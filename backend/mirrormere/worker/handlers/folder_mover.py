"""Atomic, catalog-preserving move of photos between folders and libraries."""

from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import time
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import folders as folders_q

logger = logging.getLogger(__name__)

_SIDECAR_EXTS = frozenset({"xmp", "aae", "dop"})
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")
_COPY_CHUNK_BYTES = 1024 * 1024
_SIDECAR_MAX_SHA256_BYTES = 4 * 1024 * 1024


def validate_target_folder_path(raw: str | None) -> str:
    """Strictly validate a relative POSIX target folder path.

    Rejects null bytes, absolute paths (leading '/' or '\\'), Windows drive-qualified
    paths, and any '..' path-traversal segments. Empty string or '.' maps to library root ''.
    """
    if raw is None:
        return ""
    if "\x00" in raw:
        raise ValueError("Invalid target_folder_path: null byte not allowed")

    stripped = raw.strip()
    if not stripped or stripped == ".":
        return ""
    if stripped.startswith("/") or stripped.startswith("\\"):
        raise ValueError("Invalid target_folder_path: absolute paths are not allowed")
    if _DRIVE_PREFIX_RE.match(stripped):
        raise ValueError("Invalid target_folder_path: drive-qualified paths are not allowed")

    normalized = stripped.replace("\\", "/")
    parts: list[str] = []
    for seg in normalized.split("/"):
        if seg == "" or seg == ".":
            continue
        if seg == "..":
            raise ValueError(
                "Invalid target_folder_path: parent traversal ('..') is not allowed"
            )
        parts.append(seg)
    return "/".join(parts)


def _resolve_and_verify_target_dir(
    target_root_raw: str,
    norm_folder: str,
    *,
    create_folder: bool,
) -> tuple[Path, Path]:
    """Resolve and validate (target_root, dest_dir), optionally creating dest_dir."""
    target_root = Path(target_root_raw).expanduser().resolve()
    if not target_root.is_dir():
        raise ValueError(f"Target library root does not exist: {target_root}")

    if not norm_folder:
        return target_root, target_root

    # Walk each segment before creation to reject symlink escapes outside target_root.
    current = target_root
    for seg in norm_folder.split("/"):
        current = current / seg
        if current.is_symlink():
            resolved_link = current.resolve()
            if resolved_link != target_root and not resolved_link.is_relative_to(target_root):
                raise ValueError(
                    "Invalid target_folder_path: symlink escapes target library root"
                )

    dest_dir = current
    if dest_dir.exists():
        if not dest_dir.is_dir():
            raise ValueError(
                f"Target folder path exists as a file, not a directory: {norm_folder}"
            )
        resolved_dest = dest_dir.resolve()
        if resolved_dest != target_root and not resolved_dest.is_relative_to(target_root):
            raise ValueError("Invalid target_folder_path: destination escapes target library root")
        return target_root, resolved_dest

    if not create_folder:
        raise ValueError(
            f"Target folder does not exist: {norm_folder!r} (pass create_folder=True to create it)"
        )

    dest_dir.mkdir(parents=True, exist_ok=True)
    resolved_dest = dest_dir.resolve()
    if resolved_dest != target_root and not resolved_dest.is_relative_to(target_root):
        raise ValueError("Invalid target_folder_path: destination escapes target library root")
    return target_root, resolved_dest


