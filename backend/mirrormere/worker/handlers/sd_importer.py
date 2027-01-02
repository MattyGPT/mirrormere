"""SD Card / Camera Shoot Importer: removable volume detection, pre-copy dedup, safe atomic copy & presets.

Strictly reads source media via `O_RDONLY`, detects already-imported shots by `(file_size, quick_hash_64)`
before copying a single byte, expands sanitized `{YYYY}/{MM}/{DD}/{Month}/{Shoot}` folder templates,
preserves original `mtime` via `shutil.copystat`, ingests immediately into the target library,
optionally applies House Style / Edit Presets, Auto-Horizon, and high-ISO RAW AI Denoise jobs,
and streams live `import_progress` events into `event_journal`.
"""

from __future__ import annotations

import calendar
import contextlib
import io
import json
import logging
import math
import os
import platform
import re
import secrets
import shutil
import sqlite3
import subprocess
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import edits_cloud as edits_q
from mirrormere.db.queries.jobs import enqueue_job
from mirrormere.models import ParametricRecipe
from mirrormere.worker.handlers.inbox_filer import (
    build_normalized_filename,
    validate_relative_target_folder,
)
from mirrormere.worker.handlers.scanner import (
    DiscoveredFile,
    classify_extension,
    compute_quick_hash_64,
    format_utc_iso,
    ingest_single_path,
    is_ignored_dir_name,
    is_ignored_file_name,
    mtime_ns_to_utc,
    parse_timestamp_from_filename,
    scan_directory_tree,
)

logger = logging.getLogger(__name__)

_COPY_CHUNK_BYTES = 1024 * 1024  # 1 MiB copy buffer
_SAFE_SHOOT_RE = re.compile(r"[^A-Za-z0-9 _.-]+")
_EXIF_DT_RE = re.compile(r"^(\d{4})[:\-](\d{2})[:\-](\d{2})[ T](\d{2}):(\d{2}):(\d{2})")
_SQLITE_IN_CHUNK = 400
_MACOS_SKIP_VOLUMES = frozenset({"macintosh hd", "macintosh hd - data", "recovery", "preboot", "vm"})

# Fast-probe EXIF tag IDs
_TAG_MAKE = 0x010F
_TAG_MODEL = 0x0110
_TAG_DATETIME = 0x0132
_TAG_EXIF_IFD = 0x8769
_TAG_DATETIME_ORIGINAL = 0x9003
_TAG_ISO = 0x8827
_TAG_FNUMBER = 0x829D
_TAG_FOCAL_LENGTH = 0x920A
_TAG_LENS_MODEL = 0xA434


@dataclass(slots=True)
class SdImportRequest:
    """Parameters for executing an SD card / camera shoot import."""

    source_dir: str
    target_library_id: int
    selected_rel_paths: list[str] | None = None
    skip_duplicates: bool = True
    target_subfolder: str = ""
    folder_template: str = "{YYYY}/{MM}/{YYYY}-{MM}-{DD}"
    shoot_name: str = ""
    normalize_filenames: bool = False
    include_videos: bool = True
    preset_id: int | None = None
    preset_slug: str | None = None
    apply_house_style: bool = False
    auto_enhance: bool = False
    auto_lens_optics: bool = False
    auto_horizon: bool = False
    enqueue_ai_denoise: bool = False
    min_denoise_iso: int = 1600
    denoise_model_id: str | None = None
    enqueue_downstream: bool = True


@dataclass(frozen=True, slots=True)
class HorizonResult:
    """Detected horizon correction angle in Mirrormere CW straighten_deg convention."""

    angle_deg: float
    confidence: float
    line_count: int = 0
    engine: str = "opencv_hough_horizon_cpu"


# ============================================================================
# Event Journal Helper (works standalone & with cross-process SSE broadcaster)
# ============================================================================


def _emit_import_journal_event(
    db: Database,
    payload: dict[str, Any],
    *,
    event_hub: Any | None = None,
) -> None:
    """Persist an `import_progress` row to `event_journal` and optionally push to EventHub."""
    try:
        with db.write_tx() as wconn:
            try:
                from mirrormere.api.events import publish_journal_event  # type: ignore[attr-defined]

                publish_journal_event(wconn, "import_progress", payload)
            except (ImportError, AttributeError):
                encoded = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
                now_ms = int(time.time() * 1000)
                wconn.execute(
                    """
                    INSERT INTO event_journal (event_name, payload_json, created_at_ms)
                    VALUES ('import_progress', ?, ?)
                    """,
                    (encoded, now_ms),
                )
                wconn.execute(
                    """
                    DELETE FROM event_journal
                    WHERE seq <= (
                        SELECT seq FROM event_journal
                        ORDER BY seq DESC
                        LIMIT 1 OFFSET 2000
                    )
                    """
                )
    except Exception as exc:
        logger.debug("Failed to record import_progress event_journal entry: %s", exc)

    if event_hub is not None and hasattr(event_hub, "publish"):
        with contextlib.suppress(Exception):
            event_hub.publish("import_progress", payload)


# ============================================================================
# Auto-Horizon Helper (delegates to imaging.horizon if present, else OpenCV CPU)
# ============================================================================


def detect_horizon_from_rgb(
    rgb_u8: np.ndarray,
    *,
    max_angle_deg: float = 7.0,
    min_confidence: float = 0.35,
) -> HorizonResult:
    """Estimate horizon straighten angle (degrees CW, clamped to [-7, +7]) with confidence."""
    # Delegate cleanly to Phase 1 imaging.horizon if installed/merged
    try:
        from mirrormere.imaging import horizon as horizon_mod  # type: ignore[import-not-found]

        for fn_name in ("detect_horizon_rgb", "detect_horizon", "estimate_horizon_angle"):
            fn = getattr(horizon_mod, fn_name, None)
            if callable(fn):
                res = fn(rgb_u8)
                if isinstance(res, tuple) and len(res) >= 2:
                    ang = max(-max_angle_deg, min(max_angle_deg, float(res[0])))
                    conf = max(0.0, min(1.0, float(res[1])))
                    return HorizonResult(
                        angle_deg=round(ang if conf >= min_confidence else 0.0, 2),
                        confidence=round(conf, 3),
                        engine="imaging_horizon_cpu",
                    )
                if hasattr(res, "angle_deg") and hasattr(res, "confidence"):
                    ang = max(-max_angle_deg, min(max_angle_deg, float(res.angle_deg)))
                    conf = max(0.0, min(1.0, float(res.confidence)))
                    return HorizonResult(
                        angle_deg=round(ang if conf >= min_confidence else 0.0, 2),
                        confidence=round(conf, 3),
                        engine="imaging_horizon_cpu",
                    )
    except Exception:
        pass

    if rgb_u8.ndim != 3 or rgb_u8.shape[0] < 32 or rgb_u8.shape[1] < 32:
        return HorizonResult(angle_deg=0.0, confidence=0.0, line_count=0)

    h, w = rgb_u8.shape[:2]
    longest = max(h, w)
    if longest > 640:
        scale = 640.0 / float(longest)
        work = cv2.resize(
            rgb_u8,
            (max(32, int(round(w * scale))), max(32, int(round(h * scale)))),
            interpolation=cv2.INTER_AREA,
        )
    else:
        work = rgb_u8

    wh, ww = work.shape[:2]
    gray = cv2.cvtColor(work, cv2.COLOR_RGB2GRAY)
    blurred = cv2.GaussianBlur(gray, (5, 5), 1.0)
    edges = cv2.Canny(blurred, 50, 150, apertureSize=3)

    min_len = max(24, int(round(ww * 0.10)))
    lines = cv2.HoughLinesP(
        edges,
        rho=1.0,
        theta=math.pi / 720.0,  # 0.25-degree angular resolution
        threshold=max(25, int(round(ww * 0.07))),
        minLineLength=min_len,
        maxLineGap=max(6, int(round(ww * 0.03))),
    )
    if lines is None or len(lines) == 0:
        return HorizonResult(angle_deg=0.0, confidence=0.0, line_count=0)

    near_horiz: list[tuple[float, float]] = []
    for seg in lines.reshape(-1, 4):
        x1, y1, x2, y2 = float(seg[0]), float(seg[1]), float(seg[2]), float(seg[3])
        dx = x2 - x1
        dy = y2 - y1
        if dx < 0.0:
            dx, dy = -dx, -dy
        length = math.hypot(dx, dy)
        if length < float(min_len):
            continue
        ang_deg = math.degrees(math.atan2(dy, dx))
        if abs(ang_deg) <= 12.0:
            # Prefer longer lines and lines in the central 80% vertical band
            mid_y_norm = ((y1 + y2) * 0.5) / float(wh)
            band_weight = 1.0 if 0.12 <= mid_y_norm <= 0.88 else 0.55
            near_horiz.append((ang_deg, length * band_weight))

    if not near_horiz:
        return HorizonResult(angle_deg=0.0, confidence=0.0, line_count=0)

    # Find weighted consensus peak using 0.5-degree bin sliding window
    total_weight = sum(wt for _, wt in near_horiz)
    best_center = 0.0
    best_cluster_wt = 0.0
    for cand_ang, _ in near_horiz:
        cluster_wt = sum(wt for ang, wt in near_horiz if abs(ang - cand_ang) <= 1.0)
        if cluster_wt > best_cluster_wt:
            best_cluster_wt = cluster_wt
            best_center = cand_ang

    inliers = [(ang, wt) for ang, wt in near_horiz if abs(ang - best_center) <= 1.0]
    inlier_wt = sum(wt for _, wt in inliers)
    if inlier_wt <= 0.0:
        return HorizonResult(angle_deg=0.0, confidence=0.0, line_count=0)

    consensus_line_deg = sum(ang * wt for ang, wt in inliers) / inlier_wt
    coherence = inlier_wt / max(total_weight, 1e-6)
    span_score = min(1.0, inlier_wt / max(float(ww) * 0.55, 1.0))
    confidence = round(max(0.0, min(1.0, 0.55 * coherence + 0.45 * span_score)), 3)

    if confidence < min_confidence or abs(consensus_line_deg) > max_angle_deg:
        return HorizonResult(
            angle_deg=0.0,
            confidence=confidence,
            line_count=len(inliers),
        )

    # Horizon sloping down-right (+deg in image y-down coords) needs CCW (-deg CW) rotation
    correction_deg = round(max(-max_angle_deg, min(max_angle_deg, -consensus_line_deg)), 2)
    if abs(correction_deg) < 0.05:
        correction_deg = 0.0
    return HorizonResult(
        angle_deg=correction_deg,
        confidence=confidence,
        line_count=len(inliers),
    )


