"""Online VACUUM INTO + zstd backups (catalog & full archive), lock-checked restore, rotation, health verify & telemetry."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import sqlite3
import tarfile
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]

import psutil
import zstandard as zstd

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries.jobs import prune_old_jobs
from mirrormere.models import BackupResultOut, SystemHealthOut, VerifyHealthOut

_BACKUP_NAME_RE = re.compile(
    r"^mirrormere_(catalog|full)_(\d{8})_(\d{6})(?:_\d+)?\.(?:db|tar)\.zst$"
)
_ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
_SQLITE_MAGIC = b"SQLite format 3\x00"
_ALLOWED_FULL_ARCHIVE_DIRS = frozenset({"variants", "sidecars", "luts"})
_ALLOWED_FULL_ARCHIVE_ROOT_FILES = frozenset({"catalog.db", "bootstrap.toml", "manifest.json"})


class RestoreLockError(RuntimeError):
    """Raised when a catalog restore is attempted while the worker lock is active."""


class _CountingWriter(io.RawIOBase):
    """Writable wrapper counting uncompressed bytes streamed into zstd."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.bytes_written = 0

    def writable(self) -> bool:
        return True

    def write(self, b: Any) -> int:
        written = int(self._inner.write(b))
        self.bytes_written += written
        return written

    def flush(self) -> None:
        self._inner.flush()


def is_worker_lock_active(lock_path: Path) -> bool:
    """Return True if another process currently holds the advisory flock on worker.lock."""
    if fcntl is None or not lock_path.exists():
        return False
    try:
        fd = os.open(lock_path, os.O_RDWR)
    except OSError:
        try:
            fd = os.open(lock_path, os.O_RDONLY)
        except OSError:
            return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def prune_backups(
    backups_dir: Path,
    *,
    keep_daily: int = 7,
    keep_weekly: int = 4,
    protect_paths: set[Path] | None = None,
) -> tuple[int, int]:
    """Rotate .db.zst and full .tar.zst backups independently by kind.

    Keeps newest `keep_daily` days + `keep_weekly` ISO weeks per backup kind
    (catalog vs full) so creating a full archive never prunes a same-day catalog
    backup or vice versa. Returns (pruned_count, remaining_total_backups).
    """
    protected = {p.resolve() for p in (protect_paths or set())}
    by_kind: dict[str, list[tuple[datetime, Path]]] = {}
    if backups_dir.is_dir():
        for entry in backups_dir.iterdir():
            if not entry.is_file():
                continue
            m = _BACKUP_NAME_RE.match(entry.name)
            if not m:
                continue
            kind = m.group(1)
            try:
                ts = datetime.strptime(f"{m.group(2)}_{m.group(3)}", "%Y%m%d_%H%M%S").replace(
                    tzinfo=UTC
                )
            except ValueError:
                continue
            by_kind.setdefault(kind, []).append((ts, entry.resolve()))

    keep_set: set[Path] = set(protected)
    all_paths: list[Path] = []
    for parsed in by_kind.values():
        parsed.sort(key=lambda item: (item[0], item[1].name), reverse=True)
        seen_days: list[str] = []
        seen_weeks: list[tuple[int, int]] = []
        for ts, path in parsed:
            all_paths.append(path)
            day_key = ts.strftime("%Y-%m-%d")
            iso = ts.isocalendar()
            week_key = (int(iso.year), int(iso.week))

            if day_key not in seen_days and len(seen_days) < max(1, int(keep_daily)):
                seen_days.append(day_key)
                keep_set.add(path)

            if week_key not in seen_weeks and len(seen_weeks) < max(0, int(keep_weekly)):
                seen_weeks.append(week_key)
                keep_set.add(path)

    pruned = 0
    remaining = 0
    for path in all_paths:
        if path in keep_set:
            remaining += 1
        else:
            try:
                path.unlink()
                pruned += 1
            except OSError:
                remaining += 1
    return pruned, remaining


def _iter_archive_files(root_dir: Path, arc_prefix: str) -> list[tuple[Path, str]]:
    """Collect regular non-temp files under root_dir as (abs_path, posix_arcname) pairs."""
    if not root_dir.is_dir():
        return []
    resolved_root = root_dir.resolve()
    items: list[tuple[Path, str]] = []
    for dirpath, dirnames, filenames in os.walk(resolved_root):
        dirnames.sort()
        cur_dir = Path(dirpath)
        for fname in sorted(filenames):
            if fname.startswith(".tmp."):
                continue
            fpath = cur_dir / fname
            if fpath.is_symlink() or not fpath.is_file():
                continue
            resolved_file = fpath.resolve()
            if not resolved_file.is_relative_to(resolved_root):
                continue
            rel = resolved_file.relative_to(resolved_root).as_posix()
            items.append((resolved_file, f"{arc_prefix}/{rel}"))
    return items


