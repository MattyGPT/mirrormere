"""Full-resolution CPU-only parametric edit renderer with EXIF preservation & Mirrormere Software tag."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import io
import json
import logging
import math
import os
import re
import shutil
import stat
import subprocess
import threading
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
import pyvips
from PIL import Image, ImageOps

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries.edits_cloud import (
    create_asset_variant,
    get_active_edit_stack,
)
from mirrormere.db.queries.jobs import enqueue_job
from mirrormere.models import (
    ParametricRecipe,
    RenderFormat,
    RenderVersionRequest,
    RenderVersionResponse,
)
from mirrormere.worker.handlers.luts import apply_lut_to_rgb
from mirrormere.worker.handlers.masking import apply_local_masks_to_rgb
from mirrormere.worker.handlers.proxies import (
    _RAW_SEMAPHORE,
    PROXY_TIERS,
    ensure_proxy,
    proxy_rel_path,
)

logger = logging.getLogger(__name__)

_FORMAT_EXT: dict[RenderFormat, str] = {
    "jpeg": "jpg",
    "png": "png",
    "webp": "webp",
}

_REPLACEABLE_EXT_FORMAT: dict[str, RenderFormat] = {
    ".jpg": "jpeg",
    ".jpeg": "jpeg",
    ".png": "png",
    ".webp": "webp",
}

_MIRRORMERE_TOKEN_RE = re.compile(r"(?<![a-z0-9])mirrormere(?![a-z0-9])", re.IGNORECASE)
_UNSAFE_FILENAME_RE = re.compile(r'[^A-Za-z0-9._ -]+')
_READ_BUFFER_LIMIT_BYTES = 128 * 1024 * 1024  # 128 MiB threshold for in-memory O_RDONLY read


def append_mirrormere_software(existing: str | None) -> str:
    """Append 'Mirrormere' to an existing EXIF:Software / XMP:CreatorTool string idempotently."""
    cleaned = (existing or "").strip()
    if not cleaned:
        return "Mirrormere"
    if _MIRRORMERE_TOKEN_RE.search(cleaned):
        return cleaned
    return f"{cleaned}; Mirrormere"


def sanitize_filename_stem(stem: str) -> str:
    """Return a clean, filesystem-safe filename stem without path separators or control chars."""
    cleaned = _UNSAFE_FILENAME_RE.sub("_", (stem or "").strip()).strip(" ._")
    return cleaned[:140] or "photo"


def _read_bytes_readonly(path: Path) -> bytes:
    """Read a file strictly using O_RDONLY (never opens original with any write flag)."""
    open_flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(path, open_flags)
    try:
        chunks: list[bytes] = []
        with os.fdopen(fd, "rb", closefd=False) as fh:
            while True:
                buf = fh.read(512 * 1024)
                if not buf:
                    break
                chunks.append(buf)
        return b"".join(chunks)
    finally:
        os.close(fd)


def _vips_to_rgb_u8(vimg: pyvips.Image) -> np.ndarray:
    """Convert any oriented pyvips image to a contiguous (H, W, 3) uint8 sRGB NumPy array."""
    img = vimg
    try:
        if img.get_typeof("icc-profile-data") != 0:
            img = img.icc_transform("srgb", embedded=True)
        elif img.interpretation not in ("srgb", "b-w"):
            img = img.colourspace("srgb")
    except Exception as exc:
        logger.debug("ICC/colourspace transform skipped, falling back to srgb: %s", exc)
        with contextlib.suppress(Exception):
            if img.interpretation != "srgb":
                img = img.colourspace("srgb")

    if img.bands == 1:
        img = img.colourspace("srgb")
    elif img.bands == 2:
        img = img.extract_band(0).colourspace("srgb")
    elif img.bands == 4:
        img = img.flatten(background=[0, 0, 0])
    elif img.bands > 4:
        img = img.extract_band(0, n=3)

    if img.format != "uchar":
        img = img.cast("uchar")

    raw = img.write_to_memory()
    arr = np.frombuffer(raw, dtype=np.uint8).reshape((int(img.height), int(img.width), int(img.bands)))
    if arr.shape[2] == 1:
        arr = np.repeat(arr, 3, axis=2)
    return np.ascontiguousarray(arr[:, :, :3])


def _load_fullres_rgb_readonly(
    db: Database,
    config: BootstrapConfig,
    *,
    asset_id: int,
    src_path: Path,
    media_type: str,
    is_raw: bool,
) -> np.ndarray:
    """Decode full-resolution EXIF-oriented sRGB uint8 pixels strictly read-only (0 MiB VRAM)."""
    if media_type != "photo":
        proxy_path = ensure_proxy(db, config, asset_id, "loupe_2560")
        raw_bytes = _read_bytes_readonly(proxy_path)
        vimg = pyvips.Image.new_from_buffer(raw_bytes, "").autorot()
        return _vips_to_rgb_u8(vimg)

    if is_raw:
        # 1. Full RAW demosaic via pyvips/libraw under RAM-bounded semaphore
        try:
            with _RAW_SEMAPHORE:
                vimg = pyvips.Image.new_from_file(str(src_path), access="sequential").autorot()
                return _vips_to_rgb_u8(vimg)
        except Exception as exc:
            logger.debug("pyvips RAW decode failed for %s: %s", src_path.name, exc)

        # 2. Optional rawpy fallback if installed
        try:
            import rawpy  # type: ignore[import-not-found]

            with _RAW_SEMAPHORE, rawpy.imread(str(src_path)) as raw:
                rgb = raw.postprocess(use_camera_wb=True, output_bps=8)
                return np.ascontiguousarray(rgb[:, :, :3], dtype=np.uint8)
        except Exception as exc:
            logger.debug("rawpy fallback unavailable/failed for %s: %s", src_path.name, exc)

        # 3. Best available high-resolution proxy fallback
        proxy_path = ensure_proxy(db, config, asset_id, "loupe_2560")
        raw_bytes = _read_bytes_readonly(proxy_path)
        vimg = pyvips.Image.new_from_buffer(raw_bytes, "").autorot()
        return _vips_to_rgb_u8(vimg)

    # Standard photo: prefer O_RDONLY buffer decode so original is never opened with any write mode
    file_size = src_path.stat().st_size
    raw_bytes: bytes | None = None
    if file_size <= _READ_BUFFER_LIMIT_BYTES:
        raw_bytes = _read_bytes_readonly(src_path)
        try:
            vimg = pyvips.Image.new_from_buffer(raw_bytes, "").autorot()
            return _vips_to_rgb_u8(vimg)
        except Exception as exc:
            logger.debug("pyvips buffer decode failed for %s, trying Pillow: %s", src_path.name, exc)
    else:
        try:
            vimg = pyvips.Image.new_from_file(str(src_path), access="sequential").autorot()
            return _vips_to_rgb_u8(vimg)
        except Exception as exc:
            logger.debug("pyvips file decode failed for %s, trying Pillow: %s", src_path.name, exc)

    # Pillow fallback strictly O_RDONLY
    prev_max = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = max(prev_max or 0, 250_000_000)
    try:
        if raw_bytes is not None:
            with Image.open(io.BytesIO(raw_bytes)) as im:
                oriented = ImageOps.exif_transpose(im).convert("RGB")
                return np.ascontiguousarray(np.asarray(oriented, dtype=np.uint8))
        open_flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
        fd = os.open(src_path, open_flags)
        try:
            with os.fdopen(fd, "rb", closefd=False) as fh, Image.open(fh) as im:
                oriented = ImageOps.exif_transpose(im).convert("RGB")
                return np.ascontiguousarray(np.asarray(oriented, dtype=np.uint8))
        finally:
            os.close(fd)
    finally:
        Image.MAX_IMAGE_PIXELS = prev_max


def _largest_rotated_inscribed_rect(w: int, h: int, angle_rad: float) -> tuple[int, int]:
    """Compute the largest axis-aligned rectangle (w, h) inscribed inside a rotated rectangle."""
    if w <= 0 or h <= 0:
        return max(1, w), max(1, h)
    theta = abs(angle_rad) % (math.pi / 2.0)
    if theta < 1e-6:
        return w, h

    width_is_longer = w >= h
    side_long, side_short = (w, h) if width_is_longer else (h, w)
    sin_a = math.sin(theta)
    cos_a = math.cos(theta)

    if side_short <= 2.0 * sin_a * cos_a * side_long or abs(sin_a - cos_a) < 1e-10:
        x = 0.5 * side_short
        if width_is_longer:
            wr, hr = x / sin_a, x / cos_a
        else:
            wr, hr = x / cos_a, x / sin_a
    else:
        cos_2a = cos_a * cos_a - sin_a * sin_a
        wr = (w * cos_a - h * sin_a) / cos_2a
        hr = (h * cos_a - w * sin_a) / cos_2a

    return max(1, min(w, int(math.floor(wr)))), max(1, min(h, int(math.floor(hr))))


_STRIP_TARGET_PIXELS = 1_250_000  # ~15 MiB float32 RGB per horizontal strip (L2/L3 cache friendly)
_STRIP_MIN_ROWS = 64
_STRIP_MAX_ROWS = 512
_PARALLEL_MIN_PIXELS = 1_000_000


@dataclass(frozen=True, slots=True)
class _ToneColorParams:
    has_exposure: bool
    exp_gain: np.float32
    has_wb: bool
    r_gain: np.float32
    g_gain: np.float32
    b_gain: np.float32
    has_highlights: bool
    hi_scale: np.float32
    has_shadows: bool
    sh_scale: np.float32
    has_whites_blacks: bool
    black_pt: np.float32
    span: np.float32
    has_contrast: bool
    c_factor: np.float32
    has_vibrance: bool
    v_amt: np.float32
    has_saturation: bool
    s_factor: np.float32
    has_any: bool


def _build_tone_color_params(recipe: ParametricRecipe) -> _ToneColorParams:
    has_exposure = abs(recipe.exposure_ev) > 1e-4
    exp_gain = np.float32(max(0.0625, min(16.0, 2.0 ** float(recipe.exposure_ev))))

    warm_shift = float(recipe.temp_shift) / 100.0
    if abs(warm_shift) < 1e-4 and recipe.temperature_k is not None:
        warm_shift = max(-1.0, min(1.0, (float(recipe.temperature_k) - 5500.0) / 4500.0))
    tint_shift = float(recipe.tint) / 100.0
    has_wb = abs(warm_shift) > 1e-4 or abs(tint_shift) > 1e-4
    r_gain = np.float32(max(0.5, 1.0 + 0.16 * warm_shift + 0.07 * tint_shift))
    g_gain = np.float32(max(0.5, 1.0 + 0.02 * warm_shift - 0.14 * tint_shift))
    b_gain = np.float32(max(0.5, 1.0 - 0.16 * warm_shift + 0.07 * tint_shift))

    has_highlights = abs(recipe.highlights) > 1e-3
    hi_scale = np.float32((float(recipe.highlights) / 100.0) * 0.28)
    has_shadows = abs(recipe.shadows) > 1e-3
    sh_scale = np.float32((float(recipe.shadows) / 100.0) * 0.28)

    has_whites_blacks = abs(recipe.whites) > 1e-3 or abs(recipe.blacks) > 1e-3
    black_pt = np.float32(-(float(recipe.blacks) / 100.0) * 0.12)
    white_pt = np.float32(1.0 - (float(recipe.whites) / 100.0) * 0.12)
    span = np.float32(max(0.15, float(white_pt - black_pt)))

    has_contrast = abs(recipe.contrast) > 1e-3
    # Midtone cubic contrast coefficient: positive contrast stays smooth without clipping endpoints.
    c_raw = max(-1.0, min(1.0, float(recipe.contrast) / 100.0))
    c_factor = np.float32(c_raw * (0.48 if c_raw > 0.0 else 0.88))

    has_vibrance = abs(recipe.vibrance) > 1e-3
    v_amt = np.float32(float(recipe.vibrance) / 100.0)

    has_saturation = abs(recipe.saturation) > 1e-3
    s_factor = np.float32(max(0.0, 1.0 + float(recipe.saturation) / 100.0))

    has_any = (
        has_exposure
        or has_wb
        or has_highlights
        or has_shadows
        or has_whites_blacks
        or has_contrast
        or has_vibrance
        or has_saturation
    )
    return _ToneColorParams(
        has_exposure=has_exposure,
        exp_gain=exp_gain,
        has_wb=has_wb,
        r_gain=r_gain,
        g_gain=g_gain,
        b_gain=b_gain,
        has_highlights=has_highlights,
        hi_scale=hi_scale,
        has_shadows=has_shadows,
        sh_scale=sh_scale,
        has_whites_blacks=has_whites_blacks,
        black_pt=black_pt,
        span=span,
        has_contrast=has_contrast,
        c_factor=c_factor,
        has_vibrance=has_vibrance,
        v_amt=v_amt,
        has_saturation=has_saturation,
        s_factor=s_factor,
        has_any=has_any,
    )


def _strip_slices(h: int, w: int) -> list[tuple[int, int]]:
    strip_rows = max(_STRIP_MIN_ROWS, min(_STRIP_MAX_ROWS, _STRIP_TARGET_PIXELS // max(w, 1)))
    return [(y, min(y + strip_rows, h)) for y in range(0, h, strip_rows)]


def _run_strips(
    h: int,
    w: int,
    worker_fn: Callable[[int, int], None],
    *,
    max_workers: int = 4,
) -> None:
    slices = _strip_slices(h, w)
    if h * w < _PARALLEL_MIN_PIXELS or len(slices) <= 1:
        for y0, y1 in slices:
            worker_fn(y0, y1)
        return
    workers = min(max_workers, os.cpu_count() or 1, len(slices))
    if workers <= 1:
        for y0, y1 in slices:
            worker_fn(y0, y1)
        return
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [pool.submit(worker_fn, y0, y1) for y0, y1 in slices]
        for fut in futs:
            fut.result()


def _apply_geometry_u8(rgb_u8: np.ndarray, recipe: ParametricRecipe) -> np.ndarray:
    """Apply 90-degree rotation, flips, straighten with inscribed crop, and normalized crop on uint8."""
    work = rgb_u8

    if recipe.rotation_90 == 90:
        work = cv2.rotate(work, cv2.ROTATE_90_CLOCKWISE)
    elif recipe.rotation_90 == 180:
        work = cv2.rotate(work, cv2.ROTATE_180)
    elif recipe.rotation_90 == 270:
        work = cv2.rotate(work, cv2.ROTATE_90_COUNTERCLOCKWISE)

    if recipe.flip_h and recipe.flip_v:
        work = cv2.flip(work, -1)
    elif recipe.flip_h:
        work = cv2.flip(work, 1)
    elif recipe.flip_v:
        work = cv2.flip(work, 0)

    if abs(recipe.straighten_deg) > 1e-3:
        h, w = work.shape[:2]
        center = (w * 0.5, h * 0.5)
        # OpenCV positive angle is CCW; Mirrormere straighten_deg is CW -> negate angle
        mat = cv2.getRotationMatrix2D(center, -float(recipe.straighten_deg), 1.0)
        inscribed_w, inscribed_h = _largest_rotated_inscribed_rect(
            w, h, math.radians(float(recipe.straighten_deg))
        )
        x0 = max(0, (w - inscribed_w) // 2)
        y0 = max(0, (h - inscribed_h) // 2)
        mat[0, 2] -= x0
        mat[1, 2] -= y0
        work = cv2.warpAffine(
            work,
            mat,
            (inscribed_w, inscribed_h),
            flags=cv2.INTER_CUBIC,
            borderMode=cv2.BORDER_REFLECT_101,
        )

    if (
        recipe.crop_x > 1e-5
        or recipe.crop_y > 1e-5
        or recipe.crop_w < (1.0 - 1e-5)
        or recipe.crop_h < (1.0 - 1e-5)
    ):
        h, w = work.shape[:2]
        x1 = max(0, min(w - 1, int(round(float(recipe.crop_x) * w))))
        y1 = max(0, min(h - 1, int(round(float(recipe.crop_y) * h))))
        x2 = max(x1 + 1, min(w, int(round(float(recipe.crop_x + recipe.crop_w) * w))))
        y2 = max(y1 + 1, min(h, int(round(float(recipe.crop_y + recipe.crop_h) * h))))
        work = work[y1:y2, x1:x2, :]

    return work


def _apply_tone_color_strip(
    src_u8: np.ndarray,
    dst_u8: np.ndarray,
    params: _ToneColorParams,
) -> None:
    """Apply pixel-wise Light & Color in-place inside an L2-cache-friendly horizontal strip."""
    sh, w = int(src_u8.shape[0]), int(src_u8.shape[1])
    zero = np.float32(0.0)
    one = np.float32(1.0)
    work = np.empty((sh, w, 3), dtype=np.float32)
    np.multiply(src_u8, np.float32(1.0 / 255.0), out=work, casting="unsafe")

    # 1. Exposure (EV stops) with smooth highlight shoulder rolloff above 0.62 when lifting EV
    if params.has_exposure:
        work *= params.exp_gain
        if float(params.exp_gain) > 1.0:
            knee = np.float32(0.62)
            headroom = np.float32(0.38)
            gain_minus_knee = np.float32(max(float(params.exp_gain) - 0.62, 1e-5))
            gain_minus_one = np.float32(float(params.exp_gain) - 1.0)
            above = work > knee
            if np.any(above):
                excess = np.maximum(work - knee, zero)
                u = excess / gain_minus_knee
                rolled = knee + excess / (one + (gain_minus_one * u) / headroom)
                work = np.where(above, rolled, work)
        np.clip(work, zero, one, out=work)

    # 2. White Balance (temperature_k / temp_shift) & Tint
    if params.has_wb:
        work[..., 0] *= params.r_gain
        work[..., 1] *= params.g_gain
        work[..., 2] *= params.b_gain
        np.clip(work, zero, one, out=work)

    luma: np.ndarray | None = None
    tmp1: np.ndarray | None = None
    tmp2: np.ndarray | None = None

    # 3. Highlights & Shadows recovery/lift (BT.709 sRGB luminance)
    if params.has_highlights or params.has_shadows:
        luma = np.empty((sh, w), dtype=np.float32)
        tmp1 = np.empty((sh, w), dtype=np.float32)
        tmp2 = np.empty((sh, w), dtype=np.float32)
        np.multiply(work[..., 0], np.float32(0.2126), out=luma)
        np.multiply(work[..., 1], np.float32(0.7152), out=tmp1)
        luma += tmp1
        np.multiply(work[..., 2], np.float32(0.0722), out=tmp1)
        luma += tmp1

        if params.has_highlights:
            # hi_mask = smoothstep(0.45, 1.0, luma)
            np.subtract(luma, np.float32(0.45), out=tmp1)
            tmp1 /= np.float32(0.55)
            np.clip(tmp1, zero, one, out=tmp1)
            np.multiply(tmp1, np.float32(-2.0), out=tmp2)
            tmp2 += np.float32(3.0)
            tmp1 *= tmp1
            tmp1 *= tmp2
            # delta_hi = hi_scale * hi_mask
            tmp1 *= params.hi_scale
            # work + delta_hi * (1.0 - 0.35 * work) == work * (1.0 - 0.35 * delta_hi) + delta_hi
            np.multiply(tmp1, np.float32(-0.35), out=tmp2)
            tmp2 += one
            work *= tmp2[..., None]
            work += tmp1[..., None]
            np.clip(work, zero, one, out=work)

        if params.has_shadows:
            # sh_mask = 1.0 - smoothstep(0.0, 0.55, luma)
            np.divide(luma, np.float32(0.55), out=tmp1)
            np.clip(tmp1, zero, one, out=tmp1)
            np.multiply(tmp1, np.float32(-2.0), out=tmp2)
            tmp2 += np.float32(3.0)
            tmp1 *= tmp1
            tmp1 *= tmp2
            np.subtract(one, tmp1, out=tmp1)
            tmp1 *= params.sh_scale
            # delta_sh * (0.25 + 0.75 * (1.0 - luma)) == delta_sh * (1.0 - 0.75 * luma)
            np.multiply(luma, np.float32(-0.75), out=tmp2)
            tmp2 += one
            tmp1 *= tmp2
            work += tmp1[..., None]
            np.clip(work, zero, one, out=work)

    # 4. Whites & Blacks endpoints
    if params.has_whites_blacks:
        work -= params.black_pt
        work /= params.span
        np.clip(work, zero, one, out=work)

    # 5. Midtone-anchored Contrast: x + c * 4 * x * (1 - x) * (x - 0.5)
    # Varies midtone slope without crushing blacks (0) or clipping highlights (1).
    if params.has_contrast:
        half = np.float32(0.5)
        four_c = np.float32(4.0 * float(params.c_factor))
        delta_c = work * (one - work) * (work - half) * four_c
        work += delta_c
        np.clip(work, zero, one, out=work)

    # 6. Vibrance & Saturation (BT.709 luminance + unit-gamut saturation clamping)
    if params.has_vibrance:
        if luma is None:
            luma = np.empty((sh, w), dtype=np.float32)
            tmp1 = np.empty((sh, w), dtype=np.float32)
            tmp2 = np.empty((sh, w), dtype=np.float32)
        assert tmp1 is not None and tmp2 is not None
        np.maximum(work[..., 0], work[..., 1], out=tmp1)
        np.maximum(tmp1, work[..., 2], out=tmp1)
        np.minimum(work[..., 0], work[..., 1], out=tmp2)
        np.minimum(tmp2, work[..., 2], out=tmp2)
        c_max = tmp1.copy()
        c_min = tmp2.copy()
        tmp1 -= tmp2  # sat = c_max - c_min
        np.clip(tmp1, zero, one, out=tmp1)
        np.subtract(one, tmp1, out=tmp1)
        tmp1 *= params.v_amt
        tmp1 += one  # boost in tmp1

        np.multiply(work[..., 0], np.float32(0.2126), out=luma)
        np.multiply(work[..., 1], np.float32(0.7152), out=tmp2)
        luma += tmp2
        np.multiply(work[..., 2], np.float32(0.0722), out=tmp2)
        luma += tmp2

        # Gamut-safe clamp on vibrance boost so channels stay inside [0, 1] without hue twist
        if float(params.v_amt) > 0.0:
            hi_diff = c_max - luma
            lo_diff = luma - c_min
            hi_cap = np.where(hi_diff > np.float32(1e-5), (one - luma) / np.maximum(hi_diff, np.float32(1e-5)), tmp1)
            lo_cap = np.where(lo_diff > np.float32(1e-5), luma / np.maximum(lo_diff, np.float32(1e-5)), tmp1)
            np.minimum(tmp1, np.minimum(hi_cap, lo_cap), out=tmp1)
            np.maximum(tmp1, one, out=tmp1)

        luma3 = luma[..., None]
        work -= luma3
        work *= tmp1[..., None]
        work += luma3
        np.clip(work, zero, one, out=work)

    if params.has_saturation:
        if luma is None:
            luma = np.empty((sh, w), dtype=np.float32)
            tmp1 = np.empty((sh, w), dtype=np.float32)
        assert tmp1 is not None
        np.multiply(work[..., 0], np.float32(0.2126), out=luma)
        np.multiply(work[..., 1], np.float32(0.7152), out=tmp1)
        luma += tmp1
        np.multiply(work[..., 2], np.float32(0.0722), out=tmp1)
        luma += tmp1

        luma3 = luma[..., None]
        if float(params.s_factor) > 1.0:
            # Clamp per-pixel saturation gain as a unit to keep saturated colors in gamut without hue shift
            c_max = np.maximum(np.maximum(work[..., 0], work[..., 1]), work[..., 2])
            c_min = np.minimum(np.minimum(work[..., 0], work[..., 1]), work[..., 2])
            sat_map = np.full((sh, w), params.s_factor, dtype=np.float32)
            hi_diff = c_max - luma
            lo_diff = luma - c_min
            hi_cap = np.where(hi_diff > np.float32(1e-5), (one - luma) / np.maximum(hi_diff, np.float32(1e-5)), sat_map)
            lo_cap = np.where(lo_diff > np.float32(1e-5), luma / np.maximum(lo_diff, np.float32(1e-5)), sat_map)
            np.minimum(sat_map, np.minimum(hi_cap, lo_cap), out=sat_map)
            np.maximum(sat_map, one, out=sat_map)
            work -= luma3
            work *= sat_map[..., None]
            work += luma3
        else:
            work -= luma3
            work *= params.s_factor
            work += luma3
        np.clip(work, zero, one, out=work)

    work *= np.float32(255.0)
    np.rint(work, out=work)
    np.clip(work, zero, np.float32(255.0), out=work)
    np.copyto(dst_u8, work, casting="unsafe")


def _apply_tone_color_strips(src_u8: np.ndarray, params: _ToneColorParams) -> np.ndarray:
    """Process full image through pixel-wise Light & Color in horizontal strips into a fresh uint8 array."""
    h, w = int(src_u8.shape[0]), int(src_u8.shape[1])
    out_u8 = np.empty((h, w, 3), dtype=np.uint8)
    _run_strips(
        h,
        w,
        lambda y0, y1: _apply_tone_color_strip(src_u8[y0:y1], out_u8[y0:y1], params),
        max_workers=4,
    )
    return out_u8


def _apply_clarity_inplace_u8(img_u8: np.ndarray, clarity: float) -> None:
    """Apply midtone local micro-contrast in-place on a contiguous uint8 image using fast blur + strips."""
    h, w = int(img_u8.shape[0]), int(img_u8.shape[1])
    sigma = max(2.0, min(h, w) / 40.0)

    # Large-sigma Gaussian is strictly low-frequency; area-downscale + blur + linear-upscale
    # matches exact float32 GaussianBlur to < 0.7/255 while running ~50x faster on 61MP images.
    if sigma > 12.0 and (h * w) > 2_000_000:
        scale = max(1, int(sigma // 8.0))
        small_w = max(1, w // scale)
        small_h = max(1, h // scale)
        down = cv2.resize(img_u8, (small_w, small_h), interpolation=cv2.INTER_AREA)
        blur_down = cv2.GaussianBlur(down, (0, 0), sigmaX=sigma / float(scale))
        blurred_u8 = cv2.resize(blur_down, (w, h), interpolation=cv2.INTER_LINEAR)
    else:
        blurred_u8 = cv2.GaussianBlur(img_u8, (0, 0), sigmaX=sigma)

    c_amt = np.float32((clarity / 100.0) * 0.45)
    inv_255 = np.float32(1.0 / 255.0)
    zero = np.float32(0.0)
    one = np.float32(1.0)
    four = np.float32(4.0)

    def _clarity_strip(y0: int, y1: int) -> None:
        sh = y1 - y0
        work = np.empty((sh, w, 3), dtype=np.float32)
        blur = np.empty((sh, w, 3), dtype=np.float32)
        np.multiply(img_u8[y0:y1], inv_255, out=work, casting="unsafe")
        np.multiply(blurred_u8[y0:y1], inv_255, out=blur, casting="unsafe")

        luma = np.empty((sh, w), dtype=np.float32)
        tmp = np.empty((sh, w), dtype=np.float32)
        np.multiply(work[..., 0], np.float32(0.299), out=luma)
        np.multiply(work[..., 1], np.float32(0.587), out=tmp)
        luma += tmp
        np.multiply(work[..., 2], np.float32(0.114), out=tmp)
        luma += tmp

        # mid_weight = clip(4 * luma * (1 - luma), 0, 1) * c_amt
        np.subtract(one, luma, out=tmp)
        tmp *= luma
        tmp *= four
        np.clip(tmp, zero, one, out=tmp)
        tmp *= c_amt

        # work = clip(work + (work - blur) * mid_weight * c_amt, 0, 1)
        np.subtract(work, blur, out=blur)
        blur *= tmp[..., None]
        work += blur
        np.clip(work, zero, one, out=work)

        work *= np.float32(255.0)
        np.rint(work, out=work)
        np.clip(work, zero, np.float32(255.0), out=work)
        np.copyto(img_u8[y0:y1], work, casting="unsafe")

    _run_strips(h, w, _clarity_strip, max_workers=4)


def apply_parametric_recipe_fullres(
    rgb_u8: np.ndarray,
    recipe: ParametricRecipe | None,
    *,
    asset_id: int | None = None,
    config: BootstrapConfig | None = None,
) -> np.ndarray:
    """Apply full-resolution CPU-only ParametricRecipe (tone, color, masks, geometry, clarity, LUT)."""
    if recipe is None:
        return np.ascontiguousarray(rgb_u8, dtype=np.uint8)

    params = _build_tone_color_params(recipe)
    has_local_masks = bool(recipe.masks and asset_id is not None and config is not None)
    has_clarity = abs(recipe.clarity) > 1e-4
    has_lut = bool(recipe.lut_id and recipe.lut_strength > 1e-4)

    if has_local_masks:
        # Preserve exact mask coordinate order: Tone & Color -> Local Masks in oriented original space -> Geometry
        assert asset_id is not None and config is not None
        work_u8 = _apply_tone_color_strips(rgb_u8, params) if params.has_any else rgb_u8
        try:
            work_u8 = apply_local_masks_to_rgb(work_u8, recipe.masks, asset_id, config.cache_dir)
        except Exception as exc:
            logger.warning("Local mask compositing skipped for asset %d: %s", asset_id, exc)
        work_u8 = _apply_geometry_u8(work_u8, recipe)
        out_u8 = (
            np.ascontiguousarray(work_u8, dtype=np.uint8).copy()
            if np.shares_memory(work_u8, rgb_u8)
            else np.ascontiguousarray(work_u8, dtype=np.uint8)
        )
    else:
        # Fast path (no local masks): Geometry FIRST on uint8 -> Tone & Color in L2-friendly strips!
        geom_u8 = _apply_geometry_u8(rgb_u8, recipe)
        if params.has_any:
            out_u8 = _apply_tone_color_strips(geom_u8, params)
        elif has_clarity or has_lut:
            out_u8 = (
                np.ascontiguousarray(geom_u8, dtype=np.uint8).copy()
                if np.shares_memory(geom_u8, rgb_u8)
                else np.ascontiguousarray(geom_u8, dtype=np.uint8)
            )
        else:
            return np.ascontiguousarray(geom_u8, dtype=np.uint8)

    # Clarity (midtone local micro-contrast after crop; skipped completely when abs(clarity) <= 1e-4)
    if has_clarity:
        _apply_clarity_inplace_u8(out_u8, float(recipe.clarity))

    # Film 3D LUT (.cube) in cache-friendly strips writing straight back into out_u8
    if has_lut:
        try:
            out_u8 = apply_lut_to_rgb(
                out_u8,
                recipe.lut_id,
                recipe.lut_strength,
                config.data_dir if config is not None else None,
                inplace_u8=True,
            )
        except Exception as exc:
            logger.warning("LUT %r skipped during render for asset %s: %s", recipe.lut_id, asset_id, exc)

    return np.ascontiguousarray(out_u8, dtype=np.uint8)


def _encode_rgb_image(rgb_u8: np.ndarray, fmt: RenderFormat, quality: int) -> bytes:
    """Encode (H, W, 3) uint8 sRGB array to JPEG, PNG, or WebP bytes via pyvips."""
    arr = np.ascontiguousarray(rgb_u8, dtype=np.uint8)
    h, w = int(arr.shape[0]), int(arr.shape[1])
    q = max(60, min(100, int(quality)))
    vimg = pyvips.Image.new_from_memory(arr.data, w, h, 3, "uchar")

    if fmt == "jpeg":
        subsample = (
            pyvips.enums.ForeignSubsample.OFF if q >= 90 else pyvips.enums.ForeignSubsample.AUTO
        )
        return bytes(
            vimg.write_to_buffer(".jpg", Q=q, subsample_mode=subsample, optimize_coding=True)
        )
    if fmt == "png":
        return bytes(vimg.write_to_buffer(".png", compression=6))
    if fmt == "webp":
        return bytes(vimg.write_to_buffer(".webp", Q=q))
    raise ValueError(f"Unsupported render format: {fmt!r}")


def _read_original_software_tags(original_path: Path, exiftool_bin: str) -> tuple[str | None, str | None]:
    """Read EXIF:Software and XMP:CreatorTool strictly read-only from original file via exiftool."""
    try:
        proc = subprocess.run(
            [
                exiftool_bin,
                "-json",
                "-G1",
                "-s",
                "-EXIF:Software",
                "-XMP:CreatorTool",
                str(original_path),
            ],
            capture_output=True,
            text=True,
            timeout=15.0,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None, None
        parsed = json.loads(proc.stdout)
        if not isinstance(parsed, list) or not parsed or not isinstance(parsed[0], dict):
            return None, None
        row = parsed[0]
        software = (
            row.get("IFD0:Software")
            or row.get("EXIF:Software")
            or row.get("ExifIFD:Software")
        )
        creator_tool = (
            row.get("XMP-xmp:CreatorTool")
            or row.get("XMP:CreatorTool")
        )
        sw_str = str(software).strip() if software is not None and str(software).strip() else None
        ct_str = str(creator_tool).strip() if creator_tool is not None and str(creator_tool).strip() else None
        return sw_str, ct_str
    except Exception as exc:
        logger.debug("Failed reading original Software/CreatorTool via exiftool: %s", exc)
        return None, None


def apply_exif_and_software_tag(
    *,
    original_path: Path,
    rendered_path: Path,
    width: int,
    height: int,
    append_mirrormere_exif: bool = True,
) -> str | None:
    """Copy full metadata from original to rendered_path (NEVER mutating original) & append Software tag."""
    orig_resolved = original_path.expanduser().resolve()
    out_resolved = rendered_path.expanduser().resolve()
    if out_resolved == orig_resolved:
        raise RuntimeError("Refusing to write EXIF metadata onto original file!")

    exiftool_bin = shutil.which("exiftool") or next(
        (p for p in ("/usr/bin/vendor_perl/exiftool", "/usr/bin/site_perl/exiftool", "/usr/local/bin/exiftool") if Path(p).is_file()),
        None,
    )
    if not exiftool_bin:
        logger.warning("exiftool not found in PATH; skipping EXIF preservation on %s", rendered_path.name)
        return "Mirrormere" if append_mirrormere_exif else None

    orig_software, orig_creator_tool = _read_original_software_tags(orig_resolved, exiftool_bin)

    cmd = [
        exiftool_bin,
        "-m",
        "-overwrite_original",
        "-TagsFromFile",
        str(orig_resolved),
        "-all:all",
        "-icc_profile",
        "--ThumbnailImage",
        "-Orientation#=1",
        f"-ExifImageWidth={int(width)}",
        f"-ExifImageHeight={int(height)}",
    ]

    result_software_tag: str | None
    if append_mirrormere_exif:
        new_software = append_mirrormere_software(orig_software or orig_creator_tool)
        new_creator_tool = append_mirrormere_software(orig_creator_tool or orig_software)
        cmd.append(f"-EXIF:Software={new_software}")
        cmd.append(f"-XMP:CreatorTool={new_creator_tool}")
        result_software_tag = new_software
    else:
        result_software_tag = orig_software or orig_creator_tool

    cmd.append(str(out_resolved))
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30.0, check=False)
    if proc.returncode != 0:
        logger.warning(
            "exiftool metadata copy exited with code %d for %s: %s",
            proc.returncode,
            rendered_path.name,
            proc.stderr.strip()[:300],
        )
    return result_software_tag


def _write_non_colliding_copy(
    *,
    data: bytes,
    dest_dir: Path,
    stem: str,
    ext: str,
    original_path: Path,
) -> Path:
    """Atomically create a brand-new non-colliding <stem>_Mirrormere[_N].<ext> without ever overwriting."""
    resolved_orig = original_path.expanduser().resolve()
    resolved_dir = dest_dir.expanduser().resolve()
    resolved_dir.mkdir(parents=True, exist_ok=True)

    safe_stem = sanitize_filename_stem(stem)
    tmp_name = f".tmp.mirrormere.{uuid.uuid4().hex[:12]}.{os.getpid()}.{threading.get_ident()}.{ext}"
    tmp_path = resolved_dir / tmp_name

    try:
        with open(tmp_path, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())

        for idx in range(1, 10_000):
            fname = (
                f"{safe_stem}_Mirrormere.{ext}"
                if idx == 1
                else f"{safe_stem}_Mirrormere_{idx}.{ext}"
            )
            candidate = (resolved_dir / fname).resolve()
            if candidate == resolved_orig:
                continue
            if not candidate.is_relative_to(resolved_dir):
                raise ValueError("Resolved export path escapes target directory")
            try:
                os.link(tmp_path, candidate)
                return candidate
            except FileExistsError:
                continue
            except OSError as exc:
                # Filesystems without hardlink support (FAT32/exFAT/SMB) -> fall back to O_CREAT|O_EXCL
                if exc.errno in (errno.EPERM, errno.EXDEV, errno.EOPNOTSUPP, errno.ENOTSUP, errno.ENOSYS):
                    try:
                        fd = os.open(
                            candidate,
                            os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                            0o644,
                        )
                    except FileExistsError:
                        continue
                    try:
                        with os.fdopen(fd, "wb") as out_fh:
                            out_fh.write(data)
                            out_fh.flush()
                            os.fsync(out_fh.fileno())
                        return candidate
                    except Exception:
                        with contextlib.suppress(OSError):
                            candidate.unlink()
                        raise
                raise
        raise RuntimeError("Unable to allocate a unique output filename after 10,000 attempts")
    finally:
        if tmp_path.exists():
            with contextlib.suppress(OSError):
                tmp_path.unlink()


def _validate_custom_export_dir(export_dir: str | None) -> Path:
    if not export_dir or not export_dir.strip():
        raise ValueError("export_dir is required when destination is 'custom_folder'")
    if "\x00" in export_dir:
        raise ValueError("Invalid export_dir path")
    target = Path(export_dir.strip()).expanduser().resolve()
    if target.exists() and not target.is_dir():
        raise ValueError(f"export_dir is not a directory: {target}")
    try:
        target.mkdir(parents=True, exist_ok=True)
    except PermissionError as exc:
        raise PermissionError(f"Cannot create or write to export_dir: {target}") from exc
    except OSError as exc:
        raise ValueError(f"Invalid export_dir {target}: {exc}") from exc
    if not os.access(target, os.W_OK):
        raise PermissionError(f"Export directory is not writable: {target}")
    return target


def _sha256_file_readonly(path: Path) -> str:
    """Compute SHA-256 hex digest of a file strictly using O_RDONLY."""
    digest = hashlib.sha256()
    open_flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(path, open_flags)
    try:
        with os.fdopen(fd, "rb", closefd=False) as fh:
            while True:
                buf = fh.read(512 * 1024)
                if not buf:
                    break
                digest.update(buf)
        return digest.hexdigest()
    finally:
        os.close(fd)


def _backup_original_before_replace(
    config: BootstrapConfig,
    asset_id: int,
    orig_path: Path,
) -> Path:
    """Atomically back up the untouched original into <data_dir>/replaced_originals/<asset_id>/."""
    orig_resolved = orig_path.expanduser().resolve()
    orig_sha = _sha256_file_readonly(orig_resolved)
    orig_prefix = orig_sha[:12]
    orig_name = Path(orig_resolved.name).name

    backup_dir = (config.data_dir / "replaced_originals" / str(int(asset_id))).expanduser().resolve()
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup_path = (backup_dir / f"{orig_prefix}_{orig_name}").resolve()
    if not backup_path.is_relative_to(backup_dir):
        raise ValueError("Resolved safety backup path escapes backup vault")

    orig_size = orig_resolved.stat().st_size
    if backup_path.is_file() and backup_path.stat().st_size == orig_size:
        return backup_path

    tmp_backup = (
        backup_dir
        / f".tmp.backup.{uuid.uuid4().hex[:10]}.{os.getpid()}.{threading.get_ident()}.{orig_name}"
    )
    try:
        shutil.copy2(orig_resolved, tmp_backup)
        # Ensure copied backup bytes are flushed to storage before atomic rename
        fd = os.open(tmp_backup, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0))
        try:
            with contextlib.suppress(OSError):
                os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp_backup, backup_path)
    except Exception:
        if tmp_backup.exists():
            with contextlib.suppress(OSError):
                tmp_backup.unlink()
        raise

    if not backup_path.is_file() or backup_path.stat().st_size != orig_size:
        raise RuntimeError(f"Safety backup verification failed for {orig_resolved.name}")
    return backup_path


def _atomic_replace_original(
    *,
    orig_path: Path,
    data: bytes,
) -> os.stat_result:
    """Write rendered bytes into a hidden sibling temp file, fsync, preserve mode, and os.replace."""
    orig_resolved = orig_path.expanduser().resolve()
    orig_mode = stat.S_IMODE(orig_resolved.stat().st_mode)
    tmp_name = (
        f".tmp.mirrormere.replace.{uuid.uuid4().hex[:12]}"
        f".{os.getpid()}.{threading.get_ident()}{orig_resolved.suffix}"
    )
    tmp_path = orig_resolved.parent / tmp_name

    try:
        with open(tmp_path, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        with contextlib.suppress(OSError):
            os.chmod(tmp_path, orig_mode)
        os.replace(tmp_path, orig_resolved)
    except Exception:
        if tmp_path.exists():
            with contextlib.suppress(OSError):
                tmp_path.unlink()
        raise

    # Best-effort parent directory fsync so rename metadata is durable
    with contextlib.suppress(OSError):
        dir_fd = os.open(orig_resolved.parent, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0))
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)

    return orig_resolved.stat()


def _invalidate_cached_proxies_on_disk(
    config: BootstrapConfig,
    asset_id: int,
    recorded_rel_paths: list[str],
) -> None:
    """Remove all cached proxy/thumbnail files on disk for asset_id across all tiers."""
    proxies_root = config.proxies_dir.expanduser().resolve()
    candidates: set[Path] = set()
    for rel in recorded_rel_paths:
        if rel:
            candidates.add((proxies_root / rel).resolve())
    for tier in PROXY_TIERS:
        candidates.add((proxies_root / proxy_rel_path(int(asset_id), tier)).resolve())

    for path in candidates:
        if not path.is_relative_to(proxies_root):
            continue
        with contextlib.suppress(OSError):
            if path.is_file() or path.is_symlink():
                path.unlink()


_AUX_HDR_DEPTH_MARKERS: tuple[tuple[bytes, str], ...] = (
    (b"hdrgm:", "HDR gain map"),
    (b"http://ns.adobe.com/hdr-gain-map/", "HDR gain map"),
    (b"GainMap", "HDR gain map"),
    (b"ISOGainMap", "ISO HDR gain map"),
    (b"GDepth:", "embedded depth map"),
    (b"http://ns.google.com/photos/1.0/depthmap/", "embedded depth map"),
    (b"PortraitEffectsMatte", "portrait matte data"),
    (b"MPF\x00", "multi-picture auxiliary image (HDR gain map / depth)"),
)


def inspect_in_place_replace_safety(orig_path: Path) -> str | None:
    """Return a human-readable block reason if replacing `orig_path` in-place would strip auxiliary data.

    Protects multi-frame/animated rasters, >8-bit bit depth, alpha channels on non-PNG formats,
    and embedded HDR gain maps / depth maps / portrait mattes (Android Ultra HDR, Apple Gain Map).
    """
    ext_lower = orig_path.suffix.lower()
    try:
        open_flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
        fd = os.open(orig_path, open_flags)
        try:
            with os.fdopen(fd, "rb", closefd=False) as fh:
                head = fh.read(128 * 1024)
                fh.seek(0)
                with Image.open(fh) as im:
                    n_frames = int(getattr(im, "n_frames", 1) or 1)
                    if n_frames > 1:
                        return "multi-frame or animated image"
                    if im.mode in ("I;16", "I;16B", "I;16L", "I", "F", "RGB;16", "RGBA;16"):
                        return "high bit-depth (>8-bit) pixel data"
                    if "A" in im.getbands() and ext_lower != ".png":
                        return "transparency / alpha channel"
                    icc = im.info.get("icc_profile") or b""
                    if isinstance(icc, (bytes, bytearray)) and any(
                        tok in icc for tok in (b"2100", b"PQ", b"HLG")
                    ):
                        return "HDR color transfer profile"
        finally:
            os.close(fd)
    except Exception as exc:
        logger.debug("Auxiliary safety inspection skipped for %s: %s", orig_path.name, exc)
        return None

    for marker, reason in _AUX_HDR_DEPTH_MARKERS:
        if marker in head:
            return reason
    return None


def render_and_save_version(
    db: Database,
    config: BootstrapConfig,
    asset_id: int,
    req: RenderVersionRequest,
) -> RenderVersionResponse:
    """Render full-res edited copy (0 MiB VRAM), preserve EXIF + append Software tag, and save."""
    if req.destination == "replace_original" and not req.confirm_replace_original:
        raise ValueError(
            "Replacing the original file requires explicit confirmation (confirm_replace_original=true)."
        )

    with db.read_conn() as rconn:
        row = rconn.execute(
            """
            SELECT a.id, a.library_id, a.rel_path, a.filename, a.stem, a.media_type, a.is_raw,
                   l.root_path
            FROM assets a
            JOIN libraries l ON l.id = a.library_id
            WHERE a.id = ?
            """,
            (int(asset_id),),
        ).fetchone()
        if row is None:
            raise ValueError(f"Asset {asset_id} not found")
        active_stack = get_active_edit_stack(rconn, int(asset_id))
        proxy_rows = rconn.execute(
            "SELECT rel_path FROM asset_proxies WHERE asset_id = ?",
            (int(asset_id),),
        ).fetchall()

    library_id = int(row["library_id"])
    root_path = Path(str(row["root_path"])).expanduser().resolve()
    orig_path = (root_path / str(row["rel_path"])).resolve()
    if not orig_path.is_relative_to(root_path) or not orig_path.is_file():
        raise FileNotFoundError(f"Original file not found on disk for asset {asset_id}")

    orig_stem = str(row["stem"] or orig_path.stem)
    media_type = str(row["media_type"] or "photo")
    is_raw = bool(row["is_raw"])
    effective_format: RenderFormat = req.format

    # Pre-validate destination constraints & permissions before heavy full-resolution rendering
    custom_dir: Path | None = None
    if req.destination == "custom_folder":
        custom_dir = _validate_custom_export_dir(req.export_dir)
    elif req.destination == "alongside_original" and not os.access(orig_path.parent, os.W_OK):
        raise PermissionError(
            f"Original photo folder is read-only ({orig_path.parent}); choose 'Save inside Mirrormere' or another folder."
        )
    elif req.destination == "replace_original":
        orig_ext_lower = orig_path.suffix.lower()
        if media_type != "photo" or is_raw or orig_ext_lower not in _REPLACEABLE_EXT_FORMAT:
            ext_label = orig_ext_lower or media_type
            raise ValueError(
                f"Cannot replace original file '{orig_path.name}' ({ext_label}) in-place: "
                "RAW, HEIC, video, and non-raster originals are protected. "
                "Use 'Create new file next to original' instead."
            )
        if not os.access(orig_path.parent, os.W_OK) or not os.access(orig_path, os.W_OK):
            raise PermissionError(
                f"Original file or folder is read-only ({orig_path}); choose 'Create new file next to original' or 'Save inside Mirrormere'."
            )
        aux_block_reason = inspect_in_place_replace_safety(orig_path)
        if aux_block_reason is not None:
            raise ValueError(
                f"Cannot replace original file '{orig_path.name}' in-place because it contains "
                f"{aux_block_reason} that 8-bit sRGB export would discard. "
                "Use 'Create new file next to original' instead."
            )
        # Always match output format strictly to the original file extension
        effective_format = _REPLACEABLE_EXT_FORMAT[orig_ext_lower]

    # 1. Decode full-res strictly read-only & apply saved parametric recipe
    rgb_u8 = _load_fullres_rgb_readonly(
        db,
        config,
        asset_id=int(asset_id),
        src_path=orig_path,
        media_type=media_type,
        is_raw=is_raw,
    )
    recipe = active_stack.recipe if active_stack is not None else None
    rendered_u8 = apply_parametric_recipe_fullres(
        rgb_u8,
        recipe,
        asset_id=int(asset_id),
        config=config,
    )
    del rgb_u8
    out_h, out_w = int(rendered_u8.shape[0]), int(rendered_u8.shape[1])
    encoded_bytes = _encode_rgb_image(rendered_u8, effective_format, req.quality)
    del rendered_u8

    # 2. Always write managed copy under <data_dir>/variants/<asset_id>/ and apply EXIF on temp file
    ext = _FORMAT_EXT[effective_format]
    safe_stem = sanitize_filename_stem(orig_stem)
    short_uid = uuid.uuid4().hex[:10]
    managed_filename = f"{safe_stem}_Mirrormere_{short_uid}.{ext}"
    rel_path = f"{int(asset_id)}/{managed_filename}"
    managed_path = (config.variants_dir / rel_path).resolve()
    managed_path.parent.mkdir(parents=True, exist_ok=True)
    if managed_path == orig_path:
        raise RuntimeError("Managed variant path collided with original path")

    tmp_managed = (
        managed_path.parent
        / f".tmp.{short_uid}.{os.getpid()}.{threading.get_ident()}.{ext}"
    )
    software_tag: str | None = None
    try:
        with open(tmp_managed, "wb") as fh:
            fh.write(encoded_bytes)
            fh.flush()
            os.fsync(fh.fileno())

        software_tag = apply_exif_and_software_tag(
            original_path=orig_path,
            rendered_path=tmp_managed,
            width=out_w,
            height=out_h,
            append_mirrormere_exif=bool(req.append_mirrormere_exif),
        )
        final_bytes = _read_bytes_readonly(tmp_managed)
        os.replace(tmp_managed, managed_path)
    except Exception:
        if tmp_managed.exists():
            with contextlib.suppress(OSError):
                tmp_managed.unlink()
        raise

    byte_size = len(final_bytes)
    sha256_hex = hashlib.sha256(final_bytes).hexdigest()

    # 3. Optional secondary destination write or gated atomic replace (with lossless safety backup)
    saved_path = managed_path
    display_filename = f"{safe_stem}_Mirrormere.{ext}"
    sibling_to_ingest: Path | None = None
    backup_path: Path | None = None
    replaced_stat: os.stat_result | None = None
    replaced_quick_hash: int | None = None

    if req.destination == "alongside_original":
        saved_path = _write_non_colliding_copy(
            data=final_bytes,
            dest_dir=orig_path.parent,
            stem=orig_stem,
            ext=ext,
            original_path=orig_path,
        )
        display_filename = saved_path.name
        sibling_to_ingest = saved_path
    elif req.destination == "custom_folder":
        assert custom_dir is not None
        saved_path = _write_non_colliding_copy(
            data=final_bytes,
            dest_dir=custom_dir,
            stem=orig_stem,
            ext=ext,
            original_path=orig_path,
        )
        display_filename = saved_path.name
    elif req.destination == "replace_original":
        # Zero-regret safety backup BEFORE touching original on disk
        backup_path = _backup_original_before_replace(config, int(asset_id), orig_path)
        replaced_stat = _atomic_replace_original(orig_path=orig_path, data=final_bytes)
        with contextlib.suppress(Exception):
            from mirrormere.worker.handlers.scanner import compute_quick_hash_64

            replaced_quick_hash = compute_quick_hash_64(orig_path)
        _invalidate_cached_proxies_on_disk(
            config,
            int(asset_id),
            [str(r["rel_path"]) for r in proxy_rows],
        )
        saved_path = orig_path
        display_filename = orig_path.name

    # 4. Record managed variant in asset_variants (+ refresh catalog/proxies or enqueue sibling ingest)
    clean_label = (req.label or "").strip() or (
        active_stack.note.strip() if active_stack is not None and active_stack.note else None
    ) or "Edited Version"

    with db.write_tx() as wconn:
        variant = create_asset_variant(
            wconn,
            asset_id=int(asset_id),
            variant_type="rendered_export",
            rel_path=rel_path,
            width=out_w,
            height=out_h,
            byte_size=byte_size,
            sha256=sha256_hex,
            fmt=effective_format,
            model_id="mirrormere-darkroom",
            prompt_text=clean_label,
            is_ai_generated=False,
            status="accepted",
            is_active=True,
        )
        if sibling_to_ingest is not None:
            enqueue_job(
                wconn,
                lane="ingest_fast",
                job_type="ingest_asset",
                dedupe_key=f"ingest_asset:{library_id}:{sibling_to_ingest.as_posix()}",
                priority=50,
                payload={"library_id": library_id, "path": str(sibling_to_ingest)},
            )
        if req.destination == "replace_original" and replaced_stat is not None:
            aspect_ratio = round(out_w / out_h, 6) if out_h > 0 else None
            wconn.execute(
                """
                UPDATE assets
                SET file_size = ?,
                    sha256 = ?,
                    width = ?,
                    height = ?,
                    aspect_ratio = ?,
                    orientation = 1,
                    mtime_ns = ?,
                    ctime_ns = ?,
                    inode = ?,
                    quick_hash_64 = COALESCE(?, quick_hash_64),
                    phash_64 = NULL,
                    dhash_64 = NULL,
                    sharpness_score = NULL,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                (
                    int(replaced_stat.st_size),
                    sha256_hex,
                    out_w,
                    out_h,
                    aspect_ratio,
                    int(replaced_stat.st_mtime_ns),
                    int(replaced_stat.st_ctime_ns),
                    int(replaced_stat.st_ino),
                    replaced_quick_hash,
                    int(asset_id),
                ),
            )
            wconn.execute("DELETE FROM asset_proxies WHERE asset_id = ?", (int(asset_id),))
            enqueue_job(
                wconn,
                lane="thumbs",
                job_type="thumb_gen",
                dedupe_key=f"thumb_gen:{int(asset_id)}:replace:{int(replaced_stat.st_mtime_ns)}",
                priority=10,
                asset_id=int(asset_id),
                payload={"tiers": ["micro_320", "grid_640", "loupe_2560"]},
            )

    return RenderVersionResponse(
        variant=variant,
        saved_path=str(saved_path),
        filename=display_filename,
        destination=req.destination,
        format=effective_format,
        width=out_w,
        height=out_h,
        byte_size=byte_size,
        software_tag=software_tag,
        backup_path=str(backup_path) if backup_path is not None else None,
    )
