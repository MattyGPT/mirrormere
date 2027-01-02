"""Multi-tier WebP proxy generator (pyvips SIMD + RAW preview fast-path + ffmpeg), perceptual hashes, and LRU eviction."""

from __future__ import annotations

import contextlib
import io
import logging
import os
import re
import shutil
import sqlite3
import struct
import subprocess
import threading
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import imagehash
import numpy as np
import pyvips
from PIL import Image, ImageFile, ImageOps, UnidentifiedImageError

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database, is_sqlite_lock_error
from mirrormere.db.queries.jobs import enqueue_job, record_journal_event
from mirrormere.db.queries.settings import get_setting
from mirrormere.worker.handlers.bursts_dedup import maybe_enqueue_burst_group

logger = logging.getLogger(__name__)


class PermanentDecodeError(RuntimeError):
    """Raised when a media file is permanently corrupt, empty, or lacks decodable image/video data."""

    def __init__(self, message: str, *, error_code: str = "DECODE_ERROR") -> None:
        super().__init__(message)
        self.error_code = error_code


_NO_VIDEO_STREAM_MARKERS = (
    "output file does not contain any stream",
    "does not contain any stream",
    "matches no streams",
    "invalid argument",
)
_FILE_OBJ_REPR_RE = re.compile(r"<_io\.[^>]+>")
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_JPEG_REPAIRABLE_MARKERS = frozenset({0xDB, 0xC0, 0xC2, 0xC4, 0xE0, 0xE1, 0xE2, 0xED, 0xFE})
_MAX_IN_MEMORY_FALLBACK_BYTES = 64 * 1024 * 1024
_MAX_FULL_NULL_SCAN_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class ProxyTierSpec:
    name: str
    max_edge: int
    quality: int


PROXY_TIERS: dict[str, ProxyTierSpec] = {
    "micro_320": ProxyTierSpec("micro_320", 320, 75),
    "grid_640": ProxyTierSpec("grid_640", 640, 80),
    "grid_1280": ProxyTierSpec("grid_1280", 1280, 82),
    "loupe_2560": ProxyTierSpec("loupe_2560", 2560, 88),
    "vlm_1024": ProxyTierSpec("vlm_1024", 1024, 85),
}

_EVICTION_TIER_PRIORITY: dict[str, int] = {
    "loupe_2560": 0,
    "vlm_1024": 1,
    "grid_1280": 2,
    "grid_640": 3,
    "micro_320": 4,
}

# Bound concurrent full RAW demosaics to cap peak worker RAM
_RAW_SEMAPHORE = threading.Semaphore(2)
_PILLOW_FALLBACK_LOCK = threading.Lock()
_GENERATION_LOCK_STRIPES = 256
_GENERATION_LOCKS: tuple[threading.Lock, ...] = tuple(
    threading.Lock() for _ in range(_GENERATION_LOCK_STRIPES)
)


def _get_generation_lock(asset_id: int, tier: str) -> threading.Lock:
    tier_hash = sum(ord(ch) for ch in tier)
    return _GENERATION_LOCKS[(int(asset_id) * 31 + tier_hash) % _GENERATION_LOCK_STRIPES]


def proxy_rel_path(asset_id: int, tier: str) -> str:
    """Return canonical relative path under CACHE_DIR/proxies/."""
    shard = f"{asset_id % 256:02x}"
    return f"{tier}/{shard}/{asset_id}.webp"


def base_proxy_rel_path(asset_id: int, tier: str) -> str:
    """Relative path for a strictly unedited, uncropped base proxy (used by WebGL2 Darkroom)."""
    return f"base/{proxy_rel_path(asset_id, tier)}"


def _hex_to_signed_i64(hex_str: str) -> int:
    val = int(hex_str, 16) & ((1 << 64) - 1)
    return val - (1 << 64) if val >= (1 << 63) else val


def compute_sharpness_score_from_bytes(image_bytes: bytes) -> float:
    """Compute bokeh-safe sharpness: 95th percentile of local 32x32 block Laplacian/Tenengrad score.

    Evaluates local 32x32 blocks (stride 16) so tack-sharp shallow-DOF f/1.4 portraits with
    80%+ creamy bokeh retain a high sharpness score while genuinely out-of-focus photos stay low.
    """
    with Image.open(io.BytesIO(image_bytes)) as pil_img:
        gray = pil_img.convert("L")
        if max(gray.width, gray.height) > 256:
            gray.thumbnail((256, 256))
        arr = np.asarray(gray, dtype=np.float32)

    if arr.shape[0] < 3 or arr.shape[1] < 3:
        return 0.0

    lap = (
        -4.0 * arr[1:-1, 1:-1]
        + arr[:-2, 1:-1]
        + arr[2:, 1:-1]
        + arr[1:-1, :-2]
        + arr[1:-1, 2:]
    )
    gx = (arr[1:-1, 2:] - arr[1:-1, :-2]) * np.float32(0.5)
    gy = (arr[2:, 1:-1] - arr[:-2, 1:-1]) * np.float32(0.5)
    tenengrad = (gx * gx + gy * gy) * np.float32(0.25)

    lh, lw = lap.shape
    block = 32
    if lh < block or lw < block:
        return round(float(max(np.var(lap), np.mean(tenengrad))), 4)

    stride = 16
    y_starts = list(range(0, lh - block + 1, stride))
    if y_starts[-1] != lh - block:
        y_starts.append(lh - block)
    x_starts = list(range(0, lw - block + 1, stride))
    if x_starts[-1] != lw - block:
        x_starts.append(lw - block)

    block_scores: list[float] = []
    for y in y_starts:
        y_end = y + block
        for x in x_starts:
            x_end = x + block
            lap_v = float(np.var(lap[y:y_end, x:x_end]))
            ten_v = float(np.mean(tenengrad[y:y_end, x:x_end]))
            block_scores.append(max(lap_v, ten_v))

    return round(float(np.percentile(block_scores, 95)), 4)


def compute_luma_hist_16_from_bytes(image_bytes: bytes) -> bytes | None:
    """Compute a compact 16-byte quantized uint8[16] 16-bin luminance distribution (<0.5 ms)."""
    with Image.open(io.BytesIO(image_bytes)) as pil_img:
        gray = pil_img.convert("L")
        if max(gray.width, gray.height) > 64:
            gray.thumbnail((64, 64), Image.Resampling.BILINEAR)
        arr = np.asarray(gray, dtype=np.uint8)
    if arr.size == 0:
        return None
    hist, _ = np.histogram(arr, bins=16, range=(0, 256))
    hist_f = hist.astype(np.float32)
    total = float(hist_f.sum())
    if total <= 0.0:
        return None
    quantized = np.clip(np.rint((hist_f / np.float32(total)) * np.float32(255.0)), 0, 255).astype(
        np.uint8
    )
    if int(quantized.sum()) == 0:
        quantized[int(np.argmax(hist_f))] = 255
    return quantized.tobytes()