def create_online_backup(
    db: Database,
    config: BootstrapConfig,
    *,
    output_dir: Path | None = None,
    keep_daily: int = 7,
    keep_weekly: int = 4,
    now_utc: datetime | None = None,
    full: bool = False,
) -> BackupResultOut:
    """Create a crash-safe online VACUUM INTO snapshot (.db.zst) or full .tar.zst archive."""
    target_dir = Path(output_dir).expanduser().resolve() if output_dir else config.backups_dir.resolve()
    target_dir.mkdir(parents=True, exist_ok=True)

    now = datetime.now(UTC) if now_utc is None else now_utc.astimezone(UTC)
    base_stamp = now.strftime("%Y%m%d_%H%M%S")
    prefix = "mirrormere_full" if full else "mirrormere_catalog"
    ext = "tar.zst" if full else "db.zst"
    filename = f"{prefix}_{base_stamp}.{ext}"
    final_path = target_dir / filename
    if final_path.exists():
        filename = f"{prefix}_{base_stamp}_{now.microsecond:06d}.{ext}"
        final_path = target_dir / filename

    tmp_sqlite = Path(tempfile.mktemp(prefix=".vacuum_", suffix=".db", dir=str(target_dir)))
    tmp_zst = target_dir / f".{filename}.tmp.{os.getpid()}"
    try:
        db.vacuum_into(tmp_sqlite)

        cctx = zstd.ZstdCompressor(level=3)
        if not full:
            uncompressed_bytes = tmp_sqlite.stat().st_size
            with tmp_sqlite.open("rb") as src_fh, tmp_zst.open("wb") as dst_fh:
                cctx.copy_stream(src_fh, dst_fh)
                dst_fh.flush()
                os.fsync(dst_fh.fileno())
        else:
            archived_entries: list[str] = ["catalog.db"]
            extra_files: list[tuple[Path, str]] = []
            extra_files.extend(_iter_archive_files(config.variants_dir, "variants"))
            extra_files.extend(_iter_archive_files(config.sidecars_dir, "sidecars"))
            extra_files.extend(_iter_archive_files(config.data_dir / "luts", "luts"))
            if config.bootstrap_path.is_file():
                extra_files.append((config.bootstrap_path.resolve(), "bootstrap.toml"))

            with tmp_zst.open("wb") as dst_fh:
                with cctx.stream_writer(dst_fh, closefd=False) as zstd_stream:
                    counter = _CountingWriter(zstd_stream)
                    with tarfile.open(fileobj=counter, mode="w|") as tar:
                        tar.add(tmp_sqlite, arcname="catalog.db", recursive=False)
                        for src_file, arcname in extra_files:
                            tar.add(src_file, arcname=arcname, recursive=False)
                            archived_entries.append(arcname)

                        manifest_bytes = json.dumps(
                            {
                                "format": "mirrormere_full_backup",
                                "version": 1,
                                "created_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                                "entries": archived_entries,
                            },
                            indent=2,
                        ).encode("utf-8")
                        manifest_info = tarfile.TarInfo(name="manifest.json")
                        manifest_info.size = len(manifest_bytes)
                        manifest_info.mtime = int(now.timestamp())
                        tar.addfile(manifest_info, io.BytesIO(manifest_bytes))
                    uncompressed_bytes = counter.bytes_written
                dst_fh.flush()
                os.fsync(dst_fh.fileno())

        # Sanity-verify zstd magic header before atomic rename
        with tmp_zst.open("rb") as check_fh:
            if check_fh.read(4) != _ZSTD_MAGIC:
                raise RuntimeError("Compressed backup failed zstd magic verification")

        os.replace(tmp_zst, final_path)
        compressed_bytes = final_path.stat().st_size
    finally:
        if tmp_sqlite.exists():
            tmp_sqlite.unlink()
        if tmp_zst.exists():
            tmp_zst.unlink()

    pruned_count, total_backups = prune_backups(
        target_dir,
        keep_daily=keep_daily,
        keep_weekly=keep_weekly,
        protect_paths={final_path},
    )

    return BackupResultOut(
        backup_path=str(final_path),
        filename=filename,
        compressed_bytes=compressed_bytes,
        uncompressed_bytes=uncompressed_bytes,
        created_at=now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        pruned_count=pruned_count,
        total_backups=total_backups,
    )