def _fsync_dir_best_effort(directory: Path) -> None:
    """Flush directory entry metadata to disk when supported by the OS/filesystem."""
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    with suppress(OSError):
        fd = os.open(str(directory), flags)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(_COPY_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


@dataclass(slots=True)
class _StagedFileMove:
    src: Path
    dst: Path
    used_cross_fs: bool
    dst_stat: os.stat_result


def _stage_atomic_move(
    src: Path,
    dst: Path,
    *,
    force_cross_fs: bool = False,
) -> _StagedFileMove:
    """Move src -> dst atomically, keeping rollback possible until DB commit succeeds.

    - Same filesystem: os.replace(src, dst) directly (rollback restores via os.replace(dst, src)).
    - Cross filesystem (or EXDEV): copy to sibling .tmp -> flush + fsync -> copystat ->
      os.replace(tmp, dst) -> fsync dir; src is left intact until caller calls
      _finalize_staged_moves() after DB commit!
    """
    if not src.is_file():
        raise FileNotFoundError(f"Source file not found: {src}")
    if os.path.lexists(dst):
        raise FileExistsError(f"Destination already exists: {dst}")

    src_stat = src.stat()
    dst_parent_stat = dst.parent.stat()
    same_fs = (not force_cross_fs) and (src_stat.st_dev == dst_parent_stat.st_dev)

    if same_fs:
        try:
            os.replace(src, dst)
            _fsync_dir_best_effort(dst.parent)
            if src.parent != dst.parent:
                _fsync_dir_best_effort(src.parent)
            return _StagedFileMove(
                src=src,
                dst=dst,
                used_cross_fs=False,
                dst_stat=dst.stat(),
            )
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise

    # Cross-filesystem atomic copy-to-.tmp + fsync + os.replace (unlink deferred until post-commit)
    tmp_path = dst.parent / f".mirrormere_move_{secrets.token_hex(8)}.tmp"
    src_hasher = hashlib.sha256()
    dst_hasher = hashlib.sha256()
    bytes_copied = 0
    try:
        with src.open("rb") as in_fh, tmp_path.open("wb") as out_fh:
            while True:
                chunk = in_fh.read(_COPY_CHUNK_BYTES)
                if not chunk:
                    break
                src_hasher.update(chunk)
                out_fh.write(chunk)
                dst_hasher.update(chunk)
                bytes_copied += len(chunk)
            out_fh.flush()
            os.fsync(out_fh.fileno())

        if bytes_copied != src_stat.st_size or src_hasher.hexdigest() != dst_hasher.hexdigest():
            raise OSError(f"Cross-filesystem copy verification failed for {src.name}")

        with suppress(OSError):
            shutil.copystat(src, tmp_path)

        if os.path.lexists(dst):
            raise FileExistsError(f"Destination appeared concurrently: {dst}")

        os.replace(tmp_path, dst)
        _fsync_dir_best_effort(dst.parent)
        return _StagedFileMove(
            src=src,
            dst=dst,
            used_cross_fs=True,
            dst_stat=dst.stat(),
        )
    except Exception:
        with suppress(OSError):
            if tmp_path.exists():
                tmp_path.unlink()
        raise


def _rollback_staged_moves(staged: list[_StagedFileMove]) -> None:
    """Undo all staged filesystem moves in reverse order if DB commit or a later move fails."""
    for item in reversed(staged):
        if item.used_cross_fs:
            # Source was never unlinked; remove the newly placed destination file.
            with suppress(OSError):
                if item.dst.exists() and item.src.exists():
                    item.dst.unlink()
        else:
            # Same-FS os.replace moved src -> dst; move it back to src.
            with suppress(OSError):
                if item.dst.exists() and not item.src.exists():
                    os.replace(item.dst, item.src)
                    _fsync_dir_best_effort(item.src.parent)


def _finalize_staged_moves(staged: list[_StagedFileMove]) -> None:
    """Unlink remaining cross-filesystem source files after SQLite transaction has committed."""
    for item in staged:
        if item.used_cross_fs and item.src.exists():
            try:
                item.src.unlink()
                _fsync_dir_best_effort(item.src.parent)
            except OSError as exc:
                logger.warning(
                    "Post-commit unlink of cross-FS source %s failed: %s",
                    item.src,
                    exc,
                )


def _classify_sidecar_type(ext: str, *, matched_full_filename: bool) -> str:
    low = ext.lower()
    if low == "xmp":
        return "xmp_darktable" if matched_full_filename else "xmp_adobe"
    if low == "aae":
        return "apple_aae"
    if low == "dop":
        return "dxo_dop"
    return "other"


@dataclass(slots=True)
class _SidecarSpec:
    db_id: int | None
    asset_id: int
    old_library_id: int
    old_rel_path: str
    abs_path: Path
    filename: str
    ext: str  # original extension casing without dot
    sidecar_type: str
    match_style: str  # 'full_filename' | 'stem' | 'verbatim'
    sha256: str | None = None


@dataclass(slots=True)
class _AssetMovePlan:
    asset_id: int
    old_library_id: int
    old_rel_path: str
    old_dir_path: str
    old_filename: str
    old_stem: str
    old_ext: str
    src_root: Path
    src_path: Path
    is_companion: bool
    companion_of_asset_id: int | None
    sidecars: list[_SidecarSpec] = field(default_factory=list)


def _fetch_asset_row(conn: sqlite3.Connection, asset_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT
            a.id,
            a.library_id,
            a.rel_path,
            a.dir_path,
            a.filename,
            a.stem,
            a.ext,
            a.status,
            a.primary_asset_id,
            lib.root_path AS library_root_path
        FROM assets a
        JOIN libraries lib ON lib.id = a.library_id
        WHERE a.id = ?
        """,
        (int(asset_id),),
    ).fetchone()
    return dict(row) if row is not None else None


def _fetch_active_companions(
    conn: sqlite3.Connection,
    asset_id: int,
) -> list[dict[str, Any]]:
    """Find active raw_jpeg and live_photo companion assets (via asset_pairs & primary_asset_id)."""
    rows = conn.execute(
        """
        SELECT DISTINCT
            a.id,
            a.library_id,
            a.rel_path,
            a.dir_path,
            a.filename,
            a.stem,
            a.ext,
            a.status,
            a.primary_asset_id,
            lib.root_path AS library_root_path
        FROM assets a
        JOIN libraries lib ON lib.id = a.library_id
        WHERE a.status = 'active'
          AND a.id != ?
          AND (
              a.id IN (
                  SELECT CASE
                      WHEN ap.primary_asset_id = ? THEN ap.secondary_asset_id
                      ELSE ap.primary_asset_id
                  END
                  FROM asset_pairs ap
                  WHERE ap.pair_type IN ('raw_jpeg', 'live_photo')
                    AND ap.status = 'active'
                    AND (ap.primary_asset_id = ? OR ap.secondary_asset_id = ?)
              )
              OR a.primary_asset_id = ?
              OR a.id = (SELECT primary_asset_id FROM assets WHERE id = ?)
          )
        ORDER BY a.id ASC
        """,
        (asset_id, asset_id, asset_id, asset_id, asset_id, asset_id),
    ).fetchall()
    return [dict(r) for r in rows]


def _infer_sidecar_match_style(
    sc_name: str,
    sc_ext: str,
    *,
    filename_low: str,
    stem_low: str,
) -> str:
    if not sc_ext:
        return "verbatim"
    base_low = sc_name[: -(len(sc_ext) + 1)].lower()
    if base_low == filename_low:
        return "full_filename"
    if base_low == stem_low:
        return "stem"
    return "verbatim"


def _discover_db_sidecars_for_asset(
    conn: sqlite3.Connection,
    *,
    asset_id: int,
    source_root: Path,
    filename: str,
    stem: str,
    claimed_paths: set[Path],
) -> list[_SidecarSpec]:
    """Collect DB-tracked sidecars owned by asset_id before scanning untracked disk sidecars."""
    specs: list[_SidecarSpec] = []
    filename_low = filename.lower()
    stem_low = stem.lower()

    db_rows = conn.execute(
        """
        SELECT id, library_id, rel_path, sidecar_type, sha256
        FROM asset_external_sidecars
        WHERE asset_id = ?
        ORDER BY id ASC
        """,
        (int(asset_id),),
    ).fetchall()
    for row in db_rows:
        sc_rel = str(row["rel_path"])
        sc_abs = (source_root / sc_rel).resolve()
        if sc_abs in claimed_paths:
            continue
        if not sc_abs.is_relative_to(source_root) or not sc_abs.is_file():
            continue
        sc_name = sc_abs.name
        sc_ext = sc_name.rsplit(".", 1)[1] if "." in sc_name else ""
        style = _infer_sidecar_match_style(
            sc_name,
            sc_ext,
            filename_low=filename_low,
            stem_low=stem_low,
        )
        claimed_paths.add(sc_abs)
        specs.append(
            _SidecarSpec(
                db_id=int(row["id"]),
                asset_id=int(asset_id),
                old_library_id=int(row["library_id"]),
                old_rel_path=sc_rel,
                abs_path=sc_abs,
                filename=sc_name,
                ext=sc_ext,
                sidecar_type=str(row["sidecar_type"]),
                match_style=style,
                sha256=str(row["sha256"]) if row["sha256"] else None,
            )
        )
    return specs


def _discover_disk_sidecars_for_asset(
    *,
    asset_id: int,
    library_id: int,
    source_root: Path,
    source_path: Path,
    filename: str,
    stem: str,
    claimed_paths: set[Path],
) -> list[_SidecarSpec]:
    """Collect untracked companion .xmp/.aae/.dop sidecars next to the source file on disk."""
    specs: list[_SidecarSpec] = []
    filename_low = filename.lower()
    stem_low = stem.lower()
    parent_dir = source_path.parent
    if not parent_dir.is_dir():
        return specs

    with suppress(OSError), os.scandir(parent_dir) as it:
        for entry in it:
            name = entry.name
            if "." not in name:
                continue
            base, ext = name.rsplit(".", 1)
            if ext.lower() not in _SIDECAR_EXTS:
                continue
            base_low = base.lower()
            if base_low not in (filename_low, stem_low):
                continue
            try:
                if not entry.is_file(follow_symlinks=False):
                    continue
            except OSError:
                continue
            sc_abs = Path(entry.path).resolve()
            if sc_abs in claimed_paths:
                continue
            if not sc_abs.is_relative_to(source_root):
                continue
            try:
                sc_rel = sc_abs.relative_to(source_root).as_posix()
            except ValueError:
                continue
            matched_full = base_low == filename_low
            claimed_paths.add(sc_abs)
            specs.append(
                _SidecarSpec(
                    db_id=None,
                    asset_id=int(asset_id),
                    old_library_id=int(library_id),
                    old_rel_path=sc_rel,
                    abs_path=sc_abs,
                    filename=name,
                    ext=ext,
                    sidecar_type=_classify_sidecar_type(
                        ext,
                        matched_full_filename=matched_full,
                    ),
                    match_style="full_filename" if matched_full else "stem",
                    sha256=None,
                )
            )
    return specs


def _rel_path_occupied(
    conn: sqlite3.Connection,
    *,
    library_id: int,
    rel_path: str,
    check_sidecars: bool = False,
) -> bool:
    row = conn.execute(
        "SELECT 1 FROM assets WHERE library_id = ? AND rel_path = ? LIMIT 1",
        (int(library_id), rel_path),
    ).fetchone()
    if row is not None:
        return True
    if check_sidecars:
        srow = conn.execute(
            "SELECT 1 FROM asset_external_sidecars WHERE library_id = ? AND rel_path = ? LIMIT 1",
            (int(library_id), rel_path),
        ).fetchone()
        if srow is not None:
            return True
    return False


def _format_disambiguated_filename(filename: str, index: int) -> tuple[str, str]:
    """Return (new_filename, new_stem) with _1, _2, ... suffix when index >= 1."""
    parsed = Path(filename)
    stem = parsed.stem
    suffix = parsed.suffix
    if index <= 0:
        return filename, stem
    new_stem = f"{stem}_{index}"
    return f"{new_stem}{suffix}", new_stem


def _format_sidecar_dest_name(
    sc: _SidecarSpec,
    *,
    new_asset_filename: str,
    new_asset_stem: str,
    index: int,
) -> str:
    if sc.match_style == "full_filename" and sc.ext:
        return f"{new_asset_filename}.{sc.ext}"
    if sc.match_style == "stem" and sc.ext:
        return f"{new_asset_stem}.{sc.ext}"
    name, _ = _format_disambiguated_filename(sc.filename, index)
    return name


def _allocate_group_destinations(
    conn: sqlite3.Connection,
    *,
    plans: list[_AssetMovePlan],
    target_library_id: int,
    dest_dir: Path,
    norm_target_folder: str,
) -> list[tuple[_AssetMovePlan, Path, str, str, str, list[tuple[_SidecarSpec, Path, str]]]]:
    """Allocate collision-free destination names for an asset + same-stem companions + sidecars.

    Uses IMG_001.jpg -> IMG_001_1.jpg -> IMG_001_2.jpg auto-disambiguation without ever
    overwriting an existing file on disk or colliding with an existing catalog row.
    """
    primary_stem_low = plans[0].old_stem.lower()
    same_stem_plans = [p for p in plans if p.old_stem.lower() == primary_stem_low]
    other_stem_plans = [p for p in plans if p.old_stem.lower() != primary_stem_low]

    def _to_rel(fname: str) -> str:
        return f"{norm_target_folder}/{fname}" if norm_target_folder else fname

    reserved_rels: set[str] = set()
    allocated: list[
        tuple[_AssetMovePlan, Path, str, str, str, list[tuple[_SidecarSpec, Path, str]]]
    ] = []

    # 1. Allocate a shared collision-free suffix index for the primary & same-stem companions
    chosen_same: list[
        tuple[_AssetMovePlan, Path, str, str, str, list[tuple[_SidecarSpec, Path, str]]]
    ] | None = None
    for idx in range(0, 10_000):
        candidate_batch: list[
            tuple[_AssetMovePlan, Path, str, str, str, list[tuple[_SidecarSpec, Path, str]]]
        ] = []
        batch_rels: set[str] = set()
        collision = False

        for plan in same_stem_plans:
            new_fname, new_stem = _format_disambiguated_filename(plan.old_filename, idx)
            new_rel = _to_rel(new_fname)
            new_path = dest_dir / new_fname
            if (
                new_rel in reserved_rels
                or new_rel in batch_rels
                or os.path.lexists(new_path)
                or _rel_path_occupied(conn, library_id=target_library_id, rel_path=new_rel)
            ):
                collision = True
                break
            batch_rels.add(new_rel)

            sc_allocs: list[tuple[_SidecarSpec, Path, str]] = []
            for sc in plan.sidecars:
                sc_fname = _format_sidecar_dest_name(
                    sc,
                    new_asset_filename=new_fname,
                    new_asset_stem=new_stem,
                    index=idx,
                )
                sc_rel = _to_rel(sc_fname)
                sc_path = dest_dir / sc_fname
                if (
                    sc_rel in reserved_rels
                    or sc_rel in batch_rels
                    or os.path.lexists(sc_path)
                    or _rel_path_occupied(
                        conn,
                        library_id=target_library_id,
                        rel_path=sc_rel,
                        check_sidecars=True,
                    )
                ):
                    collision = True
                    break
                batch_rels.add(sc_rel)
                sc_allocs.append((sc, sc_path, sc_rel))

            if collision:
                break

            candidate_batch.append((plan, new_path, new_rel, new_fname, new_stem, sc_allocs))

        if not collision:
            reserved_rels.update(batch_rels)
            chosen_same = candidate_batch
            break

    if chosen_same is None:
        raise RuntimeError(
            f"Unable to allocate collision-free destination for {plans[0].old_filename}"
        )
    allocated.extend(chosen_same)

    # 2. Allocate independent collision-free names for any companion with a distinct stem
    for plan in other_stem_plans:
        chosen_other: tuple[
            _AssetMovePlan, Path, str, str, str, list[tuple[_SidecarSpec, Path, str]]
        ] | None = None
        for idx in range(0, 10_000):
            new_fname, new_stem = _format_disambiguated_filename(plan.old_filename, idx)
            new_rel = _to_rel(new_fname)
            new_path = dest_dir / new_fname
            batch_rels = {new_rel}
            if (
                new_rel in reserved_rels
                or os.path.lexists(new_path)
                or _rel_path_occupied(conn, library_id=target_library_id, rel_path=new_rel)
            ):
                continue

            collision = False
            sc_allocs = []
            for sc in plan.sidecars:
                sc_fname = _format_sidecar_dest_name(
                    sc,
                    new_asset_filename=new_fname,
                    new_asset_stem=new_stem,
                    index=idx,
                )
                sc_rel = _to_rel(sc_fname)
                sc_path = dest_dir / sc_fname
                if (
                    sc_rel in reserved_rels
                    or sc_rel in batch_rels
                    or os.path.lexists(sc_path)
                    or _rel_path_occupied(
                        conn,
                        library_id=target_library_id,
                        rel_path=sc_rel,
                        check_sidecars=True,
                    )
                ):
                    collision = True
                    break
                batch_rels.add(sc_rel)
                sc_allocs.append((sc, sc_path, sc_rel))

            if not collision:
                reserved_rels.update(batch_rels)
                chosen_other = (plan, new_path, new_rel, new_fname, new_stem, sc_allocs)
                break

        if chosen_other is None:
            raise RuntimeError(
                f"Unable to allocate collision-free destination for {plan.old_filename}"
            )
        allocated.append(chosen_other)

    return allocated


def _update_vec_library_id(
    conn: sqlite3.Connection,
    asset_id: int,
    target_library_id: int,
) -> None:
    """Update sqlite-vec metadata library_id in place when moving across libraries."""
    with suppress(sqlite3.OperationalError):
        txt_row = conn.execute(
            """
            SELECT embedding, captured_year, media_type, model_config_id
            FROM vec_text_embeddings
            WHERE asset_id = ?
            """,
            (int(asset_id),),
        ).fetchone()
        if txt_row is not None:
            conn.execute("DELETE FROM vec_text_embeddings WHERE asset_id = ?", (int(asset_id),))
            conn.execute(
                """
                INSERT INTO vec_text_embeddings (
                    asset_id, embedding, library_id, captured_year, media_type, model_config_id
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    int(asset_id),
                    txt_row["embedding"],
                    int(target_library_id),
                    int(txt_row["captured_year"]),
                    str(txt_row["media_type"]),
                    int(txt_row["model_config_id"]),
                ),
            )

    with suppress(sqlite3.OperationalError):
        img_row = conn.execute(
            """
            SELECT embedding, captured_year, media_type
            FROM vec_image_embeddings
            WHERE asset_id = ?
            """,
            (int(asset_id),),
        ).fetchone()
        if img_row is not None:
            conn.execute("DELETE FROM vec_image_embeddings WHERE asset_id = ?", (int(asset_id),))
            conn.execute(
                """
                INSERT INTO vec_image_embeddings (
                    asset_id, library_id, captured_year, media_type, embedding
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    int(asset_id),
                    int(target_library_id),
                    int(img_row["captured_year"]),
                    str(img_row["media_type"]),
                    img_row["embedding"],
                ),
            )


def _record_event_journal(
    conn: sqlite3.Connection,
    event_name: str,
    payload: dict[str, Any],
) -> None:
    """Append event to cross-process event_journal table when available (migration 0017+)."""
    with suppress(sqlite3.OperationalError):
        conn.execute(
            """
            INSERT INTO event_journal (event_name, payload_json, created_at_ms)
            VALUES (?, ?, ?)
            """,
            (
                event_name,
                json.dumps(payload, separators=(",", ":"), ensure_ascii=False),
                int(time.time() * 1000),
            ),
        )


def move_assets_to_folder(
    db: Database,
    config: BootstrapConfig | None = None,
    *,
    asset_ids: list[int],
    target_library_id: int,
    target_folder_path: str,
    create_folder: bool = False,
    move_companions: bool = True,
    event_hub: Any | None = None,
    _force_cross_fs: bool = False,
) -> dict[str, Any]:
    """Atomically move selected assets (and optional companions/sidecars) into target folder.

    Preserves assets.id in place so 100% of ratings, flags, captions, faces, edit_stacks,
    AI denoise cache, collections, and share links remain intact.
    """
    _ = config  # reserved for future shadow-sidecar or cache hooks
    norm_folder = validate_target_folder_path(target_folder_path)

    with db.read_conn() as rconn:
        target_lib = rconn.execute(
            "SELECT id, name, root_path FROM libraries WHERE id = ?",
            (int(target_library_id),),
        ).fetchone()
    if target_lib is None:
        raise LookupError(f"Target library {target_library_id} not found")

    target_root, dest_dir = _resolve_and_verify_target_dir(
        str(target_lib["root_path"]),
        norm_folder,
        create_folder=create_folder,
    )

    unique_ids = list(dict.fromkeys(int(aid) for aid in asset_ids))
    moved_records: list[dict[str, Any]] = []
    error_records: list[dict[str, Any]] = []
    undo_entries: list[dict[str, Any]] = []
    published_events: list[dict[str, Any]] = []
    skipped_count = 0
    processed_asset_ids: set[int] = set()

    for requested_id in unique_ids:
        if requested_id in processed_asset_ids:
            continue

        with db.read_conn() as rconn:
            primary_row = _fetch_asset_row(rconn, requested_id)
            if primary_row is None:
                error_records.append(
                    {"asset_id": requested_id, "error": f"Asset {requested_id} not found"}
                )
                processed_asset_ids.add(requested_id)
                continue

            if str(primary_row["status"]) != "active":
                error_records.append(
                    {
                        "asset_id": requested_id,
                        "error": f"Asset {requested_id} is not active (status={primary_row['status']})",
                    }
                )
                processed_asset_ids.add(requested_id)
                continue

            try:
                old_dir_norm = folders_q.normalize_folder_path(str(primary_row["dir_path"] or ""))
            except ValueError:
                old_dir_norm = str(primary_row["dir_path"] or "")

            if int(primary_row["library_id"]) == int(target_library_id) and old_dir_norm == norm_folder:
                skipped_count += 1
                processed_asset_ids.add(requested_id)
                continue

            raw_group: list[tuple[dict[str, Any], bool, int | None]] = [
                (primary_row, False, None)
            ]
            if move_companions:
                for comp in _fetch_active_companions(rconn, requested_id):
                    cid = int(comp["id"])
                    if cid in processed_asset_ids:
                        continue
                    try:
                        comp_dir_norm = folders_q.normalize_folder_path(str(comp["dir_path"] or ""))
                    except ValueError:
                        comp_dir_norm = str(comp["dir_path"] or "")
                    if int(comp["library_id"]) == int(target_library_id) and comp_dir_norm == norm_folder:
                        continue
                    raw_group.append((comp, True, requested_id))

            # Validate source files & discover sidecars
            plans: list[_AssetMovePlan] = []
            claimed_sidecar_paths: set[Path] = set()
            group_error: str | None = None

            for row_dict, is_comp, comp_of in raw_group:
                aid = int(row_dict["id"])
                src_root = Path(str(row_dict["library_root_path"])).expanduser().resolve()
                src_rel = str(row_dict["rel_path"])
                src_path = (src_root / src_rel).resolve()
                if not src_path.is_relative_to(src_root):
                    msg = f"Source path escapes library root: {src_rel}"
                    if not is_comp:
                        group_error = msg
                        break
                    error_records.append({"asset_id": aid, "error": msg})
                    continue
                if not src_path.is_file():
                    msg = f"Source file missing on disk: {src_rel}"
                    if not is_comp:
                        group_error = msg
                        break
                    error_records.append({"asset_id": aid, "error": msg})
                    continue

                try:
                    row_dir_norm = folders_q.normalize_folder_path(str(row_dict["dir_path"] or ""))
                except ValueError:
                    row_dir_norm = str(row_dict["dir_path"] or "")

                plans.append(
                    _AssetMovePlan(
                        asset_id=aid,
                        old_library_id=int(row_dict["library_id"]),
                        old_rel_path=src_rel,
                        old_dir_path=row_dir_norm,
                        old_filename=str(row_dict["filename"]),
                        old_stem=str(row_dict["stem"]),
                        old_ext=str(row_dict["ext"]),
                        src_root=src_root,
                        src_path=src_path,
                        is_companion=is_comp,
                        companion_of_asset_id=comp_of,
                        sidecars=[],
                    )
                )

            # Pass 1: Claim all DB-tracked sidecars for every asset in the group first,
            # preserving exact asset_id ownership on RAW+JPEG / Live Photo pairs.
            # Pass 2: Pick up any untracked companion .xmp/.aae/.dop files on disk.
            if group_error is None and move_companions and plans:
                for plan in plans:
                    plan.sidecars.extend(
                        _discover_db_sidecars_for_asset(
                            rconn,
                            asset_id=plan.asset_id,
                            source_root=plan.src_root,
                            filename=plan.old_filename,
                            stem=plan.old_stem,
                            claimed_paths=claimed_sidecar_paths,
                        )
                    )
                for plan in plans:
                    plan.sidecars.extend(
                        _discover_disk_sidecars_for_asset(
                            asset_id=plan.asset_id,
                            library_id=plan.old_library_id,
                            source_root=plan.src_root,
                            source_path=plan.src_path,
                            filename=plan.old_filename,
                            stem=plan.old_stem,
                            claimed_paths=claimed_sidecar_paths,
                        )
                    )

        if group_error is not None or not plans:
            error_records.append(
                {
                    "asset_id": requested_id,
                    "error": group_error or f"Unable to move asset {requested_id}",
                }
            )
            processed_asset_ids.add(requested_id)
            continue

        staged_moves: list[_StagedFileMove] = []
        try:
            with db.read_conn() as rconn:
                allocations = _allocate_group_destinations(
                    rconn,
                    plans=plans,
                    target_library_id=int(target_library_id),
                    dest_dir=dest_dir,
                    norm_target_folder=norm_folder,
                )

            # Stage all filesystem moves first (with full rollback on any failure)
            asset_staged_map: dict[int, _StagedFileMove] = {}
            sidecar_staged_map: dict[tuple[int, str], _StagedFileMove] = {}

            for plan, new_path, _new_rel, _new_fname, _new_stem, sc_allocs in allocations:
                if not new_path.resolve().is_relative_to(target_root):
                    raise ValueError("Destination file escapes target library root")
                st_move = _stage_atomic_move(
                    plan.src_path,
                    new_path,
                    force_cross_fs=_force_cross_fs,
                )
                staged_moves.append(st_move)
                asset_staged_map[plan.asset_id] = st_move

                for sc, sc_dest_path, _sc_new_rel in sc_allocs:
                    if not sc_dest_path.resolve().is_relative_to(target_root):
                        raise ValueError("Destination sidecar escapes target library root")
                    sc_move = _stage_atomic_move(
                        sc.abs_path,
                        sc_dest_path,
                        force_cross_fs=_force_cross_fs,
                    )
                    staged_moves.append(sc_move)
                    sidecar_staged_map[(plan.asset_id, sc.old_rel_path)] = sc_move

            # Commit all catalog updates atomically in one SQLite write transaction
            group_events: list[dict[str, Any]] = []
            group_moved: list[dict[str, Any]] = []
            group_undo: list[dict[str, Any]] = []

            with db.write_tx() as wconn:
                has_inbox_ignored = (
                    wconn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'inbox_ignored_assets'"
                    ).fetchone()
                    is not None
                )

                for plan, _new_path, new_rel, new_fname, new_stem, sc_allocs in allocations:
                    st_move = asset_staged_map[plan.asset_id]
                    st = st_move.dst_stat
                    new_ext = Path(new_fname).suffix.lstrip(".").lower()

                    wconn.execute(
                        """
                        UPDATE assets
                        SET library_id   = ?,
                            rel_path     = ?,
                            dir_path     = ?,
                            filename     = ?,
                            stem         = ?,
                            ext          = ?,
                            file_size    = ?,
                            mtime_ns     = ?,
                            ctime_ns     = ?,
                            dev_id       = ?,
                            inode        = ?,
                            last_seen_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
                            updated_at   = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                        WHERE id = ?
                        """,
                        (
                            int(target_library_id),
                            new_rel,
                            norm_folder,
                            new_fname,
                            new_stem,
                            new_ext,
                            int(st.st_size),
                            int(st.st_mtime_ns),
                            int(st.st_ctime_ns),
                            int(st.st_dev),
                            int(st.st_ino),
                            plan.asset_id,
                        ),
                    )

                    # Preserve existing cached proxies without regeneration
                    wconn.execute(
                        "UPDATE asset_proxies SET source_mtime_ns = ? WHERE asset_id = ?",
                        (int(st.st_mtime_ns), plan.asset_id),
                    )

                    if plan.old_library_id != int(target_library_id):
                        if has_inbox_ignored:
                            wconn.execute(
                                "DELETE FROM inbox_ignored_assets WHERE asset_id = ?",
                                (plan.asset_id,),
                            )
                        _update_vec_library_id(wconn, plan.asset_id, int(target_library_id))

                    # Update or record moved companion sidecars
                    moved_sc_list: list[dict[str, str]] = []
                    for sc, sc_dest_path, sc_new_rel in sc_allocs:
                        sc_move = sidecar_staged_map[(plan.asset_id, sc.old_rel_path)]
                        sc_stat = sc_move.dst_stat
                        if sc.db_id is not None:
                            wconn.execute(
                                """
                                UPDATE asset_external_sidecars
                                SET library_id    = ?,
                                    rel_path      = ?,
                                    file_size     = ?,
                                    mtime_ns      = ?,
                                    discovered_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                                WHERE id = ?
                                """,
                                (
                                    int(target_library_id),
                                    sc_new_rel,
                                    int(sc_stat.st_size),
                                    int(sc_stat.st_mtime_ns),
                                    sc.db_id,
                                ),
                            )
                        else:
                            sc_sha = sc.sha256
                            if sc_sha is None and sc_stat.st_size <= _SIDECAR_MAX_SHA256_BYTES:
                                with suppress(OSError):
                                    sc_sha = _sha256_file(sc_dest_path)
                            wconn.execute(
                                """
                                INSERT INTO asset_external_sidecars (
                                    asset_id, library_id, rel_path, sidecar_type,
                                    file_size, mtime_ns, sha256
                                )
                                VALUES (?, ?, ?, ?, ?, ?, ?)
                                ON CONFLICT(library_id, rel_path) DO UPDATE SET
                                    asset_id      = excluded.asset_id,
                                    sidecar_type  = excluded.sidecar_type,
                                    file_size     = excluded.file_size,
                                    mtime_ns      = excluded.mtime_ns,
                                    sha256        = COALESCE(excluded.sha256, asset_external_sidecars.sha256),
                                    discovered_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                                """,
                                (
                                    plan.asset_id,
                                    int(target_library_id),
                                    sc_new_rel,
                                    sc.sidecar_type,
                                    int(sc_stat.st_size),
                                    int(sc_stat.st_mtime_ns),
                                    sc_sha,
                                ),
                            )
                        moved_sc_list.append(
                            {
                                "old_rel_path": sc.old_rel_path,
                                "new_rel_path": sc_new_rel,
                                "sidecar_type": sc.sidecar_type,
                            }
                        )

                    # Refresh FTS5 search document with new rel_path / dir_path / filename
                    assets_q.sync_asset_search_doc(wconn, plan.asset_id)

                    ev_payload: dict[str, Any] = {
                        "id": plan.asset_id,
                        "asset_id": plan.asset_id,
                        "library_id": int(target_library_id),
                        "old_library_id": plan.old_library_id,
                        "rel_path": new_rel,
                        "dir_path": norm_folder,
                        "old_dir_path": plan.old_dir_path,
                        "filename": new_fname,
                        "action": "moved",
                    }
                    _record_event_journal(wconn, "asset_updated", ev_payload)
                    group_events.append(ev_payload)

                    group_moved.append(
                        {
                            "asset_id": plan.asset_id,
                            "old_library_id": plan.old_library_id,
                            "old_rel_path": plan.old_rel_path,
                            "old_dir_path": plan.old_dir_path,
                            "old_filename": plan.old_filename,
                            "new_library_id": int(target_library_id),
                            "new_rel_path": new_rel,
                            "new_dir_path": norm_folder,
                            "new_filename": new_fname,
                            "is_companion": plan.is_companion,
                            "companion_of_asset_id": plan.companion_of_asset_id,
                            "moved_sidecars": moved_sc_list,
                            "used_cross_fs_copy": st_move.used_cross_fs,
                        }
                    )
                    group_undo.append(
                        {
                            "asset_id": plan.asset_id,
                            "old_library_id": plan.old_library_id,
                            "old_dir_path": plan.old_dir_path,
                            "old_rel_path": plan.old_rel_path,
                            "old_filename": plan.old_filename,
                        }
                    )

            # DB committed cleanly: now unlink any cross-FS source files
            _finalize_staged_moves(staged_moves)

            for plan in plans:
                processed_asset_ids.add(plan.asset_id)
            moved_records.extend(group_moved)
            undo_entries.extend(group_undo)
            published_events.extend(group_events)
        except Exception as exc:
            _rollback_staged_moves(staged_moves)
            error_records.append({"asset_id": requested_id, "error": str(exc)})
            processed_asset_ids.add(requested_id)

    if moved_records:
        folders_q.clear_folder_tree_cache()
        if event_hub is not None:
            for ev in published_events:
                with suppress(Exception):
                    event_hub.publish("asset_updated", ev)

    return {
        "moved_count": len(moved_records),
        "skipped_count": skipped_count,
        "failed_count": len(error_records),
        "target_library_id": int(target_library_id),
        "target_folder_path": norm_folder,
        "moved": moved_records,
        "errors": error_records,
        "undo": undo_entries,
    }