def compute_pixel_quality_from_bytes(
    image_bytes: bytes,
    *,
    sharpness_score: float | None = None,
) -> dict[str, Any]:
    """Compute fast 160x160 grayscale luma/clipping/contrast stats and deterministic quality flag."""
    with Image.open(io.BytesIO(image_bytes)) as pil_img:
        gray = pil_img.convert("L").resize((160, 160), Image.Resampling.BILINEAR)
        arr = np.asarray(gray, dtype=np.uint8)

    if arr.size == 0:
        return {
            "luma_mean": None,
            "luma_contrast": None,
            "luma_clipped": None,
            "quality_issue": None,
        }

    mean = float(np.mean(arr))
    contrast = float(np.std(arr))
    clipped = float(np.mean((arr < 5) | (arr > 250)))
    blacks_frac = float(np.mean(arr < 19))
    whites_frac = float(np.mean(arr > 240))
    luma_range = int(arr.max()) - int(arr.min())

    # Deterministic review hints (matches LVLY thresholds; Laplacian var < 8.0 ~= RMS < 2.8)
    quality_issue: str | None = None
    if blacks_frac > 0.90 or mean < 23.0:
        quality_issue = "too_dark"
    elif whites_frac > 0.90 or mean > 237.0:
        quality_issue = "too_bright"
    elif sharpness_score is not None and sharpness_score < 8.0:
        quality_issue = "blurry"
    elif luma_range < 33:
        quality_issue = "low_contrast"

    return {
        "luma_mean": round(mean / 255.0, 4),
        "luma_contrast": round(contrast / 255.0, 4),
        "luma_clipped": round(clipped, 4),
        "quality_issue": quality_issue,
    }


def compute_perceptual_hashes_from_bytes(image_bytes: bytes) -> tuple[int, int]:
    """Compute signed 64-bit (dhash_64, phash_64) in memory from encoded proxy bytes."""
    with Image.open(io.BytesIO(image_bytes)) as pil_img:
        rgb = pil_img.convert("RGB")
        dhash_val = _hex_to_signed_i64(str(imagehash.dhash(rgb)))
        phash_val = _hex_to_signed_i64(str(imagehash.phash(rgb)))
    return dhash_val, phash_val


def compute_perceptual_hashes_from_vips(image: pyvips.Image) -> tuple[int, int]:
    """Compute signed 64-bit (dhash_64, phash_64) in memory from a pyvips image."""
    thumb = image
    if max(image.width, image.height) > 64:
        scale = 64.0 / float(max(image.width, image.height))
        thumb = image.resize(scale)
    png_bytes = thumb.write_to_buffer(".png")
    return compute_perceptual_hashes_from_bytes(png_bytes)


def _normalize_srgb(image: pyvips.Image) -> pyvips.Image:
    """Convert embedded ICC profiles to sRGB via lcms2 and ensure 8-bit sRGB bands."""
    img = image
    try:
        if img.get_typeof("icc-profile-data") != 0:
            img = img.icc_transform("srgb", embedded=True)
        elif img.interpretation not in ("srgb", "b-w"):
            img = img.colourspace("srgb")
    except Exception as exc:
        logger.debug("ICC/colourspace conversion skipped, falling back to srgb: %s", exc)
        try:
            if img.interpretation != "srgb":
                img = img.colourspace("srgb")
        except Exception:
            pass

    if img.format != "uchar":
        with contextlib.suppress(Exception):
            img = img.cast("uchar")
    return img


def _format_byte_size(num_bytes: int) -> str:
    """Format byte counts cleanly for human-readable error diagnostics."""
    if num_bytes == 0:
        return "0 bytes"
    if num_bytes < 1024:
        return f"{num_bytes} bytes"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.1f} MB"


def _read_file_head_ro(src_path: Path, max_bytes: int = 65_536) -> tuple[int, bytes]:
    """Read file size and leading bytes strictly via O_RDONLY."""
    fd = os.open(src_path, os.O_RDONLY)
    try:
        st = os.fstat(fd)
        with os.fdopen(fd, "rb", closefd=False) as fh:
            head = fh.read(max_bytes)
        return int(st.st_size), head
    finally:
        os.close(fd)


def _read_all_bytes_ro(src_path: Path, max_bytes: int = _MAX_IN_MEMORY_FALLBACK_BYTES) -> bytes | None:
    """Read full file strictly O_RDONLY if within max_bytes, else return None."""
    fd = os.open(src_path, os.O_RDONLY)
    try:
        st = os.fstat(fd)
        if st.st_size <= 0 or st.st_size > max_bytes:
            return None
        with os.fdopen(fd, "rb", closefd=False) as fh:
            return fh.read(max_bytes)
    finally:
        os.close(fd)


def _is_entirely_null_file(src_path: Path, file_size: int) -> bool:
    """Return True if every byte in src_path is 0x00 (strictly O_RDONLY, bounded size)."""
    if file_size <= 0 or file_size > _MAX_FULL_NULL_SCAN_BYTES:
        return False
    fd = os.open(src_path, os.O_RDONLY)
    try:
        with os.fdopen(fd, "rb", closefd=False) as fh:
            while True:
                chunk = fh.read(65_536)
                if not chunk:
                    return True
                if any(chunk):
                    return False
    finally:
        os.close(fd)


def _looks_like_text_or_html(head: bytes) -> bool:
    """Return True if leading bytes look like HTML, XML, or plain ASCII text rather than an image."""
    sample = head[:512].lstrip()
    if not sample:
        return False
    lower = sample[:32].lower()
    if lower.startswith((b"<!doctype", b"<html", b"<?xml", b"<head", b"<body", b"<script", b"{")) and not lower.startswith(b"<svg"):
        return True
    # Check if sample is purely printable ASCII/whitespace (>= 32 bytes)
    if len(sample) >= 32:
        printable = sum(1 for b in sample if b in (9, 10, 13) or 32 <= b <= 126)
        if printable == len(sample):
            return True
    return False


def _sanitize_error_detail(detail: str | None, src_path: Path) -> str:
    """Strip internal Python file-handle reprs and full host paths from error snippets."""
    if not detail:
        return ""
    cleaned = _FILE_OBJ_REPR_RE.sub(src_path.name, detail)
    cleaned = cleaned.replace(str(src_path), src_path.name)
    first_line = " ".join(cleaned.splitlines()[:2]).strip()
    return first_line[:240]


def _describe_unreadable_file(src_path: Path, detail: str | None = None) -> str:
    """Build a clear, human-readable diagnostic explaining why a file cannot be decoded."""
    try:
        size, head = _read_file_head_ro(src_path, max_bytes=4096)
    except OSError as exc:
        return f"Cannot read media file {src_path.name}: {exc}"

    size_label = _format_byte_size(size)
    if size == 0:
        return f"Empty image file (0 bytes): {src_path.name}"

    lead = head[: min(len(head), 64)]
    if lead and not any(lead):
        if _is_entirely_null_file(src_path, size):
            return f"Corrupt image file (all null bytes, {size_label}): {src_path.name}"
        return f"Corrupt image file (null-filled header, {size_label}): {src_path.name}"

    if _looks_like_text_or_html(head):
        return f"Not a valid image (text/HTML content, {size_label}): {src_path.name}"

    header_hex = head[:8].hex()
    cleaned = _sanitize_error_detail(detail, src_path)
    if cleaned and "cannot identify image file" not in cleaned.lower():
        return f"Unreadable image file ({size_label}, header {header_hex}): {src_path.name} — {cleaned}"
    return f"Unreadable or unsupported image file ({size_label}, header {header_hex}): {src_path.name}"


