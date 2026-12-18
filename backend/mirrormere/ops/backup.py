"""Online VACUUM INTO + zstd backups with daily/weekly rotation, catalog health verify & system telemetry."""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import zstandard as zstd

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.models import BackupResultOut, SystemHealthOut, VerifyHealthOut

_BACKUP_NAME_RE = re.compile(r"^mirrormere_catalog_(\d{8})_(\d{6})(?:_\d+)?\.db\.zst$")
_ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
_SQLITE_MAGIC = b"SQLite format 3\x00"


def prune_backups(
    backups_dir: Path,
    *,
    keep_daily: int = 7,
    keep_weekly: int = 4,
    protect_paths: set[Path] | None = None,
) -> tuple[int, int]:
    """Rotate .db.zst backups keeping newest `keep_daily` days + `keep_weekly` ISO weeks.

    Returns (pruned_count, remaining_total_backups).
    """
    protected = {p.resolve() for p in (protect_paths or set())}
    parsed: list[tuple[datetime, Path]] = []
    if backups_dir.is_dir():
        for entry in backups_dir.iterdir():
            if not entry.is_file():
                continue
            m = _BACKUP_NAME_RE.match(entry.name)
            if not m:
                continue
            try:
                ts = datetime.strptime(f"{m.group(1)}_{m.group(2)}", "%Y%m%d_%H%M%S").replace(
                    tzinfo=UTC
                )
            except ValueError:
                continue
            parsed.append((ts, entry.resolve()))

    # Sort newest first
    parsed.sort(key=lambda item: (item[0], item[1].name), reverse=True)

    keep_set: set[Path] = set(protected)
    seen_days: list[str] = []
    seen_weeks: list[tuple[int, int]] = []

    for ts, path in parsed:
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
    for _, path in parsed:
        if path in keep_set:
            remaining += 1
        else:
            try:
                path.unlink()
                pruned += 1
            except OSError:
                remaining += 1
    return pruned, remaining


def create_online_backup(
    db: Database,
    config: BootstrapConfig,
    *,
    output_dir: Path | None = None,
    keep_daily: int = 7,
    keep_weekly: int = 4,
    now_utc: datetime | None = None,
) -> BackupResultOut:
    """Create a crash-safe online VACUUM INTO snapshot compressed atomically with zstd."""
    target_dir = Path(output_dir).expanduser().resolve() if output_dir else config.backups_dir.resolve()
    target_dir.mkdir(parents=True, exist_ok=True)

    now = datetime.now(UTC) if now_utc is None else now_utc.astimezone(UTC)
    base_stamp = now.strftime("%Y%m%d_%H%M%S")
    filename = f"mirrormere_catalog_{base_stamp}.db.zst"
    final_path = target_dir / filename
    if final_path.exists():
        filename = f"mirrormere_catalog_{base_stamp}_{now.microsecond:06d}.db.zst"
        final_path = target_dir / filename

    tmp_sqlite = Path(tempfile.mktemp(prefix=".vacuum_", suffix=".db", dir=str(target_dir)))
    tmp_zst = target_dir / f".{filename}.tmp.{os.getpid()}"
    try:
        db.vacuum_into(tmp_sqlite)
        uncompressed_bytes = tmp_sqlite.stat().st_size

        cctx = zstd.ZstdCompressor(level=3)
        with tmp_sqlite.open("rb") as src_fh, tmp_zst.open("wb") as dst_fh:
            cctx.copy_stream(src_fh, dst_fh)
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


def restore_backup_to_path(backup_zst_path: Path, dest_db_path: Path) -> Path:
    """Decompress a .db.zst backup atomically to dest_db_path and verify SQLite header."""
    src = Path(backup_zst_path).expanduser().resolve()
    dst = Path(dest_db_path).expanduser().resolve()
    dst.parent.mkdir(parents=True, exist_ok=True)

    tmp_out = dst.with_name(f".{dst.name}.restore.{os.getpid()}")
    try:
        dctx = zstd.ZstdDecompressor()
        with src.open("rb") as src_fh, tmp_out.open("wb") as dst_fh:
            dctx.copy_stream(src_fh, dst_fh)
            dst_fh.flush()
            os.fsync(dst_fh.fileno())

        with tmp_out.open("rb") as check_fh:
            if check_fh.read(16) != _SQLITE_MAGIC:
                raise ValueError(f"Backup {src} did not decompress to a valid SQLite database")

        os.replace(tmp_out, dst)
        return dst
    finally:
        if tmp_out.exists():
            tmp_out.unlink()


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


def run_idle_maintenance(db: Database) -> dict[str, Any]:
    """Run PRAGMA optimize and PRAGMA wal_checkpoint(TRUNCATE) cleanly."""
    checkpoint = db.run_maintenance_pragmas()
    return {
        "optimized": True,
        "wal_checkpoint": checkpoint,
    }


def _read_power_supply(power_supply_root: Path) -> tuple[bool, int | None]:
    if not power_supply_root.is_dir():
        return True, None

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
        return True, None

    return (True if on_ac is None else on_ac), battery_pct


def _read_ram_used_pct() -> float:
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
    ps_root = power_supply_root if power_supply_root is not None else Path("/sys/class/power_supply")
    on_ac, battery_pct = _read_power_supply(ps_root)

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