def detect_horizon_for_path(image_path: Path | str, *, is_raw: bool = False) -> HorizonResult:
    """Load an image strictly O_RDONLY (supporting RAW via embedded thumb) and detect horizon angle."""
    path = Path(image_path)
    open_flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(path, open_flags)
    try:
        with os.fdopen(fd, "rb", closefd=False) as fh:
            raw_bytes = fh.read()
    finally:
        os.close(fd)

    rgb_u8: np.ndarray | None = None
    if is_raw:
        with contextlib.suppress(Exception):
            import rawpy  # type: ignore[import-not-found]

            with rawpy.imread(io.BytesIO(raw_bytes)) as raw:
                thumb = raw.extract_thumb()
                if thumb.format == rawpy.ThumbFormat.JPEG:
                    with Image.open(io.BytesIO(thumb.data)) as im:
                        rgb_u8 = np.asarray(im.convert("RGB"), dtype=np.uint8)
                elif thumb.format == rawpy.ThumbFormat.BITMAP:
                    rgb_u8 = np.asarray(
                        Image.fromarray(np.asarray(thumb.data, dtype=np.uint8)).convert("RGB"),
                        dtype=np.uint8,
                    )

    if rgb_u8 is None:
        with Image.open(io.BytesIO(raw_bytes)) as im:
            rgb_u8 = np.asarray(im.convert("RGB"), dtype=np.uint8)
    return detect_horizon_from_rgb(rgb_u8)


# ============================================================================
# 1. Removable Volume / SD Card Auto-Detection
# ============================================================================


def _inspect_volume_dir(vol_path: Path) -> dict[str, Any] | None:
    """Inspect a candidate mounted volume for DCIM/camera folders, media files, and disk usage."""
    if not vol_path.is_dir() or not os.access(vol_path, os.R_OK | os.X_OK):
        return None

    dcim_dir: Path | None = None
    camera_folders: list[str] = []
    media_count = 0

    try:
        with os.scandir(vol_path) as it:
            top_entries = list(it)
    except OSError:
        return None

    for entry in top_entries:
        name = entry.name
        if is_ignored_dir_name(name) or is_ignored_file_name(name):
            continue
        with contextlib.suppress(OSError):
            if entry.is_dir(follow_symlinks=False) and name.upper() == "DCIM":
                dcim_dir = Path(entry.path)
            elif entry.is_file(follow_symlinks=False) and "." in name:
                _, ext = name.rsplit(".", 1)
                if classify_extension(ext, include_videos=True) is not None:
                    media_count += 1

    if dcim_dir is not None:
        with contextlib.suppress(OSError), os.scandir(dcim_dir) as dcim_it:
            for sub in dcim_it:
                if is_ignored_dir_name(sub.name):
                    continue
                with contextlib.suppress(OSError):
                    if sub.is_dir(follow_symlinks=False):
                        camera_folders.append(sub.name)
                        with os.scandir(sub.path) as cam_it:
                            for mf in cam_it:
                                if is_ignored_file_name(mf.name) or "." not in mf.name:
                                    continue
                                _, ext = mf.name.rsplit(".", 1)
                                if classify_extension(ext, include_videos=True) is not None:
                                    media_count += 1
                    elif sub.is_file(follow_symlinks=False) and "." in sub.name:
                        _, ext = sub.name.rsplit(".", 1)
                        if classify_extension(ext, include_videos=True) is not None:
                            media_count += 1

    # Also check Sony / Panasonic video folders (PRIVATE/M4ROOT/CLIP)
    sony_clip = vol_path / "PRIVATE" / "M4ROOT" / "CLIP"
    if sony_clip.is_dir():
        camera_folders.append("PRIVATE/M4ROOT/CLIP")
        with contextlib.suppress(OSError), os.scandir(sony_clip) as clip_it:
            for cf in clip_it:
                if "." in cf.name and classify_extension(
                    cf.name.rsplit(".", 1)[1], include_videos=True
                ):
                    media_count += 1

    # Skip mount directories with neither DCIM nor any discovered media
    if dcim_dir is None and media_count == 0 and not camera_folders:
        return None

    total_bytes = used_bytes = free_bytes = 0
    with contextlib.suppress(OSError):
        usage = shutil.disk_usage(vol_path)
        total_bytes = int(usage.total)
        used_bytes = int(usage.used)
        free_bytes = int(usage.free)

    camera_folders.sort()
    return {
        "path": str(vol_path.resolve()),
        "label": vol_path.name,
        "has_dcim": dcim_dir is not None,
        "dcim_path": str(dcim_dir.resolve()) if dcim_dir is not None else None,
        "camera_folders": camera_folders,
        "media_count_estimate": media_count,
        "total_bytes": total_bytes,
        "used_bytes": used_bytes,
        "free_bytes": free_bytes,
        "is_removable": True,
    }