def _decode_cgbi_png_to_png_bytes(raw: bytes) -> bytes | None:
    """Un-crush an Apple CgBI PNG (raw deflate + premultiplied BGRA) into standard RGBA PNG bytes."""
    if not raw.startswith(_PNG_SIGNATURE):
        return None

    pos = 8
    is_cgbi = False
    ihdr: bytes | None = None
    idat_parts: list[bytes] = []

    while pos + 12 <= len(raw):
        length = struct.unpack(">I", raw[pos : pos + 4])[0]
        ctype = raw[pos + 4 : pos + 8]
        data_end = pos + 8 + length
        if data_end + 4 > len(raw):
            break
        cdata = raw[pos + 8 : data_end]
        pos = data_end + 4
        if ctype == b"CgBI":
            is_cgbi = True
        elif ctype == b"IHDR":
            ihdr = cdata
        elif ctype == b"IDAT":
            idat_parts.append(cdata)
        elif ctype == b"IEND":
            break

    if not is_cgbi or ihdr is None or not idat_parts:
        return None

    try:
        raw_inflated = zlib.decompress(b"".join(idat_parts), -15)
        recompressed = zlib.compress(raw_inflated)
        rebuilt = bytearray(_PNG_SIGNATURE)
        for ctype, cdata in ((b"IHDR", ihdr), (b"IDAT", recompressed), (b"IEND", b"")):
            crc = zlib.crc32(ctype + cdata) & 0xFFFFFFFF
            rebuilt += struct.pack(">I", len(cdata)) + ctype + cdata + struct.pack(">I", crc)

        with Image.open(io.BytesIO(bytes(rebuilt))) as pil_img:
            rgba = pil_img.convert("RGBA")
            arr = np.asarray(rgba, dtype=np.uint8).copy()
            # Swap BGRA -> RGBA
            arr[:, :, [0, 2]] = arr[:, :, [2, 0]]
            # Un-premultiply RGB where 0 < alpha < 255
            alpha = arr[:, :, 3]
            partial = (alpha > 0) & (alpha < 255)
            if np.any(partial):
                a_f = alpha[partial].astype(np.float32)[:, None]
                rgb_f = arr[partial, :3].astype(np.float32) * (255.0 / a_f)
                arr[partial, :3] = np.clip(np.round(rgb_f), 0, 255).astype(np.uint8)
            fixed = Image.fromarray(arr, mode="RGBA")
            out = io.BytesIO()
            fixed.save(out, format="PNG")
            return out.getvalue()
    except Exception as exc:
        logger.debug("CgBI PNG decode failed: %s", exc)
        return None


def _try_repair_jpeg_markers(raw: bytes) -> bytes | None:
    """Repair a single corrupted non-0xFF marker prefix byte at a verified JPEG segment boundary."""
    if len(raw) < 16 or raw[:2] != b"\xff\xd8":
        return None

    pos = 2
    repaired = False
    buf: bytearray | None = None
    data = raw
    max_segments = 128

    for _ in range(max_segments):
        if pos + 4 > len(data):
            break
        if data[pos] == 0xFF:
            # Skip fill 0xFF bytes
            while pos < len(data) and data[pos] == 0xFF:
                pos += 1
            if pos >= len(data):
                break
            marker = data[pos]
            pos += 1
            if marker in (0xDA, 0xD9):  # SOS or EOI
                break
            if marker in (0x01,) or 0xD0 <= marker <= 0xD8:  # standalone markers
                continue
            if pos + 2 > len(data):
                break
            seg_len = int.from_bytes(data[pos : pos + 2], "big")
            if seg_len < 2 or pos + seg_len > len(data):
                break
            pos += seg_len
        else:
            # Segment boundary byte is not 0xFF; check if next byte is a known JPEG marker
            # whose declared segment length lands cleanly on the next 0xFF marker.
            candidate_marker = data[pos + 1]
            if candidate_marker not in _JPEG_REPAIRABLE_MARKERS:
                break
            seg_len = int.from_bytes(data[pos + 2 : pos + 4], "big")
            next_pos = pos + 2 + seg_len
            if seg_len < 2 or next_pos >= len(data) or data[next_pos] != 0xFF:
                break
            if buf is None:
                buf = bytearray(raw)
            buf[pos] = 0xFF
            data = buf
            repaired = True
            pos = next_pos

    return bytes(buf) if repaired and buf is not None else None


def _extract_embedded_jpeg_preview(
    src_path: Path,
    *,
    include_thumbnail: bool = False,
) -> bytes | None:
    """Extract embedded JPEG preview (or EXIF thumbnail) via exiftool -b (strictly read-only)."""
    exiftool = shutil.which("exiftool")
    if not exiftool:
        return None
    tags = (
        ("-PreviewImage", "-JpgFromRaw", "-OtherImage", "-ThumbnailImage")
        if include_thumbnail
        else ("-PreviewImage", "-JpgFromRaw", "-OtherImage")
    )
    min_bytes = 512 if include_thumbnail else 2048
    for tag in tags:
        try:
            proc = subprocess.run(
                [exiftool, "-b", tag, str(src_path)],
                capture_output=True,
                timeout=10.0,
                check=False,
            )
            if proc.returncode == 0 and len(proc.stdout) >= min_bytes and proc.stdout[:2] == b"\xff\xd8":
                return proc.stdout
        except (OSError, subprocess.SubprocessError):
            continue
    return None


def _read_raw_exif_orientation(src_path: Path) -> int:
    """Read outer RAW EXIF Orientation (1..8) strictly read-only so embedded landscape previews rotate cleanly."""
    exiftool = shutil.which("exiftool")
    if exiftool:
        with contextlib.suppress(OSError, subprocess.SubprocessError, ValueError):
            proc = subprocess.run(
                [exiftool, "-s3", "-n", "-IFD0:Orientation", "-Orientation", str(src_path)],
                capture_output=True,
                text=True,
                timeout=5.0,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                for line in proc.stdout.strip().splitlines():
                    val = int(line.strip())
                    if 1 <= val <= 8:
                        return val
    with contextlib.suppress(Exception):
        import rawpy  # type: ignore[import-not-found]

        with rawpy.imread(str(src_path)) as raw:
            flip = int(getattr(getattr(raw, "sizes", None), "flip", 0) or 0)
            # LibRaw flip: 0->1, 3->3 (180), 5->8 (90 CCW), 6->6 (90 CW)
            return {0: 1, 3: 3, 5: 8, 6: 6}.get(flip, 1)
    return 1


def _apply_exif_orientation_vips(img: pyvips.Image, orientation: int) -> pyvips.Image:
    """Apply standard EXIF Orientation (1..8) transform to an unrotated pyvips image."""
    if orientation == 2:
        return img.fliphor()
    if orientation == 3:
        return img.rot180()
    if orientation == 4:
        return img.flipver()
    if orientation == 5:
        return img.rot90().fliphor()
    if orientation == 6:
        return img.rot90()
    if orientation == 7:
        return img.rot270().fliphor()
    if orientation == 8:
        return img.rot270()
    return img


def _extract_embedded_raw_preview(src_path: Path) -> bytes | None:
    """Fast-path: extract embedded JPEG preview from RAW via exiftool -b (read-only)."""
    return _extract_embedded_jpeg_preview(src_path, include_thumbnail=False)


def _is_no_video_stream_stderr(stderr_text: str) -> bool:
    low = stderr_text.lower()
    return any(marker in low for marker in _NO_VIDEO_STREAM_MARKERS)


def _extract_video_poster_bytes(src_path: Path, duration_ms: int | None) -> bytes:
    """Extract a single JPEG poster frame from a video using ffmpeg (strictly read-only)."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg not found in PATH; cannot generate video poster proxy")

    seek_sec = 0.0
    if duration_ms is not None and duration_ms > 500:
        seek_sec = min(1.0, (duration_ms / 1000.0) * 0.1)

    attempts = [seek_sec, 0.0] if seek_sec > 0.0 else [0.0]
    last_err = ""
    for ts in attempts:
        cmd = [
            ffmpeg,
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{ts:.3f}",
            "-i",
            str(src_path),
            "-frames:v",
            "1",
            "-f",
            "image2pipe",
            "-vcodec",
            "mjpeg",
            "-",
        ]
        proc = subprocess.run(cmd, capture_output=True, timeout=30.0, check=False)
        if proc.returncode == 0 and len(proc.stdout) > 64:
            return proc.stdout
        last_err = proc.stderr.decode("utf-8", errors="replace").strip()

    if _is_no_video_stream_stderr(last_err):
        try:
            size = src_path.stat().st_size
        except OSError:
            size = 0
        raise PermanentDecodeError(
            f"Video file contains no decodable video stream ({_format_byte_size(size)}): {src_path.name}"
        )

    cleaned = _sanitize_error_detail(last_err, src_path)
    raise RuntimeError(f"ffmpeg failed to extract poster frame from {src_path.name}: {cleaned}")


def _try_ffmpeg_image_fallback(src_path: Path) -> bytes | None:
    """Try decoding a misnamed video/HEIC/exotic file via ffmpeg single-frame extraction."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    cmd = [
        ffmpeg,
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(src_path),
        "-frames:v",
        "1",
        "-f",
        "image2pipe",
        "-vcodec",
        "mjpeg",
        "-",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=20.0, check=False)
        if proc.returncode == 0 and len(proc.stdout) > 64:
            return proc.stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return None