def _verify_sqlite_snapshot(db_path: Path, *, verify_integrity: bool = True) -> None:
    """Verify SQLite 3 magic header and optional PRAGMA integrity_check on a staged snapshot."""
    with db_path.open("rb") as check_fh:
        if check_fh.read(16) != _SQLITE_MAGIC:
            raise ValueError(f"Staged file {db_path.name} is not a valid SQLite 3 database")

    if not verify_integrity:
        return

    uri = f"file:{quote(str(db_path.resolve()))}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
    except sqlite3.Error as exc:
        raise ValueError(f"Backup SQLite database failed to open: {exc}") from exc
    try:
        rows = conn.execute("PRAGMA integrity_check").fetchall()
        vals = [str(r[0]) for r in rows]
        if vals != ["ok"]:
            raise ValueError(f"Backup SQLite integrity_check failed: {'; '.join(vals)}")
    except sqlite3.Error as exc:
        raise ValueError(f"Backup SQLite integrity_check failed: {exc}") from exc
    finally:
        conn.close()


def _validate_archive_member_name(member: tarfile.TarInfo) -> str | None:
    """Validate tar member safety and return normalized relative path, or None for safe dirs."""
    if member.issym() or member.islnk() or member.isdev() or member.isfifo():
        raise ValueError(f"Unsafe special file in backup archive: {member.name!r}")

    raw = member.name.replace("\\", "/")
    while raw.startswith("./"):
        raw = raw[2:]
    raw = raw.rstrip("/")
    if not raw:
        return None
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise ValueError(f"Unsafe absolute path in backup archive: {member.name!r}")

    parts = raw.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise ValueError(f"Unsafe path traversal in backup archive: {member.name!r}")

    if member.isdir():
        if parts[0] not in _ALLOWED_FULL_ARCHIVE_DIRS:
            raise ValueError(f"Unexpected directory in backup archive: {member.name!r}")
        return None

    if not member.isfile():
        raise ValueError(f"Unsupported tar entry type in backup archive: {member.name!r}")

    if len(parts) == 1:
        if parts[0] not in _ALLOWED_FULL_ARCHIVE_ROOT_FILES:
            raise ValueError(f"Unexpected root file in backup archive: {member.name!r}")
        return parts[0]

    if parts[0] not in _ALLOWED_FULL_ARCHIVE_DIRS:
        raise ValueError(f"Unexpected subpath in backup archive: {member.name!r}")
    return "/".join(parts)


def _atomic_copy_file(src_file: Path, dst_file: Path) -> None:
    dst_file.parent.mkdir(parents=True, exist_ok=True)
    tmp_dest = dst_file.parent / f".{dst_file.name}.restore.{os.getpid()}"
    try:
        shutil.copy2(src_file, tmp_dest)
        with tmp_dest.open("rb") as fh:
            os.fsync(fh.fileno())
        os.replace(tmp_dest, dst_file)
    finally:
        if tmp_dest.exists():
            with contextlib.suppress(OSError):
                tmp_dest.unlink()


def _cleanup_stale_wal_files(dest_db_path: Path) -> list[str]:
    """Delete stale -wal and -shm files alongside a restored SQLite database."""
    removed: list[str] = []
    for suffix in ("-wal", "-shm"):
        side_file = Path(f"{dest_db_path}{suffix}")
        if side_file.exists():
            side_file.unlink()
            removed.append(str(side_file))
    return removed


