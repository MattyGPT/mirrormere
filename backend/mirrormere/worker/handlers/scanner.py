"""Strictly read-only media scanner, 2-pass move reconciler, pair detector, and watchdog watcher."""

from __future__ import annotations

import contextlib
import fnmatch
import hashlib
import json
import logging
import mimetypes
import os
import re
import sqlite3
import struct
import sys
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from mirrormere.db.connection import Database
from mirrormere.db.queries.assets import sync_asset_search_doc
from mirrormere.db.queries.jobs import enqueue_job, record_journal_event
from mirrormere.db.queries.libraries import set_library_available, touch_library_scan

logger = logging.getLogger(__name__)

# Strict case-insensitive media allowlists (extensions stored without leading dot)
RAW_EXTS = frozenset({"arw", "dng", "cr2", "cr3", "nef", "raf", "orf", "rw2", "pef", "srw"})
STILL_PHOTO_EXTS = frozenset(
    {"jpg", "jpeg", "png", "webp", "heic", "heif", "tif", "tiff", "bmp", "avif", "jxl"}
)
PHOTO_EXTS = STILL_PHOTO_EXTS | RAW_EXTS
ANIMATED_EXTS = frozenset({"gif"})
VIDEO_EXTS = frozenset({"mov", "mp4", "m4v", "avi", "3gp", "mkv", "webm"})
LIVE_PHOTO_STILL_EXTS = frozenset({"jpg", "jpeg", "heic", "heif"})

ALLOWED_EXTS = PHOTO_EXTS | ANIMATED_EXTS | VIDEO_EXTS
SIDECAR_EXTS = frozenset({"xmp", "aae", "dop"})

IGNORED_DIR_NAMES = frozenset(
    {
        "@eadir",
        "#recycle",
        "__macosx",
        "system volume information",
        "$recycle.bin",
        ".sync",
    }
)

IGNORED_FILE_NAMES = frozenset({"thumbs.db", "desktop.ini", ".ds_store"})

IGNORED_EXTS = frozenset(
    {
        "aae",
        "thm",
        "doentry",
        "ini",
        "pi2",
        "dbf",
        "cdx",
        "fpt",
        "html",
        "htm",
        "info",
        "pdf",
        "xml",
        "zip",
        "url",
        "xmp",
        "dop",
        "db",
        "tmp",
        "part",
        "crdownload",
        "!sync",
        "bts",
    }
)

_MIME_OVERRIDES: dict[str, str] = {
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
    "heic": "image/heic",
    "heif": "image/heif",
    "tif": "image/tiff",
    "tiff": "image/tiff",
    "gif": "image/gif",
    "bmp": "image/bmp",
    "avif": "image/avif",
    "jxl": "image/jxl",
    "arw": "image/x-sony-arw",
    "dng": "image/x-adobe-dng",
    "cr2": "image/x-canon-cr2",
    "cr3": "image/x-canon-cr3",
    "nef": "image/x-nikon-nef",
    "raf": "image/x-fuji-raf",
    "orf": "image/x-olympus-orf",
    "rw2": "image/x-panasonic-rw2",
    "pef": "image/x-pentax-pef",
    "srw": "image/x-samsung-srw",
    "mov": "video/quicktime",
    "mp4": "video/mp4",
    "m4v": "video/x-m4v",
    "avi": "video/x-msvideo",
    "3gp": "video/3gpp",
    "mkv": "video/x-matroska",
    "webm": "video/webm",
}

_FILENAME_TS_RE = re.compile(
    r"(?<!\d)(19\d{2}|20\d{2})[-_]?(\d{2})[-_]?(\d{2})[-_ T](\d{2})[:._-]?(\d{2})[:._-]?(\d{2})(?!\d)"
)
_DATE_ONLY_RE = re.compile(
    r"(?<!\d)((?:18|19|20)\d{2})[-._](\d{2})[-._](\d{2})(?!\d)"
)
_COMPACT_DATE_RE = re.compile(
    r"(?<!\d)((?:19|20)\d{2})(\d{2})(\d{2})(?!\d)"
)
# Distinguish archival scans like "1995 Holiday 3" from "IMG_1995" and bare serial numbers.
_LEADING_YEAR_SCAN_RE = re.compile(
    r"^\s*((?:18|19|20)\d{2})(?=$|[ ._-]+[^\d ._-])"
)
_FOLDER_MONTH_RE = re.compile(
    r"^((?:18|19|20)\d{2})[-._ ](\d{2})(?!\d)"
)
_STANDALONE_YEAR_RE = re.compile(
    r"(?<![A-Za-z0-9])((?:18|19|20)\d{2})(?![A-Za-z0-9])"
)

_QUICK_HASH_CHUNK_BYTES = 65_536
_SYNC_SHA256_MAX_BYTES = 4 * 1024 * 1024  # 4 MiB; larger files defer full sha256 to hash_compute
SCAN_COMMIT_CHUNK_SIZE = 500
MASS_VANISH_RATIO_THRESHOLD = 0.25
MASS_VANISH_MIN_ACTIVE_ASSETS = 10

NETWORK_FS_TYPES = frozenset(
    {
        "cifs",
        "smb",
        "smb2",
        "smb3",
        "smbfs",
        "nfs",
        "nfs4",
        "fuse.sshfs",
        "sshfs",
        "davfs",
        "fuse.rclone",
        "afpfs",
        "webdav",
        "ncpfs",
    }
)

_MOTION_PHOTO_EXTS = frozenset({"jpg", "jpeg", "heic", "heif"})
_MICRO_VIDEO_OFFSET_RE = re.compile(
    rb'GCamera:MicroVideoOffset\s*=\s*"(\d+)"|<GCamera:MicroVideoOffset>\s*(\d+)\s*</GCamera:MicroVideoOffset>'
)
_CONTAINER_ITEM_RE = re.compile(rb"<(?:Container:Item|rdf:li)\b([^>]*)/?>", re.DOTALL)
_ITEM_LENGTH_RE = re.compile(rb'Item:Length\s*=\s*"(\d+)"')
_MP4_FTYP_BRANDS = (b"ftypmp4", b"ftypisom", b"ftyp3gp", b"ftypM4V", b"ftypqt ", b"ftypavc1")
_MOTION_PHOTO_MAX_TAIL_SCAN_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class DiscoveredFile:
    rel_path: str
    dir_path: str
    filename: str
    stem: str
    ext: str
    media_type: str
    mime_type: str
    is_raw: bool
    abs_path: Path
    file_size: int
    mtime_ns: int
    ctime_ns: int | None
    dev_id: int | None
    inode: int | None


@dataclass(frozen=True, slots=True)
class DiscoveredSidecar:
    rel_path: str
    dir_path: str
    filename: str
    ext: str
    abs_path: Path
    file_size: int
    mtime_ns: int


@dataclass(frozen=True, slots=True)
class ScanSummary:
    library_id: int
    scan_run_id: int
    files_scanned: int
    files_added: int
    files_moved: int
    files_modified: int
    files_missing: int
    pairs_created: int
    aborted_mass_vanish: bool
    is_available: bool