def _pillow_decode_to_png_bytes(
    src_path: Path,
    *,
    max_edge: int,
    allow_truncated: bool,
) -> tuple[bytes, bool]:
    """Decode image via Pillow strictly O_RDONLY and return (png_bytes, is_all_black)."""
    fd = os.open(src_path, os.O_RDONLY)
    try:
        with _PILLOW_FALLBACK_LOCK:
            prev_max_pixels = Image.MAX_IMAGE_PIXELS
            prev_truncated = ImageFile.LOAD_TRUNCATED_IMAGES
            Image.MAX_IMAGE_PIXELS = max(prev_max_pixels or 0, 250_000_000)
            ImageFile.LOAD_TRUNCATED_IMAGES = allow_truncated
            try:
                with os.fdopen(fd, "rb", closefd=False) as fh, Image.open(fh) as pil_img:
                    pil_img.load()
                    pil_oriented = ImageOps.exif_transpose(pil_img)
                    pil_rgb = pil_oriented.convert("RGB")
                    if max(pil_rgb.width, pil_rgb.height) > max_edge:
                        pil_rgb.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
                    extrema = pil_rgb.getextrema()
                    is_all_black = all(lo == 0 and hi == 0 for lo, hi in extrema)
                    buf = io.BytesIO()
                    pil_rgb.save(buf, format="PNG")
                    return buf.getvalue(), is_all_black
            finally:
                Image.MAX_IMAGE_PIXELS = prev_max_pixels
                ImageFile.LOAD_TRUNCATED_IMAGES = prev_truncated
    finally:
        os.close(fd)


def _vips_thumbnail_buffer_materialized(
    image_bytes: bytes,
    max_edge: int,
    *,
    fail_on: str | None = None,
) -> pyvips.Image:
    """Decode encoded image bytes to an eagerly materialized sRGB pyvips thumbnail."""
    kwargs: dict[str, Any] = {"size": pyvips.enums.Size.DOWN, "linear": False}
    if fail_on is not None:
        kwargs["fail_on"] = fail_on
    img = pyvips.Image.thumbnail_buffer(image_bytes, max_edge, **kwargs)
    return _normalize_srgb(img).copy_memory()


def _decode_photo_fallback_to_vips(
    src_path: Path,
    *,
    max_edge: int,
    initial_error: Exception | None = None,
) -> pyvips.Image:
    """Multi-stage read-only recovery chain for non-standard or damaged photo files."""
    last_detail = str(initial_error) if initial_error is not None else None

    # 0. Fast rejection of empty, null-header corrupt, or HTML/text files before running heavy fallbacks
    try:
        size, head = _read_file_head_ro(src_path, max_bytes=4096)
    except OSError as exc:
        raise PermanentDecodeError(f"Cannot read media file {src_path.name}: {exc}") from exc

    lead = head[: min(len(head), 64)]
    if size == 0 or (lead and not any(lead)) or _looks_like_text_or_html(head):
        raise PermanentDecodeError(_describe_unreadable_file(src_path, last_detail))

    # 1. Permissive libvips retry (recovers mildly truncated / extraneous-byte JPEGs fast in SIMD)
    try:
        img = pyvips.Image.thumbnail(
            str(src_path),
            max_edge,
            size=pyvips.enums.Size.DOWN,
            linear=False,
            fail_on="none",
        )
        return _normalize_srgb(img).copy_memory()
    except pyvips.Error as exc:
        last_detail = str(exc)

    # 2. Apple CgBI ("crushed" iPhone) PNG un-crushing
    if head.startswith(_PNG_SIGNATURE) and b"CgBI" in head[:64]:
        raw = _read_all_bytes_ro(src_path)
        if raw is not None:
            fixed_png = _decode_cgbi_png_to_png_bytes(raw)
            if fixed_png is not None:
                try:
                    return _vips_thumbnail_buffer_materialized(fixed_png, max_edge)
                except pyvips.Error as exc:
                    last_detail = str(exc)

    # 3. In-memory JPEG segment-boundary marker repair (e.g. single zeroed 0xFF before DQT/SOF)
    if head[:2] == b"\xff\xd8":
        raw = _read_all_bytes_ro(src_path)
        if raw is not None:
            repaired = _try_repair_jpeg_markers(raw)
            if repaired is not None:
                try:
                    return _vips_thumbnail_buffer_materialized(repaired, max_edge, fail_on="none")
                except pyvips.Error as exc:
                    last_detail = str(exc)

    # 4. Pillow strict decode (handles exotic formats/ICC/headers supported by Pillow)
    try:
        png_bytes, _ = _pillow_decode_to_png_bytes(src_path, max_edge=max_edge, allow_truncated=False)
        return _vips_thumbnail_buffer_materialized(png_bytes, max_edge)
    except (OSError, UnidentifiedImageError, ValueError, pyvips.Error) as exc:
        last_detail = str(exc)

    # 5. Pillow truncated-image decode (recovers truncated JPEGs/PNGs)
    truncated_candidate: bytes | None = None
    truncated_is_black = False
    try:
        truncated_candidate, truncated_is_black = _pillow_decode_to_png_bytes(
            src_path, max_edge=max_edge, allow_truncated=True
        )
        if not truncated_is_black:
            return _vips_thumbnail_buffer_materialized(truncated_candidate, max_edge)
    except (OSError, UnidentifiedImageError, ValueError, pyvips.Error) as exc:
        last_detail = str(exc)

    # 6. Embedded EXIF preview / thumbnail fallback (e.g. corrupt JPEG body with intact EXIF thumbnail)
    embedded = _extract_embedded_jpeg_preview(src_path, include_thumbnail=True)
    if embedded is not None:
        try:
            return _vips_thumbnail_buffer_materialized(embedded, max_edge, fail_on="none")
        except pyvips.Error as exc:
            last_detail = str(exc)

    # If Pillow truncated decode succeeded (even if dark) and no embedded thumbnail existed, use it
    if truncated_candidate is not None and not (head[:2] == b"\xff\xd8" and truncated_is_black):
        try:
            return _vips_thumbnail_buffer_materialized(truncated_candidate, max_edge)
        except pyvips.Error as exc:
            last_detail = str(exc)

    # 7. ffmpeg single-frame fallback (handles misnamed video/HEIC/AVIF/exotic formats)
    ff_bytes = _try_ffmpeg_image_fallback(src_path)
    if ff_bytes is not None:
        try:
            return _vips_thumbnail_buffer_materialized(ff_bytes, max_edge, fail_on="none")
        except pyvips.Error as exc:
            last_detail = str(exc)

    raise PermanentDecodeError(_describe_unreadable_file(src_path, last_detail))