def restore_backup_to_path(
    backup_zst_path: Path,
    dest_db_path: Path,
    *,
    config: BootstrapConfig | None = None,
    force: bool = False,
    verify_integrity: bool = True,
    worker_lock_path: Path | None = None,
) -> Path:
    """Safely restore a .db.zst or full .tar.zst backup atomically with lock & integrity checks.

    - Refuses to restore if the worker lock is active unless ``force=True``.
    - Verifies zstd decompression, SQLite 3 magic header, and ``PRAGMA integrity_check``.
    - Atomically replaces ``dest_db_path`` and deletes stale ``-wal`` / ``-shm`` sidecar files.
    - For full ``.tar.zst`` archives, also restores ``variants/``, ``sidecars/``, ``luts/``,
      and ``bootstrap.toml`` safely without path traversal.
    """
    src = Path(backup_zst_path).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Backup file not found: {src}")

    dst = Path(dest_db_path).expanduser().resolve()
    lock_file = (
        Path(worker_lock_path).expanduser().resolve()
        if worker_lock_path is not None
        else (
            config.data_dir.expanduser().resolve() / "worker.lock"
            if config is not None
            else dst.parent / "worker.lock"
        )
    )
    if not force and is_worker_lock_active(lock_file):
        raise RestoreLockError(
            f"Refusing to restore while Mirrormere worker lock is active ({lock_file}). "
            "Stop the background worker first or pass --force."
        )

    with src.open("rb") as magic_fh:
        if magic_fh.read(4) != _ZSTD_MAGIC:
            raise ValueError(f"Backup {src} is not a valid zstd-compressed file")

    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix=".restore_", dir=str(dst.parent)))
    try:
        payload_path = tmp_dir / "payload.bin"
        dctx = zstd.ZstdDecompressor()
        with src.open("rb") as src_fh, payload_path.open("wb") as dst_fh:
            dctx.copy_stream(src_fh, dst_fh)
            dst_fh.flush()
            os.fsync(dst_fh.fileno())

        with payload_path.open("rb") as hdr_fh:
            header = hdr_fh.read(16)

        if header == _SQLITE_MAGIC:
            _verify_sqlite_snapshot(payload_path, verify_integrity=verify_integrity)
            os.replace(payload_path, dst)
            _cleanup_stale_wal_files(dst)
            return dst

        if not tarfile.is_tarfile(payload_path):
            raise ValueError(
                f"Backup {src} did not decompress to a valid SQLite database or tar archive"
            )

        staged_root = tmp_dir / "extracted"
        staged_root.mkdir(parents=True, exist_ok=True)
        extracted_rel_files: list[str] = []

        with tarfile.open(payload_path, mode="r:") as tar:
            for member in tar.getmembers():
                rel_name = _validate_archive_member_name(member)
                if rel_name is None:
                    continue
                target_staged = (staged_root / rel_name).resolve()
                if not target_staged.is_relative_to(staged_root.resolve()):
                    raise ValueError(f"Unsafe path escape in backup archive: {member.name!r}")
                target_staged.parent.mkdir(parents=True, exist_ok=True)
                extracted_stream = tar.extractfile(member)
                if extracted_stream is None:
                    continue
                with extracted_stream, target_staged.open("wb") as out_fh:
                    shutil.copyfileobj(extracted_stream, out_fh)
                    out_fh.flush()
                    os.fsync(out_fh.fileno())
                extracted_rel_files.append(rel_name)

        staged_db = staged_root / "catalog.db"
        if not staged_db.is_file():
            raise ValueError(f"Full backup archive {src} is missing catalog.db")

        _verify_sqlite_snapshot(staged_db, verify_integrity=verify_integrity)

        # Atomic DB swap + mandatory WAL/SHM cleanup
        os.replace(staged_db, dst)
        _cleanup_stale_wal_files(dst)

        # Restore companion directories (variants/, sidecars/, luts/) and optional bootstrap.toml
        data_root = (
            config.data_dir.expanduser().resolve() if config is not None else dst.parent.resolve()
        )
        dir_map = {
            "variants": config.variants_dir.expanduser().resolve()
            if config is not None
            else (data_root / "variants"),
            "sidecars": config.sidecars_dir.expanduser().resolve()
            if config is not None
            else (data_root / "sidecars"),
            "luts": data_root / "luts",
        }

        for rel_name in extracted_rel_files:
            if rel_name in ("catalog.db", "manifest.json"):
                continue
            staged_file = staged_root / rel_name
            if not staged_file.is_file():
                continue
            if rel_name == "bootstrap.toml":
                if config is not None:
                    _atomic_copy_file(staged_file, config.bootstrap_path.expanduser().resolve())
                continue
            top_dir, sub_rel = rel_name.split("/", 1)
            dest_base = dir_map[top_dir]
            dest_file = (dest_base / sub_rel).resolve()
            if not dest_file.is_relative_to(dest_base):
                raise ValueError(f"Refusing to restore out-of-tree file: {rel_name}")
            _atomic_copy_file(staged_file, dest_file)

        return dst
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def restore_backup_archive(
    backup_path: Path,
    config: BootstrapConfig,
    *,
    force: bool = False,
    verify_integrity: bool = True,
) -> dict[str, Any]:
    """High-level restore helper for CLI: restores catalog.db (and full-archive files) cleanly."""
    src = Path(backup_path).expanduser().resolve()
    dst = config.catalog_db_path.expanduser().resolve()
    is_full = src.name.endswith(".tar.zst")

    stale_before = [
        f"{dst}{suf}" for suf in ("-wal", "-shm") if Path(f"{dst}{suf}").exists()
    ]
    restored_db = restore_backup_to_path(
        src,
        dst,
        config=config,
        force=force,
        verify_integrity=verify_integrity,
    )
    return {
        "restored": True,
        "backup_path": str(src),
        "catalog_db_path": str(restored_db),
        "archive_type": "full" if is_full else "catalog",
        "stale_wal_files_removed": stale_before,
        "forced": force,
    }


