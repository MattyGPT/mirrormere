"""On-demand local CPU masking (0 MiB VRAM): optional ONNX + fast edge-aware OpenCV mattes & compositing."""

from __future__ import annotations

import contextlib
import logging
import os
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image

from mirrormere import models_manager as mm
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries.masks import upsert_asset_mask
from mirrormere.models import AssetMaskOut, LocalMaskAdjustment, MaskType
from mirrormere.worker.handlers.proxies import ensure_proxy

logger = logging.getLogger(__name__)

VALID_MASK_TYPES: frozenset[str] = frozenset(
    {"subject", "background", "sky", "depth_foreground", "depth_background"}
)

_WORK_MAX_EDGE = 320
_ONNX_LOCK = threading.Lock()
_ONNX_SESSIONS: dict[str, Any] = {}


def mask_rel_path(asset_id: int, mask_type: str) -> str:
    """Return canonical relative matte path under CACHE_DIR/masks/."""
    shard = f"{int(asset_id) % 256:02x}"
    return f"{shard}/{int(asset_id)}_{mask_type}.png"


def _resolve_mask_proxy_path(
    db: Database,
    config: BootstrapConfig,
    asset_id: int,
) -> Path:
    """Prefer cached vlm_1024 / grid_640 / loupe_2560 proxy, or generate vlm_1024 on demand."""
    with db.read_conn() as rconn:
        rows = rconn.execute(
            """
            SELECT tier, rel_path
            FROM asset_proxies
            WHERE asset_id = ? AND tier IN ('vlm_1024', 'grid_640', 'loupe_2560')
            """,
            (int(asset_id),),
        ).fetchall()
    by_tier = {str(r["tier"]): str(r["rel_path"]) for r in rows}
    for tier in ("vlm_1024", "grid_640", "loupe_2560"):
        rel = by_tier.get(tier)
        if rel:
            candidate = config.proxies_dir / rel
            if candidate.is_file() and candidate.stat().st_size > 0:
                return candidate
    return ensure_proxy(db, config, int(asset_id), "vlm_1024")


def _get_cpu_onnx_session(model_path: Path) -> Any | None:
    """Lazily load an optional local ONNX mask model strictly on CPUExecutionProvider (0 MiB VRAM)."""
    if not model_path.is_file():
        return None
    key = str(model_path.resolve())
    with _ONNX_LOCK:
        cached = _ONNX_SESSIONS.get(key)
        if cached is not None:
            return cached
        try:
            import onnxruntime as ort

            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 4
            opts.inter_op_num_threads = 1
            opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            sess = ort.InferenceSession(
                key,
                sess_options=opts,
                providers=["CPUExecutionProvider"],
            )
            _ONNX_SESSIONS[key] = sess
            return sess
        except Exception as exc:
            logger.warning("Failed to load optional CPU ONNX mask model %s: %s", model_path.name, exc)
            return None