def _decode_to_vips_thumbnail(
    src_path: Path,
    *,
    max_edge: int,
    media_type: str,
    is_raw: bool,
    tier: str,
    duration_ms: int | None,
) -> pyvips.Image:
    """Decode an image, RAW, or video into a properly oriented sRGB pyvips thumbnail."""
    if media_type in ("video", "live_photo_motion"):
        poster_bytes = _extract_video_poster_bytes(src_path, duration_ms)
        img = pyvips.Image.thumbnail_buffer(
            poster_bytes,
            max_edge,
            size=pyvips.enums.Size.DOWN,
            linear=False,
        )
        return _normalize_srgb(img)

    if is_raw:
        # Use embedded camera JPEG preview fast-path for non-loupe tiers
        if tier != "loupe_2560":
            preview_bytes = _extract_embedded_raw_preview(src_path)
            if preview_bytes:
                try:
                    # Check whether the embedded JPEG itself carried an EXIF Orientation tag.
                    # Sony/Canon/Nikon embedded previews are often stored unrotated landscape
                    # with no orientation tag, relying on the outer RAW's IFD0:Orientation.
                    embedded_orient = 1
                    with contextlib.suppress(Exception):
                        probe = pyvips.Image.new_from_buffer(preview_bytes, "")
                        if probe.get_typeof("orientation") != 0:
                            embedded_orient = int(probe.get("orientation") or 1)
                    img = pyvips.Image.thumbnail_buffer(
                        preview_bytes,
                        max_edge,
                        size=pyvips.enums.Size.DOWN,
                        linear=False,
                    )
                    if embedded_orient <= 1:
                        outer_orient = _read_raw_exif_orientation(src_path)
                        if outer_orient in (2, 3, 4, 5, 6, 7, 8):
                            img = _apply_exif_orientation_vips(img, outer_orient)
                    if max(img.width, img.height) >= min(max_edge, 256):
                        return _normalize_srgb(img)
                except Exception as exc:
                    logger.debug("Embedded RAW preview decode failed for %s: %s", src_path, exc)

        # Full libraw_r demosaic fallback via pyvips under RAM-bounded semaphore
        with _RAW_SEMAPHORE:
            try:
                img = pyvips.Image.thumbnail(
                    str(src_path),
                    max_edge,
                    size=pyvips.enums.Size.DOWN,
                    linear=False,
                )
                return _normalize_srgb(img)
            except pyvips.Error as exc:
                return _decode_photo_fallback_to_vips(
                    src_path,
                    max_edge=max_edge,
                    initial_error=exc,
                )

    # Standard photo / animated GIF (first frame): pyvips.Image.thumbnail auto-rotates & shrink-on-loads
    try:
        img = pyvips.Image.thumbnail(
            str(src_path),
            max_edge,
            size=pyvips.enums.Size.DOWN,
            linear=False,
        )
        return _normalize_srgb(img)
    except pyvips.Error as exc:
        return _decode_photo_fallback_to_vips(
            src_path,
            max_edge=max_edge,
            initial_error=exc,
        )