def verify_catalog_health(db: Database, config: BootstrapConfig) -> VerifyHealthOut:
    """Run PRAGMA quick_check and audit proxies, variants, WAL size, and dead-letter queue."""
    warnings: list[str] = []

    with db.read_conn() as conn:
        qc_rows = conn.execute("PRAGMA quick_check").fetchall()
        qc_vals = [str(r[0]) for r in qc_rows]
        integrity_status = "ok" if qc_vals == ["ok"] else "; ".join(qc_vals)
        if integrity_status != "ok":
            warnings.append(f"SQLite quick_check reported: {integrity_status}")

        ver_row = conn.execute(
            "SELECT COALESCE(MAX(version), 0) AS v FROM schema_migrations"
        ).fetchone()
        schema_version = int(ver_row["v"]) if ver_row is not None else 0

        asset_count = int(
            conn.execute("SELECT COUNT(*) FROM assets WHERE status = 'active'").fetchone()[0]
        )
        proxy_rows = conn.execute("SELECT rel_path FROM asset_proxies").fetchall()
        known_proxies = {str(r["rel_path"]).replace("\\", "/") for r in proxy_rows}
        proxy_count = len(known_proxies)

        variant_rows = conn.execute(
            "SELECT rel_path FROM asset_variants WHERE status != 'deleted'"
        ).fetchall()
        variant_rel_paths = [str(r["rel_path"]) for r in variant_rows]

        dead_letter_count = int(
            conn.execute("SELECT COUNT(*) FROM jobs WHERE status = 'dead_letter'").fetchone()[0]
        )

    db_bytes = 0
    wal_bytes = 0
    if isinstance(db.db_path, Path):
        if db.db_path.is_file():
            db_bytes = db.db_path.stat().st_size
        wal_path = Path(f"{db.db_path}-wal")
        if wal_path.is_file():
            wal_bytes = wal_path.stat().st_size

    # Audit orphaned proxy files on disk
    orphan_proxy_count = 0
    proxies_root = config.proxies_dir
    if proxies_root.is_dir():
        for root_str, _, filenames in os.walk(proxies_root):
            root_path = Path(root_str)
            for fname in filenames:
                if fname.startswith("."):
                    continue
                full = root_path / fname
                rel = full.relative_to(proxies_root).as_posix()
                if rel not in known_proxies:
                    orphan_proxy_count += 1

    # Audit missing generative variants on disk
    missing_variant_count = 0
    variants_root = config.variants_dir
    for rel in variant_rel_paths:
        if not (variants_root / rel).is_file():
            missing_variant_count += 1

    if orphan_proxy_count > 0:
        warnings.append(f"{orphan_proxy_count} orphaned proxy file(s) found in cache")
    if missing_variant_count > 0:
        warnings.append(f"{missing_variant_count} referenced generative variant file(s) missing on disk")
    if dead_letter_count > 0:
        warnings.append(f"{dead_letter_count} dead-letter job(s) require attention")

    ok = integrity_status == "ok" and missing_variant_count == 0
    return VerifyHealthOut(
        ok=ok,
        integrity_status=integrity_status,
        schema_version=schema_version,
        db_bytes=db_bytes,
        wal_bytes=wal_bytes,
        asset_count=asset_count,
        proxy_count=proxy_count,
        orphan_proxy_count=orphan_proxy_count,
        missing_variant_count=missing_variant_count,
        dead_letter_count=dead_letter_count,
        warnings=warnings,
    )


def run_idle_maintenance(
    db: Database,
    *,
    prune_jobs_older_than_days: int = 7,
) -> dict[str, Any]:
    """Prune old succeeded/cancelled jobs (>7d), then run PRAGMA optimize + wal_checkpoint(TRUNCATE)."""
    with db.write_tx() as wconn:
        pruned_jobs = prune_old_jobs(wconn, older_than_days=prune_jobs_older_than_days)
    checkpoint = db.run_maintenance_pragmas()
    return {
        "optimized": True,
        "pruned_jobs": pruned_jobs,
        "wal_checkpoint": checkpoint,
    }


