"""Canonical 32-bit float linear scene-referred darkroom color pipeline.

Inspired by RAWmakase & LightCraft:
- Decodes RAW via rawpy/LibRaw 16-bit linear (strictly O_RDONLY) preserving >1.0 highlight headroom.
- Decodes JPEG/HEIC/PNG/WebP/16-bit TIFF via pyvips -> sRGB -> linear float32 without premature 8-bit quantization.
- Executes exposure + filmic highlight shoulder, Bradford LMS white balance, O(N) Guided Filter
  log-luminance highlights & shadows, tone curves, 8-channel HSL, 3-way color grading, dehaze,
  selective masks, geometry, texture, clarity, defringe, shadow-tapered unsharp mask sharpening,
  vignette, film grain, spot-heal/clone, and float32 trilinear 3D LUTs before one final sRGB encode.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import logging
import math
import os
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import cv2
import numpy as np
import pyvips
from PIL import Image, ImageOps

from mirrormere.models import (
    ColorGradingWheels,
    HslAdjustments,
    ParametricRecipe,
    SpotHealStroke,
    ToneCurveParametric,
)

if TYPE_CHECKING:
    from mirrormere.config import BootstrapConfig
    from mirrormere.imaging.lens_optics import LensMetadata

logger = logging.getLogger(__name__)

_FALLBACK_RAW_SEMAPHORE = threading.Semaphore(2)


def _get_raw_semaphore() -> threading.Semaphore:
    try:
        from mirrormere.worker.handlers.proxies import _RAW_SEMAPHORE

        return _RAW_SEMAPHORE
    except Exception:
        return _FALLBACK_RAW_SEMAPHORE

_READ_BUFFER_LIMIT_BYTES = 128 * 1024 * 1024

# Exact IEC 61966-2-1 sRGB <-> Linear lookup for uint8 inputs (L1-cache fast path)
_U8_GRID = np.arange(256, dtype=np.float32) / np.float32(255.0)
_SRGB_THRESHOLD = np.float32(0.04045)
_SRGB_U8_TO_LINEAR_LUT: np.ndarray = np.where(
    _U8_GRID <= _SRGB_THRESHOLD,
    _U8_GRID / np.float32(12.92),
    np.power((_U8_GRID + np.float32(0.055)) / np.float32(1.055), np.float32(2.4)),
).astype(np.float32)

# Linear sRGB (D65) <-> CIE XYZ (D65) matrices
_SRGB_TO_XYZ = np.array(
    [
        [0.4124564, 0.3575761, 0.1804375],
        [0.2126729, 0.7151522, 0.0721750],
        [0.0193339, 0.1191920, 0.9503041],
    ],
    dtype=np.float64,
)
_XYZ_TO_SRGB = np.linalg.inv(_SRGB_TO_XYZ)

# Bradford cone response chromatic-adaptation matrix (Lindbloom / ICC standard)
_BRADFORD = np.array(
    [
        [0.8951000, 0.2664000, -0.1614000],
        [-0.7502000, 1.7135000, 0.0367000],
        [0.0389000, -0.0685000, 1.0296000],
    ],
    dtype=np.float64,
)
_BRADFORD_INV = np.linalg.inv(_BRADFORD)

# 8-channel HSL centers in degrees (Lightroom / Camera Raw order)
_HSL_CHANNELS: tuple[tuple[str, float, float], ...] = (
    ("red", 0.0, 30.0),
    ("orange", 30.0, 30.0),
    ("yellow", 60.0, 35.0),
    ("green", 120.0, 50.0),
    ("aqua", 180.0, 45.0),
    ("blue", 240.0, 45.0),
    ("purple", 280.0, 35.0),
    ("magenta", 320.0, 40.0),
)


# ============================================================================
# Transfer Functions (IEC 61966-2-1 sRGB <-> Linear Light)
# ============================================================================


def srgb_to_linear(arr: np.ndarray) -> np.ndarray:
    """Convert sRGB [0, 1] float (or uint8/uint16) array to continuous float32 linear light."""
    if arr.dtype == np.uint8:
        return np.ascontiguousarray(_SRGB_U8_TO_LINEAR_LUT[arr], dtype=np.float32)
    if arr.dtype == np.uint16:
        f = arr.astype(np.float32) * np.float32(1.0 / 65535.0)
    else:
        f = np.asarray(arr, dtype=np.float32)
    c = np.maximum(f, np.float32(0.0))
    return np.where(
        c <= np.float32(0.04045),
        c / np.float32(12.92),
        np.power((c + np.float32(0.055)) / np.float32(1.055), np.float32(2.4)),
    ).astype(np.float32, copy=False)


def linear_to_srgb(arr: np.ndarray, *, clip_max: float | None = 1.0) -> np.ndarray:
    """Convert float32 linear light to sRGB float32 (clamping [0, clip_max] when clip_max is set)."""
    f = np.asarray(arr, dtype=np.float32)
    c = np.clip(f, np.float32(0.0), np.float32(clip_max)) if clip_max is not None else np.maximum(f, np.float32(0.0))
    return np.where(
        c <= np.float32(0.0031308),
        c * np.float32(12.92),
        np.float32(1.055) * np.power(np.maximum(c, np.float32(1e-12)), np.float32(1.0 / 2.4)) - np.float32(0.055),
    ).astype(np.float32, copy=False)


def _linear_to_srgb_u8(arr: np.ndarray) -> np.ndarray:
    srgb = linear_to_srgb(arr, clip_max=1.0)
    srgb = np.clip(np.rint(srgb * np.float32(255.0)), np.float32(0.0), np.float32(255.0))
    return np.ascontiguousarray(srgb, dtype=np.uint8)


def _smoothstep(edge0: float, edge1: float, x: np.ndarray) -> np.ndarray:
    denom = max(edge1 - edge0, 1e-6)
    t = np.clip((x - np.float32(edge0)) / np.float32(denom), np.float32(0.0), np.float32(1.0))
    return t * t * (np.float32(3.0) - np.float32(2.0) * t)


def _read_bytes_readonly(path: Path) -> bytes:
    """Read a file strictly using O_RDONLY (never opens originals with any write flag)."""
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


# ============================================================================
# Strictly Read-Only 16-bit/Float32 Linear Decoders
# ============================================================================


def decode_raw_linear_f32(
    src_path: Path,
    *,
    color_space: Literal["srgb", "prophoto", "rec2020"] = "srgb",
    preserve_headroom: bool = True,
) -> np.ndarray:
    """Decode a camera RAW file strictly read-only into float32 linear light [0, inf).

    Uses rawpy/LibRaw 16-bit linear (`output_bps=16, gamma=(1, 1), no_auto_bright=False,
    bright=0.45`, rescaled `* 2.0 / 65535.0`) so exported & AI-denoised RAWs match the
    auto-brightened Loupe/Timeline preview brightness 1:1 while preserving a full stop of
    unclipped >1.0 highlight headroom and neutral `HighlightMode.Clip` highlights (zero
    magenta cast).
    """
    import rawpy  # type: ignore[import-not-found]

    cs_map = {
        "srgb": rawpy.ColorSpace.sRGB,
        "prophoto": rawpy.ColorSpace.ProPhoto,
        "rec2020": rawpy.ColorSpace.Rec2020,
    }
    out_color = cs_map.get(color_space, rawpy.ColorSpace.sRGB)
    raw_bytes = _read_bytes_readonly(src_path)

    with _get_raw_semaphore(), rawpy.imread(io.BytesIO(raw_bytes)) as raw:
        if preserve_headroom:
            try:
                # NOTE: Never use `HighlightMode.Blend` with exposure correction (causes severe
                # magenta/pink highlight cast on Sony/Canon/Nikon RAWs), and never use
                # `no_auto_bright=True` (leaves Sony/concert RAWs ~1.5 stops dark & washed out
                # compared to the Loupe pyvips/embedded preview). `no_auto_bright=False` with
                # `bright=0.45` and `* 2.0` matches Loupe brightness while retaining [0, 2.0]
                # linear headroom for highlight recovery.
                rgb16 = raw.postprocess(
                    output_bps=16,
                    gamma=(1, 1),
                    no_auto_bright=False,
                    bright=0.45,
                    use_camera_wb=True,
                    output_color=out_color,
                    highlight_mode=rawpy.HighlightMode.Clip,
                )
                return np.ascontiguousarray(
                    rgb16[:, :, :3].astype(np.float32) * np.float32(2.0 / 65535.0),
                    dtype=np.float32,
                )
            except Exception as exc:
                logger.debug("rawpy headroom decode fallback for %s: %s", src_path.name, exc)

        rgb16 = raw.postprocess(
            output_bps=16,
            gamma=(1, 1),
            no_auto_bright=False,
            bright=0.90,
            use_camera_wb=True,
            output_color=out_color,
            highlight_mode=rawpy.HighlightMode.Clip,
        )
        return np.ascontiguousarray(
            rgb16[:, :, :3].astype(np.float32) * np.float32(1.0 / 65535.0),
            dtype=np.float32,
        )


def _vips_to_linear_f32(vimg: pyvips.Image) -> np.ndarray:
    """Convert any EXIF-oriented pyvips image to float32 linear sRGB without 8-bit quantization."""
    img = vimg
    is_high_bit = img.format in ("ushort", "short", "uint", "int", "float", "double")
    target_depth = 16 if is_high_bit else 8

    try:
        if img.get_typeof("icc-profile-data") != 0:
            img = img.icc_transform("srgb", embedded=True, depth=target_depth)
        elif img.interpretation not in ("srgb", "rgb16", "b-w", "grey16"):
            img = img.colourspace("rgb16" if is_high_bit else "srgb")
    except Exception as exc:
        logger.debug("pyvips ICC/colourspace transform skipped: %s", exc)
        with contextlib.suppress(Exception):
            if img.interpretation not in ("srgb", "rgb16"):
                img = img.colourspace("rgb16" if is_high_bit else "srgb")

    if img.bands == 1:
        img = img.colourspace("rgb16" if img.format == "ushort" else "srgb")
    elif img.bands == 2:
        img = img.extract_band(0).colourspace("rgb16" if img.format == "ushort" else "srgb")
    elif img.bands == 4:
        img = img.flatten(background=[0, 0, 0])
    elif img.bands > 4:
        img = img.extract_band(0, n=3)

    h, w, bands = int(img.height), int(img.width), int(img.bands)
    if img.format == "ushort":
        raw = img.write_to_memory()
        arr16 = np.frombuffer(raw, dtype=np.uint16).reshape((h, w, bands))
        if bands == 1:
            arr16 = np.repeat(arr16, 3, axis=2)
        return srgb_to_linear(np.ascontiguousarray(arr16[:, :, :3]))
    if img.format == "float":
        raw = img.write_to_memory()
        arrf = np.frombuffer(raw, dtype=np.float32).reshape((h, w, bands))
        if bands == 1:
            arrf = np.repeat(arrf, 3, axis=2)
        arrf = np.ascontiguousarray(arrf[:, :, :3])
        if float(np.max(arrf)) > 1.5:
            arrf = arrf * np.float32(1.0 / 255.0)
        return srgb_to_linear(arrf)

    if img.format != "uchar":
        img = img.cast("uchar")
    raw = img.write_to_memory()
    arr8 = np.frombuffer(raw, dtype=np.uint8).reshape((h, w, bands))
    if bands == 1:
        arr8 = np.repeat(arr8, 3, axis=2)
    return srgb_to_linear(np.ascontiguousarray(arr8[:, :, :3]))


def decode_image_linear_f32(
    src_path: Path,
    *,
    is_raw: bool = False,
    color_space: Literal["srgb", "prophoto", "rec2020"] = "srgb",
) -> np.ndarray:
    """Decode RAW or standard image (JPEG/HEIC/PNG/WebP/16-bit TIFF) strictly O_RDONLY into linear float32."""
    if is_raw:
        try:
            return decode_raw_linear_f32(src_path, color_space=color_space)
        except Exception as exc:
            logger.debug("rawpy decode failed for %s, falling back to pyvips: %s", src_path.name, exc)
        try:
            with _get_raw_semaphore():
                vimg = pyvips.Image.new_from_file(str(src_path), access="sequential").autorot()
                return _vips_to_linear_f32(vimg)
        except Exception as exc:
            logger.debug("pyvips RAW fallback failed for %s: %s", src_path.name, exc)

    file_size = src_path.stat().st_size
    raw_bytes: bytes | None = None
    if file_size <= _READ_BUFFER_LIMIT_BYTES:
        raw_bytes = _read_bytes_readonly(src_path)
        try:
            vimg = pyvips.Image.new_from_buffer(raw_bytes, "").autorot()
            return _vips_to_linear_f32(vimg)
        except Exception as exc:
            logger.debug("pyvips buffer decode failed for %s, trying Pillow: %s", src_path.name, exc)
    else:
        try:
            vimg = pyvips.Image.new_from_file(str(src_path), access="sequential").autorot()
            return _vips_to_linear_f32(vimg)
        except Exception as exc:
            logger.debug("pyvips file decode failed for %s, trying Pillow: %s", src_path.name, exc)

    prev_max = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = max(prev_max or 0, 250_000_000)
    try:
        if raw_bytes is not None:
            with Image.open(io.BytesIO(raw_bytes)) as im:
                oriented = ImageOps.exif_transpose(im).convert("RGB")
                return srgb_to_linear(np.ascontiguousarray(np.asarray(oriented, dtype=np.uint8)))
        open_flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
        fd = os.open(src_path, open_flags)
        try:
            with os.fdopen(fd, "rb", closefd=False) as fh, Image.open(fh) as im:
                oriented = ImageOps.exif_transpose(im).convert("RGB")
                return srgb_to_linear(np.ascontiguousarray(np.asarray(oriented, dtype=np.uint8)))
        finally:
            os.close(fd)
    finally:
        Image.MAX_IMAGE_PIXELS = prev_max


# ============================================================================
# Fast O(N) Box-Filter Guided Filter (He, Sun & Tang / Fast Guided Filter)
# ============================================================================


def guided_filter_gray(
    guide: np.ndarray,
    src: np.ndarray,
    *,
    radius: int = 16,
    eps: float = 0.04,
) -> np.ndarray:
    """Fast O(N) edge-preserving guided filter on 2D float32 arrays via OpenCV boxFilter."""
    guide_f = np.ascontiguousarray(guide, dtype=np.float32)
    src_f = np.ascontiguousarray(src, dtype=np.float32)
    h, w = guide_f.shape[:2]
    r = max(1, min(int(radius), max(1, min(h, w) // 2)))
    if h < 4 or w < 4:
        return src_f.copy()

    # Subsampled Fast Guided Filter for large radii on high-megapixel images
    subsample = 1
    if r >= 20 and (h * w) > 1_500_000:
        subsample = max(2, min(8, r // 8))

    if subsample > 1:
        sw = max(4, w // subsample)
        sh = max(4, h // subsample)
        sr = max(1, r // subsample)
        k = (2 * sr + 1, 2 * sr + 1)
        g_s = cv2.resize(guide_f, (sw, sh), interpolation=cv2.INTER_AREA)
        p_s = cv2.resize(src_f, (sw, sh), interpolation=cv2.INTER_AREA) if src_f is not guide_f else g_s
        mean_i = cv2.boxFilter(g_s, cv2.CV_32F, k, borderType=cv2.BORDER_REFLECT_101)
        mean_p = mean_i if p_s is g_s else cv2.boxFilter(p_s, cv2.CV_32F, k, borderType=cv2.BORDER_REFLECT_101)
        corr_i = cv2.boxFilter(g_s * g_s, cv2.CV_32F, k, borderType=cv2.BORDER_REFLECT_101)
        corr_ip = corr_i if p_s is g_s else cv2.boxFilter(g_s * p_s, cv2.CV_32F, k, borderType=cv2.BORDER_REFLECT_101)
        var_i = np.maximum(corr_i - mean_i * mean_i, np.float32(0.0))
        cov_ip = corr_ip - mean_i * mean_p
        a_s = cov_ip / (var_i + np.float32(eps))
        b_s = mean_p - a_s * mean_i
        mean_a_s = cv2.boxFilter(a_s, cv2.CV_32F, k, borderType=cv2.BORDER_REFLECT_101)
        mean_b_s = cv2.boxFilter(b_s, cv2.CV_32F, k, borderType=cv2.BORDER_REFLECT_101)
        mean_a = cv2.resize(mean_a_s, (w, h), interpolation=cv2.INTER_LINEAR)
        mean_b = cv2.resize(mean_b_s, (w, h), interpolation=cv2.INTER_LINEAR)
        return (mean_a * guide_f + mean_b).astype(np.float32, copy=False)

    k = (2 * r + 1, 2 * r + 1)
    mean_i = cv2.boxFilter(guide_f, cv2.CV_32F, k, borderType=cv2.BORDER_REFLECT_101)
    mean_p = mean_i if src_f is guide_f else cv2.boxFilter(src_f, cv2.CV_32F, k, borderType=cv2.BORDER_REFLECT_101)
    corr_i = cv2.boxFilter(guide_f * guide_f, cv2.CV_32F, k, borderType=cv2.BORDER_REFLECT_101)
    corr_ip = corr_i if src_f is guide_f else cv2.boxFilter(guide_f * src_f, cv2.CV_32F, k, borderType=cv2.BORDER_REFLECT_101)
    var_i = np.maximum(corr_i - mean_i * mean_i, np.float32(0.0))
    cov_ip = corr_ip - mean_i * mean_p
    a = cov_ip / (var_i + np.float32(eps))
    b = mean_p - a * mean_i
    mean_a = cv2.boxFilter(a, cv2.CV_32F, k, borderType=cv2.BORDER_REFLECT_101)
    mean_b = cv2.boxFilter(b, cv2.CV_32F, k, borderType=cv2.BORDER_REFLECT_101)
    return (mean_a * guide_f + mean_b).astype(np.float32, copy=False)


# ============================================================================
# Bradford LMS Chromatic Adaptation White Balance
# ============================================================================


def _kelvin_to_xy(temp_k: float, tint_duv: float = 0.0) -> tuple[float, float]:
    """Compute CIE 1931 chromaticity (x, y) on the Planckian/daylight locus with Duv tint offset."""
    t = max(2000.0, min(15000.0, float(temp_k)))
    # Kang / Kim Planckian locus approximation (continuous across 1667K..25000K)
    if t <= 4000.0:
        x = (-0.2661239e9 / (t**3)) - (0.2343589e6 / (t**2)) + (0.8776956e3 / t) + 0.179910
    else:
        x = (-3.0258469e9 / (t**3)) + (2.1070379e6 / (t**2)) + (0.2226347e3 / t) + 0.240390

    if t <= 2222.0:
        y = -1.1063814 * (x**3) - 1.34811020 * (x**2) + 2.18555832 * x - 0.20219683
    elif t <= 4000.0:
        y = -0.9549476 * (x**3) - 1.37418593 * (x**2) + 2.09137015 * x - 0.16748867
    else:
        y = 3.0817580 * (x**3) - 5.87338670 * (x**2) + 3.75112997 * x - 0.37001483

    # Perpendicular tint shift along green-magenta axis (positive tint = magenta => lower y in src)
    y = max(0.05, min(0.85, y + float(tint_duv)))
    return float(x), float(y)


def _xy_to_xyz(x: float, y: float) -> np.ndarray:
    return np.array([x / y, 1.0, (1.0 - x - y) / y], dtype=np.float64)


def bradford_wb_matrix(
    *,
    temperature_k: int | None = None,
    temp_shift: float = 0.0,
    tint: float = 0.0,
    ref_kelvin: float = 5500.0,
) -> np.ndarray:
    """Compute a 3x3 linear sRGB chromatic-adaptation matrix via Bradford LMS cone space.

    - Positive `temp_shift` (or `temperature_k > ref_kelvin`) warms the image (boosts red, reduces blue).
    - Positive `tint` shifts toward magenta; negative `tint` shifts toward green.
    - Neutral inputs return the exact 3x3 identity matrix.
    """
    warm_norm = float(temp_shift) / 100.0
    if abs(warm_norm) > 1e-4:
        # Map [-100, +100] -> ~[3000K, 9000K] around ref_kelvin (5500K) smoothly in mired space
        ref_mired = 1_000_000.0 / ref_kelvin
        src_mired = max(85.0, min(420.0, ref_mired - warm_norm * 105.0))
        src_k = 1_000_000.0 / src_mired
    elif temperature_k is not None:
        src_k = max(2000.0, min(12000.0, float(temperature_k)))
    else:
        src_k = ref_kelvin

    tint_norm = float(tint) / 100.0
    if abs(src_k - ref_kelvin) < 1.0 and abs(tint_norm) < 1e-4:
        return np.eye(3, dtype=np.float32)

    # Positive tint -> magenta -> adapt away green excess (+duv in source white)
    src_xy = _kelvin_to_xy(src_k, tint_duv=tint_norm * 0.045)
    dst_xy = _kelvin_to_xy(ref_kelvin, tint_duv=0.0)

    src_xyz = _xy_to_xyz(*src_xy)
    dst_xyz = _xy_to_xyz(*dst_xy)

    lms_src = _BRADFORD @ src_xyz
    lms_dst = _BRADFORD @ dst_xyz
    scale = np.clip(lms_dst / np.maximum(lms_src, 1e-6), 0.25, 4.0)

    adapt_xyz = _BRADFORD_INV @ np.diag(scale) @ _BRADFORD
    mat_rgb = _XYZ_TO_SRGB @ adapt_xyz @ _SRGB_TO_XYZ
    return mat_rgb.astype(np.float32)


# ============================================================================
# Geometry, Spot-Heal / Clone, Tone, Color & Detail Operations (float32)
# ============================================================================


def _largest_rotated_inscribed_rect(w: int, h: int, angle_rad: float) -> tuple[int, int]:
    """Return the largest axis-aligned inscribed rectangle preserving the image's aspect ratio.

    Guarantees zero black/out-of-bounds diagonal wedges at any straighten angle while keeping
    aspect ratio and normalized crop coordinates 1-to-1 identical with the live WebGL preview.
    """
    if w <= 0 or h <= 0:
        return max(1, w), max(1, h)
    theta = abs(angle_rad) % (math.pi / 2.0)
    if theta < 1e-6:
        return w, h

    aspect = max(w / h, h / w)
    scale = math.cos(theta) + aspect * math.sin(theta)
    wr = max(1, min(w, int(math.floor(w / scale))))
    hr = max(1, min(h, int(math.floor(h / scale))))
    return wr, hr


def _apply_geometry(img: np.ndarray, recipe: ParametricRecipe) -> np.ndarray:
    """Apply rotation_90, flips, straighten (inscribed crop, no black corners), and crop."""
    work = img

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
        work = np.ascontiguousarray(work[y1:y2, x1:x2, :])

    return work


def _apply_spot_heals_linear(work: np.ndarray, strokes: list[SpotHealStroke]) -> np.ndarray:
    """Apply local Spot-Heal (OpenCV Telea inpainting on tight ROI) or feathered Clone strokes."""
    if not strokes:
        return work
    h, w = work.shape[:2]
    min_dim = float(min(h, w))
    out = work.copy()

    for stroke in strokes:
        if stroke.opacity <= 1e-4:
            continue
        cx = int(round(float(stroke.x) * (w - 1)))
        cy = int(round(float(stroke.y) * (h - 1)))
        rad = max(2, int(round(float(stroke.radius) * min_dim)))
        pad = max(8, rad * 2)

        x0 = max(0, cx - rad - pad)
        y0 = max(0, cy - rad - pad)
        x1 = min(w, cx + rad + pad + 1)
        y1 = min(h, cy + rad + pad + 1)
        rw, rh = x1 - x0, y1 - y0
        if rw < 3 or rh < 3:
            continue

        lcx, lcy = cx - x0, cy - y0
        mask = np.zeros((rh, rw), dtype=np.uint8)
        cv2.circle(mask, (lcx, lcy), rad, 255, -1)

        if stroke.mode == "clone" and stroke.source_x is not None and stroke.source_y is not None:
            sx = int(round(float(stroke.source_x) * (w - 1)))
            sy = int(round(float(stroke.source_y) * (h - 1)))
            dx = sx - cx
            dy = sy - cy
            ys, xs = np.mgrid[y0:y1, x0:x1]
            src_xs = np.clip(xs + dx, 0, w - 1)
            src_ys = np.clip(ys + dy, 0, h - 1)
            healed_roi = out[src_ys, src_xs]
        else:
            # OpenCV Telea inpainting in perceptual normalized space inside tight ROI
            roi_lin = out[y0:y1, x0:x1]
            roi_max = max(1.0, float(np.max(roi_lin)))
            roi_srgb = linear_to_srgb(roi_lin / np.float32(roi_max), clip_max=1.0)
            roi_u8 = np.clip(np.rint(roi_srgb * 255.0), 0, 255).astype(np.uint8)
            inpainted_u8 = cv2.inpaint(roi_u8, mask, max(3.0, float(rad) * 0.65), cv2.INPAINT_TELEA)
            healed_roi = srgb_to_linear(inpainted_u8) * np.float32(roi_max)

        alpha = mask.astype(np.float32) * np.float32(1.0 / 255.0)
        if stroke.feather > 1e-3:
            sigma = max(0.6, float(stroke.feather) * float(rad) * 0.6)
            alpha = cv2.GaussianBlur(alpha, (0, 0), sigmaX=sigma)
        alpha = np.clip(alpha * np.float32(stroke.opacity), 0.0, 1.0)[..., None]
        out[y0:y1, x0:x1] = out[y0:y1, x0:x1] * (np.float32(1.0) - alpha) + healed_roi * alpha

    return out


def _apply_filmic_shoulder(work: np.ndarray, *, knee: float = 0.55) -> np.ndarray:
    """Apply C1-continuous monotonic rational highlight shoulder mapping [knee, inf) -> [knee, 1.0)."""
    k = np.float32(knee)
    headroom = np.float32(1.0 - knee)
    above = work > k
    if not np.any(above):
        return work
    excess = np.maximum(work - k, np.float32(0.0))
    rolled = k + headroom * (excess / (excess + headroom))
    return np.where(above, rolled, work).astype(np.float32, copy=False)


def _apply_guided_highlights_shadows_linear(
    work: np.ndarray,
    *,
    highlights: float,
    shadows: float,
) -> np.ndarray:
    """Halo-free Guided-Filter log-luminance Highlights & Shadows recovery in linear light."""
    h, w = work.shape[:2]
    luma = (
        np.float32(0.2126) * work[..., 0]
        + np.float32(0.7152) * work[..., 1]
        + np.float32(0.0722) * work[..., 2]
    )
    eps_y = np.float32(1e-4)
    luma_safe = np.maximum(luma, eps_y)
    log_y = np.log2(luma_safe).astype(np.float32, copy=False)

    radius = max(4, min(48, int(round(min(h, w) * 0.045))))
    base = guided_filter_gray(log_y, log_y, radius=radius, eps=0.05)
    detail = log_y - base

    y_base = np.exp2(np.clip(base, np.float32(-14.0), np.float32(8.0)))
    # Perceptual compression of base luminance maps [0, inf) -> [0, 1) cleanly, preserving >1.0 RAW headroom
    y_perc = y_base / (y_base + np.float32(0.28))

    delta_stops = np.zeros_like(base)
    if abs(highlights) > 1e-3:
        hi_w = _smoothstep(0.28, 0.84, y_perc)
        # Negative highlights pull back up to ~1.65 stops (recovering RAW >1.0 headroom cleanly)
        hi_stops = np.float32((float(highlights) / 100.0) * (1.65 if highlights < 0 else 1.05))
        delta_stops += hi_stops * hi_w

    if abs(shadows) > 1e-3:
        sh_w = (np.float32(1.0) - _smoothstep(0.05, 0.62, y_perc)) * _smoothstep(0.0005, 0.012, y_base)
        sh_stops = np.float32((float(shadows) / 100.0) * 1.45)
        delta_stops += sh_stops * sh_w

    y_new = np.exp2(np.clip(base + delta_stops + detail, np.float32(-14.0), np.float32(8.0)))
    ratio = np.clip(y_new / luma_safe, np.float32(0.05), np.float32(8.0))
    return (work * ratio[..., None]).astype(np.float32, copy=False)


def _apply_smart_lighting_linear(
    work: np.ndarray,
    *,
    strength: float,
) -> np.ndarray:
    """DxO Smart Lighting-inspired adaptive local dynamic-range equalizer in linear light.

    Separates wide-scale illumination from fine texture via Guided Filter in log2 luminance,
    lifts compressed/backlit shadows while rolling hot highlights gently back into gamut,
    and anchors true deep blacks so punch and local micro-contrast stay crisp without HDR halos.
    """
    amt = max(0.0, min(100.0, float(strength))) / 100.0
    if amt <= 1e-4 or work.shape[0] < 8 or work.shape[1] < 8:
        return work

    h, w = work.shape[:2]
    luma = (
        np.float32(0.2126) * work[..., 0]
        + np.float32(0.7152) * work[..., 1]
        + np.float32(0.0722) * work[..., 2]
    )
    eps_y = np.float32(1e-4)
    luma_safe = np.maximum(luma, eps_y)
    log_y = np.log2(luma_safe).astype(np.float32, copy=False)

    radius = max(6, min(64, int(round(min(h, w) * 0.06))))
    base = guided_filter_gray(log_y, log_y, radius=radius, eps=0.06)
    detail = log_y - base

    # Measure scene illumination spread on downsampled grid for O(1) percentile stats
    step = max(1, min(h, w) // 96)
    sample_base = base[::step, ::step]
    p10, p50, p90 = np.percentile(sample_base, [10.0, 50.0, 90.0])
    dr_stops = float(p90 - p10)

    # Target natural mid-illumination around linear ~0.18 (log2 ~ -2.47)
    y_base = np.exp2(np.clip(base, np.float32(-14.0), np.float32(8.0)))
    y_perc = y_base / (y_base + np.float32(0.25))

    # Shadow lift scales up automatically when scene has high DR / dark lower percentiles
    shadow_need = max(0.35, min(1.35, (-2.8 - float(p10)) * 0.28 + max(0.0, dr_stops - 2.6) * 0.14))
    sh_w = (np.float32(1.0) - _smoothstep(0.04, 0.56, y_perc)) * _smoothstep(0.0012, 0.014, y_base)
    delta_sh = np.float32(amt * 1.15 * shadow_need) * sh_w

    # Highlight recovery scales up automatically when highlights approach/exceed 1.0 linear
    hi_need = max(0.30, min(1.35, (float(p90) + 1.1) * 0.42 + max(0.0, dr_stops - 3.0) * 0.12))
    hi_w = _smoothstep(0.42, 0.88, y_perc)
    delta_hi = np.float32(-amt * 1.05 * hi_need) * hi_w

    # Gentle midtone centering when median is strongly under- or over-exposed
    mid_shift = max(-0.45, min(0.55, (-2.45 - float(p50)) * 0.22)) * amt
    mid_w = _smoothstep(0.08, 0.30, y_perc) * (np.float32(1.0) - _smoothstep(0.68, 0.92, y_perc))

    delta_stops = delta_sh + delta_hi + np.float32(mid_shift) * mid_w
    # Preserve 100% local detail + slight adaptive local contrast preservation
    y_new = np.exp2(np.clip(base + delta_stops + detail * np.float32(1.0 + 0.08 * amt), np.float32(-14.0), np.float32(8.0)))
    ratio = np.clip(y_new / luma_safe, np.float32(0.12), np.float32(5.5))
    return (work * ratio[..., None]).astype(np.float32, copy=False)


def _apply_clearview_plus_perceptual(work_p: np.ndarray, strength: float) -> np.ndarray:
    """DxO ClearView Plus-inspired edge-preserving atmospheric clarity & local micro-contrast.

    Combines gentle Guided-Filter Dark Channel atmospheric veil removal, dual-scale halo-free
    local micro-contrast with warm skin-hue protection, and subtle haze chroma restoration.
    """
    amt = max(0.0, min(100.0, float(strength))) / 100.0
    if amt <= 1e-4 or work_p.shape[0] < 8 or work_p.shape[1] < 8:
        return work_p

    h, w = work_p.shape[:2]

    # 1. Gentle Guided-Filter Atmospheric Veil Removal (DxO ClearView haze clearing)
    min_ch = np.minimum(np.minimum(work_p[..., 0], work_p[..., 1]), work_p[..., 2])
    k = max(3, min(19, int(round(min(h, w) * 0.022)) | 1))
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (k, k))
    dark = cv2.erode(min_ch, kernel)
    thresh = float(np.percentile(dark, 99.3))
    bright_mask = dark >= thresh
    if np.any(bright_mask):
        airlight = np.clip(np.mean(work_p[bright_mask], axis=0).astype(np.float32), np.float32(0.70), np.float32(0.97))
    else:
        airlight = np.array([0.90, 0.90, 0.90], dtype=np.float32)

    norm_min = np.min(work_p / np.maximum(airlight[None, None, :], np.float32(0.1)), axis=2)
    dark_norm = cv2.erode(norm_min, kernel)
    raw_t = np.clip(np.float32(1.0) - np.float32(0.42 * amt) * dark_norm, np.float32(0.36), np.float32(1.0))

    luma0 = (
        np.float32(0.2126) * work_p[..., 0]
        + np.float32(0.7152) * work_p[..., 1]
        + np.float32(0.0722) * work_p[..., 2]
    )
    refined_t = np.clip(
        guided_filter_gray(luma0, raw_t, radius=max(4, min(32, k * 2)), eps=0.012),
        np.float32(0.36),
        np.float32(1.0),
    )
    # Keep shadows anchored so dehaze never crushes dark details
    haze_blend = _smoothstep(0.06, 0.24, luma0)
    t_eff = np.float32(1.0) - (np.float32(1.0) - refined_t) * haze_blend
    cleared = np.clip((work_p - airlight[None, None, :]) / t_eff[..., None] + airlight[None, None, :], 0.0, 1.0)

    # 2. Dual-Scale Halo-Free Local Micro-Contrast with Warm Skin-Hue Protection
    luma = (
        np.float32(0.2126) * cleared[..., 0]
        + np.float32(0.7152) * cleared[..., 1]
        + np.float32(0.0722) * cleared[..., 2]
    )
    r_med = max(4, min(36, int(round(min(h, w) / 28.0))))
    r_fine = max(2, min(14, int(round(min(h, w) / 90.0))))
    base_med = guided_filter_gray(luma, luma, radius=r_med, eps=0.022)
    base_fine = guided_filter_gray(luma, luma, radius=r_fine, eps=0.015)

    # Smooth skin-hue protection mask in [8 deg .. 42 deg] warm peach hues
    h_deg, sat, _val = _rgb_to_hsv_f32(cleared)
    skin_hue = _smoothstep(4.0, 14.0, h_deg) * (np.float32(1.0) - _smoothstep(34.0, 48.0, h_deg))
    skin_sat = _smoothstep(0.10, 0.22, sat) * (np.float32(1.0) - _smoothstep(0.58, 0.78, sat))
    skin_guard = np.float32(1.0) - np.float32(0.62) * skin_hue * skin_sat

    mid_w = np.clip(np.float32(4.0) * luma * (np.float32(1.0) - luma), np.float32(0.0), np.float32(1.0))
    delta_med = (luma - base_med) * np.float32(0.36 * amt) * mid_w * skin_guard
    delta_fine = (luma - base_fine) * np.float32(0.22 * amt) * mid_w * skin_guard
    out = np.clip(cleared + (delta_med + delta_fine)[..., None], np.float32(0.0), np.float32(1.0))

    # 3. Subtle chromatic purity restoration on muted hazy regions (gamut-safe)
    c_max = np.max(out, axis=2, keepdims=True)
    c_min = np.min(out, axis=2, keepdims=True)
    c_sat = np.clip(c_max - c_min, np.float32(0.0), np.float32(1.0))
    luma_out = (
        np.float32(0.2126) * out[..., 0:1]
        + np.float32(0.7152) * out[..., 1:2]
        + np.float32(0.0722) * out[..., 2:3]
    )
    vib_boost = np.float32(1.0) + np.float32(0.16 * amt) * (np.float32(1.0) - c_sat) * skin_guard[..., None]
    return np.clip(luma_out + (out - luma_out) * vib_boost, np.float32(0.0), np.float32(1.0)).astype(
        np.float32, copy=False
    )


def _eval_monotone_curve(x: np.ndarray, points: list[tuple[float, float]]) -> np.ndarray:
    """Evaluate a Fritsch-Carlson monotone cubic Hermite spline over control points in [0, 1]."""
    if len(points) < 2:
        return x
    cleaned = sorted(
        (max(0.0, min(1.0, float(px))), max(0.0, min(1.0, float(py))))
        for px, py in points
    )
    # Deduplicate identical x positions
    xs_list: list[float] = []
    ys_list: list[float] = []
    for px, py in cleaned:
        if xs_list and abs(px - xs_list[-1]) < 1e-5:
            ys_list[-1] = py
        else:
            xs_list.append(px)
            ys_list.append(py)
    if len(xs_list) < 2:
        return x

    if xs_list[0] > 0.0:
        xs_list.insert(0, 0.0)
        ys_list.insert(0, ys_list[0])
    if xs_list[-1] < 1.0:
        xs_list.append(1.0)
        ys_list.append(ys_list[-1])

    xs = np.array(xs_list, dtype=np.float64)
    ys = np.array(ys_list, dtype=np.float64)
    n = len(xs)
    h = np.diff(xs)
    delta = np.diff(ys) / np.maximum(h, 1e-9)

    m = np.zeros(n, dtype=np.float64)
    m[0] = delta[0]
    m[-1] = delta[-1]
    for i in range(1, n - 1):
        if delta[i - 1] * delta[i] <= 0.0:
            m[i] = 0.0
        else:
            w1 = 2.0 * h[i] + h[i - 1]
            w2 = h[i] + 2.0 * h[i - 1]
            m[i] = (w1 + w2) / (w1 / delta[i - 1] + w2 / delta[i])

    # Build fast 1024-sample LUT for vectorized evaluation
    grid = np.linspace(0.0, 1.0, 1024, dtype=np.float64)
    idx = np.clip(np.searchsorted(xs, grid, side="right") - 1, 0, n - 2)
    hi = h[idx]
    t = (grid - xs[idx]) / np.maximum(hi, 1e-9)
    t2 = t * t
    t3 = t2 * t
    h00 = 2.0 * t3 - 3.0 * t2 + 1.0
    h10 = t3 - 2.0 * t2 + t
    h01 = -2.0 * t3 + 3.0 * t2
    h11 = t3 - t2
    lut_y = np.clip(h00 * ys[idx] + h10 * hi * m[idx] + h01 * ys[idx + 1] + h11 * hi * m[idx + 1], 0.0, 1.0).astype(
        np.float32
    )

    pos = np.clip(x, np.float32(0.0), np.float32(1.0)) * np.float32(1023.0)
    i0 = pos.astype(np.int32)
    i1 = np.minimum(i0 + 1, 1023)
    frac = pos - i0
    return (lut_y[i0] * (np.float32(1.0) - frac) + lut_y[i1] * frac).astype(np.float32, copy=False)


def _has_active_tone_curve(tc: ToneCurveParametric | None) -> bool:
    if tc is None:
        return False
    return (
        abs(tc.highlights) > 1e-3
        or abs(tc.lights) > 1e-3
        or abs(tc.darks) > 1e-3
        or abs(tc.shadows) > 1e-3
        or len(tc.rgb_points) >= 2
        or len(tc.r_points) >= 2
        or len(tc.g_points) >= 2
        or len(tc.b_points) >= 2
    )


def _apply_tone_curve_perceptual(work_p: np.ndarray, tc: ToneCurveParametric) -> np.ndarray:
    """Apply parametric 4-zone tone curve and optional RGB/R/G/B point curves in perceptual [0, 1]."""
    out = work_p
    if (
        abs(tc.shadows) > 1e-3
        or abs(tc.darks) > 1e-3
        or abs(tc.lights) > 1e-3
        or abs(tc.highlights) > 1e-3
    ):
        # Smooth bell-shaped zone basis anchored at endpoints (0 -> 0, 1 -> 1)
        anchor = out * (np.float32(1.0) - out) * np.float32(4.0)
        w_sh = np.exp(-np.square((out - np.float32(0.14)) / np.float32(0.14))) * anchor
        w_dk = np.exp(-np.square((out - np.float32(0.36)) / np.float32(0.18))) * anchor
        w_lt = np.exp(-np.square((out - np.float32(0.64)) / np.float32(0.18))) * anchor
        w_hi = np.exp(-np.square((out - np.float32(0.86)) / np.float32(0.14))) * anchor
        delta = (
            np.float32(float(tc.shadows) / 100.0 * 0.16) * w_sh
            + np.float32(float(tc.darks) / 100.0 * 0.16) * w_dk
            + np.float32(float(tc.lights) / 100.0 * 0.16) * w_lt
            + np.float32(float(tc.highlights) / 100.0 * 0.16) * w_hi
        )
        out = np.clip(out + delta, np.float32(0.0), np.float32(1.0))

    if len(tc.rgb_points) >= 2:
        out = _eval_monotone_curve(out, tc.rgb_points)
    if len(tc.r_points) >= 2 or len(tc.g_points) >= 2 or len(tc.b_points) >= 2:
        out = out.copy()
        if len(tc.r_points) >= 2:
            out[..., 0] = _eval_monotone_curve(out[..., 0], tc.r_points)
        if len(tc.g_points) >= 2:
            out[..., 1] = _eval_monotone_curve(out[..., 1], tc.g_points)
        if len(tc.b_points) >= 2:
            out[..., 2] = _eval_monotone_curve(out[..., 2], tc.b_points)
    return out


def _has_active_hsl(hsl: HslAdjustments | None) -> bool:
    if hsl is None:
        return False
    for name, _, _ in _HSL_CHANNELS:
        ch = getattr(hsl, name)
        if abs(ch.hue) > 1e-3 or abs(ch.saturation) > 1e-3 or abs(ch.luminance) > 1e-3:
            return True
    return False


def _rgb_to_hsv_f32(rgb: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    cmax = np.maximum(np.maximum(r, g), b)
    cmin = np.minimum(np.minimum(r, g), b)
    delta = cmax - cmin

    h = np.zeros_like(cmax)
    nz = delta > np.float32(1e-6)
    safe_d = np.where(nz, delta, np.float32(1.0))
    r_max = nz & (cmax == r)
    g_max = nz & (cmax == g) & (~r_max)
    b_max = nz & (~r_max) & (~g_max)

    h = np.where(r_max, (np.float32(60.0) * (((g - b) / safe_d) % np.float32(6.0))), h)
    h = np.where(g_max, (np.float32(60.0) * (((b - r) / safe_d) + np.float32(2.0))), h)
    h = np.where(b_max, (np.float32(60.0) * (((r - g) / safe_d) + np.float32(4.0))), h)
    h = np.mod(h, np.float32(360.0))

    s = np.where(cmax > np.float32(1e-6), delta / np.maximum(cmax, np.float32(1e-6)), np.float32(0.0))
    return h, s, cmax


def _hsv_to_rgb_f32(h: np.ndarray, s: np.ndarray, v: np.ndarray) -> np.ndarray:
    h_mod = np.mod(h, np.float32(360.0)) / np.float32(60.0)
    c = v * s
    x = c * (np.float32(1.0) - np.abs(np.mod(h_mod, np.float32(2.0)) - np.float32(1.0)))
    m = v - c

    hi = np.floor(h_mod).astype(np.int32) % 6
    r = np.select([hi == 0, hi == 1, hi == 2, hi == 3, hi == 4, hi == 5], [c, x, 0.0, 0.0, x, c], default=0.0)
    g = np.select([hi == 0, hi == 1, hi == 2, hi == 3, hi == 4, hi == 5], [x, c, c, x, 0.0, 0.0], default=0.0)
    b = np.select([hi == 0, hi == 1, hi == 2, hi == 3, hi == 4, hi == 5], [0.0, 0.0, x, c, c, x], default=0.0)
    return np.clip(np.stack([r + m, g + m, b + m], axis=-1), np.float32(0.0), np.float32(1.0)).astype(
        np.float32, copy=False
    )


def _apply_hsl_perceptual(work_p: np.ndarray, hsl: HslAdjustments) -> np.ndarray:
    """Apply 8-channel HSL Color Mixer with smooth overlapping angular weights and neutral guard."""
    h_deg, sat, val = _rgb_to_hsv_f32(work_p)
    chroma_guard = _smoothstep(0.03, 0.14, sat)

    dh = np.zeros_like(h_deg)
    ds = np.zeros_like(sat)
    dl = np.zeros_like(val)

    for name, center, radius in _HSL_CHANNELS:
        ch = getattr(hsl, name)
        if abs(ch.hue) < 1e-3 and abs(ch.saturation) < 1e-3 and abs(ch.luminance) < 1e-3:
            continue
        dist = np.abs(h_deg - np.float32(center))
        dist = np.minimum(dist, np.float32(360.0) - dist)
        w = (np.float32(1.0) - _smoothstep(radius * 0.15, radius, dist)) * chroma_guard
        if abs(ch.hue) >= 1e-3:
            dh += np.float32(float(ch.hue) / 100.0 * 30.0) * w
        if abs(ch.saturation) >= 1e-3:
            ds += np.float32(float(ch.saturation) / 100.0) * w
        if abs(ch.luminance) >= 1e-3:
            dl += np.float32(float(ch.luminance) / 100.0 * 0.35) * w

    new_h = np.mod(h_deg + dh, np.float32(360.0))
    new_s = np.clip(sat * np.maximum(np.float32(0.0), np.float32(1.0) + ds), np.float32(0.0), np.float32(1.0))
    new_v = np.clip(val * np.maximum(np.float32(0.0), np.float32(1.0) + dl), np.float32(0.0), np.float32(1.0))
    return _hsv_to_rgb_f32(new_h, new_s, new_v)


def _has_active_color_grading(cg: ColorGradingWheels | None) -> bool:
    if cg is None:
        return False
    for wheel in (cg.shadows, cg.midtones, cg.highlights):
        if abs(wheel.saturation) > 1e-3 or abs(wheel.luminance) > 1e-3:
            return True
    return False


def _wheel_tint_rgb(hue_deg: float, sat_pct: float) -> np.ndarray:
    """Convert a color wheel (hue deg, sat 0..100) to zero-mean RGB tint offset."""
    rad = math.radians(float(hue_deg))
    strength = (float(sat_pct) / 100.0) * 0.22
    # Pure hue on color wheel -> zero-luma chroma vector so tinting preserves brightness
    r = math.cos(rad)
    g = math.cos(rad - 2.0 * math.pi / 3.0)
    b = math.cos(rad + 2.0 * math.pi / 3.0)
    vec = np.array([r, g, b], dtype=np.float32)
    luma = float(0.2126 * vec[0] + 0.7152 * vec[1] + 0.0722 * vec[2])
    vec -= np.float32(luma)
    return vec * np.float32(strength)


def _apply_color_grading_perceptual(work_p: np.ndarray, cg: ColorGradingWheels) -> np.ndarray:
    """Apply 3-way Shadows/Midtones/Highlights color grading wheels in perceptual space."""
    luma = (
        np.float32(0.2126) * work_p[..., 0]
        + np.float32(0.7152) * work_p[..., 1]
        + np.float32(0.0722) * work_p[..., 2]
    )
    pivot = float(0.5 + (float(cg.balance) / 100.0) * 0.25)
    spread = 0.16 + (float(cg.blending) / 100.0) * 0.34

    w_sh = np.float32(1.0) - _smoothstep(max(0.0, pivot - spread), min(1.0, pivot + spread * 0.35), luma)
    w_hi = _smoothstep(max(0.0, pivot - spread * 0.35), min(1.0, pivot + spread), luma)
    w_mid = np.clip(np.float32(1.0) - np.abs(luma - np.float32(pivot)) / np.float32(max(spread, 0.15)), 0.0, 1.0)
    # Protect pure black and pure white endpoints softly
    end_guard = _smoothstep(0.0, 0.06, luma) * (np.float32(1.0) - _smoothstep(0.94, 1.0, luma))

    out = work_p.copy()
    for wheel, weight in ((cg.shadows, w_sh), (cg.midtones, w_mid), (cg.highlights, w_hi)):
        if abs(wheel.saturation) > 1e-3:
            tint = _wheel_tint_rgb(wheel.hue, wheel.saturation)
            out += (weight * end_guard)[..., None] * tint[None, None, :]
        if abs(wheel.luminance) > 1e-3:
            lum_shift = np.float32((float(wheel.luminance) / 100.0) * 0.16)
            out += (weight * end_guard * lum_shift)[..., None]

    return np.clip(out, np.float32(0.0), np.float32(1.0))


def _apply_dehaze_perceptual(work_p: np.ndarray, dehaze: float) -> np.ndarray:
    """Apply Dark Channel Prior + Guided-Filter refined atmospheric dehaze."""
    h, w = work_p.shape[:2]
    amount = max(-1.0, min(1.0, float(dehaze) / 100.0))
    if abs(amount) < 1e-4 or h < 4 or w < 4:
        return work_p

    if amount < 0.0:
        # Negative dehaze adds gentle atmospheric veil
        veil = np.float32(abs(amount) * 0.32)
        airlight = np.float32(0.88)
        return np.clip(work_p * (np.float32(1.0) - veil) + airlight * veil, 0.0, 1.0).astype(
            np.float32, copy=False
        )

    min_ch = np.minimum(np.minimum(work_p[..., 0], work_p[..., 1]), work_p[..., 2])
    k = max(3, min(21, int(round(min(h, w) * 0.025)) | 1))
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (k, k))
    dark = cv2.erode(min_ch, kernel)

    # Estimate atmospheric light from brightest 0.5% dark-channel pixels
    thresh = float(np.percentile(dark, 99.5))
    bright_mask = dark >= thresh
    if np.any(bright_mask):
        airlight = np.mean(work_p[bright_mask], axis=0).astype(np.float32)
        airlight = np.clip(airlight, np.float32(0.65), np.float32(0.98))
    else:
        airlight = np.array([0.9, 0.9, 0.9], dtype=np.float32)

    norm_min = np.min(work_p / np.maximum(airlight[None, None, :], np.float32(0.1)), axis=2)
    dark_norm = cv2.erode(norm_min, kernel)
    omega = np.float32(0.68 * amount)
    raw_t = np.clip(np.float32(1.0) - omega * dark_norm, np.float32(0.22), np.float32(1.0))

    gray = (
        np.float32(0.2126) * work_p[..., 0]
        + np.float32(0.7152) * work_p[..., 1]
        + np.float32(0.0722) * work_p[..., 2]
    )
    radius = max(4, min(36, k * 2))
    refined_t = np.clip(guided_filter_gray(gray, raw_t, radius=radius, eps=0.01), np.float32(0.22), np.float32(1.0))

    recovered = (work_p - airlight[None, None, :]) / refined_t[..., None] + airlight[None, None, :]
    return np.clip(recovered, np.float32(0.0), np.float32(1.0)).astype(np.float32, copy=False)


def _apply_texture_and_clarity(work_p: np.ndarray, *, texture: float, clarity: float) -> np.ndarray:
    """Apply fine-medium Texture bandpass and halo-free midtone Clarity."""
    out = work_p
    h, w = out.shape[:2]

    if abs(texture) > 1e-4 and h >= 4 and w >= 4:
        fine = cv2.GaussianBlur(out, (0, 0), sigmaX=1.2)
        med = cv2.GaussianBlur(out, (0, 0), sigmaX=4.5)
        band = fine - med
        t_amt = np.float32((float(texture) / 100.0) * 0.65)
        out = np.clip(out + band * t_amt, np.float32(0.0), np.float32(1.0))

    if abs(clarity) > 1e-4 and h >= 4 and w >= 4:
        luma = (
            np.float32(0.2126) * out[..., 0]
            + np.float32(0.7152) * out[..., 1]
            + np.float32(0.0722) * out[..., 2]
        )
        radius = max(3, min(36, int(round(min(h, w) / 40.0))))
        base_luma = guided_filter_gray(luma, luma, radius=radius, eps=0.025)
        mid_weight = np.clip(np.float32(4.0) * luma * (np.float32(1.0) - luma), np.float32(0.0), np.float32(1.0))
        c_amt = np.float32((float(clarity) / 100.0) * 0.50)
        delta_y = (luma - base_luma) * mid_weight * c_amt
        out = np.clip(out + delta_y[..., None], np.float32(0.0), np.float32(1.0))

    return out


def _apply_defringe_perceptual(work_p: np.ndarray, defringe: float) -> np.ndarray:
    """Suppress purple/magenta and green axial/lateral chromatic aberration along high-contrast edges."""
    amt = max(0.0, min(1.0, float(defringe) / 100.0))
    if amt <= 1e-4 or work_p.shape[0] < 4 or work_p.shape[1] < 4:
        return work_p

    r, g, b = work_p[..., 0], work_p[..., 1], work_p[..., 2]
    luma = np.float32(0.2126) * r + np.float32(0.7152) * g + np.float32(0.0722) * b
    gx = cv2.Sobel(luma, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(luma, cv2.CV_32F, 0, 1, ksize=3)
    grad = np.hypot(gx, gy)
    # Dilate edge gradient slightly so color fringe adjacent to a bright edge is captured
    edge_zone = cv2.dilate(grad, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))
    edge_mask = _smoothstep(0.08, 0.35, edge_zone)

    # Purple/magenta fringe: both R and B exceed G; Green fringe: G exceeds both R and B
    purple_excess = np.maximum(np.minimum(r, b) - g, np.float32(0.0))
    green_excess = np.maximum(g - np.maximum(r, b), np.float32(0.0))
    fringe_strength = _smoothstep(0.03, 0.22, np.maximum(purple_excess, green_excess))
    desat_alpha = np.clip(edge_mask * fringe_strength * np.float32(amt), np.float32(0.0), np.float32(1.0))

    if not np.any(desat_alpha > 1e-4):
        return work_p

    out = work_p * (np.float32(1.0) - desat_alpha[..., None]) + luma[..., None] * desat_alpha[..., None]
    return np.clip(out, np.float32(0.0), np.float32(1.0)).astype(np.float32, copy=False)


def _apply_shadow_tapered_sharpen(
    work_p: np.ndarray,
    *,
    amount: float,
    radius: float,
    detail: float,
    masking: float,
) -> np.ndarray:
    """Luminance-only Unsharp Mask tapering smoothly to 0 in deep shadows + edge masking."""
    if amount <= 1e-4 or work_p.shape[0] < 4 or work_p.shape[1] < 4:
        return work_p

    luma = (
        np.float32(0.2126) * work_p[..., 0]
        + np.float32(0.7152) * work_p[..., 1]
        + np.float32(0.0722) * work_p[..., 2]
    )
    sigma = max(0.3, min(5.0, float(radius)))
    blurred = cv2.GaussianBlur(luma, (0, 0), sigmaX=sigma)
    high_freq = luma - blurred

    # Detail weighting controls fine micro-edge emphasis
    detail_scale = 0.65 + (float(detail) / 100.0) * 0.70
    gain = np.float32((float(amount) / 100.0) * 0.95 * detail_scale)

    # Smooth deep-shadow taper: strictly 0.0 below luma=0.025, smoothly ramping to 1.0 by 0.16
    # Guarantees default/moderate sharpening NEVER amplifies high-ISO deep-shadow noise!
    shadow_taper = _smoothstep(0.025, 0.16, luma)

    # Optional edge masking protects flat skies / smooth bokeh from sharpening noise
    if masking > 1e-3:
        gx = cv2.Sobel(luma, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(luma, cv2.CV_32F, 0, 1, ksize=3)
        grad = np.hypot(gx, gy)
        grad_smooth = cv2.GaussianBlur(grad, (0, 0), sigmaX=1.0)
        m_thresh = 0.015 + (float(masking) / 100.0) * 0.18
        edge_mask = _smoothstep(m_thresh * 0.5, m_thresh * 1.6, grad_smooth)
        weight = shadow_taper * edge_mask
    else:
        weight = shadow_taper

    delta_y = high_freq * gain * weight
    out = np.clip(work_p + delta_y[..., None], np.float32(0.0), np.float32(1.0))
    return out.astype(np.float32, copy=False)


def _apply_vignette_perceptual(
    work_p: np.ndarray,
    *,
    amount: float,
    midpoint: float,
    feather: float,
) -> np.ndarray:
    """Apply smooth elliptical radial vignette."""
    if abs(amount) <= 1e-4:
        return work_p
    h, w = work_p.shape[:2]
    yy = np.linspace(-1.0, 1.0, h, dtype=np.float32)[:, None]
    xx = np.linspace(-1.0, 1.0, w, dtype=np.float32)[None, :]
    r = np.sqrt(xx * xx + yy * yy)  # 0 at center, ~1.414 at corners

    mid = 0.25 + (float(midpoint) / 100.0) * 0.75
    fth = 0.12 + (float(feather) / 100.0) * 0.65
    falloff = _smoothstep(max(0.0, mid - fth * 0.4), mid + fth, r)

    amt = float(amount) / 100.0
    if amt < 0.0:
        gain = np.maximum(np.float32(0.08), np.float32(1.0) + np.float32(amt * 0.85) * falloff)
        return np.clip(work_p * gain[..., None], np.float32(0.0), np.float32(1.0)).astype(np.float32, copy=False)
    lift = np.float32(amt * 0.45) * falloff
    return np.clip(work_p + (np.float32(1.0) - work_p) * lift[..., None], np.float32(0.0), np.float32(1.0)).astype(
        np.float32, copy=False
    )


def _apply_film_grain_perceptual(
    work_p: np.ndarray,
    *,
    amount: float,
    size: float,
    roughness: float,
) -> np.ndarray:
    """Apply deterministic organic midtone-weighted film grain."""
    if amount <= 1e-4:
        return work_p
    h, w = work_p.shape[:2]
    seed_bytes = hashlib.blake2b(f"{h}x{w}:{size:.1f}:{roughness:.1f}".encode(), digest_size=8).digest()
    rng = np.random.default_rng(int.from_bytes(seed_bytes, "little"))

    scale = max(1.0, 1.0 + (float(size) - 20.0) / 35.0)
    gh = max(4, int(round(h / scale)))
    gw = max(4, int(round(w / scale)))
    noise = rng.standard_normal((gh, gw), dtype=np.float32)
    if gh != h or gw != w:
        noise = cv2.resize(noise, (w, h), interpolation=cv2.INTER_CUBIC)
    rough = 0.6 + (float(roughness) / 100.0) * 0.8
    noise *= np.float32((float(amount) / 100.0) * 0.045 * rough)

    luma = (
        np.float32(0.2126) * work_p[..., 0]
        + np.float32(0.7152) * work_p[..., 1]
        + np.float32(0.0722) * work_p[..., 2]
    )
    mid_weight = np.clip(np.float32(0.25) + np.float32(3.0) * luma * (np.float32(1.0) - luma), 0.0, 1.0)
    out = work_p + (noise * mid_weight)[..., None]
    return np.clip(out, np.float32(0.0), np.float32(1.0)).astype(np.float32, copy=False)


# ============================================================================
# Canonical Linear Scene-Referred Pipeline Entry Points
# ============================================================================


def _recipe_is_identity(recipe: ParametricRecipe) -> bool:
    """Fast O(1) check whether a ParametricRecipe is completely neutral."""
    return (
        recipe.rotation_90 == 0
        and not recipe.flip_h
        and not recipe.flip_v
        and abs(recipe.straighten_deg) <= 1e-3
        and recipe.crop_x <= 1e-5
        and recipe.crop_y <= 1e-5
        and recipe.crop_w >= (1.0 - 1e-5)
        and recipe.crop_h >= (1.0 - 1e-5)
        and abs(recipe.exposure_ev) <= 1e-4
        and abs(recipe.contrast) <= 1e-3
        and abs(recipe.highlights) <= 1e-3
        and abs(recipe.shadows) <= 1e-3
        and abs(recipe.whites) <= 1e-3
        and abs(recipe.blacks) <= 1e-3
        and recipe.temperature_k is None
        and abs(recipe.temp_shift) <= 1e-4
        and abs(recipe.tint) <= 1e-4
        and abs(recipe.vibrance) <= 1e-3
        and abs(recipe.saturation) <= 1e-3
        and abs(recipe.clarity) <= 1e-4
        and not (recipe.lut_id and recipe.lut_strength > 1e-4)
        and not recipe.masks
        and not _has_active_tone_curve(recipe.tone_curve)
        and not _has_active_hsl(recipe.hsl_adjustments)
        and not _has_active_color_grading(recipe.color_grading)
        and abs(recipe.dehaze) <= 1e-4
        and abs(recipe.texture) <= 1e-4
        and recipe.sharpen_amount <= 1e-4
        and recipe.defringe <= 1e-4
        and abs(recipe.vignette_amount) <= 1e-4
        and recipe.grain_amount <= 1e-4
        and not recipe.spot_heals
        and recipe.smart_lighting <= 1e-4
        and recipe.clearview_plus <= 1e-4
        and not recipe.lens_correction
        and recipe.lens_sharpness <= 1e-4
    )


def apply_linear_pipeline(
    rgb_linear_f32: np.ndarray,
    recipe: ParametricRecipe | None,
    *,
    asset_id: int | None = None,
    config: BootstrapConfig | None = None,
    lens_metadata: LensMetadata | None = None,
    return_linear: bool = False,
) -> np.ndarray:
    """Execute the complete darkroom in continuous float32 linear light with a single final sRGB encode.

    Args:
        rgb_linear_f32: (H, W, 3) float32 linear light array in `[0, inf)` (preserving >1.0 RAW headroom).
        recipe: ParametricRecipe (or None for identity display encode).
        asset_id: Optional asset ID for resolving cached local selective masks.
        config: Optional BootstrapConfig for resolving mask cache & custom LUTs.
        return_linear: If True, returns float32 linear light; if False (default), returns uint8 sRGB.
    """
    if rgb_linear_f32.ndim != 3 or rgb_linear_f32.shape[2] != 3:
        raise ValueError(f"Expected (H, W, 3) linear float32 array, got shape {rgb_linear_f32.shape}")

    work = np.ascontiguousarray(rgb_linear_f32, dtype=np.float32)

    if recipe is None or _recipe_is_identity(recipe):
        if return_linear:
            return work.copy()
        if float(np.max(work)) > 1.0001:
            work = _apply_filmic_shoulder(work)
        return _linear_to_srgb_u8(work)

    # Copy so we never mutate caller's buffer
    work = work.copy()
    has_local_masks = bool(recipe.masks and asset_id is not None and config is not None)
    has_spot_heals = bool(recipe.spot_heals)

    # Resolve optical lens profile once when optical corrections or DxO Lens Sharpness are active
    resolved_optics = None
    if recipe.lens_correction or recipe.lens_sharpness > 1e-4:
        from mirrormere.imaging.lens_optics import (
            apply_optical_lens_corrections_linear,
            resolve_lens_optics,
        )

        resolved_optics = resolve_lens_optics(lens_metadata)

    # Step -1: Optical Lens Corrections (Vignetting + fused Distortion & Lateral CA) in full sensor frame
    # Must execute BEFORE crop/straighten so radial center is exact optical sensor center!
    if recipe.lens_correction and resolved_optics is not None:
        work = apply_optical_lens_corrections_linear(
            work,
            resolved_optics,
            distortion_strength=float(recipe.lens_distortion),
            vignetting_strength=float(recipe.lens_vignetting),
            correct_ca=bool(recipe.lens_ca),
        )

    # Step 0: Local Spot-Heal / Clone in original oriented pixel space (before crop/rotation)
    if has_spot_heals:
        work = _apply_spot_heals_linear(work, recipe.spot_heals)

    # Fast path: when no spatial masks exist in pre-crop space, crop/rotate FIRST on float32
    # (saves processing discarded border pixels while preserving full float32 precision!)
    if not has_local_masks:
        work = _apply_geometry(work, recipe)

    # Step 1: Linear Exposure (* 2.0 ** exposure_ev) — preserves >1.0 RAW headroom!
    has_exposure_lift = recipe.exposure_ev > 1e-4
    if abs(recipe.exposure_ev) > 1e-4:
        gain = np.float32(max(0.0625, min(16.0, 2.0 ** float(recipe.exposure_ev))))
        work *= gain

    # Step 2: Bradford LMS Chromatic-Adaptation White Balance in linear light
    wb_mat = bradford_wb_matrix(
        temperature_k=recipe.temperature_k,
        temp_shift=recipe.temp_shift,
        tint=recipe.tint,
    )
    if not np.allclose(wb_mat, np.eye(3, dtype=np.float32), atol=1e-5):
        work = np.maximum(np.tensordot(work, wb_mat.T, axes=1), np.float32(0.0)).astype(np.float32, copy=False)

    # Step 3: Halo-free Guided Filter Log-Luminance Highlights & Shadows (operates on [0, inf)!)
    if abs(recipe.highlights) > 1e-3 or abs(recipe.shadows) > 1e-3:
        work = _apply_guided_highlights_shadows_linear(
            work,
            highlights=float(recipe.highlights),
            shadows=float(recipe.shadows),
        )

    # Step 3b: DxO Smart Lighting-inspired Adaptive Local Dynamic Range Equalizer
    if recipe.smart_lighting > 1e-4:
        work = _apply_smart_lighting_linear(work, strength=float(recipe.smart_lighting))

    # Step 4: Smooth C1 Filmic Highlight Shoulder Rolloff for >1.0 RAW / lifted highlights
    if has_exposure_lift or float(np.max(work)) > 1.0001:
        work = _apply_filmic_shoulder(work, knee=0.55)

    # Clamp negative noise floor cleanly to [0, 1] linear
    np.clip(work, np.float32(0.0), np.float32(1.0), out=work)

    # Step 5: Transition into continuous float32 perceptual domain for tonal curves,
    # Whites/Blacks, Contrast, HSL, Color Grading, Dehaze, Vibrance/Sat, Detail, Sharpen & 3D LUTs
    # (ZERO 8-bit quantization — full float32 precision throughout!)
    work_p = linear_to_srgb(work, clip_max=1.0)
    del work

    # 5a. Whites & Blacks endpoints
    if abs(recipe.whites) > 1e-3 or abs(recipe.blacks) > 1e-3:
        black_pt = np.float32(-(float(recipe.blacks) / 100.0) * 0.12)
        white_pt = np.float32(1.0 - (float(recipe.whites) / 100.0) * 0.12)
        span = np.float32(max(0.15, float(white_pt - black_pt)))
        work_p -= black_pt
        work_p /= span
        np.clip(work_p, np.float32(0.0), np.float32(1.0), out=work_p)

    # 5b. Endpoint-anchored Midtone Contrast (0 -> 0, 1 -> 1 exact!)
    if abs(recipe.contrast) > 1e-3:
        c_raw = max(-1.0, min(1.0, float(recipe.contrast) / 100.0))
        c_factor = np.float32(c_raw * (0.48 if c_raw > 0.0 else 0.88))
        four_c = np.float32(4.0 * float(c_factor))
        work_p = work_p + work_p * (np.float32(1.0) - work_p) * (work_p - np.float32(0.5)) * four_c
        np.clip(work_p, np.float32(0.0), np.float32(1.0), out=work_p)

    # 5c. Parametric & Point Tone Curves
    if _has_active_tone_curve(recipe.tone_curve):
        assert recipe.tone_curve is not None
        work_p = _apply_tone_curve_perceptual(work_p, recipe.tone_curve)

    # 5d. Dehaze (Dark Channel Prior + Guided Filter) & DxO ClearView Plus
    if abs(recipe.dehaze) > 1e-4:
        work_p = _apply_dehaze_perceptual(work_p, float(recipe.dehaze))

    if recipe.clearview_plus > 1e-4:
        work_p = _apply_clearview_plus_perceptual(work_p, float(recipe.clearview_plus))

    # 5e. 8-Channel HSL Color Mixer
    if _has_active_hsl(recipe.hsl_adjustments):
        assert recipe.hsl_adjustments is not None
        work_p = _apply_hsl_perceptual(work_p, recipe.hsl_adjustments)

    # 5f. 3-Way Color Grading Wheels
    if _has_active_color_grading(recipe.color_grading):
        assert recipe.color_grading is not None
        work_p = _apply_color_grading_perceptual(work_p, recipe.color_grading)

    # 5g. Gamut-safe Vibrance & Saturation
    if abs(recipe.vibrance) > 1e-3:
        v_amt = np.float32(float(recipe.vibrance) / 100.0)
        c_max = np.max(work_p, axis=2, keepdims=True)
        c_min = np.min(work_p, axis=2, keepdims=True)
        sat = np.clip(c_max - c_min, np.float32(0.0), np.float32(1.0))
        luma = (
            np.float32(0.2126) * work_p[..., 0:1]
            + np.float32(0.7152) * work_p[..., 1:2]
            + np.float32(0.0722) * work_p[..., 2:3]
        )
        boost = np.float32(1.0) + v_amt * (np.float32(1.0) - sat)
        if float(v_amt) > 0.0:
            hi_diff = c_max - luma
            lo_diff = luma - c_min
            hi_cap = np.where(hi_diff > np.float32(1e-5), (np.float32(1.0) - luma) / np.maximum(hi_diff, np.float32(1e-5)), boost)
            lo_cap = np.where(lo_diff > np.float32(1e-5), luma / np.maximum(lo_diff, np.float32(1e-5)), boost)
            boost = np.maximum(np.minimum(boost, np.minimum(hi_cap, lo_cap)), np.float32(1.0))
        work_p = np.clip(luma + (work_p - luma) * boost, np.float32(0.0), np.float32(1.0))

    if abs(recipe.saturation) > 1e-3:
        s_factor = np.float32(max(0.0, 1.0 + float(recipe.saturation) / 100.0))
        luma = (
            np.float32(0.2126) * work_p[..., 0:1]
            + np.float32(0.7152) * work_p[..., 1:2]
            + np.float32(0.0722) * work_p[..., 2:3]
        )
        if float(s_factor) > 1.0:
            c_max = np.max(work_p, axis=2, keepdims=True)
            c_min = np.min(work_p, axis=2, keepdims=True)
            sat_map = np.full_like(luma, s_factor)
            hi_diff = c_max - luma
            lo_diff = luma - c_min
            hi_cap = np.where(hi_diff > np.float32(1e-5), (np.float32(1.0) - luma) / np.maximum(hi_diff, np.float32(1e-5)), sat_map)
            lo_cap = np.where(lo_diff > np.float32(1e-5), luma / np.maximum(lo_diff, np.float32(1e-5)), sat_map)
            sat_map = np.maximum(np.minimum(sat_map, np.minimum(hi_cap, lo_cap)), np.float32(1.0))
            work_p = np.clip(luma + (work_p - luma) * sat_map, np.float32(0.0), np.float32(1.0))
        else:
            work_p = np.clip(luma + (work_p - luma) * s_factor, np.float32(0.0), np.float32(1.0))

    # Step 6: Local Selective Masks in continuous float32 -> Geometry (preserves mask coordinates)
    if has_local_masks:
        assert asset_id is not None and config is not None
        try:
            from mirrormere.worker.handlers.masking import apply_local_masks_to_rgb

            work_p = apply_local_masks_to_rgb(work_p, recipe.masks, asset_id, config.cache_dir)
        except Exception as exc:
            logger.warning("Local mask compositing skipped for asset %d: %s", asset_id, exc)
        work_p = _apply_geometry(work_p, recipe)

    # Step 7: Texture, Clarity & Chromatic Aberration Defringe
    if abs(recipe.texture) > 1e-4 or abs(recipe.clarity) > 1e-4:
        work_p = _apply_texture_and_clarity(
            work_p,
            texture=float(recipe.texture),
            clarity=float(recipe.clarity),
        )

    eff_defringe = float(recipe.defringe)
    if recipe.lens_correction and recipe.lens_ca and eff_defringe <= 1e-4 and (resolved_optics is None or resolved_optics.tca is None):
        # Fallback chromatic edge defringe when an uncalibrated lens requests CA correction
        eff_defringe = 28.0
    if eff_defringe > 1e-4:
        work_p = _apply_defringe_perceptual(work_p, eff_defringe)

    # Step 8: DxO-Style Radial Optical Lens Sharpness + Shadow-Tapered Unsharp Mask Sharpening
    if recipe.lens_sharpness > 1e-4:
        from mirrormere.imaging.lens_optics import apply_lens_sharpness_perceptual

        work_p = apply_lens_sharpness_perceptual(
            work_p,
            strength=float(recipe.lens_sharpness),
            optics=resolved_optics,
        )

    if recipe.sharpen_amount > 1e-4:
        work_p = _apply_shadow_tapered_sharpen(
            work_p,
            amount=float(recipe.sharpen_amount),
            radius=float(recipe.sharpen_radius),
            detail=float(recipe.sharpen_detail),
            masking=float(recipe.sharpen_masking),
        )

    # Step 9: Vignette & Film Grain
    if abs(recipe.vignette_amount) > 1e-4:
        work_p = _apply_vignette_perceptual(
            work_p,
            amount=float(recipe.vignette_amount),
            midpoint=float(recipe.vignette_midpoint),
            feather=float(recipe.vignette_feather),
        )

    if recipe.grain_amount > 1e-4:
        work_p = _apply_film_grain_perceptual(
            work_p,
            amount=float(recipe.grain_amount),
            size=float(recipe.grain_size),
            roughness=float(recipe.grain_roughness),
        )

    # Step 10: 3D OKLab / .cube LUT in continuous float32 with exact trilinear interpolation (NOT 8-bit Pillow!)
    if recipe.lut_id and recipe.lut_strength > 1e-4:
        try:
            from mirrormere.worker.handlers.luts import apply_lut_to_rgb

            work_p = apply_lut_to_rgb(
                work_p,
                recipe.lut_id,
                recipe.lut_strength,
                config.data_dir if config is not None else None,
            )
        except Exception as exc:
            logger.warning("LUT %r skipped during linear render for asset %s: %s", recipe.lut_id, asset_id, exc)

    if return_linear:
        return srgb_to_linear(work_p)

    # Single final sRGB uint8 quantization!
    out_u8 = np.clip(np.rint(work_p * np.float32(255.0)), np.float32(0.0), np.float32(255.0))
    return np.ascontiguousarray(out_u8, dtype=np.uint8)


def apply_parametric_recipe_linear(
    rgb_array: np.ndarray,
    recipe: ParametricRecipe | None,
    *,
    asset_id: int | None = None,
    config: BootstrapConfig | None = None,
    lens_metadata: LensMetadata | None = None,
    is_linear_input: bool | None = None,
    return_linear: bool = False,
) -> np.ndarray:
    """Convenience entry point accepting uint8/uint16 sRGB OR float32 linear RGB arrays."""
    if recipe is None and not return_linear:
        if rgb_array.dtype == np.uint8:
            return np.ascontiguousarray(rgb_array, dtype=np.uint8)
        lin = np.ascontiguousarray(rgb_array, dtype=np.float32) if is_linear_input else srgb_to_linear(rgb_array)
        if float(np.max(lin)) > 1.0001:
            lin = _apply_filmic_shoulder(lin)
        return _linear_to_srgb_u8(lin)

    if rgb_array.dtype == np.uint8 and recipe is not None and _recipe_is_identity(recipe) and not return_linear:
        return np.ascontiguousarray(rgb_array, dtype=np.uint8).copy()

    treat_as_linear = bool(is_linear_input) if is_linear_input is not None else (rgb_array.dtype == np.float32)
    lin_in = (
        np.ascontiguousarray(rgb_array, dtype=np.float32)
        if treat_as_linear
        else srgb_to_linear(rgb_array)
    )
    return apply_linear_pipeline(
        lin_in,
        recipe,
        asset_id=asset_id,
        config=config,
        lens_metadata=lens_metadata,
        return_linear=return_linear,
    )