def guided_filter_matte(
    guide_rgb_or_luma: np.ndarray,
    matte: np.ndarray,
    *,
    radius: int = 8,
    eps: float = 1e-3,
) -> np.ndarray:
    """Fast O(N) OpenCV box-filter Guided Filter matte refinement (Compositor GuidedMatte pattern).

    Refines a coarse or upscaled alpha matte against the image luminance guide so hair, foliage,
    and horizon mask boundaries hug real image luminance edges instead of producing Gaussian halos.
    Accepts float32 [0..1] or uint8 [0..255] guide/matte and returns float32 in [0.0, 1.0].
    """
    if guide_rgb_or_luma.ndim == 3 and guide_rgb_or_luma.shape[2] >= 3:
        g_rgb = guide_rgb_or_luma[..., :3].astype(np.float32)
        if guide_rgb_or_luma.dtype == np.uint8 or float(np.max(g_rgb)) > 1.5:
            g_rgb = g_rgb * (1.0 / 255.0)
        guide = (0.299 * g_rgb[..., 0] + 0.587 * g_rgb[..., 1] + 0.114 * g_rgb[..., 2]).astype(
            np.float32
        )
    else:
        guide = np.asarray(guide_rgb_or_luma, dtype=np.float32)
        if guide.ndim == 3:
            guide = guide[..., 0]
        if guide_rgb_or_luma.dtype == np.uint8 or float(np.max(guide)) > 1.5:
            guide = guide * (1.0 / 255.0)

    p = np.asarray(matte, dtype=np.float32)
    if p.ndim == 3:
        p = p[..., 0]
    if matte.dtype == np.uint8 or float(np.max(p)) > 1.5:
        p = p * (1.0 / 255.0)

    h, w = guide.shape[:2]
    if p.shape[0] != h or p.shape[1] != w:
        p = cv2.resize(p, (w, h), interpolation=cv2.INTER_LINEAR)

    r = max(1, min(int(radius), max(1, min(h, w) // 4)))
    ksize = (2 * r + 1, 2 * r + 1)

    mean_i = cv2.boxFilter(guide, cv2.CV_32F, ksize, borderType=cv2.BORDER_REFLECT)
    mean_p = cv2.boxFilter(p, cv2.CV_32F, ksize, borderType=cv2.BORDER_REFLECT)
    mean_ip = cv2.boxFilter(guide * p, cv2.CV_32F, ksize, borderType=cv2.BORDER_REFLECT)
    cov_ip = mean_ip - mean_i * mean_p

    mean_ii = cv2.boxFilter(guide * guide, cv2.CV_32F, ksize, borderType=cv2.BORDER_REFLECT)
    var_i = np.maximum(0.0, mean_ii - mean_i * mean_i)

    a = cov_ip / (var_i + np.float32(max(1e-6, float(eps))))
    b = mean_p - a * mean_i

    mean_a = cv2.boxFilter(a, cv2.CV_32F, ksize, borderType=cv2.BORDER_REFLECT)
    mean_b = cv2.boxFilter(b, cv2.CV_32F, ksize, borderType=cv2.BORDER_REFLECT)

    refined = mean_a * guide + mean_b
    return np.clip(refined, 0.0, 1.0).astype(np.float32)


def _run_optional_onnx_mask(
    rgb_u8: np.ndarray,
    mask_type: MaskType,
    data_dir: Path,
) -> tuple[np.ndarray, str] | None:
    """Attempt optional local CPU ONNX inference (BiRefNet_lite / Depth Anything V2 Small)."""
    h, w = rgb_u8.shape[:2]
    if mask_type in ("subject", "background"):
        model_path = mm.get_model_path(data_dir, "birefnet-lite")
        engine_tag = "onnx_birefnet_lite_guided_cpu"
    elif mask_type in ("depth_foreground", "depth_background"):
        model_path = mm.get_model_path(data_dir, "depth-anything-v2-small")
        engine_tag = "onnx_depth_anything_v2_guided_cpu"
    else:
        return None

    if model_path is None:
        return None

    sess = _get_cpu_onnx_session(model_path)
    if sess is None:
        return None

    try:
        inp = sess.get_inputs()[0]
        shape = inp.shape
        in_h = int(shape[2]) if len(shape) >= 4 and isinstance(shape[2], int) and shape[2] > 0 else 518
        in_w = int(shape[3]) if len(shape) >= 4 and isinstance(shape[3], int) and shape[3] > 0 else 518
        resized = cv2.resize(rgb_u8, (in_w, in_h), interpolation=cv2.INTER_LINEAR).astype(np.float32) / 255.0
        mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
        std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
        tensor = ((resized - mean) / std).transpose(2, 0, 1)[None, ...].astype(np.float32)

        raw = sess.run(None, {inp.name: tensor})[0]
        arr = np.asarray(raw, dtype=np.float32)
        while arr.ndim > 2:
            arr = arr[0]
        lo, hi = float(np.min(arr)), float(np.max(arr))
        norm = (arr - lo) / (hi - lo) if hi - lo > 1e-6 else np.zeros_like(arr, dtype=np.float32)

        if mask_type in ("background", "depth_background"):
            norm = 1.0 - norm

        matte = cv2.resize(norm, (w, h), interpolation=cv2.INTER_LINEAR)
        radius = max(8, min(20, min(h, w) // 32))
        matte = guided_filter_matte(rgb_u8, matte, radius=radius, eps=1e-3)
        return np.clip(np.rint(matte * 255.0), 0, 255).astype(np.uint8), engine_tag
    except Exception as exc:
        logger.warning("Optional ONNX mask inference failed (%s), using OpenCV CPU fallback: %s", engine_tag, exc)
        return None


def _resize_for_work(rgb_u8: np.ndarray, max_edge: int = _WORK_MAX_EDGE) -> tuple[np.ndarray, float]:
    h, w = rgb_u8.shape[:2]
    longest = max(h, w)
    if longest <= max_edge:
        return rgb_u8, 1.0
    scale = float(max_edge) / float(longest)
    nw = max(16, int(round(w * scale)))
    nh = max(16, int(round(h * scale)))
    small = cv2.resize(rgb_u8, (nw, nh), interpolation=cv2.INTER_AREA)
    return small, scale


def _border_saliency_matte(rgb_small: np.ndarray) -> np.ndarray:
    """Fast border-contrast + center-prior foreground saliency map in [0.0, 1.0]."""
    h, w = rgb_small.shape[:2]
    lab = cv2.cvtColor(rgb_small, cv2.COLOR_RGB2LAB).astype(np.float32)

    border_strip = max(2, min(h, w) // 16)
    border_pixels = np.concatenate(
        [
            lab[:border_strip, :, :].reshape(-1, 3),
            lab[-border_strip:, :, :].reshape(-1, 3),
            lab[:, :border_strip, :].reshape(-1, 3),
            lab[:, -border_strip:, :].reshape(-1, 3),
        ],
        axis=0,
    )
    bg_median = np.median(border_pixels, axis=0)
    dist = np.linalg.norm(lab - bg_median[None, None, :], axis=2)

    p95 = float(np.percentile(dist, 95))
    color_sal = np.clip(dist / p95, 0.0, 1.0) if p95 > 1e-3 else np.zeros((h, w), dtype=np.float32)

    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    cy, cx = (h - 1) * 0.5, (w - 1) * 0.5
    rad2 = ((xx - cx) / max(w * 0.42, 1.0)) ** 2 + ((yy - cy) / max(h * 0.42, 1.0)) ** 2
    center_prior = np.exp(-0.5 * rad2).astype(np.float32)

    # Combine color distinctiveness with soft center bias
    if float(np.max(color_sal)) > 0.12:
        combined = np.clip(color_sal * 0.72 + (color_sal * center_prior) * 0.48 + center_prior * 0.12, 0.0, 1.0)
    else:
        # Uniform image fallback: smooth centered subject region
        combined = center_prior
    return combined.astype(np.float32)


def _compute_subject_matte_cpu(rgb_small: np.ndarray) -> np.ndarray:
    """Deterministic edge-aware OpenCV GrabCut + saliency CPU subject matte in [0.0, 1.0]."""
    h, w = rgb_small.shape[:2]
    saliency = _border_saliency_matte(rgb_small)

    grabcut_mask = np.zeros((h, w), dtype=np.uint8)
    bgr = cv2.cvtColor(rgb_small, cv2.COLOR_RGB2BGR)

    rx = max(1, int(round(w * 0.10)))
    ry = max(1, int(round(h * 0.08)))
    rw = max(4, w - 2 * rx)
    rh = max(4, h - 2 * ry)

    gc_fg: np.ndarray | None = None
    if rw >= 8 and rh >= 8:
        try:
            bgd_model = np.zeros((1, 65), np.float64)
            fgd_model = np.zeros((1, 65), np.float64)
            cv2.grabCut(
                bgr,
                grabcut_mask,
                (rx, ry, rw, rh),
                bgd_model,
                fgd_model,
                3,
                cv2.GC_INIT_WITH_RECT,
            )
            fg_bin = np.where(
                (grabcut_mask == cv2.GC_FGD) | (grabcut_mask == cv2.GC_PR_FGD),
                1.0,
                0.0,
            ).astype(np.float32)
            cov = float(np.mean(fg_bin))
            if 0.02 <= cov <= 0.96:
                gc_fg = fg_bin
        except cv2.error as exc:
            logger.debug("GrabCut skipped on frame (%dx%d): %s", w, h, exc)

    if gc_fg is not None:
        matte = np.clip(gc_fg * 0.80 + saliency * 0.25, 0.0, 1.0)
    else:
        thresh = float(np.percentile(saliency, 60))
        soft = np.clip((saliency - thresh * 0.65) / max(1.0 - thresh * 0.65, 0.15), 0.0, 1.0)
        matte = soft

    # Morphological cleanup + edge-preserving smoothing
    k = max(3, (min(h, w) // 48) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    matte_u8 = np.clip(np.rint(matte * 255.0), 0, 255).astype(np.uint8)
    matte_u8 = cv2.morphologyEx(matte_u8, cv2.MORPH_CLOSE, kernel)
    matte_u8 = cv2.morphologyEx(matte_u8, cv2.MORPH_OPEN, kernel)
    matte_u8 = cv2.GaussianBlur(matte_u8, (0, 0), sigmaX=max(1.2, min(h, w) / 96.0))
    return matte_u8.astype(np.float32) / 255.0


def _compute_sky_matte_cpu(rgb_small: np.ndarray) -> np.ndarray:
    """Upper-frame sky segmentation using color/brightness, low texture gradient, and top-edge connectivity."""
    h, w = rgb_small.shape[:2]
    hsv = cv2.cvtColor(rgb_small, cv2.COLOR_RGB2HSV).astype(np.float32)
    gray = cv2.cvtColor(rgb_small, cv2.COLOR_RGB2GRAY).astype(np.float32) / 255.0

    # Local gradient magnitude (sky tends to have low high-frequency texture)
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    grad = np.sqrt(gx * gx + gy * gy)
    grad_smooth = cv2.GaussianBlur(grad, (0, 0), sigmaX=2.0)
    smooth_score = np.clip(1.0 - grad_smooth * 3.8, 0.0, 1.0)

    hue = hsv[..., 0]  # 0..179 in OpenCV
    sat = hsv[..., 1] / 255.0
    val = hsv[..., 2] / 255.0

    # Blue/cyan daytime sky, bright overcast sky, or warm sunset sky
    is_blue_cyan = ((hue >= 85.0) & (hue <= 135.0) & (val >= 0.30)).astype(np.float32)
    is_overcast = ((sat <= 0.25) & (val >= 0.62)).astype(np.float32)
    is_sunset = (((hue <= 32.0) | (hue >= 155.0)) & (val >= 0.45) & (sat >= 0.15)).astype(np.float32)
    color_sky = np.maximum(np.maximum(is_blue_cyan, is_overcast * 0.85), is_sunset * 0.80)

    # Vertical prior favoring upper 68% of image
    yy = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    upper_prior = np.clip(1.0 - np.maximum(0.0, (yy - 0.35) / 0.40), 0.0, 1.0)

    # Color similarity to top-border sky pixels
    top_strip_h = max(2, h // 16)
    lab = cv2.cvtColor(rgb_small, cv2.COLOR_RGB2LAB).astype(np.float32)
    top_lab = np.median(lab[:top_strip_h, :, :].reshape(-1, 3), axis=0)
    top_dist = np.linalg.norm(lab - top_lab[None, None, :], axis=2)
    top_sim = np.exp(-(top_dist / 32.0) ** 2).astype(np.float32)

    sky_prob = np.clip(
        upper_prior * (0.45 * color_sky + 0.30 * top_sim + 0.25 * smooth_score),
        0.0,
        1.0,
    )

    # Enforce top-edge connectivity so isolated bright objects in the lower frame aren't tagged as sky
    binary = (sky_prob >= 0.38).astype(np.uint8)
    num_labels, labels = cv2.connectedComponents(binary, connectivity=8)
    if num_labels > 1:
        top_labels = set(np.unique(labels[:top_strip_h, :]).tolist()) - {0}
        if top_labels:
            connected = np.isin(labels, list(top_labels)).astype(np.float32)
            sky_prob = sky_prob * (0.20 + 0.80 * connected)

    k = max(3, (min(h, w) // 48) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    matte_u8 = np.clip(np.rint(sky_prob * 255.0), 0, 255).astype(np.uint8)
    matte_u8 = cv2.morphologyEx(matte_u8, cv2.MORPH_CLOSE, kernel)
    matte_u8 = cv2.GaussianBlur(matte_u8, (0, 0), sigmaX=max(1.5, min(h, w) / 80.0))
    return matte_u8.astype(np.float32) / 255.0


def _compute_depth_foreground_matte_cpu(rgb_small: np.ndarray) -> np.ndarray:
    """Deterministic multi-cue CPU monocular depth heuristic (focus + perspective + saliency + contrast)."""
    h, w = rgb_small.shape[:2]
    gray = cv2.cvtColor(rgb_small, cv2.COLOR_RGB2GRAY).astype(np.float32) / 255.0

    # 1. Local focus/sharpness energy (in-focus foreground has stronger local Laplacian energy)
    lap = np.abs(cv2.Laplacian(gray, cv2.CV_32F, ksize=3))
    focus_map = cv2.GaussianBlur(lap, (0, 0), sigmaX=max(3.0, min(h, w) / 28.0))
    f_p95 = float(np.percentile(focus_map, 95))
    focus_norm = np.clip(focus_map / f_p95, 0.0, 1.0) if f_p95 > 1e-4 else np.zeros((h, w), dtype=np.float32)

    # 2. Ground-plane perspective prior (lower frame tends closer than upper sky/horizon)
    yy = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    persp = np.broadcast_to(0.20 + 0.80 * (yy**1.15), (h, w)).copy()

    # 3. Subject saliency cue
    sal = _border_saliency_matte(rgb_small)

    # 4. Local saturation/contrast cue (distant background suffers atmospheric desaturation/haze)
    hsv = cv2.cvtColor(rgb_small, cv2.COLOR_RGB2HSV).astype(np.float32)
    sat = cv2.GaussianBlur(hsv[..., 1] / 255.0, (0, 0), sigmaX=3.0)

    depth_fg = np.clip(0.35 * focus_norm + 0.30 * persp + 0.25 * sal + 0.10 * sat, 0.0, 1.0)

    # Edge-preserving bilateral filter so depth transitions follow object boundaries
    depth_u8 = np.clip(np.rint(depth_fg * 255.0), 0, 255).astype(np.uint8)
    depth_u8 = cv2.bilateralFilter(depth_u8, d=7, sigmaColor=35, sigmaSpace=35)
    lo, hi = float(np.percentile(depth_u8, 5)), float(np.percentile(depth_u8, 95))
    if hi - lo > 8.0:
        stretched = np.clip((depth_u8.astype(np.float32) - lo) / (hi - lo), 0.0, 1.0)
    else:
        stretched = depth_u8.astype(np.float32) / 255.0
    return stretched.astype(np.float32)


def _compute_cpu_opencv_matte(rgb_u8: np.ndarray, mask_type: MaskType) -> tuple[np.ndarray, str]:
    """Generate a fast (<200 ms), deterministic 8-bit matte on CPU for any of the 5 MaskTypes."""
    h, w = rgb_u8.shape[:2]
    small, _ = _resize_for_work(rgb_u8, _WORK_MAX_EDGE)

    if mask_type == "subject":
        matte_f = _compute_subject_matte_cpu(small)
        engine = "opencv_grabcut_saliency_cpu"
    elif mask_type == "background":
        matte_f = 1.0 - _compute_subject_matte_cpu(small)
        engine = "opencv_grabcut_saliency_cpu"
    elif mask_type == "sky":
        matte_f = _compute_sky_matte_cpu(small)
        engine = "opencv_sky_seg_cpu"
    elif mask_type == "depth_foreground":
        matte_f = _compute_depth_foreground_matte_cpu(small)
        engine = "opencv_depth_cue_cpu"
    elif mask_type == "depth_background":
        matte_f = 1.0 - _compute_depth_foreground_matte_cpu(small)
        engine = "opencv_depth_cue_cpu"
    else:
        raise ValueError(f"Unsupported mask_type: {mask_type!r}")

    if small.shape[0] != h or small.shape[1] != w:
        matte_f = cv2.resize(matte_f, (w, h), interpolation=cv2.INTER_LINEAR)

    # Guided Filter matte edge refinement so boundaries hug luminance edges crisply
    guide_radius = max(8, min(20, min(h, w) // 32))
    matte_f = guided_filter_matte(rgb_u8, matte_f, radius=guide_radius, eps=1.5e-3)

    matte_u8 = np.clip(np.rint(matte_f * 255.0), 0, 255).astype(np.uint8)
    return matte_u8, f"{engine}_guided"


def _write_png_matte_atomic(matte_u8: np.ndarray, target_path: Path) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = (
        target_path.parent
        / f".tmp.{target_path.stem}.{os.getpid()}.{threading.get_ident()}.png"
    )
    try:
        Image.fromarray(matte_u8, mode="L").save(tmp_path, format="PNG", optimize=True)
        os.replace(tmp_path, target_path)
    except Exception:
        if tmp_path.exists():
            with contextlib.suppress(OSError):
                tmp_path.unlink()
        raise


def _normalize_injected_matte(raw: Any, target_h: int, target_w: int) -> tuple[np.ndarray, str]:
    engine = "custom_mask_engine_cpu"
    arr_obj = raw
    if isinstance(raw, tuple) and len(raw) == 2:
        arr_obj, engine_raw = raw
        if engine_raw:
            engine = str(engine_raw)

    arr = np.asarray(arr_obj)
    if arr.ndim == 3:
        arr = arr[..., 0]
    if arr.ndim != 2:
        raise ValueError(f"mask_engine must return a 2D matte, got shape {arr.shape}")

    if arr.dtype != np.uint8:
        arr_f = arr.astype(np.float32)
        if float(np.max(arr_f)) <= 1.001 and float(np.min(arr_f)) >= -0.001:
            arr_u8 = np.clip(np.rint(arr_f * 255.0), 0, 255).astype(np.uint8)
        else:
            arr_u8 = np.clip(np.rint(arr_f), 0, 255).astype(np.uint8)
    else:
        arr_u8 = arr

    if arr_u8.shape[0] != target_h or arr_u8.shape[1] != target_w:
        arr_u8 = cv2.resize(arr_u8, (target_w, target_h), interpolation=cv2.INTER_LINEAR)
    return arr_u8, engine


def generate_asset_mask(
    db: Database,
    config: BootstrapConfig,
    asset_id: int,
    mask_type: MaskType,
    *,
    mask_engine: Callable[[np.ndarray, MaskType], Any] | None = None,
) -> AssetMaskOut:
    """Generate and cache an 8-bit PNG alpha matte strictly on demand on CPU (0 MiB VRAM)."""
    if mask_type not in VALID_MASK_TYPES:
        raise ValueError(
            f"Unsupported mask_type {mask_type!r}. Expected one of {sorted(VALID_MASK_TYPES)}"
        )

    with db.read_conn() as rconn:
        asset = rconn.execute(
            "SELECT id, status, media_type FROM assets WHERE id = ?",
            (int(asset_id),),
        ).fetchone()
    if asset is None:
        raise ValueError(f"Asset {asset_id} not found")

    proxy_path = _resolve_mask_proxy_path(db, config, int(asset_id))
    with Image.open(proxy_path) as im:
        rgb_u8 = np.asarray(im.convert("RGB"), dtype=np.uint8)

    img_h, img_w = rgb_u8.shape[:2]

    if mask_engine is not None:
        matte_u8, engine_name = _normalize_injected_matte(
            mask_engine(rgb_u8, mask_type), img_h, img_w
        )
    else:
        onnx_res = _run_optional_onnx_mask(rgb_u8, mask_type, config.data_dir)
        if onnx_res is not None:
            matte_u8, engine_name = onnx_res
        else:
            matte_u8, engine_name = _compute_cpu_opencv_matte(rgb_u8, mask_type)

    rel_path = mask_rel_path(int(asset_id), mask_type)
    target_path = config.cache_dir / "masks" / rel_path
    _write_png_matte_atomic(matte_u8, target_path)

    with db.write_tx() as wconn:
        mask_out = upsert_asset_mask(
            wconn,
            asset_id=int(asset_id),
            mask_type=mask_type,
            rel_path=rel_path,
            width=int(matte_u8.shape[1]),
            height=int(matte_u8.shape[0]),
            engine=engine_name,
        )

    return mask_out


def _run_optional_mobilesam_point_mask(
    rgb_u8: np.ndarray,
    points: list[tuple[float, float, int]],
    data_dir: Path,
) -> tuple[np.ndarray, str] | None:
    """Attempt interactive click-to-segment via installed MobileSAM encoder + decoder ONNX on CPU."""
    enc_path = mm.get_model_path(data_dir, "mobilesam-encoder")
    dec_path = mm.get_model_path(data_dir, "mobilesam-decoder")
    if enc_path is None or dec_path is None:
        return None

    enc_sess = _get_cpu_onnx_session(enc_path)
    dec_sess = _get_cpu_onnx_session(dec_path)
    if enc_sess is None or dec_sess is None:
        return None

    try:
        h, w = rgb_u8.shape[:2]
        target_len = 1024
        scale = target_len / float(max(h, w))
        new_w = max(1, int(round(w * scale)))
        new_h = max(1, int(round(h * scale)))

        resized = cv2.resize(rgb_u8, (new_w, new_h), interpolation=cv2.INTER_LINEAR).astype(np.float32)
        mean = np.array([123.675, 116.28, 103.53], dtype=np.float32)
        std = np.array([58.395, 57.12, 57.375], dtype=np.float32)
        norm = (resized - mean) / std
        padded = np.zeros((target_len, target_len, 3), dtype=np.float32)
        padded[:new_h, :new_w] = norm
        enc_tensor = padded.transpose(2, 0, 1)[None, ...].astype(np.float32)

        enc_in_name = enc_sess.get_inputs()[0].name
        image_embeddings = enc_sess.run(None, {enc_in_name: enc_tensor})[0]

        coords: list[list[float]] = []
        labels: list[float] = []
        for x_n, y_n, lbl in points:
            coords.append([float(x_n) * float(new_w), float(y_n) * float(new_h)])
            labels.append(float(lbl))
        # Append SAM ONNX padding point
        coords.append([0.0, 0.0])
        labels.append(-1.0)

        dec_inputs: dict[str, Any] = {
            "image_embeddings": image_embeddings,
            "point_coords": np.asarray([coords], dtype=np.float32),
            "point_labels": np.asarray([labels], dtype=np.float32),
            "mask_input": np.zeros((1, 1, 256, 256), dtype=np.float32),
            "has_mask_input": np.zeros((1,), dtype=np.float32),
            "orig_im_size": np.asarray([h, w], dtype=np.float32),
        }
        valid_input_names = {inp.name for inp in dec_sess.get_inputs()}
        filtered_inputs = {k: v for k, v in dec_inputs.items() if k in valid_input_names}

        outputs = dec_sess.run(None, filtered_inputs)
        masks_raw = np.asarray(outputs[0], dtype=np.float32)
        while masks_raw.ndim > 3:
            masks_raw = masks_raw[0]
        if masks_raw.ndim == 3 and masks_raw.shape[0] > 1 and len(outputs) >= 2:
            iou_preds = np.asarray(outputs[1], dtype=np.float32).reshape(-1)
            best_idx = int(np.argmax(iou_preds[: masks_raw.shape[0]]))
            mask_logits = masks_raw[best_idx]
        elif masks_raw.ndim == 3:
            mask_logits = masks_raw[0]
        else:
            mask_logits = masks_raw

        # Convert logits to soft probability matte in [0, 1]
        prob = 1.0 / (1.0 + np.exp(-np.clip(mask_logits, -20.0, 20.0)))
        if prob.shape[0] != h or prob.shape[1] != w:
            prob = cv2.resize(prob.astype(np.float32), (w, h), interpolation=cv2.INTER_LINEAR)

        guide_radius = max(8, min(20, min(h, w) // 32))
        refined = guided_filter_matte(rgb_u8, prob, radius=guide_radius, eps=1e-3)
        return np.clip(np.rint(refined * 255.0), 0, 255).astype(np.uint8), "onnx_mobilesam_guided_cpu"
    except Exception as exc:
        logger.warning("MobileSAM ONNX point-select failed, falling back to seeded GrabCut: %s", exc)
        return None


def _compute_point_matte_cpu(
    rgb_u8: np.ndarray,
    points: list[tuple[float, float, int]],
) -> tuple[np.ndarray, str]:
    """Seeded color/edge GrabCut + connected-component + Guided Filter fallback for click-to-select."""
    h, w = rgb_u8.shape[:2]
    small, _ = _resize_for_work(rgb_u8, _WORK_MAX_EDGE)
    sh, sw = small.shape[:2]
    lab = cv2.cvtColor(small, cv2.COLOR_RGB2LAB).astype(np.float32)
    bgr = cv2.cvtColor(small, cv2.COLOR_RGB2BGR)

    pos_pts: list[tuple[int, int]] = []
    neg_pts: list[tuple[int, int]] = []
    for x_n, y_n, lbl in points:
        px = max(0, min(sw - 1, int(round(float(x_n) * float(sw - 1)))))
        py = max(0, min(sh - 1, int(round(float(y_n) * float(sh - 1)))))
        if int(lbl) == 1:
            pos_pts.append((px, py))
        else:
            neg_pts.append((px, py))

    def _sample_patch_lab(px: int, py: int) -> np.ndarray:
        x0, x1 = max(0, px - 2), min(sw, px + 3)
        y0, y1 = max(0, py - 2), min(sh, py + 3)
        return np.median(lab[y0:y1, x0:x1].reshape(-1, 3), axis=0)

    pos_colors = [_sample_patch_lab(px, py) for px, py in pos_pts]
    neg_colors = [_sample_patch_lab(px, py) for px, py in neg_pts]

    # Minimum LAB distance from every pixel to any positive click seed
    pos_dists = np.stack(
        [np.linalg.norm(lab - col[None, None, :], axis=2) for col in pos_colors],
        axis=0,
    )
    min_pos_dist = np.min(pos_dists, axis=0)

    # Adaptive color threshold derived from distance distribution
    p25 = float(np.percentile(min_pos_dist, 25))
    p75 = float(np.percentile(min_pos_dist, 75))
    color_thresh = max(14.0, min(42.0, p25 + 0.45 * max(8.0, p75 - p25)))

    # Seed GrabCut mask
    gc_mask = np.full((sh, sw), cv2.GC_PR_BGD, dtype=np.uint8)
    similar_bin = (min_pos_dist <= color_thresh).astype(np.uint8)
    n_lbl, comp_labels = cv2.connectedComponents(similar_bin, connectivity=8)
    seed_comp_ids = {int(comp_labels[py, px]) for px, py in pos_pts if int(comp_labels[py, px]) > 0}
    if seed_comp_ids:
        connected_fg = np.isin(comp_labels, list(seed_comp_ids))
        gc_mask[connected_fg] = cv2.GC_PR_FGD

    seed_rad = max(3, min(10, min(sh, sw) // 36))
    for px, py in pos_pts:
        cv2.circle(gc_mask, (px, py), seed_rad, int(cv2.GC_FGD), thickness=-1)

    if neg_pts:
        neg_dists = np.stack(
            [np.linalg.norm(lab - col[None, None, :], axis=2) for col in neg_colors],
            axis=0,
        )
        min_neg_dist = np.min(neg_dists, axis=0)
        closer_to_neg = (min_neg_dist + 4.0) < min_pos_dist
        gc_mask[closer_to_neg] = cv2.GC_PR_BGD
        for px, py in neg_pts:
            cv2.circle(gc_mask, (px, py), seed_rad, int(cv2.GC_BGD), thickness=-1)
    else:
        # Mark clearly dissimilar far-from-seed pixels as definite background so GrabCut converges
        far_thresh = max(color_thresh * 1.65, float(np.percentile(min_pos_dist, 80)))
        gc_mask[min_pos_dist >= far_thresh] = cv2.GC_BGD

    has_fg = bool(np.any((gc_mask == cv2.GC_FGD) | (gc_mask == cv2.GC_PR_FGD)))
    has_bg = bool(np.any((gc_mask == cv2.GC_BGD) | (gc_mask == cv2.GC_PR_BGD)))

    matte_small: np.ndarray | None = None
    if has_fg and has_bg:
        try:
            bgd_model = np.zeros((1, 65), np.float64)
            fgd_model = np.zeros((1, 65), np.float64)
            cv2.grabCut(
                bgr,
                gc_mask,
                None,
                bgd_model,
                fgd_model,
                4,
                cv2.GC_INIT_WITH_MASK,
            )
            fg_bin = (
                (gc_mask == cv2.GC_FGD) | (gc_mask == cv2.GC_PR_FGD)
            ).astype(np.uint8)
            # Retain connected components anchored by at least one positive click
            _, fg_labels = cv2.connectedComponents(fg_bin, connectivity=8)
            keep_ids = {int(fg_labels[py, px]) for px, py in pos_pts if int(fg_labels[py, px]) > 0}
            if keep_ids:
                anchored = np.isin(fg_labels, list(keep_ids)).astype(np.float32)
                if float(np.mean(anchored)) >= 0.002:
                    matte_small = anchored
        except cv2.error as exc:
            logger.debug("Seeded GrabCut skipped on point mask (%dx%d): %s", sw, sh, exc)

    if matte_small is None:
        # Deterministic color-similarity connected component fallback
        if seed_comp_ids:
            matte_small = np.isin(comp_labels, list(seed_comp_ids)).astype(np.float32)
        else:
            matte_small = np.exp(-((min_pos_dist / max(color_thresh, 1.0)) ** 2)).astype(np.float32)
            for px, py in pos_pts:
                cv2.circle(matte_small, (px, py), max(seed_rad, 6), 1.0, thickness=-1)

    # Light morphological close to fill tiny interior pinholes
    k = max(3, (min(sh, sw) // 64) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    m_u8 = np.clip(np.rint(matte_small * 255.0), 0, 255).astype(np.uint8)
    m_u8 = cv2.morphologyEx(m_u8, cv2.MORPH_CLOSE, kernel)
    matte_f = m_u8.astype(np.float32) * (1.0 / 255.0)

    if sh != h or sw != w:
        matte_f = cv2.resize(matte_f, (w, h), interpolation=cv2.INTER_LINEAR)

    # Guided Filter refinement against full proxy luminance for crisp edge hugging
    guide_radius = max(8, min(20, min(h, w) // 32))
    matte_f = guided_filter_matte(rgb_u8, matte_f, radius=guide_radius, eps=1e-3)
    matte_u8 = np.clip(np.rint(matte_f * 255.0), 0, 255).astype(np.uint8)
    return matte_u8, "opencv_point_grabcut_guided_cpu"


def generate_point_mask(
    db: Database,
    config: BootstrapConfig,
    asset_id: int,
    points: Sequence[tuple[float, float, int]],
    *,
    mask_type: MaskType = "subject",
    mask_engine: Callable[[np.ndarray, list[tuple[float, float, int]]], Any] | None = None,
) -> AssetMaskOut:
    """Generate an interactive click-to-segment local mask using MobileSAM ONNX or GrabCut+Guided Filter.

    Each point is `(x_norm, y_norm, label)` with `x_norm, y_norm in [0.0, 1.0]` and
    `label == 1` (foreground click) or `label == 0` (background exclusion click).
    """
    if mask_type not in VALID_MASK_TYPES:
        raise ValueError(
            f"Unsupported mask_type {mask_type!r}. Expected one of {sorted(VALID_MASK_TYPES)}"
        )

    cleaned_points: list[tuple[float, float, int]] = []
    for raw in points:
        if len(raw) != 3:
            raise ValueError("Each point must be a (x_norm, y_norm, label) 3-tuple")
        x_f, y_f, lbl_i = float(raw[0]), float(raw[1]), int(raw[2])
        if not (0.0 <= x_f <= 1.0 and 0.0 <= y_f <= 1.0):
            raise ValueError(f"Point coordinates must be normalized in [0.0, 1.0], got ({x_f}, {y_f})")
        if lbl_i not in (0, 1):
            raise ValueError(f"Point label must be 0 (background) or 1 (foreground), got {lbl_i}")
        cleaned_points.append((x_f, y_f, lbl_i))

    if not cleaned_points:
        raise ValueError("At least one point is required for interactive point selection")
    if not any(lbl == 1 for _, _, lbl in cleaned_points):
        raise ValueError("At least one foreground point (label=1) is required")

    with db.read_conn() as rconn:
        asset = rconn.execute(
            "SELECT id, status, media_type FROM assets WHERE id = ?",
            (int(asset_id),),
        ).fetchone()
    if asset is None:
        raise ValueError(f"Asset {asset_id} not found")

    proxy_path = _resolve_mask_proxy_path(db, config, int(asset_id))
    with Image.open(proxy_path) as im:
        rgb_u8 = np.asarray(im.convert("RGB"), dtype=np.uint8)

    img_h, img_w = rgb_u8.shape[:2]

    if mask_engine is not None:
        matte_u8, engine_name = _normalize_injected_matte(
            mask_engine(rgb_u8, cleaned_points), img_h, img_w
        )
    else:
        sam_res = _run_optional_mobilesam_point_mask(rgb_u8, cleaned_points, config.data_dir)
        if sam_res is not None:
            matte_u8, engine_name = sam_res
        else:
            matte_u8, engine_name = _compute_point_matte_cpu(rgb_u8, cleaned_points)

    rel_path = mask_rel_path(int(asset_id), mask_type)
    target_path = config.cache_dir / "masks" / rel_path
    _write_png_matte_atomic(matte_u8, target_path)

    with db.write_tx() as wconn:
        mask_out = upsert_asset_mask(
            wconn,
            asset_id=int(asset_id),
            mask_type=mask_type,
            rel_path=rel_path,
            width=int(matte_u8.shape[1]),
            height=int(matte_u8.shape[0]),
            engine=engine_name,
        )

    return mask_out


def apply_local_masks_to_rgb(
    rgb_array: np.ndarray,
    masks: Sequence[LocalMaskAdjustment],
    asset_id: int,
    cache_dir: Path,
) -> np.ndarray:
    """Apply feathered per-mask exposure, contrast, warmth, and vibrance adjustments to RGB image."""
    if not masks:
        return rgb_array.copy()
    if rgb_array.ndim != 3 or rgb_array.shape[2] != 3:
        raise ValueError(f"Expected (H, W, 3) RGB array, got shape {rgb_array.shape}")

    is_uint8 = rgb_array.dtype == np.uint8
    work = (
        rgb_array.astype(np.float32) * (1.0 / 255.0)
        if is_uint8
        else np.asarray(rgb_array, dtype=np.float32).copy()
    )
    h, w = work.shape[:2]
    masks_root = Path(cache_dir).expanduser().resolve() / "masks"

    for adj in masks:
        if (
            abs(adj.exposure_ev) < 1e-4
            and abs(adj.contrast) < 1e-3
            and abs(adj.temp_shift) < 1e-3
            and abs(adj.vibrance) < 1e-3
        ):
            continue

        rel = mask_rel_path(int(asset_id), adj.mask_type)
        matte_path = (masks_root / rel).resolve()
        if not matte_path.is_relative_to(masks_root) or not matte_path.is_file():
            logger.debug(
                "Cached matte missing for asset %d mask_type=%s; skipping local adjustment",
                asset_id,
                adj.mask_type,
            )
            continue

        with Image.open(matte_path) as m_im:
            m_arr = np.asarray(m_im.convert("L"), dtype=np.float32) * (1.0 / 255.0)

        if m_arr.shape[0] != h or m_arr.shape[1] != w:
            m_arr = cv2.resize(m_arr, (w, h), interpolation=cv2.INTER_LINEAR)

        if adj.invert:
            m_arr = 1.0 - m_arr

        if adj.feather > 0.0:
            # Resolution-aware feathering sigma
            sigma = max(0.5, float(adj.feather) * (min(h, w) / 800.0))
            m_arr = cv2.GaussianBlur(m_arr, (0, 0), sigmaX=sigma)

        alpha = np.clip(m_arr, 0.0, 1.0)[..., None]
        edited = work.copy()

        # Exposure (stops)
        if abs(adj.exposure_ev) >= 1e-4:
            gain = float(max(0.125, min(8.0, 2.0 ** float(adj.exposure_ev))))
            edited = edited * np.float32(gain)

        # Contrast
        if abs(adj.contrast) >= 1e-3:
            c_factor = float(max(0.1, min(2.5, 1.0 + float(adj.contrast) / 100.0)))
            edited = (edited - 0.5) * np.float32(c_factor) + 0.5

        # Warmth / temp_shift
        if abs(adj.temp_shift) >= 1e-3:
            shift = float(adj.temp_shift) / 100.0 * 0.14
            edited[..., 0] = edited[..., 0] * np.float32(1.0 + shift)
            edited[..., 2] = edited[..., 2] * np.float32(1.0 - shift)

        # Selective Vibrance (boosts less-saturated colors more gently than already-vivid pixels)
        if abs(adj.vibrance) >= 1e-3:
            v_amt = float(adj.vibrance) / 100.0
            c_max = np.max(edited, axis=2, keepdims=True)
            c_min = np.min(edited, axis=2, keepdims=True)
            sat = c_max - c_min
            luma = (
                0.299 * edited[..., 0:1]
                + 0.587 * edited[..., 1:2]
                + 0.114 * edited[..., 2:3]
            )
            boost = np.float32(1.0) + np.float32(v_amt) * (np.float32(1.0) - np.clip(sat, 0.0, 1.0))
            edited = luma + (edited - luma) * boost

        edited = np.clip(edited, 0.0, 1.0)
        work = work * (1.0 - alpha) + edited * alpha

    work = np.clip(work, 0.0, 1.0)
    if is_uint8:
        return np.clip(np.rint(work * 255.0), 0, 255).astype(np.uint8)
    return work.astype(np.float32, copy=False)