def _read_linux_power_supply(power_supply_root: Path) -> tuple[bool | None, int | None]:
    if not power_supply_root.is_dir():
        return None, None

    on_ac: bool | None = None
    battery_pct: int | None = None
    try:
        for entry in sorted(power_supply_root.iterdir()):
            if not entry.is_dir():
                continue
            type_file = entry / "type"
            if not type_file.is_file():
                continue
            ptype = type_file.read_text(encoding="utf-8", errors="ignore").strip().lower()
            if ptype == "mains":
                online_file = entry / "online"
                if online_file.is_file():
                    val = online_file.read_text(encoding="utf-8", errors="ignore").strip()
                    if val == "1":
                        on_ac = True
                    elif val == "0" and on_ac is None:
                        on_ac = False
            elif ptype == "battery" and battery_pct is None:
                cap_file = entry / "capacity"
                if cap_file.is_file():
                    raw_cap = cap_file.read_text(encoding="utf-8", errors="ignore").strip()
                    if raw_cap.isdigit():
                        battery_pct = max(0, min(100, int(raw_cap)))
    except OSError:
        return None, None

    return on_ac, battery_pct


def _read_power_supply(power_supply_root: Path | None = None) -> tuple[bool, int | None]:
    """Read AC/battery state cross-platform via psutil (respecting injected Linux sysfs paths)."""
    if power_supply_root is not None:
        on_ac, battery_pct = _read_linux_power_supply(power_supply_root)
        return (True if on_ac is None else on_ac), battery_pct

    try:
        batt = psutil.sensors_battery()
        if batt is not None:
            on_ac = True if batt.power_plugged is None else bool(batt.power_plugged)
            pct = max(0, min(100, int(round(float(batt.percent)))))
            return on_ac, pct
    except (AttributeError, NotImplementedError, OSError, RuntimeError):
        pass

    on_ac_sys, battery_pct_sys = _read_linux_power_supply(Path("/sys/class/power_supply"))
    return (True if on_ac_sys is None else on_ac_sys), battery_pct_sys


def _read_ram_used_pct() -> float:
    """Read system RAM utilization percentage cross-platform via psutil with /proc/meminfo fallback."""
    try:
        vm = psutil.virtual_memory()
        return round(max(0.0, min(100.0, float(vm.percent))), 1)
    except (OSError, RuntimeError, AttributeError):
        pass

    meminfo = Path("/proc/meminfo")
    if not meminfo.is_file():
        return 0.0
    total_kb = 0
    avail_kb = 0
    try:
        for line in meminfo.read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                total_kb = int(line.split()[1])
            elif line.startswith("MemAvailable:"):
                avail_kb = int(line.split()[1])
    except (OSError, ValueError, IndexError):
        return 0.0
    if total_kb <= 0:
        return 0.0
    used_pct = ((total_kb - avail_kb) / total_kb) * 100.0
    return round(max(0.0, min(100.0, used_pct)), 1)


def get_system_health(
    config: BootstrapConfig,
    *,
    disk_warn_free_gib: float = 20.0,
    power_supply_root: Path | None = None,
) -> SystemHealthOut:
    """Return live AC/battery state, cache disk free GiB, RAM usage %, and operational warnings."""
    on_ac, battery_pct = _read_power_supply(power_supply_root)

    probe = config.cache_dir
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    try:
        disk_free_gib = round(shutil.disk_usage(probe).free / (1024**3), 2)
    except OSError:
        disk_free_gib = 0.0

    ram_used_pct = _read_ram_used_pct()

    warnings: list[str] = []
    if disk_free_gib < float(disk_warn_free_gib):
        warnings.append(
            f"Low cache disk space: {disk_free_gib:.1f} GiB free (threshold {disk_warn_free_gib:.0f} GiB)"
        )
    if ram_used_pct > 90.0:
        warnings.append(f"High memory usage: {ram_used_pct:.1f}% RAM used")
    if not on_ac:
        pct_str = f" ({battery_pct}%)" if battery_pct is not None else ""
        warnings.append(f"Running on battery power{pct_str}")

    return SystemHealthOut(
        on_ac_power=on_ac,
        battery_pct=battery_pct,
        disk_free_gib=disk_free_gib,
        ram_used_pct=ram_used_pct,
        warnings=warnings,
    )