def list_removable_volumes(
    *,
    extra_roots: Sequence[Path | str] | None = None,
    platform_override: str | None = None,
) -> list[dict[str, Any]]:
    """Auto-detect mounted SD cards & DCIM camera volumes on Linux and macOS."""
    system = platform_override or platform.system()
    scan_roots: list[Path] = []

    if extra_roots is not None:
        scan_roots.extend(Path(r).expanduser() for r in extra_roots)
    elif system == "Darwin":
        scan_roots.append(Path("/Volumes"))
    else:
        user = os.environ.get("USER") or os.environ.get("LOGNAME") or ""
        if user:
            scan_roots.append(Path(f"/run/media/{user}"))
            scan_roots.append(Path(f"/media/{user}"))
        scan_roots.extend([Path("/media"), Path("/mnt")])

    seen_resolved: set[Path] = set()
    volumes: list[dict[str, Any]] = []

    for root in scan_roots:
        if not root.is_dir():
            continue
        try:
            with os.scandir(root) as it:
                children = sorted(it, key=lambda e: e.name.lower())
        except OSError:
            continue

        for entry in children:
            if entry.name.startswith("."):
                continue
            if system == "Darwin" and entry.name.lower() in _MACOS_SKIP_VOLUMES:
                continue
            with contextlib.suppress(OSError):
                if not entry.is_dir(follow_symlinks=True):
                    continue
                resolved = Path(entry.path).resolve()
                if resolved in seen_resolved:
                    continue
                seen_resolved.add(resolved)
                info = _inspect_volume_dir(Path(entry.path))
                if info is not None:
                    volumes.append(info)

    volumes.sort(key=lambda v: (not bool(v["has_dcim"]), str(v["label"]).lower()))
    return volumes


# ============================================================================
# 2. Fast Read-Only EXIF Probe & Source Scan with Pre-Copy Deduplication
# ============================================================================


def _fast_probe_exif_readonly(path: Path) -> tuple[datetime | None, str | None, str | None, int | None]:
    """Read (captured_utc, camera_make, camera_model, iso) strictly O_RDONLY without heavy pixel decode."""
    open_flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, open_flags)
    except OSError:
        return None, None, None, None

    try:
        with os.fdopen(fd, "rb", closefd=False) as fh, Image.open(fh) as im:
            exif = im.getexif()
            if not exif:
                return None, None, None, None

            make = exif.get(_TAG_MAKE)
            model = exif.get(_TAG_MODEL)
            dt_raw = exif.get(_TAG_DATETIME)
            iso_val: int | None = None

            with contextlib.suppress(Exception):
                exif_ifd = exif.get_ifd(_TAG_EXIF_IFD)
                if exif_ifd:
                    dt_raw = exif_ifd.get(_TAG_DATETIME_ORIGINAL) or dt_raw
                    raw_iso = exif_ifd.get(_TAG_ISO)
                    if isinstance(raw_iso, (list, tuple)) and raw_iso:
                        raw_iso = raw_iso[0]
                    if raw_iso is not None:
                        iso_val = int(raw_iso)

            dt_utc: datetime | None = None
            if dt_raw:
                m = _EXIF_DT_RE.match(str(dt_raw).strip())
                if m:
                    with contextlib.suppress(ValueError):
                        dt_utc = datetime(
                            int(m.group(1)),
                            int(m.group(2)),
                            int(m.group(3)),
                            int(m.group(4)),
                            int(m.group(5)),
                            int(m.group(6)),
                            tzinfo=UTC,
                        )

            make_str = str(make).strip() if make else None
            model_str = str(model).strip() if model else None
            return dt_utc, make_str or None, model_str or None, iso_val
    except Exception:
        return None, None, None, None
    finally:
        os.close(fd)


def _to_float_rational(val: Any) -> float | None:
    if val is None:
        return None
    if isinstance(val, (list, tuple)) and len(val) == 2:
        try:
            den = float(val[1])
            return float(val[0]) / den if den != 0 else None
        except (TypeError, ValueError):
            return None
    try:
        f = float(val)
        return f if math.isfinite(f) and f > 0 else None
    except (TypeError, ValueError):
        return None


