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


def _run_optional_onnx_mask(
    rgb_u8: np.ndarray,
    mask_type: MaskType,
    data_dir: Path,
) -> tuple[np.ndarray, str] | None:
    """Attempt optional local CPU ONNX inference (BiRefNet_lite / Depth Anything V2 Small)."""
    models_dir = data_dir / "models" / "masks"
    if not models_dir.is_dir():
        return None

    h, w = rgb_u8.shape[:2]
    if mask_type in ("subject", "background"):
        candidates = ("birefnet_lite.onnx", "BiRefNet_lite.onnx")
        engine_tag = "onnx_birefnet_lite_cpu"
    elif mask_type in ("depth_foreground", "depth_background"):
        candidates = ("depth_anything_v2_small.onnx", "depth_anything_v2_vits.onnx")
        engine_tag = "onnx_depth_anything_v2_cpu"
    else:
        return None

    model_path = next((models_dir / name for name in candidates if (models_dir / name).is_file()), None)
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

    matte_u8 = np.clip(np.rint(matte_f * 255.0), 0, 255).astype(np.uint8)
    return matte_u8, engine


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
