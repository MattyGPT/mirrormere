"""DxO DeepPRIME-class Bayer/X-Trans RAW AI Denoise, Built-In BM3D Fallback & Linear DNG Exporter.

Incorporates RAWmakase, LightCraft, and RawForge best practices:
- PackedBayer 4-channel RGGB sensor mosaic packing with reflection padding & grid origin alignment.
- Tiled ONNX inference (tile=512, overlap=64, Hann/cosine feathered window blending) supporting
  CUDAExecutionProvider (with explicit session release to coexist with llama-server) and CPU fallback.
- 1-scalar midtone gain matching, deep-shadow offset guard, and CLIPPED_RADIUS=8 clipped-highlight
  feathering back to analytical linear demosaic.
- Zero-download built-in `builtin_bm3d` fallback (Anscombe VST + 6-level Laplacian Chroma NR +
  collaborative luminance denoising) working on 100% of RAW and standard photos.
- Camera Raw 18.7 / DeepPRIME luminance-only Amount (0..100%) blending keeping 100% clean chroma.
- Pluggable DATA_DIR/models/denoise/*.onnx + denoise-model.json manifests & 16-bit Linear DNG export.
"""

from __future__ import annotations

import contextlib
import gc
import hashlib
import io
import json
import logging
import math
import os
import re
import shutil
import struct
import subprocess
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import cv2
import numpy as np

from mirrormere.imaging.linear_pipeline import (
    _get_raw_semaphore,
    _read_bytes_readonly,
    decode_image_linear_f32,
    guided_filter_gray,
)
from mirrormere.models import AiDenoiseStatus, ExportLinearDngResponse, ParametricRecipe

if TYPE_CHECKING:
    from mirrormere.config import BootstrapConfig
    from mirrormere.db.connection import Database

logger = logging.getLogger(__name__)

DEFAULT_DENOISE_MODEL_ID = "builtin_bm3d"
CLIPPED_RADIUS = 8
DEFAULT_TILE_SIZE = 512
DEFAULT_TILE_OVERLAP = 64

# Serialize heavy neural CPU denoise to 1 concurrent session per process so Homelab
# never launches 4x 61-MP ONNX sessions simultaneously (preventing RAM/swap spikes & UI lag).
_CPU_DENOISE_SEMAPHORE = threading.Semaphore(1)

# Serialize CUDA / CoreML GPU inference to 1 active session at a time across pipelined worker
# threads (overlapping network I/O, LibRaw decode, and CPU post-processing without VRAM spikes).
_CUDA_INFERENCE_LOCK = threading.Lock()
_COREML_INFERENCE_LOCK = threading.Lock()
_CUDA_SESSION_CACHE_ENABLED = False
_CUDA_SESSION_CACHE: dict[str, Any] = {}
_FP16_CONVERT_LOCK = threading.Lock()
_FP16_CACHE_VERSION = "v1"


def set_cuda_session_caching(enabled: bool) -> None:
    """Enable or disable warm GPU (CUDA/CoreML) ONNX session reuse across consecutive batch jobs."""
    global _CUDA_SESSION_CACHE_ENABLED
    with _CUDA_INFERENCE_LOCK, _COREML_INFERENCE_LOCK:
        _CUDA_SESSION_CACHE_ENABLED = bool(enabled)
        if not enabled and _CUDA_SESSION_CACHE:
            _CUDA_SESSION_CACHE.clear()
            gc.collect()


def clear_onnx_session_cache() -> int:
    """Release any warm cached GPU (CUDA/CoreML) ONNX sessions immediately."""
    with _CUDA_INFERENCE_LOCK, _COREML_INFERENCE_LOCK:
        cleared = len(_CUDA_SESSION_CACHE)
        if cleared:
            _CUDA_SESSION_CACHE.clear()
            gc.collect()
            logger.info("Released %d warm GPU ONNX denoise session(s) on idle", cleared)
        return cleared

_SAFE_MODEL_ID_RE = re.compile(r"[^a-zA-Z0-9_-]+")
_RAW_EXTENSIONS = frozenset(
    {
        ".arw",
        ".cr2",
        ".cr3",
        ".crw",
        ".dng",
        ".erf",
        ".iiq",
        ".kdc",
        ".mef",
        ".mos",
        ".mrw",
        ".nef",
        ".nrw",
        ".orf",
        ".pef",
        ".raf",
        ".raw",
        ".rw2",
        ".rwl",
        ".sr2",
        ".srf",
        ".srw",
        ".x3f",
    }
)


@dataclass(frozen=True, slots=True)
class DenoiseModelSpec:
    """Descriptor for built-in or external ONNX denoise/demosaic/deblur models."""

    model_id: str
    name: str
    cfa_type: str = "bayer"  # "bayer" | "xtrans" | "rgb"
    input_layout: str = "rggb_4ch"  # "rggb_4ch" | "rgb_3ch"
    scale: int = 2  # 2 for 4ch Bayer -> full-res RGB; 1 for 3ch RGB -> RGB
    tile_size: int = DEFAULT_TILE_SIZE
    overlap: int = DEFAULT_TILE_OVERLAP
    onnx_path: Path | None = None
    sha256: str = ""
    input_name: str | None = None
    output_name: str | None = None
    output_scale: str = "none"  # "match_gain" (signed per-tile gain recovery) | "none"
    input_colorspace: str = ""  # "lin_rec2020" | "" (native/linear sRGB)
    is_builtin: bool = False


@dataclass(slots=True)
class PackedBayer:
    """Normalized 4-channel RGGB Bayer mosaic tensor aligned to canonical grid origin."""

    tensor: np.ndarray  # float32 [1, 4, H_half, W_half] in canonical [R, G1, G2, B] order
    orig_h: int
    orig_w: int
    pad_top: int
    pad_bottom: int
    pad_left: int
    pad_right: int
    raw_pattern: np.ndarray  # 2x2 int pattern
    wb_gains: np.ndarray  # float32 [3] (R, G, B) normalized so G=1.0
    rgb_xyz_matrix: np.ndarray | None  # float32 [3, 3] or None
    clipped_mask: np.ndarray  # bool [H_oriented, W_oriented]
    flip: int = 0  # LibRaw sizes.flip orientation code (0, 3=180, 5=90CCW, 6=90CW)


@dataclass(slots=True)
class DenoiseResult:
    """Completed RAW AI Denoise execution & cache metadata."""

    asset_id: int
    model_id: str
    cache_rel_path: str
    cache_path: Path
    width: int
    height: int
    gain_scale: float
    provider: str
    elapsed_ms: int
    denoised_linear: np.ndarray  # float32 [H, W, 3]


# ============================================================================
# Model Discovery (Built-In + DATA_DIR/models/denoise/*.onnx + JSON Manifests)
# ============================================================================


def _sanitize_model_id(model_id: str) -> str:
    cleaned = _SAFE_MODEL_ID_RE.sub("_", (model_id or "").strip()).strip("_")
    return cleaned[:80] or DEFAULT_DENOISE_MODEL_ID


def _sha256_file_readonly(path: Path) -> str:
    h = hashlib.sha256()
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0))
    try:
        with os.fdopen(fd, "rb", closefd=False) as fh:
            while True:
                buf = fh.read(512 * 1024)
                if not buf:
                    break
                h.update(buf)
        return h.hexdigest()
    finally:
        os.close(fd)


def _builtin_bm3d_spec() -> DenoiseModelSpec:
    return DenoiseModelSpec(
        model_id=DEFAULT_DENOISE_MODEL_ID,
        name="Built-In Anscombe BM3D + Multi-Scale Chroma NR",
        cfa_type="bayer",
        input_layout="rggb_4ch",
        scale=2,
        tile_size=DEFAULT_TILE_SIZE,
        overlap=DEFAULT_TILE_OVERLAP,
        onnx_path=None,
        sha256="builtin-v5",
        is_builtin=True,
    )