def _probe_lens_exif_readonly(path: Path, *, is_raw: bool = False) -> tuple[str | None, float | None, float | None]:
    """Read (lens_model, focal_length_mm, aperture_fnumber) strictly read-only for import optics."""
    lens_model: str | None = None
    focal_mm: float | None = None
    fnumber: float | None = None

    open_flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, open_flags)
        try:
            with os.fdopen(fd, "rb", closefd=False) as fh, Image.open(fh) as im:
                exif = im.getexif()
                if exif:
                    with contextlib.suppress(Exception):
                        exif_ifd = exif.get_ifd(_TAG_EXIF_IFD)
                        if exif_ifd:
                            raw_lens = exif_ifd.get(_TAG_LENS_MODEL)
                            if raw_lens:
                                lens_model = str(raw_lens).strip("\x00 ").strip() or None
                            focal_mm = _to_float_rational(exif_ifd.get(_TAG_FOCAL_LENGTH))
                            fnumber = _to_float_rational(exif_ifd.get(_TAG_FNUMBER))
        finally:
            os.close(fd)
    except Exception:
        pass

    if is_raw and lens_model is None:
        exiftool_bin = shutil.which("exiftool")
        if exiftool_bin:
            with contextlib.suppress(Exception):
                proc = subprocess.run(
                    [
                        exiftool_bin,
                        "-j",
                        "-n",
                        "-LensModel",
                        "-LensID",
                        "-FocalLength",
                        "-FNumber",
                        str(path),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=5.0,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    parsed = json.loads(proc.stdout)
                    if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
                        rec = parsed[0]
                        lm = rec.get("LensModel") or rec.get("LensID")
                        if lm and str(lm).strip() not in ("", "----"):
                            lens_model = str(lm).strip()
                        if focal_mm is None:
                            focal_mm = _to_float_rational(rec.get("FocalLength"))
                        if fnumber is None:
                            fnumber = _to_float_rational(rec.get("FNumber"))

    return lens_model, focal_mm, fnumber


def _lookup_existing_duplicates(
    conn: sqlite3.Connection,
    candidates: list[tuple[int, int]],
) -> dict[tuple[int, int], tuple[int, str]]:
    """Query active catalog assets matching `(file_size, quick_hash_64)` in chunks."""
    if not candidates:
        return {}
    unique_sizes = sorted({int(sz) for sz, _ in candidates})
    candidate_set = {(int(sz), int(qh)) for sz, qh in candidates}
    matches: dict[tuple[int, int], tuple[int, str]] = {}

    for start in range(0, len(unique_sizes), _SQLITE_IN_CHUNK):
        chunk = unique_sizes[start : start + _SQLITE_IN_CHUNK]
        ph = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"""
            SELECT file_size, quick_hash_64, MIN(id) AS asset_id, MIN(rel_path) AS rel_path
            FROM assets
            WHERE status = 'active'
              AND quick_hash_64 IS NOT NULL
              AND file_size IN ({ph})
            GROUP BY file_size, quick_hash_64
            """,
            chunk,
        ).fetchall()
        for row in rows:
            key = (int(row["file_size"]), int(row["quick_hash_64"]))
            if key in candidate_set:
                matches[key] = (int(row["asset_id"]), str(row["rel_path"]))
    return matches


def scan_import_source(
    db: Database,
    source_dir: Path | str,
    *,
    include_videos: bool = True,
) -> dict[str, Any]:
    """Fast strictly read-only scan of an SD card / camera folder with pre-copy deduplication."""
    root = Path(source_dir).expanduser()
    if not root.exists() or not root.is_dir():
        raise FileNotFoundError(f"Import source directory not found: {source_dir}")
    resolved_root = root.resolve()
    if not os.access(resolved_root, os.R_OK | os.X_OK):
        raise PermissionError(f"Import source directory is not readable: {resolved_root}")

    discovered, _dir_count = scan_directory_tree(
        resolved_root,
        include_videos=include_videos,
    )
    discovered.sort(key=lambda f: f.rel_path.lower())

    fingerprints: list[tuple[DiscoveredFile, int]] = []
    for item in discovered:
        try:
            qhash = compute_quick_hash_64(item.abs_path, item.file_size)
        except OSError as exc:
            logger.warning("Skipping unreadable source file %s: %s", item.abs_path, exc)
            continue
        fingerprints.append((item, qhash))

    with db.read_conn() as rconn:
        dup_map = _lookup_existing_duplicates(
            rconn,
            [(item.file_size, qhash) for item, qhash in fingerprints],
        )

    # Detect RAW+JPEG pairs within same source directory + lowercase stem
    by_dir_stem: dict[tuple[str, str], list[DiscoveredFile]] = {}
    for item, _ in fingerprints:
        by_dir_stem.setdefault((item.dir_path, item.stem.lower()), []).append(item)

    pair_partner_by_rel: dict[str, str] = {}
    raw_jpeg_pairs: list[dict[str, str]] = []
    for group in by_dir_stem.values():
        if len(group) < 2:
            continue
        raws = [f for f in group if f.is_raw]
        jpegs = [f for f in group if f.ext in ("jpg", "jpeg")]
        if raws and jpegs:
            raw_item = raws[0]
            jpg_item = jpegs[0]
            pair_partner_by_rel[raw_item.rel_path] = jpg_item.rel_path
            pair_partner_by_rel[jpg_item.rel_path] = raw_item.rel_path
            raw_jpeg_pairs.append(
                {
                    "raw_rel_path": raw_item.rel_path,
                    "jpeg_rel_path": jpg_item.rel_path,
                    "stem": raw_item.stem,
                }
            )

    files_out: list[dict[str, Any]] = []
    date_buckets: dict[str, list[dict[str, Any]]] = {}
    total_bytes = 0
    new_bytes = 0
    raw_count = 0
    jpeg_count = 0
    video_count = 0
    dup_count = 0

    for item, qhash in fingerprints:
        exif_dt, camera_make, camera_model, iso = (
            _fast_probe_exif_readonly(item.abs_path)
            if item.media_type == "photo"
            else (None, None, None, None)
        )
        fn_dt = parse_timestamp_from_filename(item.filename)
        dt = exif_dt or fn_dt or mtime_ns_to_utc(item.mtime_ns)
        captured_iso = format_utc_iso(dt)
        shoot_date = dt.strftime("%Y-%m-%d")

        dup_hit = dup_map.get((item.file_size, qhash))
        already_imported = dup_hit is not None
        if already_imported:
            dup_count += 1
        else:
            new_bytes += item.file_size

        total_bytes += item.file_size
        if item.is_raw:
            raw_count += 1
        elif item.ext in ("jpg", "jpeg"):
            jpeg_count += 1
        elif item.media_type == "video":
            video_count += 1

        entry: dict[str, Any] = {
            "rel_path": item.rel_path,
            "filename": item.filename,
            "stem": item.stem,
            "ext": item.ext,
            "media_type": item.media_type,
            "is_raw": item.is_raw,
            "file_size": item.file_size,
            "mtime_ns": item.mtime_ns,
            "quick_hash_64": qhash,
            "captured_at_utc": captured_iso,
            "shoot_date": shoot_date,
            "camera_make": camera_make,
            "camera_model": camera_model,
            "iso": iso,
            "already_imported": already_imported,
            "existing_asset_id": dup_hit[0] if dup_hit is not None else None,
            "existing_rel_path": dup_hit[1] if dup_hit is not None else None,
            "pair_rel_path": pair_partner_by_rel.get(item.rel_path),
        }
        files_out.append(entry)
        date_buckets.setdefault(shoot_date, []).append(entry)

    date_groups: list[dict[str, Any]] = []
    for date_key in sorted(date_buckets.keys(), reverse=True):
        bucket = date_buckets[date_key]
        b_dups = sum(1 for f in bucket if f["already_imported"])
        date_groups.append(
            {
                "date": date_key,
                "file_count": len(bucket),
                "new_count": len(bucket) - b_dups,
                "duplicate_count": b_dups,
                "total_bytes": sum(int(f["file_size"]) for f in bucket),
                "files": bucket,
            }
        )

    return {
        "source_dir": str(resolved_root),
        "total_files": len(files_out),
        "new_files": len(files_out) - dup_count,
        "duplicate_files": dup_count,
        "raw_count": raw_count,
        "jpeg_count": jpeg_count,
        "video_count": video_count,
        "raw_jpeg_pair_count": len(raw_jpeg_pairs),
        "total_bytes": total_bytes,
        "new_bytes": new_bytes,
        "date_groups": date_groups,
        "raw_jpeg_pairs": raw_jpeg_pairs,
        "files": files_out,
    }


# ============================================================================
# 3. Folder Template Expansion, Atomic O_RDONLY Copy & Import Execution
# ============================================================================


def sanitize_shoot_name(shoot_name: str | None) -> str:
    """Sanitize a user shoot label so it can never introduce path separators or traversal."""
    if not shoot_name:
        return ""
    cleaned = shoot_name.replace("\x00", "").replace("/", "_").replace("\\", "_").replace("..", "_")
    cleaned = _SAFE_SHOOT_RE.sub("_", cleaned).strip(" ._-")
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned[:80]


def expand_import_folder_template(
    template: str,
    *,
    captured_dt: datetime,
    shoot_name: str = "",
) -> str:
    """Expand `{YYYY}`, `{MM}`, `{DD}`, `{Month}`, `{Shoot}` safely with strict traversal defense."""
    raw_tpl = (template or "{YYYY}/{MM}/{YYYY}-{MM}-{DD}").strip()
    if "\x00" in raw_tpl:
        raise ValueError("Invalid folder_template: null byte not allowed")
    if raw_tpl.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", raw_tpl):
        raise ValueError("Invalid folder_template: absolute paths are not allowed")
    # Reject traversal before AND after expansion
    if ".." in raw_tpl.replace("\\", "/").split("/"):
        raise ValueError("Invalid folder_template: parent traversal ('..') is not allowed")

    safe_shoot = sanitize_shoot_name(shoot_name)
    month_name = calendar.month_name[max(1, min(12, captured_dt.month))]
    expanded = (
        raw_tpl.replace("{YYYY}", f"{captured_dt.year:04d}")
        .replace("{MM}", f"{captured_dt.month:02d}")
        .replace("{DD}", f"{captured_dt.day:02d}")
        .replace("{Month}", month_name)
        .replace("{Shoot}", safe_shoot)
    )

    # Clean up empty separators left behind when {Shoot} is blank (e.g. "2025-07-14_" -> "2025-07-14")
    cleaned_segments: list[str] = []
    for seg in expanded.replace("\\", "/").split("/"):
        part = seg.strip().strip("_- ")
        if part:
            cleaned_segments.append(part)
    candidate = "/".join(cleaned_segments)
    return validate_relative_target_folder(candidate)


def resolve_import_destination_folder(
    target_subfolder: str,
    folder_template: str,
    *,
    captured_dt: datetime,
    shoot_name: str = "",
) -> str:
    """Combine optional base target_subfolder and optional folder_template safely.

    If `folder_template` is empty, files are placed directly into `target_subfolder`
    (or library root if both are empty).
    """
    base_clean = (target_subfolder or "").strip().replace("\\", "/").strip("/")
    validated_base = validate_relative_target_folder(base_clean) if base_clean else ""
    tpl_clean = (folder_template or "").strip()
    expanded_tpl = (
        expand_import_folder_template(
            tpl_clean,
            captured_dt=captured_dt,
            shoot_name=shoot_name,
        )
        if tpl_clean
        else ""
    )
    combined = "/".join(p for p in (validated_base, expanded_tpl) if p)
    return validate_relative_target_folder(combined) if combined else ""


def _atomic_copy_readonly_source(src_path: Path, dest_path: Path) -> int:
    """Copy a file opening source strictly O_RDONLY -> atomic `.tmp` -> `shutil.copystat` -> `os.replace`."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.parent / f".mirrormere_sd_{os.getpid()}_{secrets.token_hex(6)}.tmp"
    open_flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    src_fd = os.open(src_path, open_flags)
    bytes_copied = 0
    try:
        with os.fdopen(src_fd, "rb", closefd=False) as src_fh, open(tmp_path, "wb") as dst_fh:
            while True:
                chunk = src_fh.read(_COPY_CHUNK_BYTES)
                if not chunk:
                    break
                dst_fh.write(chunk)
                bytes_copied += len(chunk)
            dst_fh.flush()
            os.fsync(dst_fh.fileno())
        shutil.copystat(src_path, tmp_path)
        os.replace(tmp_path, dest_path)
        return bytes_copied
    except Exception:
        with contextlib.suppress(OSError):
            if tmp_path.exists():
                tmp_path.unlink()
        raise
    finally:
        os.close(src_fd)


def _allocate_dest_path(dest_dir: Path, desired_filename: str) -> Path:
    parsed = Path(desired_filename)
    stem = parsed.stem
    suffix = parsed.suffix
    for idx in range(1, 10_000):
        name = desired_filename if idx == 1 else f"{stem}_{idx:02d}{suffix}"
        candidate = dest_dir / name
        if not candidate.exists():
            return candidate
    raise RuntimeError(f"Unable to allocate collision-free destination filename for {desired_filename}")


def _resolve_import_preset(
    conn: sqlite3.Connection,
    *,
    preset_id: int | None,
    preset_slug: str | None,
    apply_house_style: bool,
) -> tuple[str, ParametricRecipe] | None:
    """Resolve an import preset recipe from `edit_presets` (by id, slug, or is_house_style=1)."""
    row: sqlite3.Row | None = None
    if preset_id is not None:
        row = conn.execute(
            "SELECT name, recipe_json FROM edit_presets WHERE id = ?",
            (int(preset_id),),
        ).fetchone()
        if row is None:
            raise ValueError(f"Edit preset id={preset_id} not found")
    elif preset_slug is not None and preset_slug.strip():
        row = conn.execute(
            "SELECT name, recipe_json FROM edit_presets WHERE slug = ?",
            (preset_slug.strip(),),
        ).fetchone()
        if row is None:
            raise ValueError(f"Edit preset slug={preset_slug!r} not found")
    elif apply_house_style:
        row = conn.execute(
            """
            SELECT name, recipe_json FROM edit_presets
            WHERE is_house_style = 1
            ORDER BY updated_at DESC, id DESC
            LIMIT 1
            """
        ).fetchone()
        if row is None:
            return None
    else:
        return None

    recipe = ParametricRecipe.model_validate_json(str(row["recipe_json"]))
    return str(row["name"]), recipe


def _resolve_import_preset_with_taste_fallback(
    db: Database,
    *,
    preset_id: int | None,
    preset_slug: str | None,
    apply_house_style: bool,
) -> tuple[str, ParametricRecipe] | None:
    """Resolve import preset, falling back to learned My Darkroom Style if House Style isn't pinned yet."""
    with db.read_conn() as rconn:
        resolved = _resolve_import_preset(
            rconn,
            preset_id=preset_id,
            preset_slug=preset_slug,
            apply_house_style=apply_house_style,
        )
    if resolved is not None:
        return resolved
    if apply_house_style and preset_id is None and not (preset_slug and preset_slug.strip()):
        with contextlib.suppress(Exception):
            from mirrormere.worker.handlers.taste_profile import compute_taste_profile

            profile = compute_taste_profile(db)
            if profile.ready and profile.median_recipe is not None:
                return "My Darkroom Style", profile.median_recipe
    return None


def _apply_import_develop_to_photo(
    db: Database,
    config: BootstrapConfig,
    *,
    asset_id: int,
    file_path: Path,
    is_raw: bool,
    resolved_preset: tuple[str, ParametricRecipe] | None,
    auto_enhance: bool,
    auto_lens_optics: bool,
    auto_horizon: bool,
    camera_make: str | None = None,
    camera_model: str | None = None,
    lens_model: str | None = None,
    focal_length_mm: float | None = None,
    aperture_fnumber: float | None = None,
    iso_val: int | None = None,
) -> tuple[bool, bool, bool, float | None]:
    """Compose House Style/Preset + Smart Auto Enhance v2 + Lens Optics + Auto-Horizon cleanly."""
    from mirrormere.imaging.lens_optics import LensMetadata, resolve_lens_optics

    recipe = ParametricRecipe()
    notes: list[str] = []
    source = "local_auto"
    preset_applied = False
    auto_enhanced = False
    optics_applied = False
    horizon_deg: float | None = None

    if resolved_preset is not None:
        preset_name, preset_recipe = resolved_preset
        recipe = preset_recipe.model_copy(deep=True)
        notes.append(f"Preset: {preset_name}")
        source = "preset"
        preset_applied = True

    if auto_enhance and file_path.is_file():
        with contextlib.suppress(Exception):
            from mirrormere.worker.handlers.auto_advisor import (
                _load_preview_rgb_384,
                suggest_recipe_from_rgb,
            )

            preview_rgb = _load_preview_rgb_384(file_path, is_raw=is_raw)
            enhanced, reason, _, _ = suggest_recipe_from_rgb(
                preview_rgb,
                current_recipe=recipe,
                include_film_look=False,
                auto_optics=False,
            )
            recipe = enhanced
            notes.append(f"Smart Auto Enhance ({reason})")
            auto_enhanced = True

    if auto_lens_optics:
        lm = LensMetadata(
            camera_make=camera_make,
            camera_model=camera_model,
            lens_model=lens_model,
            focal_length_mm=focal_length_mm,
            aperture=aperture_fnumber,
            iso=iso_val,
        )
        resolved_opt = resolve_lens_optics(lm)
        recipe = recipe.model_copy(
            update={
                "lens_correction": True,
                "lens_distortion": 100.0,
                "lens_vignetting": 100.0,
                "lens_ca": True,
                "lens_sharpness": resolved_opt.recommended_sharpness,
            }
        )
        profile_tag = resolved_opt.profile_name or "Optical Profile"
        notes.append(f"Lens Optics & Sharpness ({profile_tag})")
        optics_applied = True

    if auto_horizon and file_path.is_file():
        with contextlib.suppress(Exception):
            hres = detect_horizon_for_path(file_path, is_raw=is_raw)
            if abs(hres.angle_deg) >= 0.25 and hres.confidence >= 0.35:
                recipe = recipe.model_copy(update={"straighten_deg": hres.angle_deg})
                notes.append(f"Horizon ({hres.angle_deg:+.2f}°)")
                horizon_deg = hres.angle_deg

    if preset_applied or auto_enhanced or optics_applied or horizon_deg is not None:
        with db.write_tx() as wconn:
            edits_q.save_edit_stack(
                wconn,
                int(asset_id),
                recipe,
                source=source,
                note=" · ".join(notes)[:240],
            )

    return preset_applied, auto_enhanced, optics_applied, horizon_deg


def _coerce_request(req: SdImportRequest | dict[str, Any]) -> SdImportRequest:
    if isinstance(req, SdImportRequest):
        return req
    if hasattr(req, "model_dump"):
        data = req.model_dump()
    elif isinstance(req, dict):
        data = dict(req)
    else:
        raise TypeError(f"Unsupported import request type: {type(req)!r}")
    allowed = set(SdImportRequest.__dataclass_fields__.keys())
    filtered = {k: v for k, v in data.items() if k in allowed}
    return SdImportRequest(**filtered)


def execute_card_import(
    db: Database,
    config: BootstrapConfig,
    req: SdImportRequest | dict[str, Any],
    *,
    event_hub: Any | None = None,
) -> dict[str, Any]:
    """Execute a safe SD card / camera shoot import with dedup, presets, auto-horizon & AI denoise."""
    parsed = _coerce_request(req)
    import_id = f"imp_{uuid.uuid4().hex[:12]}"

    # Validate target library & preset before copying any files
    with db.read_conn() as rconn:
        lib_row = rconn.execute(
            "SELECT id, name, root_path, is_available FROM libraries WHERE id = ?",
            (int(parsed.target_library_id),),
        ).fetchone()
        if lib_row is None:
            raise ValueError(f"Target library {parsed.target_library_id} not found")
    resolved_preset = _resolve_import_preset_with_taste_fallback(
        db,
        preset_id=parsed.preset_id,
        preset_slug=parsed.preset_slug,
        apply_house_style=parsed.apply_house_style,
    )

    target_root = Path(str(lib_row["root_path"])).expanduser().resolve()
    if not target_root.is_dir():
        raise FileNotFoundError(f"Target library root directory does not exist: {target_root}")

    # Validate base subfolder & template early before iterating
    resolve_import_destination_folder(
        parsed.target_subfolder,
        parsed.folder_template,
        captured_dt=datetime.now(UTC),
        shoot_name=parsed.shoot_name,
    )

    scan = scan_import_source(
        db,
        parsed.source_dir,
        include_videos=parsed.include_videos,
    )
    source_root = Path(scan["source_dir"]).resolve()
    selected_set = (
        {str(p).strip() for p in parsed.selected_rel_paths if str(p).strip()}
        if parsed.selected_rel_paths is not None
        else None
    )

    queue_items: list[dict[str, Any]] = []
    skipped_duplicate_count = 0
    for item in scan["files"]:
        if selected_set is not None and item["rel_path"] not in selected_set:
            continue
        if parsed.skip_duplicates and item["already_imported"]:
            skipped_duplicate_count += 1
            continue
        queue_items.append(item)

    total_to_copy = len(queue_items)
    total_bytes_planned = sum(int(it["file_size"]) for it in queue_items)
    _emit_import_journal_event(
        db,
        {
            "import_id": import_id,
            "phase": "started",
            "source_dir": str(source_root),
            "target_library_id": int(parsed.target_library_id),
            "completed": 0,
            "total": total_to_copy,
            "imported_count": 0,
            "skipped_duplicate_count": skipped_duplicate_count,
            "failed_count": 0,
            "bytes_copied": 0,
            "total_bytes": total_bytes_planned,
            "current_file": None,
        },
        event_hub=event_hub,
    )

    imported_count = 0
    failed_count = 0
    preset_applied_count = 0
    auto_enhanced_count = 0
    optics_applied_count = 0
    horizon_adjusted_count = 0
    denoise_queued_count = 0
    bytes_copied = 0
    imported_asset_ids: list[int] = []
    results_items: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []

    for idx, item in enumerate(queue_items, start=1):
        rel_src = str(item["rel_path"])
        src_path = (source_root / rel_src).resolve()
        if not src_path.is_relative_to(source_root) or not src_path.is_file():
            failed_count += 1
            err = f"Source file escaped root or disappeared: {rel_src}"
            errors.append({"rel_path": rel_src, "error": err})
            results_items.append({"source_rel_path": rel_src, "status": "failed", "error": err})
            continue

        try:
            dt = datetime.fromisoformat(str(item["captured_at_utc"]).replace("Z", "+00:00"))
        except ValueError:
            dt = datetime.now(UTC)

        try:
            rel_folder = resolve_import_destination_folder(
                parsed.target_subfolder,
                parsed.folder_template,
                captured_dt=dt,
                shoot_name=parsed.shoot_name,
            )
            dest_dir = (target_root / rel_folder).resolve() if rel_folder else target_root
            if dest_dir != target_root and not dest_dir.is_relative_to(target_root):
                raise ValueError("Expanded destination folder escapes target library root")

            desired_name = (
                build_normalized_filename(
                    captured_at_utc=str(item["captured_at_utc"]),
                    camera_model=item.get("camera_model"),
                    camera_make=item.get("camera_make"),
                    original_filename=str(item["filename"]),
                )
                if parsed.normalize_filenames
                else str(item["filename"])
            )
            dest_path = _allocate_dest_path(dest_dir, desired_name)
            if not dest_path.resolve().is_relative_to(target_root):
                raise ValueError("Destination file path escapes target library root")

            copied_sz = _atomic_copy_readonly_source(src_path, dest_path)
            bytes_copied += copied_sz

            asset_id = ingest_single_path(
                db,
                int(parsed.target_library_id),
                dest_path,
                enqueue_downstream=parsed.enqueue_downstream,
            )
            if asset_id is None:
                raise RuntimeError(f"Catalog ingest declined imported file: {dest_path.name}")

            imported_count += 1
            imported_asset_ids.append(int(asset_id))

            # Seed extracted EXIF (camera/lens/focal/aperture/ISO) so optics & queries see it immediately
            iso_val = item.get("iso")
            cam_make = item.get("camera_make")
            cam_model = item.get("camera_model")
            lens_model, focal_mm, aperture_f = (
                _probe_lens_exif_readonly(dest_path, is_raw=bool(item["is_raw"]))
                if item["media_type"] == "photo"
                else (None, None, None)
            )
            if iso_val is not None or cam_make or cam_model or lens_model or focal_mm or aperture_f:
                with db.write_tx() as wconn:
                    wconn.execute(
                        """
                        INSERT INTO asset_metadata (
                            asset_id, camera_make, camera_model, lens_model,
                            focal_length_mm, aperture_fnumber, iso, raw_exif_json, extractor_version
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, '{}', 'sd_importer_v1')
                        ON CONFLICT(asset_id) DO UPDATE SET
                            camera_make = COALESCE(asset_metadata.camera_make, excluded.camera_make),
                            camera_model = COALESCE(asset_metadata.camera_model, excluded.camera_model),
                            lens_model = COALESCE(asset_metadata.lens_model, excluded.lens_model),
                            focal_length_mm = COALESCE(asset_metadata.focal_length_mm, excluded.focal_length_mm),
                            aperture_fnumber = COALESCE(asset_metadata.aperture_fnumber, excluded.aperture_fnumber),
                            iso = COALESCE(asset_metadata.iso, excluded.iso)
                        """,
                        (
                            int(asset_id),
                            cam_make,
                            cam_model,
                            lens_model,
                            focal_mm,
                            aperture_f,
                            int(iso_val) if iso_val is not None else None,
                        ),
                    )

            # Optional House Style/Preset + Smart Auto Enhance v2 + Lens Optics & Sharpness + Auto-Horizon
            preset_applied = False
            auto_enhanced = False
            optics_applied = False
            horizon_deg: float | None = None
            if item["media_type"] == "photo":
                (
                    preset_applied,
                    auto_enhanced,
                    optics_applied,
                    horizon_deg,
                ) = _apply_import_develop_to_photo(
                    db,
                    config,
                    asset_id=int(asset_id),
                    file_path=dest_path,
                    is_raw=bool(item["is_raw"]),
                    resolved_preset=resolved_preset,
                    auto_enhance=bool(parsed.auto_enhance),
                    auto_lens_optics=bool(parsed.auto_lens_optics),
                    auto_horizon=bool(parsed.auto_horizon),
                    camera_make=str(cam_make) if cam_make else None,
                    camera_model=str(cam_model) if cam_model else None,
                    lens_model=lens_model,
                    focal_length_mm=focal_mm,
                    aperture_fnumber=aperture_f,
                    iso_val=int(iso_val) if iso_val is not None else None,
                )
                if preset_applied:
                    preset_applied_count += 1
                if auto_enhanced:
                    auto_enhanced_count += 1
                if optics_applied:
                    optics_applied_count += 1
                if horizon_deg is not None:
                    horizon_adjusted_count += 1

            # Optional high-ISO RAW AI Denoise job enqueue
            denoise_job_id: int | None = None
            if parsed.enqueue_ai_denoise and item["is_raw"]:
                iso_ok = (
                    (iso_val is not None and int(iso_val) >= int(parsed.min_denoise_iso))
                    or int(parsed.min_denoise_iso) <= 0
                )
                if iso_ok:
                    with db.write_tx() as wconn:
                        jid, _created = enqueue_job(
                            wconn,
                            lane="thumbs",
                            job_type="raw_ai_denoise",
                            dedupe_key=f"raw_ai_denoise:{asset_id}",
                            priority=60,
                            asset_id=int(asset_id),
                            payload={
                                "asset_id": int(asset_id),
                                "model_id": parsed.denoise_model_id,
                                "device": "auto",
                                "iso": int(iso_val) if iso_val is not None else None,
                                "source": "sd_import",
                            },
                        )
                    denoise_job_id = int(jid)
                    denoise_queued_count += 1

            dest_rel = dest_path.relative_to(target_root).as_posix()
            results_items.append(
                {
                    "source_rel_path": rel_src,
                    "dest_rel_path": dest_rel,
                    "target_rel_path": dest_rel,
                    "target_folder": rel_folder,
                    "asset_id": int(asset_id),
                    "status": "imported",
                    "bytes_copied": copied_sz,
                    "preset_applied": preset_applied,
                    "horizon_deg": horizon_deg,
                    "denoise_job_id": denoise_job_id,
                }
            )
        except Exception as exc:
            failed_count += 1
            err_msg = str(exc)
            errors.append({"rel_path": rel_src, "error": err_msg})
            results_items.append(
                {
                    "source_rel_path": rel_src,
                    "status": "failed",
                    "error": err_msg,
                }
            )

        _emit_import_journal_event(
            db,
            {
                "import_id": import_id,
                "phase": "copying",
                "source_dir": str(source_root),
                "target_library_id": int(parsed.target_library_id),
                "completed": idx,
                "total": total_to_copy,
                "imported_count": imported_count,
                "skipped_duplicate_count": skipped_duplicate_count,
                "failed_count": failed_count,
                "bytes_copied": bytes_copied,
                "total_bytes": total_bytes_planned,
                "current_file": item["filename"],
            },
            event_hub=event_hub,
        )

    _emit_import_journal_event(
        db,
        {
            "import_id": import_id,
            "phase": "completed",
            "source_dir": str(source_root),
            "target_library_id": int(parsed.target_library_id),
            "completed": total_to_copy,
            "total": total_to_copy,
            "imported_count": imported_count,
            "skipped_duplicate_count": skipped_duplicate_count,
            "failed_count": failed_count,
            "preset_applied_count": preset_applied_count,
            "horizon_adjusted_count": horizon_adjusted_count,
            "denoise_queued_count": denoise_queued_count,
            "bytes_copied": bytes_copied,
            "total_bytes": total_bytes_planned,
            "current_file": None,
        },
        event_hub=event_hub,
    )

    return {
        "import_id": import_id,
        "source_dir": str(source_root),
        "target_library_id": int(parsed.target_library_id),
        "imported_count": imported_count,
        "skipped_duplicate_count": skipped_duplicate_count,
        "failed_count": failed_count,
        "preset_applied_count": preset_applied_count,
        "auto_enhanced_count": auto_enhanced_count,
        "optics_applied_count": optics_applied_count,
        "horizon_adjusted_count": horizon_adjusted_count,
        "denoise_queued_count": denoise_queued_count,
        "bytes_copied": bytes_copied,
        "imported_asset_ids": imported_asset_ids,
        "items": results_items,
        "errors": errors,
    }


# ============================================================================
# 4. Browser Local Folder / Client SD Card Import (Check Dedup, Stream Upload, Finalize)
# ============================================================================


def check_local_duplicates(
    db: Database,
    items: Sequence[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Fast pre-upload duplicate check matching `(file_size, LOWER(filename))` against active catalog assets."""
    if not items:
        return {}
    unique_sizes = sorted({int(it["file_size"]) for it in items if int(it.get("file_size", 0)) > 0})
    if not unique_sizes:
        return {}

    size_name_hits: dict[tuple[int, str], tuple[int, str]] = {}
    with db.read_conn() as rconn:
        for start in range(0, len(unique_sizes), _SQLITE_IN_CHUNK):
            chunk = unique_sizes[start : start + _SQLITE_IN_CHUNK]
            ph = ",".join("?" for _ in chunk)
            rows = rconn.execute(
                f"""
                SELECT file_size, LOWER(filename) AS lname, MIN(id) AS asset_id, MIN(rel_path) AS rel_path
                FROM assets
                WHERE status = 'active'
                  AND file_size IN ({ph})
                GROUP BY file_size, LOWER(filename)
                """,
                chunk,
            ).fetchall()
            for row in rows:
                size_name_hits[(int(row["file_size"]), str(row["lname"]))] = (
                    int(row["asset_id"]),
                    str(row["rel_path"]),
                )

    matched: dict[str, dict[str, Any]] = {}
    for it in items:
        rel_path = str(it.get("rel_path") or it.get("filename") or "")
        fname = Path(str(it.get("filename") or rel_path)).name.lower()
        fsize = int(it.get("file_size") or 0)
        hit = size_name_hits.get((fsize, fname))
        if hit is not None:
            matched[rel_path] = {
                "existing_asset_id": hit[0],
                "existing_rel_path": hit[1],
            }
    return matched


def import_uploaded_card_file(
    db: Database,
    config: BootstrapConfig,
    *,
    tmp_upload_path: Path,
    original_filename: str,
    target_library_id: int,
    target_subfolder: str = "",
    folder_template: str = "{YYYY}/{YYYY}-{MM}-{DD} {Shoot}",
    shoot_name: str = "",
    normalize_filenames: bool = False,
    last_modified_ms: int | None = None,
    skip_duplicates: bool = True,
    enqueue_downstream: bool = True,
) -> dict[str, Any]:
    """Safely ingest a single browser-uploaded SD card / local folder file into the target library."""
    safe_orig_name = Path(original_filename.replace("\\", "/")).name.strip()
    if not safe_orig_name or safe_orig_name in (".", "..") or "\x00" in safe_orig_name:
        raise ValueError("Invalid uploaded filename")
    if is_ignored_file_name(safe_orig_name):
        raise ValueError(f"Ignored system file: {safe_orig_name}")

    ext = Path(safe_orig_name).suffix.lower().lstrip(".")
    classified = classify_extension(ext)
    if classified is None:
        raise ValueError(f"Unsupported media file extension: .{ext or '(none)'}")
    media_type, _mime_type, is_raw = classified

    with db.read_conn() as rconn:
        lib_row = rconn.execute(
            "SELECT id, name, root_path FROM libraries WHERE id = ?",
            (int(target_library_id),),
        ).fetchone()
        if lib_row is None:
            raise ValueError(f"Target library {target_library_id} not found")
    target_root = Path(str(lib_row["root_path"])).expanduser().resolve()
    if not target_root.is_dir():
        raise FileNotFoundError(f"Target library root directory does not exist: {target_root}")

    file_size = int(tmp_upload_path.stat().st_size)
    if file_size <= 0:
        raise ValueError(f"Uploaded file {safe_orig_name} is empty")

    qhash = compute_quick_hash_64(tmp_upload_path, file_size)
    if skip_duplicates:
        with db.read_conn() as rconn:
            dup_map = _lookup_existing_duplicates(rconn, [(file_size, qhash)])
        dup_hit = dup_map.get((file_size, qhash))
        if dup_hit is not None:
            return {
                "status": "skipped_duplicate",
                "asset_id": dup_hit[0],
                "existing_rel_path": dup_hit[1],
                "target_rel_path": dup_hit[1],
                "target_folder": str(Path(dup_hit[1]).parent).replace("\\", "/")
                if "/" in dup_hit[1]
                else "",
                "byte_size": file_size,
                "is_raw": is_raw,
                "iso": None,
                "media_type": media_type,
            }

    # Probe EXIF from uploaded temp file before placing into folder template
    dt_utc: datetime | None = None
    camera_make: str | None = None
    camera_model: str | None = None
    iso_val: int | None = None
    lens_model: str | None = None
    focal_mm: float | None = None
    aperture_f: float | None = None
    if media_type == "photo":
        dt_utc, camera_make, camera_model, iso_val = _fast_probe_exif_readonly(tmp_upload_path)
        lens_model, focal_mm, aperture_f = _probe_lens_exif_readonly(tmp_upload_path, is_raw=is_raw)

    if dt_utc is None:
        dt_utc = parse_timestamp_from_filename(safe_orig_name)
    if dt_utc is None and last_modified_ms is not None and last_modified_ms > 0:
        with contextlib.suppress(OSError, OverflowError, ValueError):
            dt_utc = datetime.fromtimestamp(float(last_modified_ms) / 1000.0, tz=UTC)
    if dt_utc is None:
        dt_utc = datetime.now(UTC)

    captured_iso = format_utc_iso(dt_utc)
    rel_folder = resolve_import_destination_folder(
        target_subfolder,
        folder_template,
        captured_dt=dt_utc,
        shoot_name=shoot_name,
    )
    dest_dir = (target_root / rel_folder).resolve() if rel_folder else target_root
    if dest_dir != target_root and not dest_dir.is_relative_to(target_root):
        raise ValueError("Expanded destination folder escapes target library root")

    desired_name = (
        build_normalized_filename(
            captured_at_utc=captured_iso,
            camera_model=camera_model,
            camera_make=camera_make,
            original_filename=safe_orig_name,
        )
        if normalize_filenames
        else safe_orig_name
    )
    dest_path = _allocate_dest_path(dest_dir, desired_name)
    if not dest_path.resolve().is_relative_to(target_root):
        raise ValueError("Destination file path escapes target library root")

    if last_modified_ms is not None and last_modified_ms > 0:
        with contextlib.suppress(OSError, ValueError):
            ts = float(last_modified_ms) / 1000.0
            os.utime(tmp_upload_path, (ts, ts))

    copied_sz = _atomic_copy_readonly_source(tmp_upload_path, dest_path)
    asset_id = ingest_single_path(
        db,
        int(target_library_id),
        dest_path,
        enqueue_downstream=enqueue_downstream,
    )
    if asset_id is None:
        raise RuntimeError(f"Catalog ingest declined imported file: {dest_path.name}")

    if iso_val is not None or camera_make or camera_model or lens_model or focal_mm or aperture_f:
        with db.write_tx() as wconn:
            wconn.execute(
                """
                INSERT INTO asset_metadata (
                    asset_id, camera_make, camera_model, lens_model,
                    focal_length_mm, aperture_fnumber, iso, raw_exif_json, extractor_version
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, '{}', 'sd_importer_v1')
                ON CONFLICT(asset_id) DO UPDATE SET
                    camera_make = COALESCE(asset_metadata.camera_make, excluded.camera_make),
                    camera_model = COALESCE(asset_metadata.camera_model, excluded.camera_model),
                    lens_model = COALESCE(asset_metadata.lens_model, excluded.lens_model),
                    focal_length_mm = COALESCE(asset_metadata.focal_length_mm, excluded.focal_length_mm),
                    aperture_fnumber = COALESCE(asset_metadata.aperture_fnumber, excluded.aperture_fnumber),
                    iso = COALESCE(asset_metadata.iso, excluded.iso)
                """,
                (
                    int(asset_id),
                    camera_make,
                    camera_model,
                    lens_model,
                    focal_mm,
                    aperture_f,
                    int(iso_val) if iso_val is not None else None,
                ),
            )

    dest_rel = dest_path.relative_to(target_root).as_posix()
    return {
        "status": "imported",
        "asset_id": int(asset_id),
        "existing_rel_path": None,
        "target_rel_path": dest_rel,
        "target_folder": rel_folder,
        "byte_size": copied_sz,
        "is_raw": is_raw,
        "iso": iso_val,
        "media_type": media_type,
    }


def finalize_imported_assets(
    db: Database,
    config: BootstrapConfig,
    *,
    asset_ids: Sequence[int],
    preset_id: int | None = None,
    preset_slug: str | None = None,
    apply_house_style: bool = False,
    auto_enhance: bool = False,
    auto_lens_optics: bool = False,
    auto_horizon: bool = False,
    enqueue_ai_denoise: bool = False,
    min_denoise_iso: int = 1600,
    denoise_model_id: str | None = None,
    event_hub: Any | None = None,
) -> dict[str, Any]:
    """Apply post-import Batch Develop (House Style, Smart Auto Enhance, Lens Optics, Horizon, Denoise)."""
    clean_ids = sorted({int(aid) for aid in asset_ids if int(aid) > 0})
    if not clean_ids:
        return {
            "preset_applied_count": 0,
            "auto_enhanced_count": 0,
            "optics_applied_count": 0,
            "horizon_adjusted_count": 0,
            "denoise_queued_count": 0,
            "processed_count": 0,
        }

    resolved_preset = _resolve_import_preset_with_taste_fallback(
        db,
        preset_id=preset_id,
        preset_slug=preset_slug,
        apply_house_style=apply_house_style,
    )
    with db.read_conn() as rconn:
        ph = ",".join("?" for _ in clean_ids)
        rows = rconn.execute(
            f"""
            SELECT a.id, a.rel_path, a.filename, a.media_type, l.root_path,
                   m.camera_make, m.camera_model, m.lens_model,
                   m.focal_length_mm, m.aperture_fnumber, m.iso
            FROM assets a
            JOIN libraries l ON l.id = a.library_id
            LEFT JOIN asset_metadata m ON m.asset_id = a.id
            WHERE a.id IN ({ph})
            """,
            clean_ids,
        ).fetchall()

    preset_applied_count = 0
    auto_enhanced_count = 0
    optics_applied_count = 0
    horizon_adjusted_count = 0
    denoise_queued_count = 0

    for row in rows:
        aid = int(row["id"])
        media_type = str(row["media_type"] or "")
        ext = Path(str(row["filename"] or "")).suffix.lower().lstrip(".")
        classified = classify_extension(ext)
        is_raw = bool(classified[2]) if classified else False
        iso_val = int(row["iso"]) if row["iso"] is not None else None
        abs_path = Path(str(row["root_path"])).expanduser().resolve() / str(row["rel_path"])

        if media_type == "photo":
            p_ok, ae_ok, op_ok, h_deg = _apply_import_develop_to_photo(
                db,
                config,
                asset_id=aid,
                file_path=abs_path,
                is_raw=is_raw,
                resolved_preset=resolved_preset,
                auto_enhance=bool(auto_enhance),
                auto_lens_optics=bool(auto_lens_optics),
                auto_horizon=bool(auto_horizon),
                camera_make=str(row["camera_make"]) if row["camera_make"] else None,
                camera_model=str(row["camera_model"]) if row["camera_model"] else None,
                lens_model=str(row["lens_model"]) if row["lens_model"] else None,
                focal_length_mm=float(row["focal_length_mm"]) if row["focal_length_mm"] is not None else None,
                aperture_fnumber=float(row["aperture_fnumber"]) if row["aperture_fnumber"] is not None else None,
                iso_val=iso_val,
            )
            if p_ok:
                preset_applied_count += 1
            if ae_ok:
                auto_enhanced_count += 1
            if op_ok:
                optics_applied_count += 1
            if h_deg is not None:
                horizon_adjusted_count += 1

        if enqueue_ai_denoise and is_raw:
            iso_ok = (iso_val is not None and iso_val >= int(min_denoise_iso)) or int(min_denoise_iso) <= 0
            if iso_ok:
                with db.write_tx() as wconn:
                    enqueue_job(
                        wconn,
                        lane="thumbs",
                        job_type="raw_ai_denoise",
                        dedupe_key=f"raw_ai_denoise:{aid}",
                        priority=60,
                        asset_id=aid,
                        payload={
                            "asset_id": aid,
                            "model_id": denoise_model_id,
                            "device": "auto",
                            "iso": iso_val,
                            "source": "sd_import_browser",
                        },
                    )
                denoise_queued_count += 1

    _emit_import_journal_event(
        db,
        {
            "phase": "completed",
            "source": "browser_sd_import",
            "imported_count": len(rows),
            "preset_applied_count": preset_applied_count,
            "auto_enhanced_count": auto_enhanced_count,
            "optics_applied_count": optics_applied_count,
            "horizon_adjusted_count": horizon_adjusted_count,
            "denoise_queued_count": denoise_queued_count,
        },
        event_hub=event_hub,
    )
    return {
        "preset_applied_count": preset_applied_count,
        "auto_enhanced_count": auto_enhanced_count,
        "optics_applied_count": optics_applied_count,
        "horizon_adjusted_count": horizon_adjusted_count,
        "denoise_queued_count": denoise_queued_count,
        "processed_count": len(rows),
    }