def newest_first_priority(captured_at_utc: str, *, offset: int = 0) -> int:
    """Map UTC ISO timestamp to an integer queue priority (smaller = newer = runs first)."""
    try:
        dt = datetime.fromisoformat(captured_at_utc.replace("Z", "+00:00"))
        epoch_minutes = int(dt.timestamp() // 60)
    except ValueError:
        epoch_minutes = 0
    # 50_000_000 minutes is year ~2065; ensures positive priorities ordered newest-first
    return max(1, (50_000_000 - epoch_minutes) + offset)


def _make_precise_utc(
    year: int,
    month: int | None = None,
    day: int | None = None,
    *,
    hour: int | None = None,
    minute: int | None = None,
    second: int | None = None,
) -> tuple[datetime, str] | None:
    if not (1800 <= year <= 2099):
        return None
    m = month if month is not None else 7
    d = day if day is not None else (1 if month is None else 15)
    hh = hour if hour is not None else 12
    mm = minute if minute is not None else 0
    ss = second if second is not None else 0
    try:
        dt = datetime(year, m, d, hh, mm, ss, tzinfo=UTC)
    except ValueError:
        return None
    if month is None:
        precision = "year"
    elif day is None:
        precision = "month"
    elif hour is None:
        precision = "day"
    else:
        precision = "time"
    return dt, precision


def parse_date_with_precision_from_filename(filename: str) -> tuple[datetime, str] | None:
    """Extract (utc_datetime, precision) from camera timestamps, YYYY-MM-DD dates, or archival scan years."""
    stem = Path(filename).stem
    match = _FILENAME_TS_RE.search(stem)
    if match:
        y, mo, d, hh, mm, ss = (int(g) for g in match.groups())
        return _make_precise_utc(y, mo, d, hour=hh, minute=mm, second=ss)

    date_m = _DATE_ONLY_RE.search(stem) or _COMPACT_DATE_RE.search(stem)
    if date_m:
        y, mo, d = (int(g) for g in date_m.groups())
        res = _make_precise_utc(y, mo, d)
        if res is not None:
            return res

    year_m = _LEADING_YEAR_SCAN_RE.match(stem)
    if year_m:
        return _make_precise_utc(int(year_m.group(1)))

    return None


def parse_date_with_precision_from_folder(dir_path: str) -> tuple[datetime, str] | None:
    """Extract (utc_datetime, precision) from enclosing folder names (deepest-first), skipping multi-year ranges."""
    if not dir_path:
        return None
    parts = [p.strip() for p in str(dir_path).replace("\\", "/").split("/") if p.strip() and p.strip() != "."]
    for name in reversed(parts):
        years = _STANDALONE_YEAR_RE.findall(name)
        if len(years) > 1:
            return None
        date_m = _DATE_ONLY_RE.search(name)
        if date_m:
            res = _make_precise_utc(int(date_m.group(1)), int(date_m.group(2)), int(date_m.group(3)))
            if res is not None:
                return res
        month_m = _FOLDER_MONTH_RE.match(name)
        if month_m:
            res = _make_precise_utc(int(month_m.group(1)), int(month_m.group(2)))
            if res is not None:
                return res
        if len(years) == 1:
            res = _make_precise_utc(int(years[0]))
            if res is not None:
                return res
    return None


def parse_timestamp_from_filename(filename: str) -> datetime | None:
    """Extract a UTC datetime from common camera filename patterns (e.g. YYYYMMDD_HHMMSS)."""
    parsed = parse_date_with_precision_from_filename(filename)
    return parsed[0] if parsed is not None else None


def mtime_ns_to_utc(mtime_ns: int) -> datetime:
    """Convert nanosecond epoch mtime to a UTC datetime."""
    return datetime.fromtimestamp(mtime_ns / 1_000_000_000, tz=UTC)


def format_utc_iso(dt: datetime) -> str:
    """Format a timezone-aware datetime as canonical ISO-8601 UTC with milliseconds."""
    utc_dt = dt.astimezone(UTC)
    return utc_dt.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def classify_extension(ext_no_dot: str, *, include_videos: bool = True) -> tuple[str, str, bool] | None:
    """Return (media_type, mime_type, is_raw) for an allowed extension, or None if ignored."""
    ext = ext_no_dot.lower()
    if ext in IGNORED_EXTS or ext not in ALLOWED_EXTS:
        return None
    if ext in VIDEO_EXTS:
        if not include_videos:
            return None
        media_type = "video"
        is_raw = False
    elif ext in ANIMATED_EXTS:
        media_type = "animated"
        is_raw = False
    else:
        media_type = "photo"
        is_raw = ext in RAW_EXTS

    mime = _MIME_OVERRIDES.get(ext)
    if not mime:
        guessed, _ = mimetypes.guess_type(f"file.{ext}")
        mime = guessed or "application/octet-stream"
    return media_type, mime, is_raw


def is_ignored_dir_name(name: str) -> bool:
    """Return True for hidden dot-directories and known NAS/OS clutter folders."""
    return name.startswith(".") or name.lower() in IGNORED_DIR_NAMES


def is_sync_temp_filename(name: str) -> bool:
    """Return True for Syncthing, Resilio Sync, and partial sync/download temp filenames."""
    low = name.lower()
    if low.startswith(".syncthing.") or low.startswith("~syncthing~"):
        return True
    if low == ".sync" or low.startswith(".sync."):
        return True
    return low.endswith((".syncthing.tmp", ".!sync", ".bts", ".tmp", ".part", ".crdownload"))


def is_ignored_file_name(name: str) -> bool:
    """Return True for hidden dotfiles, sync temp files, and known OS thumbnail/clutter filenames."""
    return name.startswith(".") or name.lower() in IGNORED_FILE_NAMES or is_sync_temp_filename(name)


def _matches_ignore_globs(rel_posix: str, ignore_globs: list[str]) -> bool:
    if not ignore_globs:
        return False
    lowered = rel_posix.lower()
    for pat in ignore_globs:
        norm_pat = pat.lower()
        if fnmatch.fnmatch(lowered, norm_pat):
            return True
        if norm_pat.startswith("**/") and fnmatch.fnmatch(lowered, norm_pat[3:]):
            return True
    return False


def compute_quick_hash_64(path: Path, file_size: int | None = None) -> int:
    """Compute a fast signed 64-bit content fingerprint strictly via O_RDONLY.

    Hashes file_size || first 64 KiB || last 64 KiB using BLAKE2b-64.
    """
    fd = os.open(path, os.O_RDONLY)
    try:
        st = os.fstat(fd)
        size = st.st_size if file_size is None else file_size
        hasher = hashlib.blake2b(digest_size=8)
        hasher.update(struct.pack("<Q", max(0, size)))
        with os.fdopen(fd, "rb", closefd=False) as fh:
            head = fh.read(_QUICK_HASH_CHUNK_BYTES)
            hasher.update(head)
            if size > _QUICK_HASH_CHUNK_BYTES:
                tail_offset = max(_QUICK_HASH_CHUNK_BYTES, size - _QUICK_HASH_CHUNK_BYTES)
                fh.seek(tail_offset)
                hasher.update(fh.read(_QUICK_HASH_CHUNK_BYTES))
        return int(struct.unpack("<q", hasher.digest())[0])
    finally:
        os.close(fd)


def compute_sha256(path: Path) -> str:
    """Compute full SHA-256 hex digest opening the source file strictly O_RDONLY."""
    fd = os.open(path, os.O_RDONLY)
    try:
        with os.fdopen(fd, "rb", closefd=False) as fh:
            return hashlib.file_digest(fh, "sha256").hexdigest()
    finally:
        os.close(fd)


def _find_mp4_box_offset_in_buffer(buf: bytes, *, min_offset: int = 0) -> int | None:
    """Find byte offset of an embedded ISO BMFF MP4 `ftyp` box inside `buf`."""
    best: int | None = None
    for marker in _MP4_FTYP_BRANDS:
        start = max(4, min_offset + 4)
        while True:
            pos = buf.find(marker, start)
            if pos < 4:
                break
            box_offset = pos - 4
            box_size = int.from_bytes(buf[box_offset : box_offset + 4], "big")
            if 16 <= box_size <= 256:
                if best is None or box_offset < best:
                    best = box_offset
                break
            start = pos + 4
    return best


def _extract_xmp_motion_photo_length(xmp_bytes: bytes) -> int | None:
    """Parse Android Motion Photo / MicroVideo trailer byte length from XMP metadata."""
    mv = _MICRO_VIDEO_OFFSET_RE.search(xmp_bytes)
    if mv is not None:
        raw = mv.group(1) or mv.group(2)
        if raw:
            val = int(raw)
            if val > 16:
                return val

    if b"MotionPhoto" in xmp_bytes or b"video/mp4" in xmp_bytes:
        for item_m in _CONTAINER_ITEM_RE.finditer(xmp_bytes):
            attrs = item_m.group(1)
            if b"video/mp4" in attrs or b"MotionPhoto" in attrs:
                len_m = _ITEM_LENGTH_RE.search(attrs)
                if len_m is not None:
                    val = int(len_m.group(1))
                    if val > 16:
                        return val
    return None


def detect_motion_photo_offset(
    path: Path,
    *,
    ext: str | None = None,
    file_size: int | None = None,
) -> int | None:
    """Detect Android Motion Photo embedded MP4 byte offset strictly via O_RDONLY.

    Supports Google Pixel MotionPhoto v2 (`GCamera:MotionPhoto` + `Container:Item` `Item:Length`),
    MicroVideo v1 (`GCamera:MicroVideoOffset`), Samsung `MotionPhoto_Data`, and raw JPEG+MP4
    (`ftypmp4`/`ftypisom`) trailers. Performs zero extra reads on normal JPEGs ending in `FF D9`.
    """
    eff_ext = (ext if ext is not None else path.suffix.lstrip(".")).lower()
    if eff_ext not in _MOTION_PHOTO_EXTS:
        return None

    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        size = int(st.st_size) if file_size is None else int(file_size)
        if size < 64:
            return None

        with os.fdopen(fd, "rb", closefd=False) as fh:
            head = fh.read(_QUICK_HASH_CHUNK_BYTES)
            if size > _QUICK_HASH_CHUNK_BYTES:
                tail_start = max(0, size - _QUICK_HASH_CHUNK_BYTES)
                fh.seek(tail_start)
                tail = fh.read(_QUICK_HASH_CHUNK_BYTES)
            else:
                tail_start = 0
                tail = head

            # 1. Explicit XMP offset / length (Google MotionPhoto v2 & MicroVideo v1)
            xmp_length = _extract_xmp_motion_photo_length(head)
            if xmp_length is None and tail is not head:
                xmp_length = _extract_xmp_motion_photo_length(tail)

            if xmp_length is not None and 16 < xmp_length < size - 16:
                cand = size - xmp_length
                probe_start = max(0, cand - 64)
                fh.seek(probe_start)
                probe = fh.read(160)
                rel = _find_mp4_box_offset_in_buffer(probe, min_offset=0)
                if rel is not None:
                    actual = probe_start + rel
                    if 0 < actual < size - 16:
                        return actual
                # Direct ftyp box check even with uncommon major brand
                local_idx = cand - probe_start
                if (
                    local_idx >= 0
                    and local_idx + 8 <= len(probe)
                    and probe[local_idx + 4 : local_idx + 8] == b"ftyp"
                ):
                    return cand

            is_jpeg = eff_ext in ("jpg", "jpeg")
            has_motion_hint = (
                b"MotionPhoto" in head
                or b"MicroVideo" in head
                or b"MotionPhoto_Data" in tail
            )

            # Fast zero-extra-read exit for normal JPEGs ending cleanly at EOI (0xFF 0xD9)
            if is_jpeg and not has_motion_hint:
                trimmed = tail.rstrip(b"\x00")
                if len(trimmed) >= 2 and trimmed[-2:] == b"\xff\xd9":
                    return None
            elif not is_jpeg and not has_motion_hint:
                return None

            # 2. Check already-read tail buffer for Samsung MotionPhoto_Data or MP4 ftyp box
            samsung_idx = tail.find(b"MotionPhoto_Data")
            if samsung_idx >= 0:
                after_marker = samsung_idx + len(b"MotionPhoto_Data")
                rel = _find_mp4_box_offset_in_buffer(tail, min_offset=after_marker)
                if rel is not None:
                    actual = tail_start + rel
                    if (is_jpeg and actual > 0) or (not is_jpeg and actual > 1024):
                        return actual

            min_rel = 0 if (is_jpeg or tail_start > 1024) else max(0, 1024 - tail_start)
            rel_in_tail = _find_mp4_box_offset_in_buffer(tail, min_offset=min_rel)
            if rel_in_tail is not None:
                actual = tail_start + rel_in_tail
                if (is_jpeg and actual > 0) or (not is_jpeg and actual > 1024):
                    return actual

            # 3. Bounded backward chunk scan (up to 16 MiB) for larger embedded MP4 trailers
            if size > _QUICK_HASH_CHUNK_BYTES:
                scan_floor = max(1024 if not is_jpeg else 4, size - _MOTION_PHOTO_MAX_TAIL_SCAN_BYTES)
                chunk_bytes = 256 * 1024
                overlap = 64
                pos = tail_start
                while pos > scan_floor:
                    read_start = max(scan_floor, pos - chunk_bytes)
                    read_len = min(size - read_start, (pos - read_start) + overlap)
                    fh.seek(read_start)
                    chunk = fh.read(read_len)
                    if not chunk:
                        break
                    sm_pos = chunk.find(b"MotionPhoto_Data")
                    if sm_pos >= 0:
                        rel = _find_mp4_box_offset_in_buffer(
                            chunk, min_offset=sm_pos + len(b"MotionPhoto_Data")
                        )
                        if rel is not None:
                            return read_start + rel
                    rel = _find_mp4_box_offset_in_buffer(chunk, min_offset=0)
                    if rel is not None:
                        actual = read_start + rel
                        if (is_jpeg and actual > 0) or (not is_jpeg and actual > 1024):
                            return actual
                    pos = read_start
    except OSError:
        return None
    finally:
        os.close(fd)
    return None


def _unescape_mount_path(raw: str) -> str:
    return (
        raw.replace("\\040", " ")
        .replace("\\011", "\t")
        .replace("\\012", "\n")
        .replace("\\134", "\\")
    )


def is_network_mount(
    path: Path,
    *,
    proc_mounts_path: Path = Path("/proc/mounts"),
) -> bool:
    """Return True if `path` resides on an SMB/CIFS/NFS/SSHFS/WebDAV network filesystem."""
    try:
        resolved = path.expanduser().resolve()
    except OSError:
        resolved = path.expanduser()
    resolved_str = str(resolved)

    if proc_mounts_path.is_file():
        best_mount = ""
        best_fstype = ""
        try:
            for line in proc_mounts_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                parts = line.split()
                if len(parts) < 3:
                    continue
                mount_point = _unescape_mount_path(parts[1])
                fstype = parts[2].lower()
                if (
                    mount_point == "/"
                    or resolved_str == mount_point
                    or resolved_str.startswith(mount_point.rstrip("/") + "/")
                ) and len(mount_point) >= len(best_mount):
                    best_mount = mount_point
                    best_fstype = fstype
        except OSError:
            return False
        return best_fstype in NETWORK_FS_TYPES

    # Cross-OS fallback via psutil.disk_partitions (macOS/Windows)
    try:
        import psutil

        best_mount = ""
        best_fstype = ""
        for part in psutil.disk_partitions(all=True):
            mp = part.mountpoint
            if not mp:
                continue
            if (
                mp == "/"
                or resolved_str == mp
                or resolved_str.startswith(mp.rstrip("/") + "/")
            ) and len(mp) >= len(best_mount):
                best_mount = mp
                best_fstype = (part.fstype or "").lower()
        return best_fstype in NETWORK_FS_TYPES
    except Exception:
        return False


def scan_directory_tree(
    root_path: Path,
    *,
    include_videos: bool = True,
    ignore_globs: list[str] | None = None,
    settle_seconds: float = 0.0,
    now_epoch: float | None = None,
    sidecars_out: list[DiscoveredSidecar] | None = None,
) -> tuple[list[DiscoveredFile], int]:
    """Iteratively walk root_path with os.scandir(), returning (media_files, dir_count)."""
    resolved_root = root_path.expanduser().resolve()
    globs = ignore_globs or []
    sidecar_ext_globs = {f"**/*.{ext}" for ext in SIDECAR_EXTS} | {f"*.{ext}" for ext in SIDECAR_EXTS}
    sidecar_globs = [g for g in globs if g.lower() not in sidecar_ext_globs]
    discovered: list[DiscoveredFile] = []
    dir_count = 0
    settle_s = max(0.0, float(settle_seconds))
    settle_cutoff_ns: int | None = None
    if settle_s > 0.0:
        ref_now = time.time() if now_epoch is None else float(now_epoch)
        settle_cutoff_ns = int((ref_now - settle_s) * 1_000_000_000)

    # Iterative stack avoids recursion limits on deep folder trees
    stack: list[tuple[Path, str]] = [(resolved_root, "")]
    while stack:
        current_dir, rel_dir = stack.pop()
        dir_count += 1
        try:
            with os.scandir(current_dir) as it:
                entries = list(it)
        except OSError as exc:
            logger.warning("Cannot read directory %s: %s", current_dir, exc)
            continue

        for entry in entries:
            name = entry.name
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError:
                continue

            if is_dir:
                if is_ignored_dir_name(name):
                    continue
                child_rel_dir = f"{rel_dir}/{name}" if rel_dir else name
                if _matches_ignore_globs(child_rel_dir + "/", globs):
                    continue
                stack.append((Path(entry.path), child_rel_dir))
                continue

            try:
                if not entry.is_file(follow_symlinks=False):
                    continue
            except OSError:
                continue

            if is_ignored_file_name(name):
                continue

            if "." not in name:
                continue
            stem, ext = name.rsplit(".", 1)
            if not stem:
                continue

            ext_lower = ext.lower()
            rel_path = f"{rel_dir}/{name}" if rel_dir else name

            if sidecars_out is not None and ext_lower in SIDECAR_EXTS:
                if not _matches_ignore_globs(rel_path, sidecar_globs):
                    try:
                        sc_st = entry.stat(follow_symlinks=False)
                    except OSError as exc:
                        logger.warning("Cannot stat sidecar %s: %s", entry.path, exc)
                    else:
                        sidecars_out.append(
                            DiscoveredSidecar(
                                rel_path=rel_path,
                                dir_path=rel_dir,
                                filename=name,
                                ext=ext_lower,
                                abs_path=Path(entry.path),
                                file_size=int(sc_st.st_size),
                                mtime_ns=int(sc_st.st_mtime_ns),
                            )
                        )
                continue

            classified = classify_extension(ext, include_videos=include_videos)
            if classified is None:
                continue
            media_type, mime_type, is_raw = classified

            if _matches_ignore_globs(rel_path, globs):
                continue

            try:
                st = entry.stat(follow_symlinks=False)
            except OSError as exc:
                logger.warning("Cannot stat file %s: %s", entry.path, exc)
                continue

            if settle_cutoff_ns is not None and int(st.st_mtime_ns) > settle_cutoff_ns:
                logger.debug(
                    "Skipping recently modified inbox file %s (still settling within %.1fs)",
                    entry.path,
                    settle_s,
                )
                continue

            discovered.append(
                DiscoveredFile(
                    rel_path=rel_path,
                    dir_path=rel_dir,
                    filename=name,
                    stem=stem,
                    ext=ext.lower(),
                    media_type=media_type,
                    mime_type=mime_type,
                    is_raw=is_raw,
                    abs_path=Path(entry.path),
                    file_size=int(st.st_size),
                    mtime_ns=int(st.st_mtime_ns),
                    ctime_ns=int(getattr(st, "st_ctime_ns", st.st_mtime_ns)),
                    dev_id=int(st.st_dev) if st.st_dev else None,
                    inode=int(st.st_ino) if st.st_ino else None,
                )
            )

    return discovered, dir_count


def _parse_ignore_globs(raw_json: str | None) -> list[str]:
    if not raw_json:
        return []
    try:
        parsed = json.loads(raw_json)
        if isinstance(parsed, list):
            return [str(p) for p in parsed]
    except json.JSONDecodeError:
        pass
    return []


def _pair_asset_rows(conn: sqlite3.Connection, rows: list[sqlite3.Row]) -> int:
    """Pair Live Photo (.jpg/.heic + .mov) and RAW+JPEG assets within a candidate row list."""
    by_dir_stem: dict[tuple[str, str], list[sqlite3.Row]] = {}
    by_apple_cid: dict[str, list[sqlite3.Row]] = {}
    for r in rows:
        key = (str(r["dir_path"]), str(r["stem"]).lower())
        by_dir_stem.setdefault(key, []).append(r)
        cid = r["apple_content_id"]
        if cid and str(cid).strip():
            by_apple_cid.setdefault(str(cid).strip(), []).append(r)

    created = 0

    def _record_pair(primary_id: int, secondary_id: int, pair_type: str, set_live_motion: bool) -> None:
        nonlocal created
        if primary_id == secondary_id:
            return
        cur = conn.execute(
            """
            INSERT INTO asset_pairs (primary_asset_id, secondary_asset_id, pair_type, detected_by, status)
            VALUES (?, ?, ?, 'reconciler', 'active')
            ON CONFLICT(primary_asset_id, secondary_asset_id, pair_type) DO NOTHING
            """,
            (primary_id, secondary_id, pair_type),
        )
        if cur.rowcount > 0:
            created += 1

        if set_live_motion:
            conn.execute(
                """
                UPDATE assets
                SET media_type = 'live_photo_motion',
                    primary_asset_id = ?,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                  AND (media_type != 'live_photo_motion' OR primary_asset_id IS NULL OR primary_asset_id != ?)
                """,
                (primary_id, secondary_id, primary_id),
            )
        else:
            conn.execute(
                """
                UPDATE assets
                SET primary_asset_id = ?,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                  AND (primary_asset_id IS NULL OR primary_asset_id != ?)
                """,
                (primary_id, secondary_id, primary_id),
            )

    # 1. Pair by matching Apple ContentIdentifier (works even if filenames differ)
    for group in by_apple_cid.values():
        stills = [r for r in group if str(r["ext"]).lower() in LIVE_PHOTO_STILL_EXTS]
        movs = [r for r in group if str(r["ext"]).lower() == "mov"]
        if stills and movs:
            _record_pair(int(stills[0]["id"]), int(movs[0]["id"]), "live_photo", True)

    # 2. Pair by same directory + same stem
    for group in by_dir_stem.values():
        if len(group) < 2:
            continue

        # Live Photo: .jpg/.jpeg/.heic/.heif + .mov
        stills = [r for r in group if str(r["ext"]).lower() in LIVE_PHOTO_STILL_EXTS]
        movs = [r for r in group if str(r["ext"]).lower() == "mov"]
        if stills and movs:
            mov = movs[0]
            dur_ms = mov["duration_ms"]
            # Before ffprobe/exiftool extracts duration, duration_ms is NULL; once known,
            # Apple Live Photos are short (<= 4.5s) unless explicitly linked via apple_content_id.
            if dur_ms is None or int(dur_ms) <= 4500:
                _record_pair(int(stills[0]["id"]), int(mov["id"]), "live_photo", True)

        # RAW + JPEG pair: RAW is primary, JPEG is secondary
        raws = [r for r in group if int(r["is_raw"]) == 1]
        jpegs = [r for r in group if str(r["ext"]).lower() in ("jpg", "jpeg")]
        if raws and jpegs:
            _record_pair(int(raws[0]["id"]), int(jpegs[0]["id"]), "raw_jpeg", False)

    return created


def detect_pairs_for_library(conn: sqlite3.Connection, library_id: int) -> int:
    """Detect Apple Live Photo (.jpg/.heic + .mov) and RAW+JPEG pairs in a library."""
    rows = conn.execute(
        """
        SELECT
            a.id, a.dir_path, a.stem, a.ext, a.media_type, a.is_raw,
            a.duration_ms, a.primary_asset_id, m.apple_content_id
        FROM assets a
        LEFT JOIN asset_metadata m ON m.asset_id = a.id
        WHERE a.library_id = ?
          AND a.status = 'active'
        ORDER BY a.id ASC
        """,
        (library_id,),
    ).fetchall()
    return _pair_asset_rows(conn, rows)


def detect_pairs_for_asset(
    conn: sqlite3.Connection,
    library_id: int,
    asset_id: int,
) -> int:
    """O(1) stem- and apple_content_id-scoped pair detector for single-file watchdog ingestion."""
    target = conn.execute(
        """
        SELECT
            a.id, a.dir_path, a.stem, a.ext, a.media_type, a.is_raw,
            a.duration_ms, a.primary_asset_id, m.apple_content_id
        FROM assets a
        LEFT JOIN asset_metadata m ON m.asset_id = a.id
        WHERE a.id = ?
          AND a.library_id = ?
          AND a.status = 'active'
        LIMIT 1
        """,
        (int(asset_id), int(library_id)),
    ).fetchone()
    if target is None:
        return 0

    dir_path = str(target["dir_path"])
    stem = str(target["stem"])
    stem_variants = list(dict.fromkeys([stem, stem.lower(), stem.upper()]))
    stem_ph = ",".join("?" for _ in stem_variants)

    rows_by_id: dict[int, sqlite3.Row] = {}
    stem_rows = conn.execute(
        f"""
        SELECT
            a.id, a.dir_path, a.stem, a.ext, a.media_type, a.is_raw,
            a.duration_ms, a.primary_asset_id, m.apple_content_id
        FROM assets a
        LEFT JOIN asset_metadata m ON m.asset_id = a.id
        WHERE a.library_id = ?
          AND a.dir_path = ?
          AND a.stem IN ({stem_ph})
          AND a.status = 'active'
        ORDER BY a.id ASC
        """,
        [int(library_id), dir_path, *stem_variants],
    ).fetchall()
    for r in stem_rows:
        rows_by_id[int(r["id"])] = r

    apple_cid = target["apple_content_id"]
    if apple_cid and str(apple_cid).strip():
        cid_rows = conn.execute(
            """
            SELECT
                a.id, a.dir_path, a.stem, a.ext, a.media_type, a.is_raw,
                a.duration_ms, a.primary_asset_id, m.apple_content_id
            FROM asset_metadata m
            JOIN assets a ON a.id = m.asset_id
            WHERE m.apple_content_id = ?
              AND a.library_id = ?
              AND a.status = 'active'
            ORDER BY a.id ASC
            """,
            (str(apple_cid).strip(), int(library_id)),
        ).fetchall()
        for r in cid_rows:
            rows_by_id[int(r["id"])] = r

    if len(rows_by_id) < 2:
        return 0
    return _pair_asset_rows(conn, [rows_by_id[k] for k in sorted(rows_by_id)])


_SIDECAR_MAX_SHA256_BYTES = 4 * 1024 * 1024


def _classify_sidecar_type(ext: str, *, matched_full_filename: bool) -> str:
    low = ext.lower()
    if low == "xmp":
        return "xmp_darktable" if matched_full_filename else "xmp_adobe"
    if low == "aae":
        return "apple_aae"
    if low == "dop":
        return "dxo_dop"
    return "other"


def _match_sidecar_to_asset(
    sidecar: DiscoveredSidecar,
    dir_assets: list[sqlite3.Row],
) -> tuple[sqlite3.Row, str] | None:
    """Match a discovered companion sidecar to its owning active asset in the same directory."""
    if not dir_assets:
        return None
    suffix_len = len(sidecar.ext) + 1
    if len(sidecar.filename) <= suffix_len:
        return None
    base_lower = sidecar.filename[:-suffix_len].lower()

    # 1. Exact full-filename match (e.g., IMG_1234.ARW.xmp, IMG_1234.ARW.dop, IMG_1234.JPG.aae)
    for asset in dir_assets:
        if str(asset["filename"]).lower() == base_lower:
            return asset, _classify_sidecar_type(sidecar.ext, matched_full_filename=True)

    # 2. Stem match (e.g., IMG_1234.xmp, IMG_1234.aae, IMG_1234.dop)
    stem_matches = [a for a in dir_assets if str(a["stem"]).lower() == base_lower]
    if not stem_matches:
        return None

    if sidecar.ext in ("xmp", "dop"):
        # Prefer primary/RAW photos over secondary JPEG/Live Photo motion clips
        stem_matches.sort(
            key=lambda a: (
                0 if int(a["is_raw"]) == 1 else 1,
                0 if a["primary_asset_id"] is None else 1,
                0 if str(a["media_type"]) == "photo" else 1,
                int(a["id"]),
            )
        )
    else:
        # Apple .aae applies to primary still photo (non-motion)
        stem_matches.sort(
            key=lambda a: (
                0 if a["primary_asset_id"] is None else 1,
                0 if str(a["media_type"]) == "photo" else 1,
                0 if int(a["is_raw"]) == 0 else 1,
                int(a["id"]),
            )
        )
    return stem_matches[0], _classify_sidecar_type(sidecar.ext, matched_full_filename=False)


def sync_external_sidecars(
    conn: sqlite3.Connection,
    library_id: int,
    discovered_sidecars: list[DiscoveredSidecar],
    *,
    sha256_by_rel: dict[str, str | None] | None = None,
    enqueue_xmp_refresh: bool = False,
    already_queued_asset_ids: set[int] | None = None,
) -> int:
    """Reconcile companion .xmp/.aae/.dop files into asset_external_sidecars for a library."""
    asset_rows = conn.execute(
        """
        SELECT id, dir_path, filename, stem, is_raw, media_type, primary_asset_id, captured_at_utc
        FROM assets
        WHERE library_id = ?
          AND status = 'active'
        ORDER BY id ASC
        """,
        (library_id,),
    ).fetchall()
    assets_by_dir: dict[str, list[sqlite3.Row]] = {}
    for r in asset_rows:
        assets_by_dir.setdefault(str(r["dir_path"]), []).append(r)

    existing_rows = conn.execute(
        """
        SELECT id, asset_id, rel_path, sidecar_type, file_size, mtime_ns, sha256
        FROM asset_external_sidecars
        WHERE library_id = ?
        """,
        (library_id,),
    ).fetchall()
    existing_by_rel: dict[str, sqlite3.Row] = {str(r["rel_path"]): r for r in existing_rows}

    queued_ids = set(already_queued_asset_ids or ())
    seen_rels: set[str] = set()
    upserted = 0

    for sc in discovered_sidecars:
        matched = _match_sidecar_to_asset(sc, assets_by_dir.get(sc.dir_path, []))
        if matched is None:
            continue
        asset_row, sidecar_type = matched
        asset_id = int(asset_row["id"])
        seen_rels.add(sc.rel_path)

        prev = existing_by_rel.get(sc.rel_path)
        changed = (
            prev is None
            or int(prev["asset_id"]) != asset_id
            or str(prev["sidecar_type"]) != sidecar_type
            or int(prev["file_size"]) != sc.file_size
            or int(prev["mtime_ns"]) != sc.mtime_ns
        )
        if not changed:
            continue

        sha = (sha256_by_rel or {}).get(sc.rel_path)
        if sha is None and sc.file_size <= _SIDECAR_MAX_SHA256_BYTES:
            try:
                sha = compute_sha256(sc.abs_path)
            except OSError:
                sha = None

        conn.execute(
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
            (asset_id, library_id, sc.rel_path, sidecar_type, sc.file_size, sc.mtime_ns, sha),
        )
        upserted += 1

        if enqueue_xmp_refresh and sc.ext == "xmp" and asset_id not in queued_ids:
            prio = newest_first_priority(str(asset_row["captured_at_utc"]))
            enqueue_job(
                conn,
                lane="ingest_fast",
                job_type="exif_extract",
                dedupe_key=f"exif_extract:{asset_id}",
                priority=prio,
                asset_id=asset_id,
            )
            queued_ids.add(asset_id)

    stale_rels = [rel for rel in existing_by_rel if rel not in seen_rels]
    if stale_rels:
        conn.executemany(
            "DELETE FROM asset_external_sidecars WHERE library_id = ? AND rel_path = ?",
            [(library_id, rel) for rel in stale_rels],
        )

    return upserted


def _sync_companion_sidecars_for_asset(
    conn: sqlite3.Connection,
    library_id: int,
    root_path: Path,
    asset_id: int,
    item: DiscoveredFile,
) -> int:
    """Discover and record any companion .xmp/.aae/.dop files next to a single ingested asset."""
    parent_dir = item.abs_path.parent
    if not parent_dir.is_dir():
        return 0
    candidate_bases = {item.stem.lower(), item.filename.lower()}
    found: list[tuple[DiscoveredSidecar, bool]] = []
    try:
        with os.scandir(parent_dir) as it:
            for entry in it:
                name = entry.name
                if is_ignored_file_name(name) or "." not in name:
                    continue
                try:
                    if not entry.is_file(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                base, ext = name.rsplit(".", 1)
                ext_low = ext.lower()
                if ext_low not in SIDECAR_EXTS or base.lower() not in candidate_bases:
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                sc_path = Path(entry.path)
                try:
                    rel_path = sc_path.relative_to(root_path).as_posix()
                except ValueError:
                    continue
                found.append(
                    (
                        DiscoveredSidecar(
                            rel_path=rel_path,
                            dir_path=item.dir_path,
                            filename=name,
                            ext=ext_low,
                            abs_path=sc_path,
                            file_size=int(st.st_size),
                            mtime_ns=int(st.st_mtime_ns),
                        ),
                        base.lower() == item.filename.lower(),
                    )
                )
    except OSError:
        return 0

    recorded = 0
    for sc, is_full_name in found:
        sidecar_type = _classify_sidecar_type(sc.ext, matched_full_filename=is_full_name)
        sha: str | None = None
        if sc.file_size <= _SIDECAR_MAX_SHA256_BYTES:
            try:
                sha = compute_sha256(sc.abs_path)
            except OSError:
                sha = None
        conn.execute(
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
            (asset_id, library_id, sc.rel_path, sidecar_type, sc.file_size, sc.mtime_ns, sha),
        )
        recorded += 1
    return recorded


def _enqueue_post_ingest_jobs(
    conn: sqlite3.Connection,
    asset_id: int,
    captured_at_utc: str,
    *,
    need_sha256: bool = False,
) -> None:
    prio = newest_first_priority(captured_at_utc)
    enqueue_job(
        conn,
        lane="ingest_fast",
        job_type="exif_extract",
        dedupe_key=f"exif_extract:{asset_id}",
        priority=prio,
        asset_id=asset_id,
    )
    if need_sha256:
        enqueue_job(
            conn,
            lane="ingest_fast",
            job_type="hash_compute",
            dedupe_key=f"hash_compute:{asset_id}",
            priority=prio + 500_000,
            asset_id=asset_id,
        )


def _insert_new_asset(
    conn: sqlite3.Connection,
    library_id: int,
    item: DiscoveredFile,
    *,
    quick_hash_64: int,
    sha256: str | None,
    motion_photo_offset: int | None = None,
) -> tuple[int, str]:
    fn_dt = parse_timestamp_from_filename(item.filename)
    dt = fn_dt if fn_dt is not None else mtime_ns_to_utc(item.mtime_ns)
    captured_at_utc = format_utc_iso(dt)

    cur = conn.execute(
        """
        INSERT INTO assets (
            library_id, rel_path, dir_path, filename, stem, ext,
            media_type, mime_type,
            file_size, mtime_ns, ctime_ns, dev_id, inode,
            quick_hash_64, sha256, is_raw, motion_photo_offset,
            status, captured_at_utc, captured_year, captured_month, captured_day
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?)
        RETURNING id
        """,
        (
            library_id,
            item.rel_path,
            item.dir_path,
            item.filename,
            item.stem,
            item.ext,
            item.media_type,
            item.mime_type,
            item.file_size,
            item.mtime_ns,
            item.ctime_ns,
            item.dev_id,
            item.inode,
            quick_hash_64,
            sha256,
            1 if item.is_raw else 0,
            motion_photo_offset,
            captured_at_utc,
            dt.year,
            dt.month,
            dt.day,
        ),
    )
    asset_id = int(cur.fetchone()["id"])
    sync_asset_search_doc(conn, asset_id)
    return asset_id, captured_at_utc


def _reattach_moved_asset(
    conn: sqlite3.Connection,
    asset_id: int,
    item: DiscoveredFile,
    *,
    quick_hash_64: int | None = None,
    sha256: str | None = None,
) -> None:
    conn.execute(
        """
        UPDATE assets
        SET rel_path      = ?,
            dir_path      = ?,
            filename      = ?,
            stem          = ?,
            ext           = ?,
            file_size     = ?,
            mtime_ns      = ?,
            ctime_ns      = ?,
            dev_id        = ?,
            inode         = ?,
            quick_hash_64 = COALESCE(?, quick_hash_64),
            sha256        = COALESCE(?, sha256),
            status        = 'active',
            missing_since = NULL,
            last_seen_at  = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
            updated_at    = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        """,
        (
            item.rel_path,
            item.dir_path,
            item.filename,
            item.stem,
            item.ext,
            item.file_size,
            item.mtime_ns,
            item.ctime_ns,
            item.dev_id,
            item.inode,
            quick_hash_64,
            sha256,
            asset_id,
        ),
    )
    sync_asset_search_doc(conn, asset_id)


_VALID_SCAN_TRIGGER_SOURCES = frozenset({"startup", "manual", "watcher_reconcile", "periodic"})


def _normalize_scan_trigger_source(trigger_source: str | None) -> str:
    """Coerce trigger_source into the scan_runs CHECK constraint set so queued/legacy jobs never fail."""
    raw = (trigger_source or "").strip().lower()
    if raw in _VALID_SCAN_TRIGGER_SOURCES:
        return raw
    if raw.startswith("periodic"):
        return "periodic"
    if "watch" in raw or "upload" in raw or "reconcile" in raw:
        return "watcher_reconcile"
    if raw.startswith("start"):
        return "startup"
    return "manual"


def reconcile_library(
    db: Database,
    library_id: int,
    *,
    trigger_source: str = "manual",
    enqueue_downstream: bool = True,
    commit_chunk_size: int = SCAN_COMMIT_CHUNK_SIZE,
) -> ScanSummary:
    """Reconcile a read-only photo library with chunked 500-row commits, 2-pass moves & scan_progress events."""
    chunk_size = max(1, int(commit_chunk_size))
    safe_trigger_source = _normalize_scan_trigger_source(trigger_source)
    with db.write_tx() as wconn:
        lib_row = wconn.execute(
            """
            SELECT id, root_path, include_videos, ignore_globs_json, is_available,
                   is_inbox, settle_seconds
            FROM libraries
            WHERE id = ?
            """,
            (library_id,),
        ).fetchone()
        if lib_row is None:
            raise ValueError(f"Library {library_id} not found")

        run_cur = wconn.execute(
            """
            INSERT INTO scan_runs (library_id, trigger_source, status)
            VALUES (?, ?, 'running')
            RETURNING id
            """,
            (library_id, safe_trigger_source),
        )
        scan_run_id = int(run_cur.fetchone()["id"])

    root_path = Path(str(lib_row["root_path"])).expanduser()
    include_videos = bool(lib_row["include_videos"])
    ignore_globs = _parse_ignore_globs(lib_row["ignore_globs_json"])
    is_inbox = bool(lib_row["is_inbox"])
    inbox_settle_seconds = (
        max(0, int(lib_row["settle_seconds"]))
        if is_inbox and lib_row["settle_seconds"] is not None
        else 0
    )

    # Check if root mount/directory is available before walking
    if not root_path.is_dir() or not os.access(root_path, os.R_OK | os.X_OK):
        with db.write_tx() as wconn:
            active_cnt = int(
                wconn.execute(
                    "SELECT COUNT(*) FROM assets WHERE library_id = ? AND status = 'active'",
                    (library_id,),
                ).fetchone()[0]
            )
            set_library_available(wconn, library_id, False)
            wconn.execute(
                """
                UPDATE scan_runs
                SET status = 'completed',
                    completed_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                (scan_run_id,),
            )
            record_journal_event(
                wconn,
                "scan_progress",
                {
                    "library_id": library_id,
                    "scan_run_id": scan_run_id,
                    "status": "unavailable",
                    "files_scanned": 0,
                    "files_added": 0,
                    "files_moved": 0,
                    "files_modified": 0,
                    "files_missing": 0,
                },
            )
        logger.warning(
            "Library %d root %s is unavailable; preserved %d active assets",
            library_id,
            root_path,
            active_cnt,
        )
        return ScanSummary(
            library_id=library_id,
            scan_run_id=scan_run_id,
            files_scanned=0,
            files_added=0,
            files_moved=0,
            files_modified=0,
            files_missing=0,
            pairs_created=0,
            aborted_mass_vanish=active_cnt > 0,
            is_available=False,
        )

    # Fast read-only os.scandir() walk outside any SQLite transaction
    discovered_sidecars: list[DiscoveredSidecar] = []
    discovered_files, _dir_count = scan_directory_tree(
        root_path,
        include_videos=include_videos,
        ignore_globs=ignore_globs,
        settle_seconds=float(inbox_settle_seconds),
        sidecars_out=discovered_sidecars,
    )
    disk_by_rel: dict[str, DiscoveredFile] = {f.rel_path: f for f in discovered_files}

    # Load existing assets & sidecars for this library
    with db.read_conn() as rconn:
        existing_rows = rconn.execute(
            """
            SELECT
                id, rel_path, file_size, mtime_ns, dev_id, inode,
                quick_hash_64, sha256, status, captured_at_utc
            FROM assets
            WHERE library_id = ?
              AND status IN ('active', 'missing', 'hidden_in_app')
            """,
            (library_id,),
        ).fetchall()
        existing_sidecar_rows = rconn.execute(
            """
            SELECT rel_path, file_size, mtime_ns
            FROM asset_external_sidecars
            WHERE library_id = ?
            """,
            (library_id,),
        ).fetchall()

    existing_sidecar_meta: dict[str, tuple[int, int]] = {
        str(r["rel_path"]): (int(r["file_size"]), int(r["mtime_ns"]))
        for r in existing_sidecar_rows
    }
    sidecar_sha256_by_rel: dict[str, str | None] = {}
    for sc in discovered_sidecars:
        prev_meta = existing_sidecar_meta.get(sc.rel_path)
        if prev_meta == (sc.file_size, sc.mtime_ns):
            continue
        if sc.file_size <= _SIDECAR_MAX_SHA256_BYTES:
            try:
                sidecar_sha256_by_rel[sc.rel_path] = compute_sha256(sc.abs_path)
            except OSError:
                sidecar_sha256_by_rel[sc.rel_path] = None

    existing_by_rel: dict[str, dict[str, Any]] = {str(r["rel_path"]): dict(r) for r in existing_rows}
    prev_active_rows = [dict(r) for r in existing_rows if str(r["status"]) == "active"]
    prev_active_count = len(prev_active_rows)

    unchanged_ids: list[int] = []
    returning_same_path: list[tuple[int, DiscoveredFile, bool]] = []
    modified_same_path: list[tuple[int, DiscoveredFile]] = []
    unseen_existing: dict[int, dict[str, Any]] = {}
    new_disk_files: list[DiscoveredFile] = []

    for rel_path, row in existing_by_rel.items():
        disk_item = disk_by_rel.get(rel_path)
        if disk_item is None:
            unseen_existing[int(row["id"])] = row
        else:
            changed = (
                int(row["file_size"]) != disk_item.file_size
                or int(row["mtime_ns"]) != disk_item.mtime_ns
            )
            if str(row["status"]) == "missing":
                returning_same_path.append((int(row["id"]), disk_item, changed))
            elif changed:
                modified_same_path.append((int(row["id"]), disk_item))
            else:
                unchanged_ids.append(int(row["id"]))

    for rel_path, disk_item in disk_by_rel.items():
        if rel_path not in existing_by_rel:
            new_disk_files.append(disk_item)

    # Pass 1: Same-FS move/rename matching via (dev_id, inode, file_size)
    unseen_by_inode: dict[tuple[int, int, int], list[int]] = {}
    for aid, row in unseen_existing.items():
        if row["dev_id"] is not None and row["inode"] is not None and int(row["inode"]) > 0:
            key = (int(row["dev_id"]), int(row["inode"]), int(row["file_size"]))
            unseen_by_inode.setdefault(key, []).append(aid)

    moved_matches: list[tuple[int, DiscoveredFile, int | None, str | None]] = []
    still_new_files: list[DiscoveredFile] = []

    for item in new_disk_files:
        matched_aid: int | None = None
        if item.dev_id is not None and item.inode is not None and item.inode > 0:
            key = (item.dev_id, item.inode, item.file_size)
            candidates = unseen_by_inode.get(key)
            if candidates:
                matched_aid = candidates.pop(0)
                unseen_existing.pop(matched_aid, None)

        if matched_aid is not None:
            moved_matches.append((matched_aid, item, None, None))
        else:
            still_new_files.append(item)

    # Pass 2: Cross-FS / copy-delete move matching via (file_size, quick_hash_64) verified by sha256.
    # Only pre-hash before chunked commits when unseen assets exist that could be move candidates!
    # On initial scans (unseen_by_qhash empty), hash + commit directly in 500-row chunks so large
    # NAS libraries stream assets into SQLite immediately instead of waiting hours before first commit.
    unseen_by_qhash: dict[tuple[int, int], list[int]] = {}
    for aid, row in unseen_existing.items():
        if row["quick_hash_64"] is not None:
            key = (int(row["file_size"]), int(row["quick_hash_64"]))
            unseen_by_qhash.setdefault(key, []).append(aid)

    prehashed_new_files: list[tuple[DiscoveredFile, int, str | None, int | None]] = []
    deferred_new_files: list[DiscoveredFile] = []

    if unseen_by_qhash:
        for item in still_new_files:
            try:
                qhash = compute_quick_hash_64(item.abs_path, item.file_size)
            except OSError as exc:
                logger.warning("Cannot read %s for quick hash: %s", item.abs_path, exc)
                continue

            candidates = unseen_by_qhash.get((item.file_size, qhash), [])
            matched_aid = None
            new_sha: str | None = None

            if candidates:
                try:
                    new_sha = compute_sha256(item.abs_path)
                except OSError as exc:
                    logger.warning("Cannot read %s for sha256 verification: %s", item.abs_path, exc)
                    continue

                for idx, cand_id in enumerate(candidates):
                    cand_row = unseen_existing.get(cand_id)
                    if cand_row is None:
                        continue
                    cand_sha = cand_row.get("sha256")
                    if cand_sha is not None and str(cand_sha) != new_sha:
                        continue
                    matched_aid = cand_id
                    candidates.pop(idx)
                    unseen_existing.pop(cand_id, None)
                    break

            if matched_aid is not None:
                moved_matches.append((matched_aid, item, qhash, new_sha))
            else:
                if new_sha is None and item.file_size <= _SYNC_SHA256_MAX_BYTES:
                    try:
                        new_sha = compute_sha256(item.abs_path)
                    except OSError as exc:
                        logger.warning("Cannot compute sha256 for %s: %s", item.abs_path, exc)
                        continue
                motion_offset = detect_motion_photo_offset(
                    item.abs_path, ext=item.ext, file_size=item.file_size
                )
                prehashed_new_files.append((item, qhash, new_sha, motion_offset))
    else:
        deferred_new_files = still_new_files

    # Mass-vanish guardrail check on remaining unseen ACTIVE assets BEFORE mutating anything
    missing_active_ids = [
        aid for aid, row in unseen_existing.items() if str(row["status"]) == "active"
    ]
    aborted_mass_vanish = (
        prev_active_count >= MASS_VANISH_MIN_ACTIVE_ASSETS
        and (len(missing_active_ids) / prev_active_count) > MASS_VANISH_RATIO_THRESHOLD
    )

    total_discovered = len(discovered_files)
    if aborted_mass_vanish:
        with db.write_tx() as wconn:
            set_library_available(wconn, library_id, False)
            wconn.execute(
                """
                UPDATE scan_runs
                SET status = 'completed',
                    files_scanned = ?,
                    files_added = 0,
                    files_moved = 0,
                    files_modified = 0,
                    files_missing = 0,
                    completed_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                (total_discovered, scan_run_id),
            )
            record_journal_event(
                wconn,
                "scan_progress",
                {
                    "library_id": library_id,
                    "scan_run_id": scan_run_id,
                    "status": "aborted_mass_vanish",
                    "files_scanned": total_discovered,
                    "files_added": 0,
                    "files_moved": 0,
                    "files_modified": 0,
                    "files_missing": 0,
                },
            )
        logger.warning(
            "Mass-vanish guardrail triggered on library %d: %d/%d active assets missing (>25%%). "
            "Preserved all asset rows and marked library unavailable.",
            library_id,
            len(missing_active_ids),
            prev_active_count,
        )
        return ScanSummary(
            library_id=library_id,
            scan_run_id=scan_run_id,
            files_scanned=total_discovered,
            files_added=0,
            files_moved=0,
            files_modified=0,
            files_missing=0,
            pairs_created=0,
            aborted_mass_vanish=True,
            is_available=False,
        )

    files_added = 0
    files_moved = 0
    files_modified = 0
    files_missing = 0
    pairs_created = 0
    processed_so_far = 0
    queued_exif_asset_ids: set[int] = set()

    # Mark library mount healthy
    with db.write_tx() as wconn:
        set_library_available(wconn, library_id, True)

    # 1. Touch last_seen_at for unchanged assets in chunks
    for start in range(0, len(unchanged_ids), chunk_size):
        batch = unchanged_ids[start : start + chunk_size]
        with db.write_tx() as wconn:
            wconn.executemany(
                "UPDATE assets SET last_seen_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') WHERE id = ?",
                [(aid,) for aid in batch],
            )
        processed_so_far += len(batch)

    # 2. Restore assets that reappeared at the same rel_path in chunks
    for start in range(0, len(returning_same_path), chunk_size):
        raw_chunk = returning_same_path[start : start + chunk_size]
        prepared_ret: list[tuple[int, DiscoveredFile, bool, int | None, str | None, int | None]] = []
        for aid, item, changed in raw_chunk:
            if changed:
                try:
                    qhash = compute_quick_hash_64(item.abs_path, item.file_size)
                    sha = (
                        compute_sha256(item.abs_path)
                        if item.file_size <= _SYNC_SHA256_MAX_BYTES
                        else None
                    )
                    motion_offset = detect_motion_photo_offset(
                        item.abs_path, ext=item.ext, file_size=item.file_size
                    )
                except OSError:
                    continue
                prepared_ret.append((aid, item, True, qhash, sha, motion_offset))
            else:
                prepared_ret.append((aid, item, False, None, None, None))
        if not prepared_ret:
            continue
        with db.write_tx() as wconn:
            for aid, item, changed, qhash, sha, motion_offset in prepared_ret:
                if changed:
                    wconn.execute(
                        """
                        UPDATE assets
                        SET file_size = ?, mtime_ns = ?, ctime_ns = ?, dev_id = ?, inode = ?,
                            quick_hash_64 = ?, sha256 = ?, motion_photo_offset = ?,
                            status = 'active', missing_since = NULL,
                            last_seen_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
                            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                        WHERE id = ?
                        """,
                        (
                            item.file_size,
                            item.mtime_ns,
                            item.ctime_ns,
                            item.dev_id,
                            item.inode,
                            qhash,
                            sha,
                            motion_offset,
                            aid,
                        ),
                    )
                    wconn.execute("DELETE FROM asset_proxies WHERE asset_id = ?", (aid,))
                    files_modified += 1
                    if enqueue_downstream:
                        _enqueue_post_ingest_jobs(
                            wconn,
                            aid,
                            str(existing_by_rel[item.rel_path]["captured_at_utc"]),
                            need_sha256=(sha is None),
                        )
                        queued_exif_asset_ids.add(aid)
                else:
                    wconn.execute(
                        """
                        UPDATE assets
                        SET status = 'active', missing_since = NULL,
                            last_seen_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
                            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                        WHERE id = ?
                        """,
                        (aid,),
                    )
            processed_so_far += len(prepared_ret)
            record_journal_event(
                wconn,
                "scan_progress",
                {
                    "library_id": library_id,
                    "scan_run_id": scan_run_id,
                    "status": "running",
                    "files_scanned": total_discovered,
                    "files_processed": processed_so_far,
                    "files_added": files_added,
                    "files_moved": files_moved,
                    "files_modified": files_modified,
                    "files_missing": files_missing,
                },
            )

    # 3. Update in-place modified assets in chunks
    for start in range(0, len(modified_same_path), chunk_size):
        raw_chunk = modified_same_path[start : start + chunk_size]
        prepared_mod: list[tuple[int, DiscoveredFile, int, str | None, int | None]] = []
        for aid, item in raw_chunk:
            try:
                qhash = compute_quick_hash_64(item.abs_path, item.file_size)
                sha = (
                    compute_sha256(item.abs_path)
                    if item.file_size <= _SYNC_SHA256_MAX_BYTES
                    else None
                )
                motion_offset = detect_motion_photo_offset(
                    item.abs_path, ext=item.ext, file_size=item.file_size
                )
                prepared_mod.append((aid, item, qhash, sha, motion_offset))
            except OSError as exc:
                logger.warning("Cannot hash modified file %s: %s", item.abs_path, exc)
        if not prepared_mod:
            continue
        with db.write_tx() as wconn:
            for aid, item, qhash, sha, motion_offset in prepared_mod:
                wconn.execute(
                    """
                    UPDATE assets
                    SET file_size = ?, mtime_ns = ?, ctime_ns = ?, dev_id = ?, inode = ?,
                        quick_hash_64 = ?, sha256 = ?, motion_photo_offset = ?,
                        last_seen_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
                        updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE id = ?
                    """,
                    (
                        item.file_size,
                        item.mtime_ns,
                        item.ctime_ns,
                        item.dev_id,
                        item.inode,
                        qhash,
                        sha,
                        motion_offset,
                        aid,
                    ),
                )
                wconn.execute("DELETE FROM asset_proxies WHERE asset_id = ?", (aid,))
                files_modified += 1
                if enqueue_downstream:
                    _enqueue_post_ingest_jobs(
                        wconn,
                        aid,
                        str(existing_by_rel[item.rel_path]["captured_at_utc"]),
                        need_sha256=(sha is None),
                    )
                    queued_exif_asset_ids.add(aid)
            processed_so_far += len(prepared_mod)
            record_journal_event(
                wconn,
                "scan_progress",
                {
                    "library_id": library_id,
                    "scan_run_id": scan_run_id,
                    "status": "running",
                    "files_scanned": total_discovered,
                    "files_processed": processed_so_far,
                    "files_added": files_added,
                    "files_moved": files_moved,
                    "files_modified": files_modified,
                    "files_missing": files_missing,
                },
            )

    # 4. Re-attach moved/renamed assets in place in chunks
    for start in range(0, len(moved_matches), chunk_size):
        batch = moved_matches[start : start + chunk_size]
        with db.write_tx() as wconn:
            for aid, item, qhash, sha in batch:
                _reattach_moved_asset(wconn, aid, item, quick_hash_64=qhash, sha256=sha)
                files_moved += 1
            processed_so_far += len(batch)
            record_journal_event(
                wconn,
                "scan_progress",
                {
                    "library_id": library_id,
                    "scan_run_id": scan_run_id,
                    "status": "running",
                    "files_scanned": total_discovered,
                    "files_processed": processed_so_far,
                    "files_added": files_added,
                    "files_moved": files_moved,
                    "files_modified": files_modified,
                    "files_missing": files_missing,
                },
            )

    # 5a. Insert pre-hashed new assets in 500-row chunked write_tx() commits
    for start in range(0, len(prehashed_new_files), chunk_size):
        batch = prehashed_new_files[start : start + chunk_size]
        with db.write_tx() as wconn:
            for item, qhash, sha, motion_offset in batch:
                aid, captured_at_utc = _insert_new_asset(
                    wconn,
                    library_id,
                    item,
                    quick_hash_64=qhash,
                    sha256=sha,
                    motion_photo_offset=motion_offset,
                )
                files_added += 1
                if enqueue_downstream:
                    _enqueue_post_ingest_jobs(
                        wconn, aid, captured_at_utc, need_sha256=(sha is None)
                    )
                    queued_exif_asset_ids.add(aid)
            processed_so_far += len(batch)
            wconn.execute(
                """
                UPDATE scan_runs
                SET files_scanned = ?, files_added = ?, files_moved = ?,
                    files_modified = ?, files_missing = ?
                WHERE id = ?
                """,
                (
                    total_discovered,
                    files_added,
                    files_moved,
                    files_modified,
                    files_missing,
                    scan_run_id,
                ),
            )
            record_journal_event(
                wconn,
                "scan_progress",
                {
                    "library_id": library_id,
                    "scan_run_id": scan_run_id,
                    "status": "running",
                    "files_scanned": total_discovered,
                    "files_processed": processed_so_far,
                    "files_added": files_added,
                    "files_moved": files_moved,
                    "files_modified": files_modified,
                    "files_missing": files_missing,
                },
            )

    # 5b. Stream deferred new assets (initial/addition scans) in 500-row hash-and-commit chunks
    for start in range(0, len(deferred_new_files), chunk_size):
        raw_chunk = deferred_new_files[start : start + chunk_size]
        prepared_new: list[tuple[DiscoveredFile, int, str | None, int | None]] = []
        for item in raw_chunk:
            try:
                qhash = compute_quick_hash_64(item.abs_path, item.file_size)
                sha = (
                    compute_sha256(item.abs_path)
                    if item.file_size <= _SYNC_SHA256_MAX_BYTES
                    else None
                )
                motion_offset = detect_motion_photo_offset(
                    item.abs_path, ext=item.ext, file_size=item.file_size
                )
                prepared_new.append((item, qhash, sha, motion_offset))
            except OSError as exc:
                logger.warning("Cannot hash new file %s: %s", item.abs_path, exc)
        if not prepared_new:
            continue
        with db.write_tx() as wconn:
            for item, qhash, sha, motion_offset in prepared_new:
                aid, captured_at_utc = _insert_new_asset(
                    wconn,
                    library_id,
                    item,
                    quick_hash_64=qhash,
                    sha256=sha,
                    motion_photo_offset=motion_offset,
                )
                files_added += 1
                if enqueue_downstream:
                    _enqueue_post_ingest_jobs(
                        wconn, aid, captured_at_utc, need_sha256=(sha is None)
                    )
                    queued_exif_asset_ids.add(aid)
            processed_so_far += len(prepared_new)
            wconn.execute(
                """
                UPDATE scan_runs
                SET files_scanned = ?, files_added = ?, files_moved = ?,
                    files_modified = ?, files_missing = ?
                WHERE id = ?
                """,
                (
                    total_discovered,
                    files_added,
                    files_moved,
                    files_modified,
                    files_missing,
                    scan_run_id,
                ),
            )
            record_journal_event(
                wconn,
                "scan_progress",
                {
                    "library_id": library_id,
                    "scan_run_id": scan_run_id,
                    "status": "running",
                    "files_scanned": total_discovered,
                    "files_processed": processed_so_far,
                    "files_added": files_added,
                    "files_moved": files_moved,
                    "files_modified": files_modified,
                    "files_missing": files_missing,
                },
            )

    # 6. Soft-mark individually missing assets in chunks (never hard-delete automatically)
    for start in range(0, len(missing_active_ids), chunk_size):
        batch = missing_active_ids[start : start + chunk_size]
        with db.write_tx() as wconn:
            wconn.executemany(
                """
                UPDATE assets
                SET status = 'missing',
                    missing_since = COALESCE(missing_since, strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                [(aid,) for aid in batch],
            )
        files_missing += len(batch)

    # 7 & 8. Finalize pairs, external sidecars, scan_runs completion & final scan_progress event
    with db.write_tx() as wconn:
        pairs_created = detect_pairs_for_library(wconn, library_id)
        sync_external_sidecars(
            wconn,
            library_id,
            discovered_sidecars,
            sha256_by_rel=sidecar_sha256_by_rel,
            enqueue_xmp_refresh=enqueue_downstream,
            already_queued_asset_ids=queued_exif_asset_ids,
        )
        touch_library_scan(wconn, library_id)
        wconn.execute(
            """
            UPDATE scan_runs
            SET status = 'completed',
                files_scanned = ?,
                files_added = ?,
                files_moved = ?,
                files_modified = ?,
                files_missing = ?,
                completed_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
            """,
            (
                total_discovered,
                files_added,
                files_moved,
                files_modified,
                files_missing,
                scan_run_id,
            ),
        )
        record_journal_event(
            wconn,
            "scan_progress",
            {
                "library_id": library_id,
                "scan_run_id": scan_run_id,
                "status": "completed",
                "files_scanned": total_discovered,
                "files_processed": total_discovered,
                "files_added": files_added,
                "files_moved": files_moved,
                "files_modified": files_modified,
                "files_missing": files_missing,
                "pairs_created": pairs_created,
            },
        )

    return ScanSummary(
        library_id=library_id,
        scan_run_id=scan_run_id,
        files_scanned=total_discovered,
        files_added=files_added,
        files_moved=files_moved,
        files_modified=files_modified,
        files_missing=files_missing,
        pairs_created=pairs_created,
        aborted_mass_vanish=False,
        is_available=True,
    )


def ingest_single_path(
    db: Database,
    library_id: int,
    file_path: Path | str,
    *,
    enqueue_downstream: bool = True,
) -> int | None:
    """Ingest or update a single file inside a library (used by watchdog ingest_asset jobs)."""
    with db.read_conn() as rconn:
        lib = rconn.execute(
            """
            SELECT id, root_path, include_videos, ignore_globs_json, is_inbox, settle_seconds
            FROM libraries
            WHERE id = ?
            """,
            (library_id,),
        ).fetchone()
    if lib is None:
        return None

    root_path = Path(str(lib["root_path"])).expanduser().resolve()
    target = Path(file_path).expanduser().resolve()
    try:
        rel_obj = target.relative_to(root_path)
    except ValueError:
        logger.warning("Refusing to ingest path outside library %d: %s", library_id, target)
        return None

    if not target.is_file():
        return None

    # Check ignored path components
    for part in rel_obj.parts[:-1]:
        if is_ignored_dir_name(part):
            return None
    name = rel_obj.name
    if is_ignored_file_name(name) or "." not in name:
        return None

    stem, ext = name.rsplit(".", 1)
    if not stem:
        return None

    classified = classify_extension(ext, include_videos=bool(lib["include_videos"]))
    if classified is None:
        return None
    media_type, mime_type, is_raw = classified

    rel_path = rel_obj.as_posix()
    dir_path = rel_obj.parent.as_posix() if rel_obj.parent != Path(".") else ""
    ignore_globs = _parse_ignore_globs(lib["ignore_globs_json"])
    if _matches_ignore_globs(rel_path, ignore_globs):
        return None

    try:
        st = target.stat()
    except OSError:
        return None

    if bool(lib["is_inbox"]):
        settle_s = max(0, int(lib["settle_seconds"] or 0))
        if settle_s > 0 and st.st_mtime > (time.time() - settle_s):
            logger.debug(
                "Skipping inbox file %s (mtime within %ds settle window)",
                target,
                settle_s,
            )
            return None

    item = DiscoveredFile(
        rel_path=rel_path,
        dir_path=dir_path,
        filename=name,
        stem=stem,
        ext=ext.lower(),
        media_type=media_type,
        mime_type=mime_type,
        is_raw=is_raw,
        abs_path=target,
        file_size=int(st.st_size),
        mtime_ns=int(st.st_mtime_ns),
        ctime_ns=int(getattr(st, "st_ctime_ns", st.st_mtime_ns)),
        dev_id=int(st.st_dev) if st.st_dev else None,
        inode=int(st.st_ino) if st.st_ino else None,
    )

    qhash = compute_quick_hash_64(item.abs_path, item.file_size)
    sha = compute_sha256(item.abs_path) if item.file_size <= _SYNC_SHA256_MAX_BYTES else None
    motion_offset = detect_motion_photo_offset(
        item.abs_path, ext=item.ext, file_size=item.file_size
    )

    with db.write_tx() as wconn:
        existing = wconn.execute(
            """
            SELECT id, file_size, mtime_ns, status, captured_at_utc
            FROM assets
            WHERE library_id = ? AND rel_path = ?
            """,
            (library_id, item.rel_path),
        ).fetchone()

        if existing is not None:
            aid = int(existing["id"])
            changed = (
                int(existing["file_size"]) != item.file_size
                or int(existing["mtime_ns"]) != item.mtime_ns
            )
            wconn.execute(
                """
                UPDATE assets
                SET file_size = ?, mtime_ns = ?, ctime_ns = ?, dev_id = ?, inode = ?,
                    quick_hash_64 = ?, sha256 = COALESCE(?, sha256),
                    motion_photo_offset = COALESCE(?, motion_photo_offset),
                    status = 'active', missing_since = NULL,
                    last_seen_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                (
                    item.file_size,
                    item.mtime_ns,
                    item.ctime_ns,
                    item.dev_id,
                    item.inode,
                    qhash,
                    sha,
                    motion_offset,
                    aid,
                ),
            )
            if changed:
                wconn.execute("DELETE FROM asset_proxies WHERE asset_id = ?", (aid,))
                if enqueue_downstream:
                    _enqueue_post_ingest_jobs(
                        wconn, aid, str(existing["captured_at_utc"]), need_sha256=(sha is None)
                    )
            detect_pairs_for_asset(wconn, library_id, aid)
            _sync_companion_sidecars_for_asset(wconn, library_id, root_path, aid, item)
            return aid

        # Attempt move re-attachment against missing assets before inserting new row
        if item.dev_id is not None and item.inode is not None and item.inode > 0:
            moved = wconn.execute(
                """
                SELECT id FROM assets
                WHERE library_id = ? AND dev_id = ? AND inode = ? AND file_size = ?
                  AND status = 'missing'
                LIMIT 1
                """,
                (library_id, item.dev_id, item.inode, item.file_size),
            ).fetchone()
            if moved is not None:
                aid = int(moved["id"])
                _reattach_moved_asset(wconn, aid, item, quick_hash_64=qhash, sha256=sha)
                detect_pairs_for_asset(wconn, library_id, aid)
                _sync_companion_sidecars_for_asset(wconn, library_id, root_path, aid, item)
                return aid

        if sha is not None:
            moved_hash = wconn.execute(
                """
                SELECT id, sha256 FROM assets
                WHERE library_id = ? AND file_size = ? AND quick_hash_64 = ?
                  AND status = 'missing'
                LIMIT 1
                """,
                (library_id, item.file_size, qhash),
            ).fetchone()
            if moved_hash is not None and (
                moved_hash["sha256"] is None or str(moved_hash["sha256"]) == sha
            ):
                aid = int(moved_hash["id"])
                _reattach_moved_asset(wconn, aid, item, quick_hash_64=qhash, sha256=sha)
                detect_pairs_for_asset(wconn, library_id, aid)
                _sync_companion_sidecars_for_asset(wconn, library_id, root_path, aid, item)
                return aid

        aid, captured_at_utc = _insert_new_asset(
            wconn,
            library_id,
            item,
            quick_hash_64=qhash,
            sha256=sha,
            motion_photo_offset=motion_offset,
        )
        if enqueue_downstream:
            _enqueue_post_ingest_jobs(wconn, aid, captured_at_utc, need_sha256=(sha is None))
        detect_pairs_for_asset(wconn, library_id, aid)
        _sync_companion_sidecars_for_asset(wconn, library_id, root_path, aid, item)
        return aid


def check_inotify_headroom(
    dir_count: int,
    *,
    proc_path: Path = Path("/proc/sys/fs/inotify/max_user_watches"),
) -> tuple[bool, int | None, int]:
    """Check Linux inotify max_user_watches headroom before starting recursive watchdog.

    Returns (has_headroom, current_limit_or_none, required_watches).
    Non-Linux platforms always return (True, None, required).
    """
    required = dir_count * 2 + 4096
    if not sys.platform.startswith("linux") or not proc_path.is_file():
        return True, None, required
    try:
        limit = int(proc_path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return True, None, required
    return limit >= required, limit, required


def _count_subdirectories(root_path: Path) -> int:
    count = 0
    stack = [root_path]
    while stack:
        cur = stack.pop()
        count += 1
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    if not is_ignored_dir_name(entry.name) and entry.is_dir(follow_symlinks=False):
                        stack.append(Path(entry.path))
        except OSError:
            continue
    return count


class _DebouncedLibraryEventHandler(FileSystemEventHandler):
    def __init__(self, watcher: LibraryWatcher, library_id: int) -> None:
        self._watcher = watcher
        self._library_id = library_id

    def on_created(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._watcher.record_path_event(self._library_id, Path(str(event.src_path)))

    def on_modified(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._watcher.record_path_event(self._library_id, Path(str(event.src_path)))

    def on_moved(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._watcher.record_reconcile_needed(self._library_id)

    def on_deleted(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._watcher.record_reconcile_needed(self._library_id)


class LibraryWatcher:
    """Debounced watchdog observer with Linux inotify limit guard, dynamic reload & NAS mount detection."""

    def __init__(
        self,
        db: Database,
        *,
        settle_seconds: float = 1.5,
        proc_inotify_path: Path = Path("/proc/sys/fs/inotify/max_user_watches"),
        proc_mounts_path: Path = Path("/proc/mounts"),
    ) -> None:
        self.db = db
        self.settle_seconds = settle_seconds
        self.proc_inotify_path = proc_inotify_path
        self.proc_mounts_path = proc_mounts_path
        self.degraded_polling = False
        self._observer: Any = None
        self._watched_libraries: dict[int, Path] = {}
        self._watch_handles: dict[int, Any] = {}
        self._network_libraries: dict[int, Path] = {}
        self._all_known_libraries: dict[int, Path] = {}
        self._lock = threading.Lock()
        # (library_id, path) -> (last_event_monotonic, last_observed_size)
        self._pending_paths: dict[tuple[int, Path], tuple[float, int | None]] = {}
        self._pending_reconciles: dict[int, float] = {}
        self._stop_event = threading.Event()
        self._flusher_thread: threading.Thread | None = None

    @property
    def network_libraries(self) -> dict[int, Path]:
        with self._lock:
            return dict(self._network_libraries)

    def libraries_requiring_polling(self) -> list[int]:
        """Return library IDs that require periodic scan reconciliation (degraded inotify or NAS mount)."""
        with self._lock:
            if self.degraded_polling:
                known = sorted(self._all_known_libraries.keys())
                if known:
                    return known
            else:
                return sorted(self._network_libraries.keys())
        with self.db.read_conn() as rconn:
            rows = rconn.execute(
                "SELECT id FROM libraries WHERE is_available = 1 ORDER BY id ASC"
            ).fetchall()
        return [int(r["id"]) for r in rows]

    def _load_db_libraries(self) -> list[tuple[int, Path]]:
        with self.db.read_conn() as rconn:
            rows = rconn.execute(
                "SELECT id, root_path FROM libraries WHERE is_available = 1 ORDER BY id ASC"
            ).fetchall()
        return [(int(r["id"]), Path(str(r["root_path"])).expanduser()) for r in rows]

    def record_path_event(self, library_id: int, path: Path) -> None:
        if is_ignored_file_name(path.name) or "." not in path.name:
            return
        ext = path.name.rsplit(".", 1)[1].lower()
        if ext not in ALLOWED_EXTS:
            return
        try:
            size = path.stat().st_size
        except OSError:
            size = None
        with self._lock:
            self._pending_paths[(library_id, path)] = (time.monotonic(), size)

    def record_reconcile_needed(self, library_id: int) -> None:
        with self._lock:
            self._pending_reconciles[library_id] = time.monotonic()

    def start(self, libraries: list[tuple[int, Path]] | None = None) -> bool:
        """Start watching configured libraries. Returns False if degraded to polling."""
        if libraries is None:
            libraries = self._load_db_libraries()

        valid_libs = [(lid, p) for lid, p in libraries if p.is_dir()]
        local_libs: list[tuple[int, Path]] = []
        net_libs: dict[int, Path] = {}
        for lid, p in valid_libs:
            if is_network_mount(p, proc_mounts_path=self.proc_mounts_path):
                net_libs[lid] = p
                logger.info(
                    "Library %d (%s) is on a network mount; using periodic scan reconciliation instead of inotify.",
                    lid,
                    p,
                )
            else:
                local_libs.append((lid, p))

        with self._lock:
            self._all_known_libraries = {lid: p for lid, p in valid_libs}
            self._network_libraries = net_libs

        total_dirs = sum(_count_subdirectories(p) for _, p in local_libs)
        has_headroom, limit, required = check_inotify_headroom(
            total_dirs, proc_path=self.proc_inotify_path
        )
        if not has_headroom:
            self.degraded_polling = True
            logger.warning(
                "Linux inotify max_user_watches (%s) is below recommended headroom (%d for %d dirs). "
                "Run `sudo sysctl fs.inotify.max_user_watches=524288`. Falling back to periodic scans.",
                limit,
                required,
                total_dirs,
            )
            return False

        self.degraded_polling = False
        self._stop_event.clear()
        observer = Observer()
        for lid, root_path in local_libs:
            handler = _DebouncedLibraryEventHandler(self, lid)
            try:
                handle = observer.schedule(handler, str(root_path), recursive=True)
                self._watched_libraries[lid] = root_path
                self._watch_handles[lid] = handle
            except OSError as exc:
                logger.warning("Failed to watch library %d (%s): %s", lid, root_path, exc)

        observer.start()
        self._observer = observer
        self._flusher_thread = threading.Thread(
            target=self._flush_loop, name="mirrormere-watcher-flush", daemon=True
        )
        self._flusher_thread.start()
        return True

    def sync_libraries(self, libraries: list[tuple[int, Path]] | None = None) -> dict[str, Any]:
        """Dynamically reconcile watched directories with the current `libraries` table."""
        if libraries is None:
            libraries = self._load_db_libraries()

        valid_libs = [(lid, p) for lid, p in libraries if p.is_dir()]
        desired_local: dict[int, Path] = {}
        desired_net: dict[int, Path] = {}
        for lid, p in valid_libs:
            if is_network_mount(p, proc_mounts_path=self.proc_mounts_path):
                desired_net[lid] = p
            else:
                desired_local[lid] = p

        added: list[int] = []
        removed: list[int] = []

        with self._lock:
            self._all_known_libraries = {lid: p for lid, p in valid_libs}
            self._network_libraries = desired_net

        # Check inotify headroom across desired local libraries
        total_dirs = sum(_count_subdirectories(p) for p in desired_local.values())
        has_headroom, limit, required = check_inotify_headroom(
            total_dirs, proc_path=self.proc_inotify_path
        )
        if not has_headroom:
            if self._observer is not None:
                self._observer.stop()
                self._observer.join(timeout=3.0)
                self._observer = None
            self._watched_libraries.clear()
            self._watch_handles.clear()
            self.degraded_polling = True
            logger.warning(
                "Dynamic watch reload exceeded inotify headroom (%s < %d for %d dirs); degraded to polling.",
                limit,
                required,
                total_dirs,
            )
            return {
                "added": [],
                "removed": [],
                "watched_libraries": [],
                "network_libraries": sorted(desired_net.keys()),
                "degraded_polling": True,
            }

        self.degraded_polling = False
        if self._observer is None:
            self._stop_event.clear()
            observer = Observer()
            for lid, root_path in desired_local.items():
                handler = _DebouncedLibraryEventHandler(self, lid)
                try:
                    handle = observer.schedule(handler, str(root_path), recursive=True)
                    self._watched_libraries[lid] = root_path
                    self._watch_handles[lid] = handle
                    added.append(lid)
                except OSError as exc:
                    logger.warning("Failed to watch library %d (%s): %s", lid, root_path, exc)
            observer.start()
            self._observer = observer
            if self._flusher_thread is None or not self._flusher_thread.is_alive():
                self._flusher_thread = threading.Thread(
                    target=self._flush_loop, name="mirrormere-watcher-flush", daemon=True
                )
                self._flusher_thread.start()
        else:
            # Remove deleted or path-changed libraries
            for lid in list(self._watched_libraries.keys()):
                if lid not in desired_local or desired_local[lid] != self._watched_libraries[lid]:
                    handle = self._watch_handles.pop(lid, None)
                    if handle is not None:
                        with contextlib.suppress(Exception):
                            self._observer.unschedule(handle)
                    self._watched_libraries.pop(lid, None)
                    removed.append(lid)

            # Schedule newly added local libraries
            for lid, root_path in desired_local.items():
                if lid in self._watched_libraries:
                    continue
                handler = _DebouncedLibraryEventHandler(self, lid)
                try:
                    handle = self._observer.schedule(handler, str(root_path), recursive=True)
                    self._watched_libraries[lid] = root_path
                    self._watch_handles[lid] = handle
                    added.append(lid)
                except OSError as exc:
                    logger.warning("Failed to watch new library %d (%s): %s", lid, root_path, exc)

        return {
            "added": sorted(added),
            "removed": sorted(removed),
            "watched_libraries": sorted(self._watched_libraries.keys()),
            "network_libraries": sorted(desired_net.keys()),
            "degraded_polling": self.degraded_polling,
        }

    def _flush_loop(self) -> None:
        tick = min(0.25, max(0.05, self.settle_seconds / 3.0))
        while not self._stop_event.wait(tick):
            self.flush_ready()

    def flush_ready(self) -> int:
        """Enqueue settled file events whose file size has stabilized."""
        now = time.monotonic()
        ready_files: list[tuple[int, Path]] = []
        ready_reconciles: list[int] = []

        with self._lock:
            for key, (ts, prev_size) in list(self._pending_paths.items()):
                if now - ts < self.settle_seconds:
                    continue
                lid, path = key
                try:
                    cur_size = path.stat().st_size
                except OSError:
                    self._pending_paths.pop(key, None)
                    continue
                if prev_size is not None and cur_size != prev_size:
                    # File still growing; reset settle timer
                    self._pending_paths[key] = (now, cur_size)
                    continue
                self._pending_paths.pop(key, None)
                ready_files.append((lid, path))

            for lid, ts in list(self._pending_reconciles.items()):
                if now - ts >= self.settle_seconds:
                    self._pending_reconciles.pop(lid, None)
                    ready_reconciles.append(lid)

        enqueued = 0
        if ready_files or ready_reconciles:
            with self.db.write_tx() as wconn:
                for lid, path in ready_files:
                    _, created = enqueue_job(
                        wconn,
                        lane="ingest_fast",
                        job_type="ingest_asset",
                        dedupe_key=f"ingest_asset:{lid}:{path.as_posix()}",
                        priority=50,
                        payload={"library_id": lid, "path": str(path)},
                    )
                    if created:
                        enqueued += 1
                for lid in ready_reconciles:
                    _, created = enqueue_job(
                        wconn,
                        lane="ingest_fast",
                        job_type="scan_dir",
                        dedupe_key=f"scan_dir:{lid}",
                        priority=40,
                        payload={"library_id": lid, "trigger_source": "watcher_reconcile"},
                    )
                    if created:
                        enqueued += 1
        return enqueued

    def stop(self) -> None:
        self._stop_event.set()
        if self._observer is not None:
            self._observer.stop()
            self._observer.join(timeout=3.0)
            self._observer = None
        if self._flusher_thread is not None:
            self._flusher_thread.join(timeout=3.0)
            self._flusher_thread = None
        self._watched_libraries.clear()
        self._watch_handles.clear()
        self._network_libraries.clear()
        self._all_known_libraries.clear()