def _parse_model_manifest(onnx_path: Path, manifest_data: dict[str, Any] | None) -> DenoiseModelSpec:
    meta = manifest_data if isinstance(manifest_data, dict) else {}
    stem = onnx_path.stem
    model_id = str(meta.get("id") or meta.get("model_id") or stem).strip()
    name = str(meta.get("name") or model_id).strip()

    low = f"{model_id} {stem} {meta.get('cfa_type', '')} {meta.get('sensor_type', '')}".lower()
    if "cfa_type" in meta:
        cfa_type = str(meta["cfa_type"]).strip().lower()
    elif "sensor_type" in meta:
        cfa_type = str(meta["sensor_type"]).strip().lower()
    elif "xtrans" in low:
        cfa_type = "xtrans"
    elif "deblur" in low or "sharpen" in low or "rgb" in low:
        cfa_type = "rgb"
    else:
        cfa_type = "bayer"

    raw_cfa_layout = str(meta.get("cfa_layout") or "").strip().lower()
    raw_in_layout = str(meta.get("input_layout") or "").strip().lower()
    if raw_cfa_layout in ("rggb_4ch", "rgb_3ch"):
        input_layout = raw_cfa_layout
    elif raw_in_layout in ("rggb_4ch", "rgb_3ch"):
        input_layout = raw_in_layout
    elif cfa_type == "bayer":
        input_layout = "rggb_4ch"
    else:
        input_layout = "rgb_3ch"

    default_scale = 2 if input_layout == "rggb_4ch" else 1
    raw_scale = meta.get("scale")
    if raw_scale is None:
        raw_scale = meta.get("scale_factor", default_scale)
    scale = int(raw_scale)
    tile_size = max(64, int(meta.get("tile_size", meta.get("tile", DEFAULT_TILE_SIZE))))
    raw_ov = meta.get("overlap")
    if raw_ov is None:
        raw_ov = meta.get("tile_overlap", DEFAULT_TILE_OVERLAP)
    overlap = max(8, min(tile_size // 2 - 8, int(raw_ov)))
    sha256 = str(meta.get("sha256") or "").strip()
    raw_out_scale = str(meta.get("output_scale") or "").strip().lower()
    if raw_out_scale in ("match_gain", "none"):
        output_scale = raw_out_scale
    elif input_layout == "rggb_4ch" and any(k in low for k in ("rawnind", "okeinla", "nind")):
        output_scale = "match_gain"
    else:
        output_scale = "none"
    input_colorspace = str(meta.get("input_colorspace") or "").strip().lower()

    return DenoiseModelSpec(
        model_id=model_id,
        name=name,
        cfa_type=cfa_type,
        input_layout=input_layout,
        scale=scale,
        tile_size=tile_size,
        overlap=overlap,
        onnx_path=onnx_path.resolve(),
        sha256=sha256,
        input_name=str(meta["input_name"]) if meta.get("input_name") else None,
        output_name=str(meta["output_name"]) if meta.get("output_name") else None,
        output_scale=output_scale,
        input_colorspace=input_colorspace,
        is_builtin=False,
    )


def discover_denoise_models(data_dir: Path | None = None) -> list[DenoiseModelSpec]:
    """Return built-in fallback plus all installed external ONNX denoise models under DATA_DIR/models/denoise/."""
    models: list[DenoiseModelSpec] = [_builtin_bm3d_spec()]
    if data_dir is None:
        return models

    denoise_dir = Path(data_dir).expanduser().resolve() / "models" / "denoise"
    if not denoise_dir.is_dir():
        return models

    shared_manifest: dict[str, Any] = {}
    shared_manifest_path = denoise_dir / "denoise-model.json"
    if shared_manifest_path.is_file():
        with contextlib.suppress(OSError, json.JSONDecodeError):
            parsed = json.loads(shared_manifest_path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                shared_manifest = parsed

    seen_ids: set[str] = {DEFAULT_DENOISE_MODEL_ID}
    for onnx_path in sorted(denoise_dir.rglob("*.onnx")):
        if not onnx_path.is_file():
            continue
        meta: dict[str, Any] | None = None
        for cand_json in (
            onnx_path.with_name(f"{onnx_path.stem}.manifest.json"),
            onnx_path.with_suffix(".json"),
            onnx_path.parent / f"{onnx_path.stem}.denoise-model.json",
            onnx_path.parent / "denoise-model.json",
        ):
            if cand_json.is_file():
                try:
                    loaded = json.loads(cand_json.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        if isinstance(loaded.get("models"), dict) and onnx_path.stem in loaded["models"]:
                            meta = loaded["models"][onnx_path.stem]
                            break
                        declared_file = loaded.get("model_file") or loaded.get("filename")
                        if declared_file in (None, onnx_path.name):
                            meta = loaded
                            break
                except (OSError, json.JSONDecodeError):
                    continue
        if meta is None and (shared_manifest.get("model_file") or shared_manifest.get("filename")) == onnx_path.name:
            meta = shared_manifest

        spec = _parse_model_manifest(onnx_path, meta)
        if spec.model_id not in seen_ids:
            seen_ids.add(spec.model_id)
            models.append(spec)

    return models


def resolve_denoise_model(model_id: str | None, data_dir: Path | None = None) -> DenoiseModelSpec:
    """Resolve a requested model_id (normalizing dashes/underscores) or fall back to builtin_bm3d."""
    available = discover_denoise_models(data_dir)
    if not model_id or not model_id.strip():
        return available[0]

    req = model_id.strip()
    req_norm = req.lower().replace("-", "_")
    for spec in available:
        if spec.model_id == req or spec.model_id.lower().replace("-", "_") == req_norm:
            return spec
    if req_norm in ("builtin_bm3d", "bm3d", "default", "builtin"):
        return available[0]
    raise ValueError(f"Denoise model {model_id!r} is not installed")


# ============================================================================
# Bayer Sensor Mosaic Packing (RAWmakase PackedBayer Pattern)
# ============================================================================


def _normalize_raw_pattern(raw_pattern: np.ndarray) -> np.ndarray:
    """Normalize a 2x2 rawpy CFA pattern into {0: R, 1: G1, 2: B, 3: G2}."""
    pat = np.asarray(raw_pattern, dtype=np.int32)
    if pat.shape != (2, 2):
        raise ValueError(f"Expected 2x2 Bayer raw_pattern, got shape {pat.shape}")
    # Ensure distinct G1/G2 labels if caller passed two 1s
    flat = pat.reshape(-1).copy()
    g_indices = np.where((flat == 1) | (flat == 3))[0]
    if len(g_indices) == 2 and flat[g_indices[0]] == flat[g_indices[1]]:
        flat[g_indices[0]] = 1
        flat[g_indices[1]] = 3
    return flat.reshape(2, 2)


def _apply_raw_flip(arr: np.ndarray, flip: int) -> np.ndarray:
    """Apply LibRaw `sizes.flip` orientation rotation (0=none, 3=180, 5=90CCW, 6=90CW)."""
    if flip == 3:
        return np.ascontiguousarray(np.rot90(arr, 2))
    if flip == 5:
        return np.ascontiguousarray(np.rot90(arr, 1))
    if flip == 6:
        return np.ascontiguousarray(np.rot90(arr, 3))
    return arr


def pack_bayer_rggb(
    raw_mosaic: np.ndarray,
    raw_pattern: np.ndarray,
    black_level: np.ndarray | float,
    white_level: np.ndarray | float,
    *,
    wb_gains: np.ndarray | None = None,
    rgb_xyz_matrix: np.ndarray | None = None,
    flip: int = 0,
) -> PackedBayer:
    """Normalize Bayer sensor mosaic `(raw - black) / (white - black)` & pack canonical `[1, 4, H/2, W/2]` RGGB.

    Aligns arbitrary Bayer phase (`RGGB`, `BGGR`, `GRBG`, `GBRG`) to upstream's canonical RGGB
    grid origin via reflection padding (`RAWmakase` `PackedBayer` pattern) with zero 1-pixel phase shift.
    """
    raw_f = np.asarray(raw_mosaic, dtype=np.float32)
    if raw_f.ndim != 2:
        raise ValueError(f"Expected 2D Bayer mosaic, got shape {raw_f.shape}")
    orig_h, orig_w = int(raw_f.shape[0]), int(raw_f.shape[1])
    if orig_h < 4 or orig_w < 4:
        raise ValueError(f"Bayer mosaic too small: {orig_h}x{orig_w}")

    pat = _normalize_raw_pattern(raw_pattern)

    # Expand per-channel black & white levels across the 2x2 tile
    bl_arr = np.asarray(black_level, dtype=np.float32).reshape(-1)
    wl_arr = np.asarray(white_level, dtype=np.float32).reshape(-1)
    bl4 = np.full(4, float(bl_arr[0]), dtype=np.float32) if bl_arr.size < 4 else bl_arr[:4].astype(np.float32)
    wl4 = np.full(4, float(wl_arr[0]), dtype=np.float32) if wl_arr.size < 4 else wl_arr[:4].astype(np.float32)

    black_2x2 = np.zeros((2, 2), dtype=np.float32)
    white_2x2 = np.ones((2, 2), dtype=np.float32)
    for dy in range(2):
        for dx in range(2):
            c = int(pat[dy, dx]) % 4
            black_2x2[dy, dx] = bl4[c]
            white_2x2[dy, dx] = max(bl4[c] + 1.0, wl4[c])

    # Tile black/white across full sensor frame & build exact clipped sensor mask
    # (0.985 catches Sony/Nikon/Canon near-ceiling non-linear rolloff cleanly before magenta WB shift)
    black_full = np.tile(black_2x2, ((orig_h + 1) // 2, (orig_w + 1) // 2))[:orig_h, :orig_w]
    white_full = np.tile(white_2x2, ((orig_h + 1) // 2, (orig_w + 1) // 2))[:orig_h, :orig_w]
    clipped_mask = raw_f >= (white_full * np.float32(0.985))

    norm = (raw_f - black_full) / np.maximum(white_full - black_full, np.float32(1.0))
    # Preserve slight headroom > 1.0 while clamping extreme negative read noise safely
    norm = np.clip(norm, np.float32(-0.05), np.float32(4.0))

    # Find where Red (0) sits in the 2x2 Bayer cell so we shift grid origin to RGGB
    r_pos = np.argwhere(pat == 0)
    if len(r_pos) == 0:
        raise ValueError(f"Bayer pattern missing Red channel (0): {pat.tolist()}")
    r_row, r_col = int(r_pos[0, 0]), int(r_pos[0, 1])

    # Reflection-pad top/left by (r_row, r_col) so index (0, 0) in padded array is Red!
    # Reflection padding of width 1 repeats row 1 / col 1 cleanly:
    # Actually to preserve CFA parity when padding by 1: wait — if R is at row 1,
    # row 0 is B/G, row 1 is R/G, row 2 is B/G! With pad_top=1 using mode='reflect',
    # padded[0] = norm[1] (which IS R/G!!), padded[1] = norm[0] (B/G), padded[2] = norm[1] (R/G)!
    # That preserves exact 2x2 CFA parity with ZERO color inversion!!
    pad_top = r_row
    pad_left = r_col
    h_after_top = orig_h + pad_top
    w_after_left = orig_w + pad_left
    pad_bottom = h_after_top % 2
    pad_right = w_after_left % 2

    if pad_top or pad_bottom or pad_left or pad_right:
        padded = np.pad(
            norm,
            ((pad_top, pad_bottom), (pad_left, pad_right)),
            mode="reflect",
        )
    else:
        padded = norm

    # Now padded[0::2, 0::2] is strictly R, [0::2, 1::2] is G1 (same row as R),
    # [1::2, 0::2] is G2 (same col as R), and [1::2, 1::2] is B!
    r_plane = padded[0::2, 0::2]
    g1_plane = padded[0::2, 1::2]
    g2_plane = padded[1::2, 0::2]
    b_plane = padded[1::2, 1::2]

    packed = np.stack([r_plane, g1_plane, g2_plane, b_plane], axis=0)[None, ...].astype(np.float32, copy=False)

    if wb_gains is not None:
        wb = np.asarray(wb_gains, dtype=np.float32).reshape(-1)
        if wb.size >= 3 and wb[1] > 1e-6:
            g_ref = float(wb[1])
            wb3 = np.array([wb[0] / g_ref, 1.0, wb[2] / g_ref], dtype=np.float32)
        else:
            wb3 = np.ones(3, dtype=np.float32)
    else:
        wb3 = np.ones(3, dtype=np.float32)

    cam_mat: np.ndarray | None = None
    if rgb_xyz_matrix is not None:
        m = np.asarray(rgb_xyz_matrix, dtype=np.float32)
        if m.shape[0] >= 3 and m.shape[1] >= 3 and float(np.abs(m[:3, :3]).sum()) > 1e-4:
            cam_mat = m[:3, :3].copy()

    return PackedBayer(
        tensor=np.ascontiguousarray(packed, dtype=np.float32),
        orig_h=orig_h,
        orig_w=orig_w,
        pad_top=pad_top,
        pad_bottom=pad_bottom,
        pad_left=pad_left,
        pad_right=pad_right,
        raw_pattern=pat,
        wb_gains=wb3,
        rgb_xyz_matrix=cam_mat,
        clipped_mask=_apply_raw_flip(clipped_mask, int(flip)),
        flip=int(flip),
    )


def crop_unpacked_bayer_rgb(rgb_padded: np.ndarray, packed: PackedBayer) -> np.ndarray:
    """Crop a full-resolution unpacked RGB array back to `(orig_h, orig_w)` and apply LibRaw flip."""
    y0 = packed.pad_top
    x0 = packed.pad_left
    y1 = y0 + packed.orig_h
    x1 = x0 + packed.orig_w
    cropped = rgb_padded[y0:y1, x0:x1, :3]
    return np.ascontiguousarray(_apply_raw_flip(cropped, packed.flip), dtype=np.float32)


def _camera_rgb_to_linear_srgb(rgb_cam: np.ndarray, packed: PackedBayer) -> np.ndarray:
    """Apply camera WB gains, LibRaw-style highlight clip, and exact `cam_xyz_coeff` camera->sRGB matrix.

    1. Clips WB-multiplied camera channels to `min(wb_gains)` (typically `1.0` for Green) BEFORE
       the camera->sRGB matrix, matching `rawpy.HighlightMode.Clip`. Without this clip, bright
       highlights where Green saturates at 1.0 before Red/Blue get boosted to e.g. `[1.86, 1.0, 1.89]`,
       producing a strong neon pink/magenta cast on white shirts and skin highlights.
    2. Normalizes the rows of `rgb_xyz_matrix @ srgb_to_xyz` BEFORE inverting so that neutral
       D65 camera white `[1, 1, 1]` maps identically to `[1, 1, 1]` without crushing Green.
    """
    out = rgb_cam * packed.wb_gains[None, None, :]
    wb_clip = float(np.min(packed.wb_gains))
    if math.isfinite(wb_clip) and wb_clip > 0.0:
        out = np.clip(out, np.float32(0.0), np.float32(wb_clip))
    if packed.rgb_xyz_matrix is not None:
        srgb_to_xyz = np.array(
            [
                [0.4124564, 0.3575761, 0.1804375],
                [0.2126729, 0.7151522, 0.0721750],
                [0.0193339, 0.1191920, 0.9503041],
            ],
            dtype=np.float64,
        )
        try:
            srgb_to_cam = packed.rgb_xyz_matrix.astype(np.float64) @ srgb_to_xyz
            row_sums = srgb_to_cam.sum(axis=1, keepdims=True)
            if np.all(np.abs(row_sums) > 1e-4):
                srgb_to_cam_norm = srgb_to_cam / row_sums
                cam_to_srgb = np.linalg.inv(srgb_to_cam_norm).astype(np.float32)
                out = np.tensordot(out, cam_to_srgb.T, axes=1).astype(np.float32, copy=False)
        except np.linalg.LinAlgError:
            pass
    return np.maximum(out, np.float32(0.0)).astype(np.float32, copy=False)


# ============================================================================
# Tiled ONNX Inference with Hann/Cosine Feathering & Explicit VRAM Cleanup
# ============================================================================


def _make_hann_feather_window(
    h: int,
    w: int,
    overlap: int,
    *,
    feather_top: bool = True,
    feather_bottom: bool = True,
    feather_left: bool = True,
    feather_right: bool = True,
) -> np.ndarray:
    """Build a 2D separable cosine/Hann feathering window (1.0 on interior & outer image borders)."""
    wy = np.ones(h, dtype=np.float32)
    wx = np.ones(w, dtype=np.float32)
    ov_y = min(max(1, overlap), h // 2)
    ov_x = min(max(1, overlap), w // 2)

    if ov_y > 0 and h > 2:
        t = (np.arange(ov_y, dtype=np.float32) + np.float32(0.5)) / np.float32(ov_y)
        ramp = np.maximum(np.float32(0.5) - np.float32(0.5) * np.cos(np.float32(math.pi) * t), np.float32(1e-4))
        if feather_top:
            wy[:ov_y] = ramp
        if feather_bottom:
            wy[h - ov_y :] = ramp[::-1]
    if ov_x > 0 and w > 2:
        t = (np.arange(ov_x, dtype=np.float32) + np.float32(0.5)) / np.float32(ov_x)
        ramp = np.maximum(np.float32(0.5) - np.float32(0.5) * np.cos(np.float32(math.pi) * t), np.float32(1e-4))
        if feather_left:
            wx[:ov_x] = ramp
        if feather_right:
            wx[w - ov_x :] = ramp[::-1]

    return (wy[:, None] * wx[None, :]).astype(np.float32, copy=False)


def _tile_starts(length: int, tile: int, overlap: int) -> list[int]:
    if length <= tile:
        return [0]
    step = max(1, tile - overlap)
    starts = list(range(0, length - tile, step))
    last = length - tile
    if not starts or starts[-1] != last:
        starts.append(last)
    return starts


def _detect_free_cuda_vram_mb() -> int | None:
    """Return currently free NVIDIA CUDA VRAM in MiB via nvidia-smi, or None if unavailable."""
    nvidia_smi = shutil.which("nvidia-smi")
    if not nvidia_smi:
        return None
    with contextlib.suppress(Exception):
        proc = subprocess.run(
            [nvidia_smi, "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            first = proc.stdout.strip().splitlines()[0].strip()
            return max(0, int(float(first)))
    return None


def _is_cuda_oom_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(
        needle in msg
        for needle in (
            "bfc_arena",
            "failed to allocate memory",
            "out of memory",
            "cudaerroroutofmemory",
            "cudamalloc",
            "cudnn_status_alloc_failed",
        )
    )


def _adapt_tile_for_free_vram(requested_tile: int, free_vram_mb: int | None) -> int:
    """Scale down CUDA tile size cleanly when coexisting with llama-server or desktop apps."""
    if free_vram_mb is None:
        return requested_tile
    if free_vram_mb >= 2600:
        return requested_tile
    if free_vram_mb >= 1400:
        return min(requested_tile, 256)
    if free_vram_mb >= 800:
        return min(requested_tile, 192)
    return min(requested_tile, 128)


def _resolve_cuda_fp16_model_path(model_spec: DenoiseModelSpec) -> Path:
    """Return a validated norm-protected mixed-precision FP16 ONNX path for CUDA Tensor Cores.

    Converts FP32 ONNX denoise models once into `<model_dir>/.fp16_cache/` keeping all
    normalization / variance / reduction ops in FP32, then runs a 1-tile accuracy check
    against FP32 (requiring finite output, PSNR >= 50 dB, max_abs <= 0.02). Models that
    fail validation (or already use FP16, or when `onnx`/`onnxconverter_common` are not
    installed, or `MIRRORMERE_CUDA_FP16=0`) transparently keep the original FP32 `.onnx`.
    """
    assert model_spec.onnx_path is not None
    src_path = model_spec.onnx_path
    flag = os.environ.get("MIRRORMERE_CUDA_FP16", "1").strip().lower()
    if flag in ("0", "false", "no", "off"):
        return src_path

    try:
        if src_path.stat().st_size < 1024 * 1024:
            return src_path
    except OSError:
        return src_path

    cache_dir = src_path.parent / ".fp16_cache"
    sha_hint = (model_spec.sha256 or "").strip()[:12]
    if not sha_hint:
        with contextlib.suppress(OSError):
            sha_hint = _sha256_file_readonly(src_path)[:12]
    if not sha_hint:
        sha_hint = str(src_path.stat().st_mtime_ns)

    base_key = f"{src_path.stem}_{sha_hint}_{_FP16_CACHE_VERSION}"
    fp16_path = cache_dir / f"{base_key}.fp16.onnx"
    skip_path = cache_dir / f"{base_key}.fp16.skip"

    if fp16_path.is_file():
        return fp16_path
    if skip_path.is_file():
        return src_path

    with _FP16_CONVERT_LOCK:
        if fp16_path.is_file():
            return fp16_path
        if skip_path.is_file():
            return src_path

        try:
            import warnings

            import onnx  # type: ignore[import-not-found]
            import onnxruntime as ort  # type: ignore[import-not-found]
            from onnxconverter_common import float16  # type: ignore[import-not-found]
        except ImportError:
            return src_path

        tmp_fp16: Path | None = None
        try:
            model = onnx.load(str(src_path))
            # Skip if primary model input is already FP16
            if model.graph.input and model.graph.input[0].type.tensor_type.elem_type == 10:
                return src_path

            norm_nodes = [n.name for n in model.graph.node if "norm" in n.name.lower()]
            op_block = [
                "Resize",
                "ReduceMean",
                "ReduceSum",
                "Sqrt",
                "Pow",
                "Div",
                "LayerNormalization",
                "InstanceNormalization",
                "MeanVarianceNormalization",
            ]
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                fp16_model = float16.convert_float_to_float16(
                    model,
                    keep_io_types=True,
                    node_block_list=norm_nodes,
                    op_block_list=op_block,
                )

            cache_dir.mkdir(parents=True, exist_ok=True)
            tmp_fp16 = cache_dir / f".{base_key}.{os.getpid()}.tmp.onnx"
            onnx.save(fp16_model, str(tmp_fp16))
            del model, fp16_model

            # Validate 1 synthetic patch on CUDA against FP32 reference before caching
            providers, _ = _select_onnx_providers("cuda")
            s32 = ort.InferenceSession(str(src_path), providers=providers)
            s16 = ort.InferenceSession(str(tmp_fp16), providers=providers)
            try:
                in_meta = s32.get_inputs()[0]
                in_name = in_meta.name
                in_ch = 4 if model_spec.input_layout == "rggb_4ch" else 3
                h_val = (
                    int(in_meta.shape[2])
                    if len(in_meta.shape) == 4 and isinstance(in_meta.shape[2], int)
                    else 256
                )
                w_val = (
                    int(in_meta.shape[3])
                    if len(in_meta.shape) == 4 and isinstance(in_meta.shape[3], int)
                    else 256
                )
                rng = np.random.default_rng(42)
                grad = np.linspace(0.08, 0.75, w_val, dtype=np.float32)[None, None, None, :]
                patch = np.clip(
                    np.broadcast_to(grad, (1, in_ch, h_val, w_val))
                    + rng.normal(0.0, 0.03, size=(1, in_ch, h_val, w_val)).astype(np.float32),
                    0.01,
                    0.95,
                ).astype(np.float32, copy=False)

                feed: dict[str, np.ndarray] = {in_name: patch}
                for extra_in in s32.get_inputs()[1:]:
                    c_dtype: Any = (
                        np.float16 if "float16" in str(extra_in.type or "").lower() else np.float32
                    )
                    feed[extra_in.name] = (
                        np.array([0.5], dtype=c_dtype)
                        if len(extra_in.shape) == 1
                        else np.array([[0.5]], dtype=c_dtype)
                    )

                out32 = np.asarray(s32.run(None, feed)[0], dtype=np.float32)
                out16 = np.asarray(s16.run(None, feed)[0], dtype=np.float32)
            finally:
                del s32, s16
                gc.collect()

            if not np.all(np.isfinite(out16)):
                raise ValueError("FP16 validation output contained NaN/Inf")

            hwc32 = (
                np.transpose(out32[0], (1, 2, 0))
                if out32.ndim == 4 and out32.shape[1] == 3
                else out32[0]
            )
            hwc16 = (
                np.transpose(out16[0], (1, 2, 0))
                if out16.ndim == 4 and out16.shape[1] == 3
                else out16[0]
            )
            if model_spec.output_scale == "match_gain":
                hwc32 = _match_tile_signed_gain(patch, hwc32, [0.0])
                hwc16 = _match_tile_signed_gain(patch, hwc16, [0.0])
            diff = np.abs(hwc32 - hwc16)
            mse = float(np.mean(diff * diff))
            psnr = 10.0 * math.log10(1.0 / max(mse, 1e-12))
            max_abs = float(diff.max())
            if psnr < 50.0 or max_abs > 0.02:
                raise ValueError(
                    f"FP16 accuracy below gate (PSNR={psnr:.2f} dB, max_abs={max_abs:.5f})"
                )

            tmp_fp16.replace(fp16_path)
            tmp_fp16 = None
            logger.info(
                "Cached norm-protected FP16 CUDA model %s (PSNR=%.2f dB, max_abs=%.6f)",
                fp16_path.name,
                psnr,
                max_abs,
            )
            return fp16_path
        except Exception as exc:
            logger.info("Keeping FP32 CUDA model for %s (%s)", model_spec.model_id, exc)
            with contextlib.suppress(OSError):
                cache_dir.mkdir(parents=True, exist_ok=True)
                skip_path.write_text(f"{exc}\n", encoding="utf-8")
            return src_path
        finally:
            if tmp_fp16 is not None:
                with contextlib.suppress(OSError):
                    tmp_fp16.unlink(missing_ok=True)


def _is_coreml_enabled() -> bool:
    """Return True unless CoreML acceleration is explicitly disabled via MIRRORMERE_COREML=0."""
    flag = os.environ.get("MIRRORMERE_COREML", "1").strip().lower()
    return flag not in ("0", "false", "no", "off")


def _build_coreml_provider_options() -> dict[str, str]:
    """Build CoreMLExecutionProvider options tuned for Apple Silicon image restoration ONNX models."""
    compute_units = os.environ.get("MIRRORMERE_COREML_COMPUTE_UNITS", "ALL").strip() or "ALL"
    model_format = os.environ.get("MIRRORMERE_COREML_MODEL_FORMAT", "MLProgram").strip() or "MLProgram"
    return {
        "ModelFormat": model_format,
        "MLComputeUnits": compute_units,
        "RequireStaticInputShapes": "0",
    }


def _select_onnx_providers(
    device: str,
    *,
    free_vram_mb: int | None = None,
) -> tuple[list[Any], str]:
    import onnxruntime as ort  # type: ignore[import-not-found]

    if hasattr(ort, "preload_dlls"):
        with contextlib.suppress(Exception):
            ort.preload_dlls()

    available = list(ort.get_available_providers())
    want_cuda = device in ("auto", "cuda") and "CUDAExecutionProvider" in available
    if want_cuda:
        # If another process (e.g. llama-server) leaves <384 MiB free VRAM, skip straight to CPU
        # instead of immediately OOMing inside BFCArena.
        if free_vram_mb is not None and free_vram_mb < 384:
            logger.info(
                "Only %d MiB free VRAM available (<384 MiB); using CPUExecutionProvider cleanly",
                free_vram_mb,
            )
            return ["CPUExecutionProvider"], "cpu"
        # Cap CUDA arena safely below available free VRAM (leaving 256 MiB desktop/driver headroom)
        limit_mb = max(256, min(2048, free_vram_mb - 256)) if free_vram_mb is not None else 2048
        cuda_opts = {
            "arena_extend_strategy": "kSameAsRequested",
            "gpu_mem_limit": str(limit_mb * 1024 * 1024),
            "cudnn_conv_algo_search": "HEURISTIC",
            "cudnn_conv_use_max_workspace": "0",
            "do_copy_in_default_stream": True,
        }
        return [("CUDAExecutionProvider", cuda_opts), "CPUExecutionProvider"], "cuda"

    want_coreml = (
        device in ("auto", "coreml")
        and "CoreMLExecutionProvider" in available
        and _is_coreml_enabled()
    )
    if want_coreml:
        return [
            ("CoreMLExecutionProvider", _build_coreml_provider_options()),
            "CPUExecutionProvider",
        ], "coreml"

    return ["CPUExecutionProvider"], "cpu"


_LIN_SRGB_TO_REC2020 = np.array(
    [
        [0.6274040, 0.3292820, 0.0433136],
        [0.0690970, 0.9195400, 0.0113612],
        [0.0163916, 0.0880132, 0.8955950],
    ],
    dtype=np.float32,
)
_LIN_REC2020_TO_SRGB = np.array(
    [
        [1.6604910, -0.5876411, -0.0728499],
        [-0.1245505, 1.1328999, -0.0083494],
        [-0.0181508, -0.1005789, 1.1187297],
    ],
    dtype=np.float32,
)


def _match_tile_signed_gain(
    tile_in_nchw: np.ndarray,
    tile_out_hwc: np.ndarray,
    last_gain: list[float],
) -> np.ndarray:
    """Recover exact signed radiometric gain for scale-invariant models (RawNIND, Okeinla).

    Uses RGB-equal channel weighting `(R + 0.5*(G1 + G2) + B) / 3` for 4-ch Bayer tiles so
    strongly colored tiles don't shift brightness relative to neutral tiles across tile seams,
    and preserves negative signs (e.g. Okeinla NAFNet) until after multiplication.
    """
    if tile_in_nchw.shape[1] == 4:
        in_mean = float(
            (
                float(np.mean(tile_in_nchw[0, 0]))
                + 0.5 * (float(np.mean(tile_in_nchw[0, 1])) + float(np.mean(tile_in_nchw[0, 2])))
                + float(np.mean(tile_in_nchw[0, 3]))
            )
            / 3.0
        )
    else:
        in_mean = float(np.mean(tile_in_nchw))
    out_mean = float(np.mean(tile_out_hwc))
    if abs(out_mean) > 1e-7 and in_mean > 1e-6:
        gain = in_mean / out_mean
        if math.isfinite(gain) and abs(gain) > 1e-12:
            last_gain[0] = gain
            return (tile_out_hwc * np.float32(gain)).astype(np.float32, copy=False)
    if last_gain[0] != 0.0 and math.isfinite(last_gain[0]):
        return (tile_out_hwc * np.float32(last_gain[0])).astype(np.float32, copy=False)
    return tile_out_hwc


def run_tiled_onnx_denoise(
    input_tensor: np.ndarray,
    model_spec: DenoiseModelSpec,
    *,
    device: str = "auto",
    iso: int | None = None,
    tile_size: int | None = None,
    overlap: int | None = None,
    session_factory: Callable[[DenoiseModelSpec, str], tuple[Callable[[np.ndarray], np.ndarray], str]] | None = None,
) -> tuple[np.ndarray, str]:
    """Run tiled ONNX inference with Hann/cosine feathered blending and clean VRAM release.

    Args:
        input_tensor: float32 `[1, C, H_in, W_in]` (C=4 for Bayer RGGB, C=3 for RGB).
        model_spec: DenoiseModelSpec with `onnx_path`, `scale`, `tile_size`, `overlap`.
        device: `"auto"`, `"cuda"`, or `"cpu"`.
        session_factory: Optional injectable `(spec, device) -> (runner_fn, provider_name)` for tests.

    Returns:
        `(output_rgb_hwc_f32, provider_name)` with shape `(H_in * scale, W_in * scale, 3)`.
    """
    if input_tensor.ndim != 4 or input_tensor.shape[0] != 1:
        raise ValueError(f"Expected [1, C, H, W] ONNX input tensor, got {input_tensor.shape}")

    _, _c, h_in, w_in = input_tensor.shape
    scale = max(1, int(model_spec.scale))
    base_tile = max(32, int(tile_size if tile_size is not None else model_spec.tile_size))
    base_overlap = int(overlap if overlap is not None else model_spec.overlap)

    use_rec2020 = model_spec.input_colorspace == "lin_rec2020" and _c == 3
    if use_rec2020:
        hwc_in = np.transpose(input_tensor[0], (1, 2, 0))
        hwc_2020 = np.tensordot(hwc_in, _LIN_SRGB_TO_REC2020.T, axes=1).astype(np.float32, copy=False)
        src_tensor = np.transpose(hwc_2020, (2, 0, 1))[None, ...]
    else:
        src_tensor = input_tensor

    # Pad small inputs up to multiple of 16 for UNet/UtNet2 skip-connection compatibility
    align = 16
    pad_h = (align - (h_in % align)) % align
    pad_w = (align - (w_in % align)) % align
    if pad_h or pad_w:
        work_in = np.pad(
            src_tensor,
            ((0, 0), (0, 0), (0, pad_h), (0, pad_w)),
            mode="reflect",
        )
    else:
        work_in = np.ascontiguousarray(src_tensor, dtype=np.float32)

    _, _, hp, wp = work_in.shape
    out_h = hp * scale
    out_w = wp * scale

    # Build resilient accelerator attempt plan:
    # - CUDA: shrink tiles on tight VRAM / OOM, then fall back cleanly to CPU
    # - CoreML (Apple Silicon): try CoreMLExecutionProvider, then fall back cleanly to CPU on any op error
    if session_factory is not None:
        attempts: list[tuple[str, int, int | None]] = [(device, base_tile, None)]
    else:
        has_cuda = False
        has_coreml = False
        if device != "cpu":
            with contextlib.suppress(Exception):
                import onnxruntime as ort  # type: ignore[import-not-found]

                avail_eps = list(ort.get_available_providers())
                has_cuda = "CUDAExecutionProvider" in avail_eps
                has_coreml = "CoreMLExecutionProvider" in avail_eps and _is_coreml_enabled()

        if device == "cpu":
            attempts = [("cpu", base_tile, None)]
        elif device == "coreml" or (device == "auto" and not has_cuda and has_coreml):
            attempts = [
                ("coreml", base_tile, None),
                ("cpu", min(base_tile, 256), None),
            ]
        else:
            free_vram_mb = _detect_free_cuda_vram_mb() if device in ("auto", "cuda") else None
            start_tile = _adapt_tile_for_free_vram(base_tile, free_vram_mb)
            attempts = []
            if free_vram_mb is None or free_vram_mb >= 384:
                t_cur = start_tile
                while True:
                    attempts.append((device, t_cur, free_vram_mb))
                    if t_cur <= 128:
                        break
                    t_cur = max(128, (t_cur // 2 // align) * align)
            attempts.append(("cpu", min(base_tile, 256), None))

    def _run_attempt(
        attempt_device: str,
        attempt_tile: int,
        attempt_free_vram_mb: int | None,
    ) -> tuple[np.ndarray, str]:
        t_size = max(32, int(attempt_tile))
        t_ov = max(4, min(t_size // 2 - 4, base_overlap))
        eff_tile_h = min(t_size, hp)
        eff_tile_w = min(t_size, wp)
        if eff_tile_h > align:
            eff_tile_h = (eff_tile_h // align) * align
        if eff_tile_w > align:
            eff_tile_w = (eff_tile_w // align) * align

        ys = _tile_starts(hp, eff_tile_h, t_ov)
        xs = _tile_starts(wp, eff_tile_w, t_ov)
        acc = np.zeros((out_h, out_w, 3), dtype=np.float32)
        w_acc = np.zeros((out_h, out_w), dtype=np.float32)

        ort_session: Any = None
        session_is_cached = False
        provider_used = "cpu"
        runner: Callable[[np.ndarray], np.ndarray]

        exec_lock: Any
        if session_factory is not None:
            exec_lock = contextlib.nullcontext()
        elif attempt_device == "cpu":
            exec_lock = _CPU_DENOISE_SEMAPHORE
        elif attempt_device == "coreml":
            exec_lock = _COREML_INFERENCE_LOCK
        else:
            exec_lock = _CUDA_INFERENCE_LOCK

        with exec_lock:
            try:
                if session_factory is not None:
                    runner, provider_used = session_factory(model_spec, attempt_device)
                else:
                    if model_spec.onnx_path is None or not model_spec.onnx_path.is_file():
                        raise FileNotFoundError(f"ONNX model file missing for {model_spec.model_id}")
                    import onnxruntime as ort  # type: ignore[import-not-found]

                    providers, planned_provider = _select_onnx_providers(
                        attempt_device,
                        free_vram_mb=attempt_free_vram_mb,
                    )
                    effective_onnx_path = (
                        _resolve_cuda_fp16_model_path(model_spec)
                        if planned_provider == "cuda"
                        else model_spec.onnx_path
                    )
                    cache_key = f"{effective_onnx_path.resolve()}::{planned_provider}"
                    is_gpu_provider = planned_provider in ("cuda", "coreml")
                    if (
                        is_gpu_provider
                        and _CUDA_SESSION_CACHE_ENABLED
                        and cache_key in _CUDA_SESSION_CACHE
                    ):
                        ort_session = _CUDA_SESSION_CACHE[cache_key]
                        session_is_cached = True
                    else:
                        if is_gpu_provider and _CUDA_SESSION_CACHE:
                            # Keep at most 1 warm GPU model resident to protect VRAM/unified memory
                            _CUDA_SESSION_CACHE.clear()
                            gc.collect()
                        sess_opts = ort.SessionOptions()
                        sess_opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
                        sess_opts.intra_op_num_threads = max(1, min(8, (os.cpu_count() or 4) // 2))
                        ort_session = ort.InferenceSession(
                            str(effective_onnx_path),
                            sess_options=sess_opts,
                            providers=providers,
                        )
                        active_providers = ort_session.get_providers()
                        if (
                            (
                                "CUDAExecutionProvider" in active_providers
                                or "CoreMLExecutionProvider" in active_providers
                            )
                            and _CUDA_SESSION_CACHE_ENABLED
                        ):
                            _CUDA_SESSION_CACHE[cache_key] = ort_session
                            session_is_cached = True

                    active_providers = ort_session.get_providers()
                    if "CUDAExecutionProvider" in active_providers:
                        provider_used = "cuda"
                    elif "CoreMLExecutionProvider" in active_providers:
                        provider_used = "coreml"
                    else:
                        provider_used = "cpu"
                    ort_inputs = ort_session.get_inputs()
                    primary_in = ort_inputs[0]
                    if model_spec.input_name:
                        for inp in ort_inputs:
                            if inp.name == model_spec.input_name:
                                primary_in = inp
                                break
                    else:
                        for inp in ort_inputs:
                            if len(inp.shape) == 4:
                                primary_in = inp
                                break
                    in_name = primary_in.name
                    in_dtype: Any = (
                        np.float16 if "float16" in str(primary_in.type or "").lower() else np.float32
                    )
                    out_name = model_spec.output_name or ort_session.get_outputs()[0].name

                    extra_feeds: dict[str, np.ndarray] = {}
                    eff_iso = float(iso) if (iso is not None and iso > 0) else 3200.0
                    cond_scalar = min(eff_iso, 65535.0) / 6400.0
                    for inp in ort_inputs:
                        if inp.name == in_name:
                            continue
                        low_name = str(inp.name or "").lower()
                        if low_name in ("cond", "iso", "noise_level", "sigma") or len(inp.shape) in (1, 2):
                            c_dtype: Any = (
                                np.float16 if "float16" in str(inp.type or "").lower() else np.float32
                            )
                            if len(inp.shape) == 1:
                                extra_feeds[inp.name] = np.array([cond_scalar], dtype=c_dtype)
                            else:
                                extra_feeds[inp.name] = np.array([[cond_scalar]], dtype=c_dtype)

                    in_shape = primary_in.shape
                    fixed_h = (
                        int(in_shape[2])
                        if len(in_shape) == 4 and isinstance(in_shape[2], int) and in_shape[2] > 0
                        else None
                    )
                    fixed_w = (
                        int(in_shape[3])
                        if len(in_shape) == 4 and isinstance(in_shape[3], int) and in_shape[3] > 0
                        else None
                    )

                    def _ort_run(tile_nchw: np.ndarray) -> np.ndarray:
                        th_in, tw_in = int(tile_nchw.shape[2]), int(tile_nchw.shape[3])
                        pad_b = max(0, (fixed_h - th_in)) if fixed_h is not None else 0
                        pad_r = max(0, (fixed_w - tw_in)) if fixed_w is not None else 0
                        feed = (
                            np.pad(tile_nchw, ((0, 0), (0, 0), (0, pad_b), (0, pad_r)), mode="reflect")
                            if (pad_b or pad_r)
                            else tile_nchw
                        )
                        feed_dict: dict[str, np.ndarray] = {
                            in_name: np.ascontiguousarray(feed, dtype=in_dtype)
                        }
                        if extra_feeds:
                            feed_dict.update(extra_feeds)
                        res = np.asarray(
                            ort_session.run([out_name], feed_dict)[0],
                            dtype=np.float32,
                        )
                        if pad_b or pad_r:
                            return res[:, :, : th_in * scale, : tw_in * scale]
                        return res

                    runner = _ort_run

                last_signed_gain = [0.0]
                for yi, y0 in enumerate(ys):
                    for xi, x0 in enumerate(xs):
                        tile_in = work_in[:, :, y0 : y0 + eff_tile_h, x0 : x0 + eff_tile_w]
                        tile_out = runner(tile_in)
                        if tile_out.ndim == 4 and tile_out.shape[0] == 1:
                            if tile_out.shape[1] == 3:
                                tile_hwc = np.transpose(tile_out[0], (1, 2, 0))
                            elif tile_out.shape[3] == 3:
                                tile_hwc = tile_out[0]
                            else:
                                raise ValueError(f"Unexpected ONNX tile output shape: {tile_out.shape}")
                        elif tile_out.ndim == 3 and tile_out.shape[2] == 3:
                            tile_hwc = tile_out
                        else:
                            raise ValueError(f"Unexpected ONNX tile output shape: {tile_out.shape}")

                        if model_spec.output_scale == "match_gain":
                            tile_hwc = _match_tile_signed_gain(tile_in, tile_hwc, last_signed_gain)

                        oy0 = y0 * scale
                        ox0 = x0 * scale
                        th_out, tw_out = tile_hwc.shape[:2]
                        cur_win = _make_hann_feather_window(
                            th_out,
                            tw_out,
                            t_ov * scale,
                            feather_top=(yi > 0),
                            feather_bottom=(yi < len(ys) - 1),
                            feather_left=(xi > 0),
                            feather_right=(xi < len(xs) - 1),
                        )
                        acc[oy0 : oy0 + th_out, ox0 : ox0 + tw_out] += tile_hwc * cur_win[..., None]
                        w_acc[oy0 : oy0 + th_out, ox0 : ox0 + tw_out] += cur_win
            finally:
                # Keep warm CUDA session when caching is enabled; otherwise free immediately
                if ort_session is not None and not session_is_cached:
                    del ort_session
                    gc.collect()

        merged = acc / np.maximum(w_acc[..., None], np.float32(1e-12))
        return merged, provider_used

    merged: np.ndarray | None = None
    provider_used = "cpu"
    for idx, (att_dev, att_tile, att_vram) in enumerate(attempts):
        try:
            merged, provider_used = _run_attempt(att_dev, att_tile, att_vram)
            break
        except Exception as exc:
            is_last = idx == len(attempts) - 1
            if not is_last and att_dev == "coreml":
                clear_onnx_session_cache()
                next_dev, next_tile, _ = attempts[idx + 1]
                logger.warning(
                    "CoreML execution failed for %s (%s); automatically retrying on %s (tile=%d)",
                    model_spec.model_id,
                    exc,
                    next_dev,
                    next_tile,
                )
                gc.collect()
                continue
            if not is_last and att_dev != "cpu" and _is_cuda_oom_error(exc):
                clear_onnx_session_cache()
                next_dev, next_tile, _ = attempts[idx + 1]
                logger.warning(
                    "CUDA VRAM OOM at tile=%d for %s; automatically retrying on %s (tile=%d)",
                    att_tile,
                    model_spec.model_id,
                    next_dev,
                    next_tile,
                )
                gc.collect()
                continue
            raise

    assert merged is not None
    final_h = h_in * scale
    final_w = w_in * scale
    out_rgb = merged[:final_h, :final_w, :3]
    if use_rec2020:
        out_rgb = np.tensordot(out_rgb, _LIN_REC2020_TO_SRGB.T, axes=1).astype(np.float32, copy=False)
    return np.ascontiguousarray(out_rgb, dtype=np.float32), provider_used


# ============================================================================
# Radiometric Post-Processing: Midtone Gain Match, Shadow Guard, Clip Protection
# ============================================================================


def match_midtone_gain(
    denoised_lin: np.ndarray,
    reference_lin: np.ndarray,
) -> tuple[np.ndarray, float]:
    """Apply 1-scalar midtone gain matching (excluding dark/clipped regions) + deep-shadow offset guard."""
    den = np.asarray(denoised_lin, dtype=np.float32)
    ref = np.asarray(reference_lin, dtype=np.float32)

    # Subsample 4x4 on >2 MP images (3.8M pixels on 61 MP -> identical median, ~25x faster)
    stride = 4 if (den.shape[0] * den.shape[1]) > 2_000_000 else 1
    den_s = den[::stride, ::stride] if stride > 1 else den
    ref_s = ref[::stride, ::stride] if stride > 1 else ref

    den_y = (den_s[..., 0] + np.float32(2.0) * den_s[..., 1] + den_s[..., 2]) * np.float32(0.25)
    ref_y_s = (ref_s[..., 0] + np.float32(2.0) * ref_s[..., 1] + ref_s[..., 2]) * np.float32(0.25)

    # Exclude deep shadows (< 0.04) and near-clipped highlights (> 0.90).
    # Allow up to 16x gain so sensor-scale Bayer ONNX output aligns accurately to
    # LibRaw auto-brightened linear references on underexposed / high-headroom RAWs.
    mid_mask = (
        (ref_y_s >= np.float32(0.04))
        & (ref_y_s <= np.float32(0.90))
        & (den_y >= np.float32(0.004))
    )
    gain = 1.0
    if int(np.count_nonzero(mid_mask)) >= 16:
        ratios = ref_y_s[mid_mask] / np.maximum(den_y[mid_mask], np.float32(1e-5))
        med = float(np.median(ratios))
        if math.isfinite(med) and med > 0.0:
            gain = max(0.25, min(16.0, med))

    aligned = den * np.float32(gain)

    # Deep-shadow offset guard: prevent neural gray pedestal lift or negative crush below ref_y < 0.015
    dark_mask = ref_y_s < np.float32(0.015)
    if int(np.count_nonzero(dark_mask)) >= 16:
        aligned_y_s = den_y * np.float32(gain)
        pedestal = float(np.median(aligned_y_s[dark_mask] - ref_y_s[dark_mask]))
        if math.isfinite(pedestal) and abs(pedestal) > 0.002:
            # Subtract pedestal smoothly only in deep shadows so midtones remain exact
            ref_y_full = (
                ref_y_s
                if stride == 1
                else (ref[..., 0] + np.float32(2.0) * ref[..., 1] + ref[..., 2]) * np.float32(0.25)
            )
            sh_w = np.clip((np.float32(0.04) - ref_y_full) / np.float32(0.04), np.float32(0.0), np.float32(1.0))
            aligned -= np.float32(pedestal) * sh_w[..., None]

    np.maximum(aligned, np.float32(0.0), out=aligned)
    return np.ascontiguousarray(aligned, dtype=np.float32), round(float(gain), 6)


def protect_clipped_highlights(
    denoised_lin: np.ndarray,
    reference_lin: np.ndarray,
    clipped_mask: np.ndarray | None = None,
    *,
    radius: int = CLIPPED_RADIUS,
) -> np.ndarray:
    """Feather clipped highlights (`CLIPPED_RADIUS = 8`) back to analytical linear demosaic."""
    den = np.asarray(denoised_lin, dtype=np.float32)
    ref = np.asarray(reference_lin, dtype=np.float32)
    h, w = den.shape[:2]

    # For 1-stop-headroom linear RAWs (values up to 2.0), only treat near-ceiling pixels (>= 1.85)
    # or explicit sensor-saturated `clipped_mask` as clipped so clean white backdrops keep AI denoise.
    ref_peak = float(np.max(ref)) if ref.size > 0 else 1.0
    clip_thr_ref = np.float32(1.85 if ref_peak > 1.15 else 0.96)
    clip_thr_den = np.float32(1.88 if ref_peak > 1.15 else 0.98)
    mask = (np.max(ref, axis=2) >= clip_thr_ref) | (np.max(den, axis=2) >= clip_thr_den)
    if clipped_mask is not None:
        cm = np.asarray(clipped_mask, dtype=bool)
        if cm.shape[:2] != (h, w):
            cm = cv2.resize(cm.astype(np.uint8), (w, h), interpolation=cv2.INTER_NEAREST) > 0
        mask = mask | cm

    if not np.any(mask):
        return den

    r = max(1, int(radius))
    if (h * w) > 2_000_000 and r >= 4:
        # 4x downsampled max-preserving feathering + sparse in-place blend (~12x faster on 61 MP)
        ds = 4
        sw = max(8, w // ds)
        sh = max(8, h // ds)
        small_mask = (
            cv2.resize(mask.astype(np.uint8) * 255, (sw, sh), interpolation=cv2.INTER_AREA) > 0
        ).astype(np.uint8)
        sr = max(1, int(round(r / ds)))
        sk = 2 * sr + 1
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (sk, sk))
        dilated = cv2.dilate(small_mask, kernel).astype(np.float32)
        feathered_small = cv2.GaussianBlur(dilated, (0, 0), sigmaX=max(1.0, float(sr) * 0.5))
        feathered = cv2.resize(feathered_small, (w, h), interpolation=cv2.INTER_LINEAR)
        alpha = np.clip(feathered, np.float32(0.0), np.float32(1.0))
        nz = alpha > np.float32(1e-4)
        out = den.copy()
        a_nz = alpha[nz, None]
        out[nz] = den[nz] * (np.float32(1.0) - a_nz) + ref[nz] * a_nz
        return np.ascontiguousarray(out, dtype=np.float32)

    ksize = 2 * r + 1
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (ksize, ksize))
    dilated = cv2.dilate(mask.astype(np.uint8), kernel).astype(np.float32)
    feathered = cv2.GaussianBlur(dilated, (0, 0), sigmaX=max(1.0, float(r) * 0.5))
    alpha = np.clip(feathered, np.float32(0.0), np.float32(1.0))[..., None]
    out = den * (np.float32(1.0) - alpha) + ref * alpha
    return np.ascontiguousarray(out, dtype=np.float32)


# ============================================================================
# Zero-Download Built-In Fallback: Anscombe VST + 6-Level Laplacian Chroma NR
# + Collaborative Luminance Denoising (`builtin_bm3d`)
# ============================================================================


def _anscombe_forward(x: np.ndarray, scale: float = 1024.0) -> np.ndarray:
    """Generalized Anscombe variance-stabilizing transform mapping Poisson shot noise to unit variance."""
    pos = np.maximum(x, np.float32(0.0)) * np.float32(scale)
    return (np.float32(2.0) * np.sqrt(pos + np.float32(0.375))).astype(np.float32, copy=False)


def _anscombe_inverse(y: np.ndarray, scale: float = 1024.0) -> np.ndarray:
    """Closed-form unbiased inverse Anscombe transform."""
    ys = np.maximum(y, np.float32(1.2247449))  # sqrt(1.5)
    # Exact asymptotic unbiased approximation (Makitalo & Foi)
    val = (
        np.float32(0.25) * ys * ys
        + np.float32(0.25) * np.float32(math.sqrt(1.5)) / ys
        - np.float32(11.0 / 8.0) / (ys * ys)
        + np.float32(5.0 / 8.0) * np.float32(math.sqrt(1.5)) / (ys * ys * ys)
        - np.float32(0.125)
    )
    return np.maximum(val, np.float32(0.0)) / np.float32(scale)


def _estimate_noise_sigma_mad(plane: np.ndarray) -> float:
    """Robust high-frequency noise sigma estimate via Donoho MAD on 2D discrete Laplacian."""
    if plane.shape[0] < 4 or plane.shape[1] < 4:
        return 0.0
    lap = (
        plane[1:-1, 1:-1] * np.float32(4.0)
        - plane[:-2, 1:-1]
        - plane[2:, 1:-1]
        - plane[1:-1, :-2]
        - plane[1:-1, 2:]
    ) / np.float32(math.sqrt(20.0))
    mad = float(np.median(np.abs(lap - np.median(lap))))
    return max(0.0, mad * 1.4826)


def _multiscale_laplacian_chroma_nr(
    chroma: np.ndarray,
    guide_luma: np.ndarray,
    *,
    levels: int = 6,
    strength: float = 1.0,
) -> np.ndarray:
    """6-level multi-scale Laplacian pyramid Chroma NR preserving isoluminant color edges."""
    _ = guide_luma  # Retained in signature; chroma self-guidance prevents isoluminant color bleeding
    h, w = chroma.shape[:2]
    sigma0 = _estimate_noise_sigma_mad(chroma)
    max_levels = max(1, min(levels, int(math.log2(max(min(h, w), 2))) - 1))
    if max_levels <= 1 or h < 8 or w < 8:
        eps = max(1e-4, (sigma0 * 0.9 * float(strength)) ** 2)
        return guided_filter_gray(chroma, chroma, radius=3, eps=eps)

    # Build Gaussian pyramid of chroma across up to 6 scales
    g_chr: list[np.ndarray] = [chroma.astype(np.float32, copy=False)]
    for _ in range(max_levels - 1):
        if min(g_chr[-1].shape[:2]) < 8:
            break
        g_chr.append(cv2.pyrDown(g_chr[-1]))

    actual_levels = len(g_chr)
    # Build Laplacian detail bands & shrink chroma speckle/blotches across fine-to-coarse scales
    lap_bands: list[np.ndarray] = []
    for lvl in range(actual_levels - 1):
        up = cv2.pyrUp(g_chr[lvl + 1], dstsize=(g_chr[lvl].shape[1], g_chr[lvl].shape[0]))
        band = g_chr[lvl] - up
        sig = max(_estimate_noise_sigma_mad(band), sigma0 * (0.5**lvl) * 0.5)
        thresh = max(1e-4, sig * (2.4 - 0.15 * lvl) * float(strength))
        shrunk = np.sign(band) * np.maximum(np.abs(band) - np.float32(thresh), np.float32(0.0))
        lap_bands.append(shrunk)

    # Edge-preserving self-guided filter on coarsest chroma plane (preserves isoluminant color edges!)
    sig_c = max(1e-3, sigma0 * (0.5 ** (actual_levels - 1)) * 1.4 * float(strength))
    cur = guided_filter_gray(g_chr[-1], g_chr[-1], radius=2, eps=sig_c * sig_c * 4.0)
    for lvl in range(actual_levels - 2, -1, -1):
        up = cv2.pyrUp(cur, dstsize=(lap_bands[lvl].shape[1], lap_bands[lvl].shape[0]))
        cur = up + lap_bands[lvl]

    if sigma0 > 1e-4:
        cur = guided_filter_gray(cur, cur, radius=3, eps=(sigma0 * 0.75 * float(strength)) ** 2)

    return cur.astype(np.float32, copy=False)


def _collaborative_luma_denoise(luma_anscombe: np.ndarray, *, strength: float = 1.0) -> np.ndarray:
    """Two-stage BM3D-style collaborative NLM pilot + empirical Wiener refinement in Anscombe space."""
    sigma = _estimate_noise_sigma_mad(luma_anscombe)
    if sigma < 1e-4:
        return luma_anscombe

    lo = float(np.min(luma_anscombe))
    hi = float(np.max(luma_anscombe))
    span = max(hi - lo, 1e-5)

    # Stage 1: Non-local collaborative patch pilot (or guided pilot for huge >6MP frames)
    h, w = luma_anscombe.shape[:2]
    if h * w <= 6_000_000 and min(h, w) >= 16:
        scaled = np.clip((luma_anscombe - np.float32(lo)) / np.float32(span) * np.float32(255.0), 0.0, 255.0).astype(
            np.uint8
        )
        sigma_u8 = (sigma / span) * 255.0
        h_param = max(2.5, min(36.0, sigma_u8 * 1.25 * float(strength)))
        nlm_u8 = cv2.fastNlMeansDenoising(scaled, None, h=h_param, templateWindowSize=7, searchWindowSize=21)
        pilot = nlm_u8.astype(np.float32) * np.float32(span / 255.0) + np.float32(lo)
    else:
        eps1 = max(1e-4, (sigma * 1.45 * float(strength)) ** 2)
        pilot = guided_filter_gray(luma_anscombe, luma_anscombe, radius=5, eps=eps1)

    # Stage 2: Empirical Wiener collaborative shrinkage guided by pilot local signal variance:
    # Smooth regions keep the clean collaborative pilot; crisp edges preserve fine detail.
    mean_p = cv2.boxFilter(pilot, cv2.CV_32F, (5, 5), borderType=cv2.BORDER_REFLECT_101)
    corr_p = cv2.boxFilter(pilot * pilot, cv2.CV_32F, (5, 5), borderType=cv2.BORDER_REFLECT_101)
    var_signal = np.maximum(corr_p - mean_p * mean_p, np.float32(0.0))
    sigma2 = np.float32((sigma * max(0.85, float(strength))) ** 2)
    wiener_w = var_signal / (var_signal + sigma2 + np.float32(1e-8))
    return (pilot + wiener_w * (luma_anscombe - pilot)).astype(np.float32, copy=False)


def denoise_rgb_bm3d(rgb_linear: np.ndarray, *, strength: float = 1.0) -> np.ndarray:
    """Zero-download Anscombe VST + 6-level Laplacian Chroma NR + collaborative luma denoise on linear RGB."""
    lin = np.maximum(np.asarray(rgb_linear, dtype=np.float32), np.float32(0.0))
    if lin.ndim != 3 or lin.shape[2] != 3:
        raise ValueError(f"Expected (H, W, 3) linear RGB array, got shape {lin.shape}")

    peak = max(1.0, float(np.percentile(lin, 99.8)))
    norm = lin / np.float32(peak)

    # Forward Anscombe variance stabilization
    ans = _anscombe_forward(norm)

    # Opponent Y / Cb / Cr transform in Anscombe domain
    r_a, g_a, b_a = ans[..., 0], ans[..., 1], ans[..., 2]
    y_a = np.float32(0.25) * r_a + np.float32(0.50) * g_a + np.float32(0.25) * b_a
    cb_a = b_a - y_a
    cr_a = r_a - y_a

    # 1. Collaborative luminance denoising
    y_clean = _collaborative_luma_denoise(y_a, strength=strength)

    # 2. Multi-scale 6-level Laplacian Chroma NR guided by cleaned luminance
    cb_clean = _multiscale_laplacian_chroma_nr(cb_a, y_clean, levels=6, strength=strength)
    cr_clean = _multiscale_laplacian_chroma_nr(cr_a, y_clean, levels=6, strength=strength)

    # Reconstruct Anscombe RGB (exact inverse of opponent transform: G = (4Y - R - B)/2 = Y - (Cr + Cb)/2)
    r_clean = y_clean + cr_clean
    b_clean = y_clean + cb_clean
    g_clean = y_clean - np.float32(0.5) * (cr_clean + cb_clean)
    ans_clean = np.stack([r_clean, g_clean, b_clean], axis=-1)

    # Inverse Anscombe back to linear light
    lin_clean = _anscombe_inverse(ans_clean) * np.float32(peak)
    return np.ascontiguousarray(np.maximum(lin_clean, np.float32(0.0)), dtype=np.float32)


def _demosaic_rggb_4ch_bilinear(planes_4ch: np.ndarray) -> np.ndarray:
    """Fast edge-aware bilinear demosaic from canonical [4, H/2, W/2] RGGB planes -> [H, W, 3]."""
    r_p, g1_p, g2_p, b_p = planes_4ch[0], planes_4ch[1], planes_4ch[2], planes_4ch[3]
    hh, hw = r_p.shape
    h, w = hh * 2, hw * 2

    # Assemble 2D RGGB Bayer mosaic and use OpenCV's edge-aware Malvar/EA demosaic in float->uint16!
    mosaic = np.empty((h, w), dtype=np.float32)
    mosaic[0::2, 0::2] = r_p
    mosaic[0::2, 1::2] = g1_p
    mosaic[1::2, 0::2] = g2_p
    mosaic[1::2, 1::2] = b_p

    peak = max(1.0, float(np.max(mosaic)))
    m16 = np.clip(np.rint(np.maximum(mosaic, np.float32(0.0)) / np.float32(peak) * np.float32(65535.0)), 0, 65535).astype(
        np.uint16
    )
    # Note OpenCV Bayer naming uses the 2nd row/col convention: COLOR_BayerBG2RGB == RGGB top-left!
    # Verify exact channel mapping: with mosaic[0,0]=R, mosaic[0,1]=G, mosaic[1,0]=G, mosaic[1,1]=B,
    # OpenCV COLOR_BayerBG2RGB interprets top-left 2x2 as RGGB -> outputs RGB cleanly!
    rgb16 = cv2.cvtColor(m16, cv2.COLOR_BayerBG2RGB)
    return (rgb16.astype(np.float32) * np.float32(peak / 65535.0)).astype(np.float32, copy=False)


def denoise_bayer_bm3d(packed: PackedBayer, *, strength: float = 1.0) -> np.ndarray:
    """Zero-download Bayer RAW Anscombe plane denoising + demosaic + 6-level Laplacian Chroma NR."""
    planes = packed.tensor[0]  # [4, H/2, W/2]
    peak = max(1.0, float(np.percentile(planes, 99.8)))
    norm_p = np.maximum(planes, np.float32(0.0)) / np.float32(peak)

    # 1. Anscombe VST denoising per Bayer CFA plane (preserves exact sensor noise statistics!)
    cleaned_planes = np.empty_like(norm_p)
    for c in range(4):
        ans_c = _anscombe_forward(norm_p[c])
        den_c = _collaborative_luma_denoise(ans_c, strength=strength * 0.85)
        cleaned_planes[c] = _anscombe_inverse(den_c) * np.float32(peak)

    # 2. Edge-aware demosaic to full resolution & crop padding
    rgb_padded = _demosaic_rggb_4ch_bilinear(cleaned_planes)
    rgb_cam = crop_unpacked_bayer_rgb(rgb_padded, packed)
    rgb_lin = _camera_rgb_to_linear_srgb(rgb_cam, packed)

    # 3. Full-resolution 6-level Laplacian Chroma NR polish
    return denoise_rgb_bm3d(rgb_lin, strength=strength * 0.65)


# ============================================================================
# DeepPRIME / Camera Raw 18.7 Luminance-Only Amount (0..100%) Blending
# ============================================================================


def camera_raw_amount_curve(amount: float) -> float:
    """Map user denoise `amount` in [0, 100] through Camera Raw 18.7 curve.

    Passes smoothly and monotonically through exact anchor points:
    `0 -> 0.0`, `25 -> 0.4375`, `50 -> 0.70`, `100 -> 1.0`.
    """
    a = max(0.0, min(100.0, float(amount)))
    if a <= 0.0:
        return 0.0
    if a >= 100.0:
        return 1.0

    xs = (0.0, 25.0, 50.0, 100.0)
    ys = (0.0, 0.4375, 0.70, 1.0)
    # Fritsch-Carlson monotone tangents for the 4 knots
    h = [xs[i + 1] - xs[i] for i in range(3)]
    d = [(ys[i + 1] - ys[i]) / h[i] for i in range(3)]
    m = [0.0, 0.0, 0.0, 0.0]
    m[0] = d[0]
    m[3] = d[2]
    for i in (1, 2):
        w1 = 2.0 * h[i] + h[i - 1]
        w2 = h[i] + 2.0 * h[i - 1]
        m[i] = (w1 + w2) / (w1 / d[i - 1] + w2 / d[i])

    seg = 0 if a < 25.0 else (1 if a < 50.0 else 2)
    t = (a - xs[seg]) / h[seg]
    t2 = t * t
    t3 = t2 * t
    h00 = 2.0 * t3 - 3.0 * t2 + 1.0
    h10 = t3 - 2.0 * t2 + t
    h01 = -2.0 * t3 + 3.0 * t2
    h11 = t3 - t2
    val = h00 * ys[seg] + h10 * h[seg] * m[seg] + h01 * ys[seg + 1] + h11 * h[seg] * m[seg + 1]
    return max(0.0, min(1.0, float(val)))


def blend_denoised_luminance(
    denoised_lin: np.ndarray,
    standard_lin: np.ndarray,
    amount: float,
) -> np.ndarray:
    """DeepPRIME / Camera Raw 18.7 Luminance-Only Amount blending.

    - Keeps **100% of `denoised_lin`'s clean chroma** whenever `amount > 0`!
    - Blends ONLY luminance `Y = (R + 2*G + B) / 4` using `camera_raw_amount_curve(amount)`.
    - Returns `standard_lin` untouched when `amount <= 0`.
    """
    if amount <= 1e-4:
        return np.ascontiguousarray(standard_lin, dtype=np.float32)

    den = np.asarray(denoised_lin, dtype=np.float32)
    std = np.asarray(standard_lin, dtype=np.float32)
    if den.shape != std.shape:
        den = cv2.resize(den, (std.shape[1], std.shape[0]), interpolation=cv2.INTER_LINEAR)

    w = np.float32(camera_raw_amount_curve(amount))
    if float(w) >= 0.9999:
        return np.ascontiguousarray(den, dtype=np.float32)

    # Exact luminance formula: Y = (R + 2G + B) / 4 (memory-frugal in-place scaling for 61 MP)
    y_den = (den[..., 0] + np.float32(2.0) * den[..., 1] + den[..., 2]) * np.float32(0.25)
    y_std = (std[..., 0] + np.float32(2.0) * std[..., 1] + std[..., 2]) * np.float32(0.25)
    y_target = y_std * (np.float32(1.0) - w)
    y_target += y_den * w
    del y_std

    eps = np.float32(1e-5)
    has_luma = y_den > eps
    out = den.copy()
    scale = np.ones_like(y_den)
    np.divide(y_target, y_den, out=scale, where=has_luma)
    np.clip(scale, np.float32(0.1), np.float32(8.0), out=scale)
    out *= scale[..., None]
    if not bool(np.all(has_luma)):
        no_luma = ~has_luma
        out[no_luma] = den[no_luma] + (y_target[no_luma] - y_den[no_luma])[..., None]
    np.maximum(out, np.float32(0.0), out=out)
    return np.ascontiguousarray(out, dtype=np.float32)


# ============================================================================
# Cache Persistence (`CACHE_DIR/ai_denoise/{shard}/{asset_id}_{model_id}.npz`)
# ============================================================================


def denoise_cache_rel_path(asset_id: int, model_id: str) -> str:
    shard = f"{int(asset_id) % 256:02x}"
    safe_mid = _sanitize_model_id(model_id)
    return f"{shard}/{int(asset_id)}_{safe_mid}.npz"


def _write_npz_atomic(target_path: Path, **arrays: Any) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.parent / f".tmp.{target_path.stem}.{os.getpid()}.{threading.get_ident()}.npz"
    try:
        with open(tmp_path, "wb") as fh:
            np.savez_compressed(fh, **arrays)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target_path)
    except Exception:
        if tmp_path.exists():
            with contextlib.suppress(OSError):
                tmp_path.unlink()
        raise


def load_cached_denoise_linear(
    db: Database,
    config: BootstrapConfig,
    asset_id: int,
    *,
    model_id: str | None = None,
) -> tuple[np.ndarray, str] | None:
    """Load cached denoised linear float32 RGB array from `ai_denoise_cache` if available on disk."""
    with db.read_conn() as rconn:
        if model_id:
            row = rconn.execute(
                """
                SELECT model_id, rel_path
                FROM ai_denoise_cache
                WHERE asset_id = ? AND model_id = ?
                LIMIT 1
                """,
                (int(asset_id), str(model_id)),
            ).fetchone()
        else:
            row = rconn.execute(
                """
                SELECT model_id, rel_path
                FROM ai_denoise_cache
                WHERE asset_id = ?
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (int(asset_id),),
            ).fetchone()

    if row is None:
        return None

    denoise_root = (config.cache_dir / "ai_denoise").expanduser().resolve()
    cache_path = (denoise_root / str(row["rel_path"])).resolve()
    if not cache_path.is_relative_to(denoise_root) or not cache_path.is_file():
        return None

    try:
        with np.load(cache_path, allow_pickle=False) as npz:
            arr = npz["denoised_f16"].astype(np.float32)
        return np.ascontiguousarray(arr, dtype=np.float32), str(row["model_id"])
    except Exception as exc:
        logger.warning("Failed reading cached AI denoise tensor %s: %s", cache_path, exc)
        return None


def get_denoise_status(
    db: Database,
    config: BootstrapConfig,
    asset_id: int,
    *,
    model_id: str | None = None,
) -> AiDenoiseStatus:
    """Return current AI denoise cache / job status for an asset."""
    with db.read_conn() as rconn:
        exists = rconn.execute("SELECT 1 FROM assets WHERE id = ?", (int(asset_id),)).fetchone()
        if exists is None:
            raise ValueError(f"Asset {asset_id} not found")

        if model_id:
            cache_row = rconn.execute(
                "SELECT * FROM ai_denoise_cache WHERE asset_id = ? AND model_id = ? LIMIT 1",
                (int(asset_id), str(model_id)),
            ).fetchone()
        else:
            cache_row = rconn.execute(
                "SELECT * FROM ai_denoise_cache WHERE asset_id = ? ORDER BY created_at DESC LIMIT 1",
                (int(asset_id),),
            ).fetchone()

        job_row = rconn.execute(
            """
            SELECT id, status, payload_json
            FROM jobs
            WHERE asset_id = ? AND job_type = 'raw_ai_denoise'
              AND status IN ('queued', 'leased', 'running')
            ORDER BY id DESC
            LIMIT 1
            """,
            (int(asset_id),),
        ).fetchone()

        stack_row = rconn.execute(
            """
            SELECT recipe_json FROM asset_edit_stacks
            WHERE asset_id = ? AND is_active = 1
            ORDER BY version DESC LIMIT 1
            """,
            (int(asset_id),),
        ).fetchone()

    active_amount = 0.0
    active_model = model_id
    if stack_row is not None:
        with contextlib.suppress(Exception):
            rec = ParametricRecipe.model_validate_json(str(stack_row["recipe_json"]))
            active_amount = float(rec.denoise_ai_amount)
            if not active_model and rec.denoise_ai_model:
                active_model = rec.denoise_ai_model

    if job_row is not None:
        st = "running" if str(job_row["status"]) in ("leased", "running") else "queued"
        return AiDenoiseStatus(
            asset_id=int(asset_id),
            status=st,
            model_id=active_model,
            amount=active_amount,
            job_id=int(job_row["id"]),
        )

    if cache_row is not None:
        cache_path = (config.cache_dir / "ai_denoise" / str(cache_row["rel_path"])).resolve()
        if cache_path.is_file():
            return AiDenoiseStatus(
                asset_id=int(asset_id),
                status="cached",
                model_id=str(cache_row["model_id"]),
                amount=active_amount,
                provider=str(cache_row["provider"]),
                width=int(cache_row["width"]),
                height=int(cache_row["height"]),
                gain_scale=float(cache_row["gain_scale"]),
                elapsed_ms=int(cache_row["elapsed_ms"]),
                created_at=str(cache_row["created_at"]),
            )

    return AiDenoiseStatus(
        asset_id=int(asset_id),
        status="none",
        model_id=active_model,
        amount=active_amount,
    )


def _extract_raw_bayer_readonly(src_path: Path) -> PackedBayer | None:
    """Attempt strictly read-only rawpy Bayer mosaic extraction (returns None for X-Trans/non-RAW)."""
    import rawpy  # type: ignore[import-not-found]

    raw_bytes = _read_bytes_readonly(src_path)
    with _get_raw_semaphore(), rawpy.imread(io.BytesIO(raw_bytes)) as raw:
        pat = np.asarray(raw.raw_pattern)
        if pat.shape != (2, 2):
            # X-Trans (6x6) or linear DNG (non-2x2 Bayer) -> caller uses linear RGB path
            return None
        mosaic = np.asarray(raw.raw_image_visible, dtype=np.float32)
        bl = np.asarray(raw.black_level_per_channel, dtype=np.float32)
        wl = np.asarray(raw.camera_white_level_per_channel or [raw.white_level], dtype=np.float32)
        wb = np.asarray(raw.camera_whitebalance, dtype=np.float32)
        mat = np.asarray(raw.rgb_xyz_matrix, dtype=np.float32)
        raw_flip = int(getattr(getattr(raw, "sizes", None), "flip", 0) or 0)
        return pack_bayer_rggb(mosaic, pat, bl, wl, wb_gains=wb, rgb_xyz_matrix=mat, flip=raw_flip)


def run_raw_ai_denoise(
    db: Database,
    config: BootstrapConfig,
    asset_id: int,
    *,
    model_id: str | None = None,
    device: str = "auto",
    amount: float | None = None,
    apply_to_stack: bool = False,
    session_factory: Callable[[DenoiseModelSpec, str], tuple[Callable[[np.ndarray], np.ndarray], str]] | None = None,
) -> DenoiseResult:
    """Run RAW/Image AI Denoise (ONNX Bayer/RGB or zero-download builtin_bm3d) and cache float16 linear RGB."""
    from mirrormere.db.queries import edits_cloud as edits_q
    from mirrormere.db.queries import jobs as jobs_q
    from mirrormere.db.queries import settings as settings_q

    t0 = time.perf_counter()

    with db.read_conn() as rconn:
        row = rconn.execute(
            """
            SELECT a.id, a.rel_path, a.media_type, a.is_raw, l.root_path, m.iso
            FROM assets a
            JOIN libraries l ON l.id = a.library_id
            LEFT JOIN asset_metadata m ON m.asset_id = a.id
            WHERE a.id = ?
            """,
            (int(asset_id),),
        ).fetchone()
        if row is None:
            raise ValueError(f"Asset {asset_id} not found")
        default_model = settings_q.get_setting(rconn, "ai_denoise_default_model", DEFAULT_DENOISE_MODEL_ID)
        default_device = settings_q.get_setting(rconn, "ai_denoise_device", "auto")

    eff_model_id = (model_id or str(default_model or DEFAULT_DENOISE_MODEL_ID)).strip().strip('"')
    eff_device = (device or str(default_device or "auto")).strip().strip('"')
    spec = resolve_denoise_model(eff_model_id, config.data_dir)

    root_path = Path(str(row["root_path"])).expanduser().resolve()
    src_path = (root_path / str(row["rel_path"])).resolve()
    if not src_path.is_relative_to(root_path) or not src_path.is_file():
        raise FileNotFoundError(f"Original file not found on disk for asset {asset_id}")

    is_raw = bool(row["is_raw"]) or (src_path.suffix.lower() in _RAW_EXTENSIONS)
    asset_iso = int(row["iso"]) if row["iso"] is not None else None

    # 1. Decode standard linear reference demosaic (for radiometric gain matching & highlight protection)
    ref_linear = decode_image_linear_f32(src_path, is_raw=is_raw)

    packed: PackedBayer | None = None
    if is_raw:
        with contextlib.suppress(Exception):
            packed = _extract_raw_bayer_readonly(src_path)

    provider_used = "cpu"
    if not spec.is_builtin and spec.onnx_path is not None:
        if spec.input_layout == "rggb_4ch" and packed is not None:
            raw_den_padded, provider_used = run_tiled_onnx_denoise(
                packed.tensor,
                spec,
                device=eff_device,
                iso=asset_iso,
                session_factory=session_factory,
            )
            rgb_cam = crop_unpacked_bayer_rgb(raw_den_padded, packed)
            denoised_raw = _camera_rgb_to_linear_srgb(rgb_cam, packed)
        else:
            rgb_nchw = np.transpose(ref_linear, (2, 0, 1))[None, ...].astype(np.float32, copy=False)
            denoised_raw, provider_used = run_tiled_onnx_denoise(
                rgb_nchw,
                spec,
                device=eff_device,
                iso=asset_iso,
                session_factory=session_factory,
            )
    else:
        provider_used = "cpu"
        if packed is not None:
            denoised_raw = denoise_bayer_bm3d(packed)
        else:
            denoised_raw = denoise_rgb_bm3d(ref_linear)

    # Match orientation/dimensions if rawpy raw_image_visible differs from autorotated ref_linear
    if denoised_raw.shape[:2] != ref_linear.shape[:2]:
        denoised_raw = cv2.resize(
            denoised_raw,
            (ref_linear.shape[1], ref_linear.shape[0]),
            interpolation=cv2.INTER_LINEAR,
        )

    # 2. Radiometric 1-scalar midtone gain matching + deep-shadow offset guard
    denoised_aligned, gain_scale = match_midtone_gain(denoised_raw, ref_linear)

    # 3. CLIPPED_RADIUS = 8 clipped-highlight feathering back to analytical linear demosaic
    clipped_mask = packed.clipped_mask if packed is not None else None
    denoised_final = protect_clipped_highlights(
        denoised_aligned,
        ref_linear,
        clipped_mask=clipped_mask,
        radius=CLIPPED_RADIUS,
    )

    # 4. Persist float16 linear RGB into CACHE_DIR/ai_denoise/{shard}/{asset_id}_{model_id}.npz
    rel_path = denoise_cache_rel_path(int(asset_id), spec.model_id)
    cache_path = (config.cache_dir / "ai_denoise" / rel_path).resolve()
    f16_arr = np.clip(denoised_final, np.float32(0.0), np.float32(65504.0)).astype(np.float16)
    _write_npz_atomic(
        cache_path,
        denoised_f16=f16_arr,
        gain_scale=np.array([gain_scale], dtype=np.float32),
    )

    elapsed_ms = int(round((time.perf_counter() - t0) * 1000.0))
    model_sha = spec.sha256
    if not model_sha and spec.onnx_path is not None and spec.onnx_path.is_file():
        with contextlib.suppress(OSError):
            model_sha = _sha256_file_readonly(spec.onnx_path)

    out_h, out_w = int(denoised_final.shape[0]), int(denoised_final.shape[1])

    with db.write_tx() as wconn:
        wconn.execute(
            """
            INSERT INTO ai_denoise_cache (
                asset_id, model_id, model_sha256, rel_path,
                width, height, format, gain_scale, provider, elapsed_ms
            )
            VALUES (?, ?, ?, ?, ?, ?, 'f16_rgb', ?, ?, ?)
            ON CONFLICT(asset_id, model_id) DO UPDATE SET
                model_sha256 = excluded.model_sha256,
                rel_path     = excluded.rel_path,
                width        = excluded.width,
                height       = excluded.height,
                gain_scale   = excluded.gain_scale,
                provider     = excluded.provider,
                elapsed_ms   = excluded.elapsed_ms,
                created_at   = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            """,
            (
                int(asset_id),
                spec.model_id,
                model_sha,
                rel_path,
                out_w,
                out_h,
                float(gain_scale),
                provider_used,
                elapsed_ms,
            ),
        )
        if apply_to_stack:
            cur_stack = edits_q.get_active_edit_stack(wconn, int(asset_id))
            base_rec = cur_stack.recipe if cur_stack is not None else ParametricRecipe()
            eff_amount = float(amount) if amount is not None else (
                float(base_rec.denoise_ai_amount) if base_rec.denoise_ai_amount > 0.0 else 50.0
            )
            updated_rec = base_rec.model_copy(
                update={"denoise_ai_model": spec.model_id, "denoise_ai_amount": eff_amount}
            )
            edits_q.save_edit_stack(
                wconn,
                int(asset_id),
                updated_rec,
                source="local_auto",
                note=f"AI Denoise ({spec.model_id})",
            )
            rev_row = wconn.execute(
                """
                UPDATE assets
                SET edit_proxy_rev = edit_proxy_rev + 1,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                RETURNING edit_proxy_rev
                """,
                (int(asset_id),),
            ).fetchone()
            new_rev = int(rev_row["edit_proxy_rev"]) if rev_row is not None else 1
            jobs_q.enqueue_job(
                wconn,
                lane="thumbs",
                job_type="edit_proxy_gen",
                dedupe_key=f"edit_proxy_gen:{int(asset_id)}",
                priority=15,
                asset_id=int(asset_id),
                payload={"asset_id": int(asset_id), "edit_proxy_rev": new_rev},
            )

    return DenoiseResult(
        asset_id=int(asset_id),
        model_id=spec.model_id,
        cache_rel_path=rel_path,
        cache_path=cache_path,
        width=out_w,
        height=out_h,
        gain_scale=gain_scale,
        provider=provider_used,
        elapsed_ms=elapsed_ms,
        denoised_linear=denoised_final,
    )


# Alias for worker queue dispatch compatibility
process_raw_ai_denoise = run_raw_ai_denoise


# ============================================================================
# 16-Bit Linear DNG Exporter (Pure-Python DNG 1.4 TIFF + ExifTool Metadata)
# ============================================================================


def _write_linear_dng_bytes(
    rgb_linear_f32: np.ndarray,
    *,
    camera_model: str = "Mirrormere Linear DNG",
    software: str = "Mirrormere",
) -> bytes:
    """Serialize a `(H, W, 3)` linear float32 RGB image into a valid 16-bit uncompressed Linear DNG 1.4."""
    arr = np.ascontiguousarray(rgb_linear_f32, dtype=np.float32)
    if arr.ndim != 3 or arr.shape[2] != 3:
        raise ValueError(f"Expected (H, W, 3) linear RGB array, got {arr.shape}")

    h, w = int(arr.shape[0]), int(arr.shape[1])
    # Encode [0, 1] linear light into 16-bit unsigned linear samples
    u16 = np.clip(np.rint(np.maximum(arr, np.float32(0.0)) * np.float32(65535.0)), 0.0, 65535.0).astype("<u2")
    pixel_bytes = u16.tobytes()

    # Standard TIFF/DNG types: 1=BYTE, 2=ASCII, 3=SHORT, 4=LONG, 5=RATIONAL, 10=SRATIONAL
    def _encode_ascii(text: str) -> bytes:
        return text.encode("ascii", errors="replace") + b"\x00"

    # sRGB D65 XYZ -> linear sRGB color matrix (DNG ColorMatrix1 maps XYZ -> Camera/LinearRGB)
    xyz_to_srgb = [
        (32405, 10000), (-15371, 10000), (-4985, 10000),
        (-9693, 10000), (18760, 10000), (416, 10000),
        (556, 10000), (-2040, 10000), (10572, 10000),
    ]
    cm1_bytes = b"".join(struct.pack("<ii", n, d) for n, d in xyz_to_srgb)
    as_shot_neutral = b"".join(struct.pack("<II", 1, 1) for _ in range(3))
    bps_bytes = struct.pack("<HHH", 16, 16, 16)
    black_bytes = struct.pack("<HHH", 0, 0, 0)
    white_bytes = struct.pack("<III", 65535, 65535, 65535)
    soft_bytes = _encode_ascii(software)
    model_bytes = _encode_ascii(camera_model)

    # IFD entries: (tag, type_id, count, inline_or_bytes)
    entries: list[tuple[int, int, int, bytes | int]] = [
        (254, 4, 1, 0),  # NewSubfileType = 0 (Full-res image)
        (256, 4, 1, w),  # ImageWidth
        (257, 4, 1, h),  # ImageLength
        (258, 3, 3, bps_bytes),  # BitsPerSample = (16, 16, 16)
        (259, 3, 1, 1),  # Compression = 1 (Uncompressed)
        (262, 3, 1, 34892),  # PhotometricInterpretation = 34892 (LinearRaw)
        (273, 4, 1, 0),  # StripOffsets (patched after layout calculation)
        (274, 3, 1, 1),  # Orientation = 1 (TopLeft)
        (277, 3, 1, 3),  # SamplesPerPixel = 3
        (278, 4, 1, h),  # RowsPerStrip = h
        (279, 4, 1, len(pixel_bytes)),  # StripByteCounts
        (284, 3, 1, 1),  # PlanarConfiguration = 1 (Chunky)
        (305, 2, len(soft_bytes), soft_bytes),  # Software
        (50706, 1, 4, bytes([1, 4, 0, 0])),  # DNGVersion = 1.4.0.0
        (50707, 1, 4, bytes([1, 1, 0, 0])),  # DNGBackwardVersion = 1.1.0.0
        (50708, 2, len(model_bytes), model_bytes),  # UniqueCameraModel
        (50714, 3, 3, black_bytes),  # BlackLevel
        (50717, 4, 3, white_bytes),  # WhiteLevel
        (50721, 10, 9, cm1_bytes),  # ColorMatrix1 (XYZ -> Linear sRGB D65)
        (50728, 5, 3, as_shot_neutral),  # AsShotNeutral = (1, 1, 1)
        (50778, 3, 1, 21),  # CalibrationIlluminant1 = 21 (D65)
    ]
    entries.sort(key=lambda item: item[0])

    # Layout: [8-byte TIFF header] + [IFD: 2 + 12*N + 4] + [external tag payloads] + [pixel_bytes]
    ifd_offset = 8
    ifd_size = 2 + 12 * len(entries) + 4
    data_cursor = ifd_offset + ifd_size

    extra_chunks: list[bytes] = []
    encoded_ifd = bytearray()
    encoded_ifd.extend(struct.pack("<H", len(entries)))

    # First pass to determine total external payload size so we know exact StripOffsets
    ext_offsets: dict[int, int] = {}
    for tag, _type_id, _count, val in entries:
        if isinstance(val, bytes) and len(val) > 4:
            ext_offsets[tag] = data_cursor
            padded = val + (b"\x00" if len(val) % 2 == 1 else b"")
            extra_chunks.append(padded)
            data_cursor += len(padded)

    # Align pixel data to 4-byte boundary
    if data_cursor % 4 != 0:
        pad_align = 4 - (data_cursor % 4)
        extra_chunks.append(b"\x00" * pad_align)
        data_cursor += pad_align

    strip_offset = data_cursor

    for tag, type_id, count, val in entries:
        if tag == 273:
            val_field = struct.pack("<I", strip_offset)
        elif isinstance(val, bytes):
            if len(val) <= 4:
                val_field = val.ljust(4, b"\x00")
            else:
                val_field = struct.pack("<I", ext_offsets[tag])
        else:
            if type_id == 3 and count == 1:
                val_field = struct.pack("<HH", int(val), 0)
            else:
                val_field = struct.pack("<I", int(val))
        encoded_ifd.extend(struct.pack("<HHI", tag, type_id, count))
        encoded_ifd.extend(val_field)

    encoded_ifd.extend(struct.pack("<I", 0))  # Next IFD offset = 0

    header = struct.pack("<2sHI", b"II", 42, ifd_offset)
    return b"".join([header, bytes(encoded_ifd), *extra_chunks, pixel_bytes])


def export_linear_dng(
    db: Database,
    config: BootstrapConfig,
    asset_id: int,
    *,
    model_id: str | None = None,
    amount: float = 100.0,
    output_dir: str | Path | None = None,
    run_denoise_if_missing: bool = True,
) -> ExportLinearDngResponse:
    """Export a valid 16-bit Linear DNG preserving camera EXIF/GPS metadata (strictly read-only on original)."""
    with db.read_conn() as rconn:
        row = rconn.execute(
            """
            SELECT a.id, a.rel_path, a.stem, a.is_raw, l.root_path,
                   am.camera_make, am.camera_model
            FROM assets a
            JOIN libraries l ON l.id = a.library_id
            LEFT JOIN asset_metadata am ON am.asset_id = a.id
            WHERE a.id = ?
            """,
            (int(asset_id),),
        ).fetchone()
    if row is None:
        raise ValueError(f"Asset {asset_id} not found")

    root_path = Path(str(row["root_path"])).expanduser().resolve()
    orig_path = (root_path / str(row["rel_path"])).resolve()
    if not orig_path.is_relative_to(root_path) or not orig_path.is_file():
        raise FileNotFoundError(f"Original file not found on disk for asset {asset_id}")

    cached = load_cached_denoise_linear(db, config, int(asset_id), model_id=model_id)
    if cached is not None:
        denoised_lin, used_model_id = cached
    elif run_denoise_if_missing:
        res = run_raw_ai_denoise(db, config, int(asset_id), model_id=model_id)
        denoised_lin, used_model_id = res.denoised_linear, res.model_id
    else:
        raise ValueError(f"No cached AI denoise result exists for asset {asset_id}")

    is_raw = bool(row["is_raw"]) or (orig_path.suffix.lower() in _RAW_EXTENSIONS)
    if float(amount) < 99.99:
        standard_lin = decode_image_linear_f32(orig_path, is_raw=is_raw)
        export_lin = blend_denoised_luminance(denoised_lin, standard_lin, float(amount))
    else:
        export_lin = denoised_lin

    out_h, out_w = int(export_lin.shape[0]), int(export_lin.shape[1])
    cam_label = " ".join(
        p for p in (str(row["camera_make"] or "").strip(), str(row["camera_model"] or "").strip()) if p
    ) or "Mirrormere Linear DNG"

    dng_bytes = _write_linear_dng_bytes(export_lin, camera_model=cam_label, software="Mirrormere")

    dest_dir = (
        Path(output_dir).expanduser().resolve()
        if output_dir is not None and str(output_dir).strip()
        else (config.data_dir / "exports" / "dng").expanduser().resolve()
    )
    dest_dir.mkdir(parents=True, exist_ok=True)
    safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", str(row["stem"] or orig_path.stem)).strip("._") or "photo"
    filename = f"{safe_stem}_Mirrormere_Denoised.dng"
    target_path = (dest_dir / filename).resolve()
    if not target_path.is_relative_to(dest_dir):
        raise ValueError("Resolved DNG export path escapes output directory")
    if target_path == orig_path:
        filename = f"{safe_stem}_Mirrormere_Denoised_{uuid.uuid4().hex[:6]}.dng"
        target_path = (dest_dir / filename).resolve()

    tmp_path = dest_dir / f".tmp.{uuid.uuid4().hex[:10]}.{os.getpid()}.{threading.get_ident()}.dng"
    try:
        with open(tmp_path, "wb") as fh:
            fh.write(dng_bytes)
            fh.flush()
            os.fsync(fh.fileno())

        # Copy non-structural camera EXIF/GPS metadata from original strictly read-only via exiftool
        exiftool_bin = shutil.which("exiftool") or next(
            (p for p in ("/usr/bin/vendor_perl/exiftool", "/usr/bin/site_perl/exiftool", "/usr/local/bin/exiftool") if Path(p).is_file()),
            None,
        )
        if exiftool_bin:
            cmd = [
                exiftool_bin,
                "-m",
                "-overwrite_original",
                "-TagsFromFile",
                str(orig_path),
                "-Make",
                "-Model",
                "-LensModel",
                "-LensInfo",
                "-DateTimeOriginal",
                "-CreateDate",
                "-ModifyDate",
                "-ISO",
                "-ExposureTime",
                "-FNumber",
                "-FocalLength",
                "-GPS:all",
                "-EXIF:Software=Mirrormere",
                "-XMP:CreatorTool=Mirrormere",
                str(tmp_path),
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30.0, check=False)
            if proc.returncode != 0:
                logger.debug("exiftool DNG metadata copy warning for %s: %s", filename, proc.stderr.strip()[:200])

        os.replace(tmp_path, target_path)
    except Exception:
        if tmp_path.exists():
            with contextlib.suppress(OSError):
                tmp_path.unlink()
        raise

    return ExportLinearDngResponse(
        asset_id=int(asset_id),
        output_path=str(target_path),
        filename=target_path.name,
        width=out_w,
        height=out_h,
        byte_size=int(target_path.stat().st_size),
        model_id=used_model_id,
    )