def _write_webp_atomic(
    image: pyvips.Image, target_path: Path, quality: int
) -> tuple[int, int, int, bytes]:
    """Encode stripped WebP in a single sequential libvips pass and atomically os.replace()."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    webp_bytes: bytes = image.write_to_buffer(".webp", Q=quality, strip=True)
    tmp_name = f".tmp.{target_path.stem}.{os.getpid()}.{threading.get_ident()}.webp"
    tmp_path = target_path.parent / tmp_name
    try:
        with open(tmp_path, "wb") as fh:
            fh.write(webp_bytes)
        os.replace(tmp_path, target_path)
        return int(image.width), int(image.height), len(webp_bytes), webp_bytes
    except Exception:
        if tmp_path.exists():
            with contextlib.suppress(OSError):
                tmp_path.unlink()
        raise


def _load_asset_info(db: Database, asset_id: int) -> dict[str, Any]:
    with db.read_conn() as rconn:
        row = rconn.execute(
            """
            SELECT
                a.id, a.library_id, a.rel_path, a.media_type, a.is_raw, a.mtime_ns,
                a.duration_ms, a.dhash_64, a.phash_64, a.sharpness_score, a.width, a.height,
                a.luma_hist_16, a.edit_proxy_rev,
                l.root_path
            FROM assets a
            JOIN libraries l ON l.id = a.library_id
            WHERE a.id = ?
            """,
            (asset_id,),
        ).fetchone()
    if row is None:
        raise ValueError(f"Asset {asset_id} not found")
    return dict(row)


def _best_effort_touch_proxy(db: Database, asset_id: int, tier: str) -> None:
    """Update LRU last_accessed_at without failing proxy serving on transient SQLite lock."""
    try:
        with db.write_tx() as wconn:
            wconn.execute(
                """
                UPDATE asset_proxies
                SET last_accessed_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE asset_id = ? AND tier = ?
                """,
                (asset_id, tier),
            )
    except sqlite3.OperationalError as exc:
        if is_sqlite_lock_error(exc):
            logger.warning(
                "Deferred last_accessed_at update for asset %d (%s) due to SQLite lock: %s",
                asset_id,
                tier,
                exc,
            )
            return
        raise


def _raw_proxy_orientation_mismatched(
    *,
    is_raw: bool,
    edit_proxy_rev: int,
    asset_w: int | None,
    asset_h: int | None,
    proxy_w: int | None,
    proxy_h: int | None,
) -> bool:
    """Return True when an unedited RAW proxy was generated sideways relative to outer EXIF orientation."""
    if not is_raw or int(edit_proxy_rev or 0) > 0:
        return False
    if not asset_w or not asset_h or not proxy_w or not proxy_h:
        return False
    if asset_w == asset_h or proxy_w == proxy_h:
        return False
    return (asset_w < asset_h and proxy_w > proxy_h) or (asset_w > asset_h and proxy_w < proxy_h)


def ensure_proxy(
    db: Database,
    config: BootstrapConfig,
    asset_id: int,
    tier: str,
    *,
    touch_lru: bool = True,
) -> Path:
    """Return an existing valid proxy Path immediately, or generate it synchronously on demand.

    Exported for both API `ui_urgent` requests (`GET /media/proxy/{asset_id}/{tier}`)
    and worker handlers (`vlm_local`, `thumb_gen`).
    """
    spec = PROXY_TIERS.get(tier)
    if spec is None:
        raise ValueError(f"Unsupported proxy tier: {tier!r}. Expected one of {sorted(PROXY_TIERS)}")

    asset = _load_asset_info(db, asset_id)
    source_mtime_ns = int(asset["mtime_ns"])
    is_raw = bool(asset["is_raw"])
    edit_proxy_rev = int(asset.get("edit_proxy_rev") or 0)

    # Fast-path check for existing valid cached proxy
    with db.read_conn() as rconn:
        existing = rconn.execute(
            """
            SELECT rel_path, source_mtime_ns, width, height
            FROM asset_proxies
            WHERE asset_id = ? AND tier = ?
            """,
            (asset_id, tier),
        ).fetchone()

    repaired_orientation = False
    if existing is not None and int(existing["source_mtime_ns"]) == source_mtime_ns:
        orient_bad = _raw_proxy_orientation_mismatched(
            is_raw=is_raw,
            edit_proxy_rev=edit_proxy_rev,
            asset_w=asset.get("width"),
            asset_h=asset.get("height"),
            proxy_w=existing["width"],
            proxy_h=existing["height"],
        )
        if orient_bad:
            repaired_orientation = True
        else:
            cached_path = config.proxies_dir / str(existing["rel_path"])
            if cached_path.is_file() and cached_path.stat().st_size > 0:
                if touch_lru:
                    _best_effort_touch_proxy(db, asset_id, tier)
                return cached_path

    # On-disk fast-path for extended tiers (e.g. grid_1280 on schemas whose asset_proxies CHECK
    # only lists the original 4 tiers)
    if existing is None and tier == "grid_1280":
        disk_path = config.proxies_dir / proxy_rel_path(asset_id, tier)
        if disk_path.is_file():
            st = disk_path.stat()
            if st.st_size > 0 and st.st_mtime_ns >= source_mtime_ns:
                return disk_path

    # Serialize concurrent on-demand requests for the exact same (asset_id, tier)
    lock = _get_generation_lock(asset_id, tier)
    with lock:
        # Re-check after acquiring lock
        with db.read_conn() as rconn:
            existing = rconn.execute(
                """
                SELECT rel_path, source_mtime_ns, width, height
                FROM asset_proxies
                WHERE asset_id = ? AND tier = ?
                """,
                (asset_id, tier),
            ).fetchone()
        if existing is not None and int(existing["source_mtime_ns"]) == source_mtime_ns:
            orient_bad = _raw_proxy_orientation_mismatched(
                is_raw=is_raw,
                edit_proxy_rev=edit_proxy_rev,
                asset_w=asset.get("width"),
                asset_h=asset.get("height"),
                proxy_w=existing["width"],
                proxy_h=existing["height"],
            )
            if orient_bad:
                repaired_orientation = True
            else:
                cached_path = config.proxies_dir / str(existing["rel_path"])
                if cached_path.is_file() and cached_path.stat().st_size > 0:
                    return cached_path

        src_path = Path(str(asset["root_path"])).expanduser().resolve() / str(asset["rel_path"])
        if not src_path.is_file():
            raise FileNotFoundError(f"Source file for asset {asset_id} not found: {src_path}")

        media_type = str(asset["media_type"])
        vips_img = _decode_to_vips_thumbnail(
            src_path,
            max_edge=spec.max_edge,
            media_type=media_type,
            is_raw=bool(asset["is_raw"]),
            tier=tier,
            duration_ms=asset["duration_ms"],
        )

        rel = proxy_rel_path(asset_id, tier)
        target_path = config.proxies_dir / rel
        try:
            width, height, byte_size, webp_bytes = _write_webp_atomic(
                vips_img, target_path, spec.quality
            )
        except pyvips.Error as exc:
            if media_type in ("video", "live_photo_motion"):
                raise PermanentDecodeError(
                    f"Failed to encode poster thumbnail for {src_path.name}: "
                    f"{_sanitize_error_detail(str(exc), src_path)}"
                ) from exc
            # libvips decodes lazily during WebP encoding; retry through full recovery chain
            fallback_img = _decode_photo_fallback_to_vips(
                src_path,
                max_edge=spec.max_edge,
                initial_error=exc,
            )
            width, height, byte_size, webp_bytes = _write_webp_atomic(
                fallback_img, target_path, spec.quality
            )

        # Compute perceptual hashes & Laplacian variance sharpness in-memory (single libvips pass)
        dhash_64: int | None = asset["dhash_64"]
        phash_64: int | None = asset["phash_64"]
        sharpness_score: float | None = asset["sharpness_score"]
        computed_hashes = False
        computed_sharpness = False
        if dhash_64 is None or phash_64 is None:
            try:
                dhash_64, phash_64 = compute_perceptual_hashes_from_bytes(webp_bytes)
                computed_hashes = True
            except Exception as exc:
                logger.warning("Failed to compute perceptual hashes for asset %d: %s", asset_id, exc)

        if sharpness_score is None:
            try:
                sharpness_score = compute_sharpness_score_from_bytes(webp_bytes)
                computed_sharpness = True
            except Exception as exc:
                logger.warning("Failed to compute sharpness score for asset %d: %s", asset_id, exc)

        pixel_quality: dict[str, Any] | None = None
        if computed_sharpness and str(asset["media_type"]) == "photo":
            try:
                pixel_quality = compute_pixel_quality_from_bytes(
                    webp_bytes,
                    sharpness_score=sharpness_score,
                )
            except Exception as exc:
                logger.debug("Failed to compute pixel quality for asset %d: %s", asset_id, exc)

        luma_hist_16: bytes | None = None
        if asset.get("luma_hist_16") is None and tier in ("micro_320", "grid_640"):
            try:
                luma_hist_16 = compute_luma_hist_16_from_bytes(webp_bytes)
            except Exception as exc:
                logger.debug("Failed to compute luma_hist_16 for asset %d: %s", asset_id, exc)

        try:
            with db.write_tx() as wconn:
                try:
                    wconn.execute(
                        """
                        INSERT INTO asset_proxies (
                            asset_id, tier, rel_path, format, width, height,
                            byte_size, color_space, source_mtime_ns, created_at, last_accessed_at
                        )
                        VALUES (
                            ?, ?, ?, 'webp', ?, ?,
                            ?, 'sRGB', ?,
                            strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
                            strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                        )
                        ON CONFLICT(asset_id, tier) DO UPDATE SET
                            rel_path         = excluded.rel_path,
                            format           = excluded.format,
                            width            = excluded.width,
                            height           = excluded.height,
                            byte_size        = excluded.byte_size,
                            color_space      = excluded.color_space,
                            source_mtime_ns  = excluded.source_mtime_ns,
                            last_accessed_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                        """,
                        (asset_id, tier, rel, width, height, byte_size, source_mtime_ns),
                    )
                except sqlite3.IntegrityError:
                    # Extended tiers like `grid_1280` are cached cleanly on disk even when
                    # `asset_proxies.tier` retains the original 4-tier CHECK constraint.
                    if tier != "grid_1280":
                        raise
                if repaired_orientation:
                    # Bust browser 24h proxy cache so grid thumbnails immediately show upright proxy
                    wconn.execute(
                        """
                        UPDATE assets
                        SET edit_proxy_rev = COALESCE(edit_proxy_rev, 0) + 1,
                            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                        WHERE id = ?
                        """,
                        (asset_id,),
                    )
                if (
                    (computed_hashes and dhash_64 is not None and phash_64 is not None)
                    or (computed_sharpness and sharpness_score is not None)
                    or luma_hist_16 is not None
                ):
                    if pixel_quality is not None:
                        wconn.execute(
                            """
                            UPDATE assets
                            SET dhash_64 = COALESCE(dhash_64, ?),
                                phash_64 = COALESCE(phash_64, ?),
                                sharpness_score = COALESCE(sharpness_score, ?),
                                luma_mean = COALESCE(luma_mean, ?),
                                luma_contrast = COALESCE(luma_contrast, ?),
                                luma_clipped = COALESCE(luma_clipped, ?),
                                quality_issue = COALESCE(quality_issue, ?),
                                luma_hist_16 = COALESCE(luma_hist_16, ?),
                                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                            WHERE id = ?
                            """,
                            (
                                dhash_64,
                                phash_64,
                                sharpness_score,
                                pixel_quality["luma_mean"],
                                pixel_quality["luma_contrast"],
                                pixel_quality["luma_clipped"],
                                pixel_quality["quality_issue"],
                                luma_hist_16,
                                asset_id,
                            ),
                        )
                    else:
                        wconn.execute(
                            """
                            UPDATE assets
                            SET dhash_64 = COALESCE(dhash_64, ?),
                                phash_64 = COALESCE(phash_64, ?),
                                sharpness_score = COALESCE(sharpness_score, ?),
                                luma_hist_16 = COALESCE(luma_hist_16, ?),
                                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                            WHERE id = ?
                            """,
                            (dhash_64, phash_64, sharpness_score, luma_hist_16, asset_id),
                        )
        except sqlite3.OperationalError as exc:
            if is_sqlite_lock_error(exc):
                # File is already atomically written to disk; serve it immediately rather than 500ing
                logger.warning(
                    "Generated %s proxy at %s for asset %d, but deferred catalog write due to SQLite lock: %s",
                    tier,
                    target_path,
                    asset_id,
                    exc,
                )
            else:
                raise

        return target_path


_SCREENSHOT_RESOLUTIONS: frozenset[tuple[int, int]] = frozenset(
    {
        (1280, 720),
        (1280, 800),
        (1366, 768),
        (1440, 900),
        (1680, 1050),
        (1920, 1080),
        (1920, 1200),
        (2560, 1440),
        (2560, 1600),
        (2880, 1800),
        (3024, 1964),
        (3440, 1440),
        (3456, 2234),
        (3840, 2160),
    }
)


def _is_screenshot_or_png(
    filename: str | None,
    width: int | None,
    height: int | None,
) -> bool:
    """Return True if an asset is a PNG or has common desktop/phone screenshot dimensions/naming."""
    fn = (filename or "").strip().lower()
    if fn.endswith(".png"):
        return True
    if any(tok in fn for tok in ("screenshot", "screen_shot", "screen shot", "snip")):
        return True
    if width and height and width > 0 and height > 0:
        w, h = int(width), int(height)
        if (w, h) in _SCREENSHOT_RESOLUTIONS:
            return True
        # Tall modern mobile phone screenshots (19:9 - 21:9 portrait, >= 320px wide)
        if h > w >= 320 and (float(h) / float(w)) >= 1.90:
            return True
    return False


def generate_proxies_for_asset(
    db: Database,
    config: BootstrapConfig,
    asset_id: int,
    *,
    tiers: tuple[str, ...] = ("micro_320", "grid_640"),
    enqueue_burst_group: bool = True,
    enqueue_face_detect: bool = True,
    enqueue_visual_embed: bool = True,
    enqueue_ocr_extract: bool = True,
    enqueue_video_intel: bool = True,
) -> dict[str, Path]:
    """Generate one or more proxy tiers for an asset (thumb_gen handler)."""
    results: dict[str, Path] = {}
    for tier in tiers:
        if tier in PROXY_TIERS:
            results[tier] = ensure_proxy(db, config, asset_id, tier)

    if (
        enqueue_burst_group
        or enqueue_face_detect
        or enqueue_visual_embed
        or enqueue_ocr_extract
        or enqueue_video_intel
    ) and results:
        with db.read_conn() as rconn:
            row = rconn.execute(
                """
                SELECT library_id, media_type, primary_asset_id, filename, width, height
                FROM assets
                WHERE id = ?
                """,
                (asset_id,),
            ).fetchone()
            ocr_enabled = (
                (get_setting(rconn, "ocr_enabled", "true") or "true").strip().lower() == "true"
            )
            audio_transcription_enabled = (
                (get_setting(rconn, "audio_transcription_enabled", "false") or "false")
                .strip()
                .lower()
                == "true"
            )
        if row is not None:
            lib_id = int(row["library_id"])
            media_type = str(row["media_type"])
            is_top_level = row["primary_asset_id"] is None
            is_top_level_photo = media_type == "photo" and is_top_level
            is_top_level_video = media_type == "video" and is_top_level
            with db.write_tx() as wconn:
                if enqueue_burst_group:
                    maybe_enqueue_burst_group(wconn, lib_id)
                if enqueue_visual_embed and is_top_level_photo:
                    enqueue_job(
                        wconn,
                        lane="visual_embed_cpu",
                        job_type="visual_embed",
                        dedupe_key=f"visual_embed:{asset_id}",
                        priority=120,
                        asset_id=asset_id,
                    )
                if enqueue_face_detect and is_top_level_photo:
                    enqueue_job(
                        wconn,
                        lane="face_cpu",
                        job_type="face_detect",
                        dedupe_key=f"face_detect:{asset_id}",
                        priority=150,
                        asset_id=asset_id,
                    )
                if (
                    enqueue_ocr_extract
                    and is_top_level_photo
                    and ocr_enabled
                    and _is_screenshot_or_png(row["filename"], row["width"], row["height"])
                ):
                    enqueue_job(
                        wconn,
                        lane="ocr_cpu",
                        job_type="ocr_extract",
                        dedupe_key=f"ocr_extract:{asset_id}",
                        priority=130,
                        asset_id=asset_id,
                        payload={"reason": "screenshot_heuristic"},
                    )
                if enqueue_video_intel and is_top_level_video:
                    enqueue_job(
                        wconn,
                        lane="visual_embed_cpu",
                        job_type="video_keyframes",
                        dedupe_key=f"video_keyframes:{asset_id}",
                        priority=140,
                        asset_id=asset_id,
                    )
                    enqueue_job(
                        wconn,
                        lane="thumbs",
                        job_type="video_proxy",
                        dedupe_key=f"video_proxy:{asset_id}",
                        priority=50_500_000,
                        asset_id=asset_id,
                    )
                    if audio_transcription_enabled:
                        enqueue_job(
                            wconn,
                            lane="audio_cpu",
                            job_type="video_transcribe",
                            dedupe_key=f"video_transcribe:{asset_id}",
                            priority=160,
                            asset_id=asset_id,
                        )
    return results


def ensure_base_proxy(
    db: Database,
    config: BootstrapConfig,
    asset_id: int,
    tier: str,
) -> Path:
    """Return a strictly unedited, uncropped proxy Path for WebGL2 Darkroom & Interactive Crop.

    - If the asset has no baked edits (`edit_proxy_rev == 0`), reuses the regular proxy with zero extra disk cost.
    - If edits have been baked into `asset_proxies` (`edit_proxy_rev > 0`), serves/generates an
      isolated unedited proxy under `proxies/base/` so WebGL2 Darkroom & Crop never double-apply edits!
    """
    spec = PROXY_TIERS.get(tier)
    if spec is None:
        raise ValueError(f"Unsupported proxy tier: {tier!r}. Expected one of {sorted(PROXY_TIERS)}")

    asset = _load_asset_info(db, asset_id)
    source_mtime_ns = int(asset["mtime_ns"])
    edit_proxy_rev = int(asset.get("edit_proxy_rev") or 0)
    if edit_proxy_rev <= 0:
        return ensure_proxy(db, config, asset_id, tier)

    target_path = (config.proxies_dir / base_proxy_rel_path(asset_id, tier)).resolve()
    if target_path.is_file():
        st = target_path.stat()
        if st.st_size > 0 and st.st_mtime_ns >= source_mtime_ns:
            return target_path

    lock = _get_generation_lock(asset_id, f"base:{tier}")
    with lock:
        if target_path.is_file():
            st = target_path.stat()
            if st.st_size > 0 and st.st_mtime_ns >= source_mtime_ns:
                return target_path

        src_path = Path(str(asset["root_path"])).expanduser().resolve() / str(asset["rel_path"])
        if not src_path.is_file():
            raise FileNotFoundError(f"Source file for asset {asset_id} not found: {src_path}")

        vips_img = _decode_to_vips_thumbnail(
            src_path,
            max_edge=spec.max_edge,
            media_type=str(asset["media_type"]),
            is_raw=bool(asset["is_raw"]),
            tier=tier,
            duration_ms=asset["duration_ms"],
        )
        _write_webp_atomic(vips_img, target_path, spec.quality)
        with contextlib.suppress(OSError):
            st_now = target_path.stat()
            if st_now.st_mtime_ns < source_mtime_ns:
                os.utime(target_path, ns=(source_mtime_ns, source_mtime_ns))
        return target_path


def render_edited_proxies_for_asset(
    db: Database,
    config: BootstrapConfig,
    asset_id: int,
    *,
    tiers: tuple[str, ...] = ("micro_320", "grid_640", "loupe_2560"),
) -> dict[str, Any]:
    """Re-bake edited WebP proxies using the active ParametricRecipe and bump `assets.edit_proxy_rev`.

    Applies `edit_renderer.apply_parametric_recipe_fullres` (when an active edit stack exists;
    regenerates clean unedited proxies when reverted), writes each tier atomically, updates
    `asset_proxies`, increments `assets.edit_proxy_rev`, and records an `asset_updated` journal event.
    """
    # Lazy imports avoid circular import between proxies.py and edit_renderer.py
    from mirrormere.db.queries.edits_cloud import get_active_edit_stack
    from mirrormere.worker.handlers.edit_renderer import (
        _vips_to_rgb_u8,
        apply_parametric_recipe_fullres,
    )

    valid_tiers = [t for t in tiers if t in PROXY_TIERS]
    if not valid_tiers:
        valid_tiers = ["micro_320", "grid_640", "loupe_2560"]

    asset = _load_asset_info(db, asset_id)
    source_mtime_ns = int(asset["mtime_ns"])
    src_path = Path(str(asset["root_path"])).expanduser().resolve() / str(asset["rel_path"])
    if not src_path.is_file():
        raise FileNotFoundError(f"Source file for asset {asset_id} not found: {src_path}")

    with db.read_conn() as rconn:
        active_stack = get_active_edit_stack(rconn, asset_id)
        cached_tiers = {
            str(r["tier"])
            for r in rconn.execute(
                "SELECT tier FROM asset_proxies WHERE asset_id = ?",
                (asset_id,),
            ).fetchall()
        }

    # Keep any already-cached grid_1280 tier in sync so HiDPI grids never serve stale unedited tiles
    grid_1280_disk = config.proxies_dir / proxy_rel_path(asset_id, "grid_1280")
    if (
        ("grid_1280" in cached_tiers or grid_1280_disk.is_file())
        and "grid_1280" not in valid_tiers
    ):
        valid_tiers.append("grid_1280")

    recipe = active_stack.recipe if active_stack is not None else None
    max_target_edge = max(PROXY_TIERS[t].max_edge for t in valid_tiers)
    decode_edge = max_target_edge
    if recipe is not None:
        min_crop = min(float(recipe.crop_w), float(recipe.crop_h))
        if 0.05 < min_crop < 0.99:
            decode_edge = min(6000, int(round(max_target_edge / max(0.25, min_crop))))

    media_type = str(asset["media_type"])
    base_vips = _decode_to_vips_thumbnail(
        src_path,
        max_edge=decode_edge,
        media_type=media_type,
        is_raw=bool(asset["is_raw"]),
        tier="loupe_2560" if decode_edge >= 1280 else "grid_640",
        duration_ms=asset["duration_ms"],
    )

    if recipe is not None:
        rgb_u8 = _vips_to_rgb_u8(base_vips)
        edited_u8 = apply_parametric_recipe_fullres(
            rgb_u8,
            recipe,
            asset_id=asset_id,
            config=config,
        )
        eh, ew = int(edited_u8.shape[0]), int(edited_u8.shape[1])
        master_vips = pyvips.Image.new_from_memory(
            np.ascontiguousarray(edited_u8, dtype=np.uint8).data,
            ew,
            eh,
            3,
            "uchar",
        ).copy_memory()
    else:
        master_vips = base_vips.copy_memory()

    written_meta: list[tuple[str, str, int, int, int]] = []
    paths_by_tier: dict[str, Path] = {}
    mw, mh = int(master_vips.width), int(master_vips.height)
    master_long = max(mw, mh, 1)

    for tier in valid_tiers:
        spec = PROXY_TIERS[tier]
        if master_long > spec.max_edge:
            scale = float(spec.max_edge) / float(master_long)
            tier_img = master_vips.resize(scale)
        else:
            tier_img = master_vips

        rel = proxy_rel_path(asset_id, tier)
        target_path = config.proxies_dir / rel
        with _get_generation_lock(asset_id, tier):
            w, h, bsize, _ = _write_webp_atomic(tier_img, target_path, spec.quality)
        written_meta.append((tier, rel, w, h, bsize))
        paths_by_tier[tier] = target_path

    with db.write_tx() as wconn:
        for tier, rel, w, h, bsize in written_meta:
            try:
                wconn.execute(
                    """
                    INSERT INTO asset_proxies (
                        asset_id, tier, rel_path, format, width, height,
                        byte_size, color_space, source_mtime_ns, created_at, last_accessed_at
                    )
                    VALUES (
                        ?, ?, ?, 'webp', ?, ?,
                        ?, 'sRGB', ?,
                        strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
                        strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    )
                    ON CONFLICT(asset_id, tier) DO UPDATE SET
                        rel_path         = excluded.rel_path,
                        format           = excluded.format,
                        width            = excluded.width,
                        height           = excluded.height,
                        byte_size        = excluded.byte_size,
                        color_space      = excluded.color_space,
                        source_mtime_ns  = excluded.source_mtime_ns,
                        last_accessed_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    """,
                    (asset_id, tier, rel, w, h, bsize, source_mtime_ns),
                )
            except sqlite3.IntegrityError:
                if tier != "grid_1280":
                    raise
        rev_row = wconn.execute(
            """
            UPDATE assets
            SET edit_proxy_rev = edit_proxy_rev + 1,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
            RETURNING edit_proxy_rev
            """,
            (asset_id,),
        ).fetchone()
        new_rev = int(rev_row["edit_proxy_rev"]) if rev_row is not None else 1
        record_journal_event(
            wconn,
            "asset_updated",
            {
                "asset_id": int(asset_id),
                "action": "edit_proxy_gen",
                "edit_proxy_rev": new_rev,
                "tiers": [t for t, *_ in written_meta],
            },
        )

    return {
        "asset_id": int(asset_id),
        "edit_proxy_rev": new_rev,
        "has_recipe": recipe is not None,
        "tiers": {t: str(p) for t, p in paths_by_tier.items()},
    }


def evict_proxy_cache(
    db: Database,
    config: BootstrapConfig,
    *,
    max_bytes: int | None = None,
) -> int:
    """Enforce proxy_cache_max_gib LRU cap, evicting loupe/vlm caches before grid/micro tiers."""
    if max_bytes is None:
        with db.read_conn() as rconn:
            cap_str = get_setting(rconn, "proxy_cache_max_gib", "30") or "30"
        try:
            cap_gib = max(0.01, float(cap_str))
        except ValueError:
            cap_gib = 30.0
        max_bytes = int(cap_gib * (1024**3))

    with db.read_conn() as rconn:
        total_bytes = int(
            rconn.execute("SELECT COALESCE(SUM(byte_size), 0) FROM asset_proxies").fetchone()[0]
        )
        if total_bytes <= max_bytes:
            return 0

        rows = rconn.execute(
            """
            SELECT asset_id, tier, rel_path, byte_size, last_accessed_at
            FROM asset_proxies
            ORDER BY last_accessed_at ASC
            """
        ).fetchall()

    # Sort primarily by tier eviction priority (loupe_2560/vlm_1024 first), then oldest access
    ordered = sorted(
        rows,
        key=lambda r: (_EVICTION_TIER_PRIORITY.get(str(r["tier"]), 99), str(r["last_accessed_at"])),
    )

    to_delete: list[tuple[int, str, str]] = []
    remaining = total_bytes
    for r in ordered:
        if remaining <= max_bytes:
            break
        to_delete.append((int(r["asset_id"]), str(r["tier"]), str(r["rel_path"])))
        remaining -= int(r["byte_size"])

    if not to_delete:
        return 0

    for _aid, _tier, rel in to_delete:
        fp = config.proxies_dir / rel
        if fp.exists():
            try:
                fp.unlink()
            except OSError as exc:
                logger.warning("Failed to unlink evicted proxy %s: %s", fp, exc)

    with db.write_tx() as wconn:
        wconn.executemany(
            "DELETE FROM asset_proxies WHERE asset_id = ? AND tier = ?",
            [(aid, tier) for aid, tier, _ in to_delete],
        )

    return len(to_delete)
