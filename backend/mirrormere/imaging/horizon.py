"""Fast 0-VRAM CPU OpenCV Auto-Horizon detector (LSD + probabilistic Hough)."""

from __future__ import annotations

import logging
import math
from pathlib import Path
from typing import TYPE_CHECKING

import cv2
import numpy as np
from PIL import Image, ImageOps

if TYPE_CHECKING:
    from mirrormere.config import BootstrapConfig
    from mirrormere.db.connection import Database

logger = logging.getLogger(__name__)

MAX_HORIZON_ANGLE_DEG = 7.0
_CANDIDATE_MAX_ANGLE_DEG = 12.0
_MIN_ACTIONABLE_ANGLE_DEG = 0.15
_DEFAULT_MIN_CONFIDENCE = 0.35
_ANALYSIS_MAX_EDGE = 768


def _extract_candidate_segments(gray_u8: np.ndarray) -> list[tuple[float, float, float]]:
    """Extract near-horizontal (angle_deg, length, mid_y_norm) segments via LSD + HoughLinesP."""
    h, w = gray_u8.shape[:2]
    if h < 16 or w < 16:
        return []

    blurred = cv2.GaussianBlur(gray_u8, (3, 3), sigmaX=0.8)
    min_len = max(14.0, float(w) * 0.06)
    segments: list[tuple[float, float, float]] = []

    # 1. OpenCV Line Segment Detector (accurate sub-pixel gradient orientations)
    try:
        lsd = cv2.createLineSegmentDetector(cv2.LSD_REFINE_STD)
        lines, _widths, _prec, _nfa = lsd.detect(blurred)
        if lines is not None and len(lines) > 0:
            pts = lines.reshape(-1, 4)
            for x1, y1, x2, y2 in pts:
                dx = float(x2 - x1)
                dy = float(y2 - y1)
                length = math.hypot(dx, dy)
                if length < min_len:
                    continue
                if dx < 0.0:
                    dx, dy = -dx, -dy
                angle_deg = math.degrees(math.atan2(dy, dx))
                if abs(angle_deg) <= _CANDIDATE_MAX_ANGLE_DEG:
                    mid_y = (float(y1) + float(y2)) * 0.5 / float(h)
                    segments.append((angle_deg, length, mid_y))
    except Exception as exc:
        logger.debug("LSD detector unavailable, falling back to HoughLinesP: %s", exc)

    # 2. Canny + Probabilistic HoughLinesP (bridges dashed/textured horizons like ocean waves/treelines)
    v_med = float(np.median(blurred))
    lo = int(max(12.0, min(90.0, 0.55 * v_med)))
    hi = int(max(lo + 25, min(220.0, 1.45 * v_med)))
    edges = cv2.Canny(blurred, lo, hi, apertureSize=3, L2gradient=True)
    hough_lines = cv2.HoughLinesP(
        edges,
        rho=1.0,
        theta=math.pi / 720.0,
        threshold=max(24, int(w * 0.08)),
        minLineLength=int(max(18.0, w * 0.09)),
        maxLineGap=max(6, int(w * 0.025)),
    )
    if hough_lines is not None and len(hough_lines) > 0:
        for line in hough_lines.reshape(-1, 4):
            x1, y1, x2, y2 = float(line[0]), float(line[1]), float(line[2]), float(line[3])
            dx = x2 - x1
            dy = y2 - y1
            length = math.hypot(dx, dy)
            if length < min_len:
                continue
            if dx < 0.0:
                dx, dy = -dx, -dy
            angle_deg = math.degrees(math.atan2(dy, dx))
            if abs(angle_deg) <= _CANDIDATE_MAX_ANGLE_DEG:
                mid_y = (y1 + y2) * 0.5 / float(h)
                segments.append((angle_deg, length * 1.15, mid_y))

    return segments


def _count_vertical_and_diagonal_support(gray_u8: np.ndarray) -> float:
    """Measure non-horizontal edge energy so cluttered diagonals/portraits reduce false confidence."""
    h, w = gray_u8.shape[:2]
    gx = cv2.Sobel(gray_u8, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray_u8, cv2.CV_32F, 0, 1, ksize=3)
    mag = np.hypot(gx, gy)
    strong = mag > max(18.0, float(np.percentile(mag, 85)))
    if not np.any(strong):
        return 0.0
    # Horizontal edges have strong vertical gradient |gy| >> |gx|
    horiz_energy = float(np.sum(np.abs(gy[strong])))
    vert_energy = float(np.sum(np.abs(gx[strong])))
    total = horiz_energy + vert_energy
    if total <= 1e-6:
        return 0.0
    return horiz_energy / total


def detect_horizon_angle(
    rgb_or_gray: np.ndarray,
    *,
    min_confidence: float = _DEFAULT_MIN_CONFIDENCE,
) -> tuple[float, float]:
    """Detect the dominant horizon leveling correction `(angle_deg, confidence)`.

    Returns Mirrormere `straighten_deg` convention (positive = rotate CW, negative = rotate CCW)
    clamped safely to `[-7.0, +7.0]` degrees. Returns `(0.0, confidence)` when `confidence` is
    below `min_confidence` so portraits or tilted architecture are not erroneously rotated.
    """
    if rgb_or_gray is None or rgb_or_gray.size == 0:
        return 0.0, 0.0

    arr = rgb_or_gray
    if arr.ndim == 3 and arr.shape[2] >= 3:
        if arr.dtype != np.uint8:
            arr_f = arr[..., :3].astype(np.float32)
            mx = float(np.max(arr_f)) if arr_f.size else 1.0
            scale = 255.0 if mx <= 1.5 else 1.0
            arr_u8 = np.clip(np.rint(arr_f * scale), 0, 255).astype(np.uint8)
        else:
            arr_u8 = arr[..., :3]
        gray = cv2.cvtColor(arr_u8, cv2.COLOR_RGB2GRAY)
    elif arr.ndim == 2:
        if arr.dtype != np.uint8:
            arr_f = arr.astype(np.float32)
            mx = float(np.max(arr_f)) if arr_f.size else 1.0
            scale = 255.0 if mx <= 1.5 else 1.0
            gray = np.clip(np.rint(arr_f * scale), 0, 255).astype(np.uint8)
        else:
            gray = arr
    else:
        return 0.0, 0.0

    h, w = gray.shape[:2]
    if h < 16 or w < 16:
        return 0.0, 0.0

    max_edge = max(h, w)
    if max_edge > _ANALYSIS_MAX_EDGE:
        scale = _ANALYSIS_MAX_EDGE / float(max_edge)
        new_w = max(16, int(round(w * scale)))
        new_h = max(16, int(round(h * scale)))
        gray = cv2.resize(gray, (new_w, new_h), interpolation=cv2.INTER_AREA)
        h, w = gray.shape[:2]

    segments = _extract_candidate_segments(gray)
    if not segments:
        return 0.0, 0.0

    # Weight segments by length^1.6 and suppress extreme top/bottom 4% image frame borders
    angles = np.array([s[0] for s in segments], dtype=np.float64)
    lengths = np.array([s[1] for s in segments], dtype=np.float64)
    mid_ys = np.array([s[2] for s in segments], dtype=np.float64)

    border_mask = (mid_ys >= 0.04) & (mid_ys <= 0.96)
    if not np.any(border_mask):
        return 0.0, 0.0

    angles = angles[border_mask]
    lengths = lengths[border_mask]
    mid_ys = mid_ys[border_mask]

    # Prefer lines in the central vertical 15%..85% band where natural horizons reside
    center_weight = np.where((mid_ys >= 0.15) & (mid_ys <= 0.85), 1.0, 0.55)
    weights = np.power(lengths / float(w), 1.6) * center_weight

    total_w = float(np.sum(weights))
    if total_w <= 1e-8:
        return 0.0, 0.0

    # Smooth 0.25-degree angular histogram over [-12, +12] degrees to locate dominant peak
    bin_step = 0.25
    bin_edges = np.arange(-_CANDIDATE_MAX_ANGLE_DEG, _CANDIDATE_MAX_ANGLE_DEG + bin_step, bin_step)
    hist, _ = np.histogram(angles, bins=bin_edges, weights=weights)
    kernel = np.array([0.1, 0.2, 0.4, 0.2, 0.1], dtype=np.float64)
    smooth_hist = np.convolve(hist, kernel, mode="same")

    peak_idx = int(np.argmax(smooth_hist))
    peak_angle = float(bin_edges[peak_idx] + 0.5 * bin_step)

    # Gather inliers within +/- 1.25 degrees of the dominant peak
    inliers = np.abs(angles - peak_angle) <= 1.25
    if not np.any(inliers):
        return 0.0, 0.0

    inlier_angles = angles[inliers]
    inlier_weights = weights[inliers]
    inlier_lengths = lengths[inliers]

    # Weighted mean of tight inliers (robust against outlier diagonals)
    inlier_w_sum = float(np.sum(inlier_weights))
    dominant_slope_deg = float(np.sum(inlier_angles * inlier_weights) / max(inlier_w_sum, 1e-9))

    # Confidence scoring:
    # 1. Angular coherence: how much near-horizontal line weight agrees with the peak
    coherence = inlier_w_sum / max(total_w, 1e-9)
    # 2. Coverage: longest continuous/total inlier span relative to frame width
    max_span_ratio = float(np.max(inlier_lengths)) / float(w)
    total_span_ratio = min(1.5, float(np.sum(inlier_lengths)) / float(w))
    span_score = min(1.0, 0.65 * min(1.0, max_span_ratio / 0.32) + 0.35 * min(1.0, total_span_ratio / 0.70))
    # 3. Horizontal dominance vs strong diagonal/vertical clutter
    horiz_ratio = _count_vertical_and_diagonal_support(gray)
    orient_factor = min(1.0, max(0.35, horiz_ratio / 0.50))
    # 4. Penalize very steep slopes > 7.5 deg (often intentional Dutch tilt or perspective lines)
    steep_penalty = 1.0 if abs(dominant_slope_deg) <= MAX_HORIZON_ANGLE_DEG else max(
        0.2, 1.0 - (abs(dominant_slope_deg) - MAX_HORIZON_ANGLE_DEG) / 5.0
    )

    confidence = round(
        max(0.0, min(1.0, coherence * span_score * orient_factor * steep_penalty)),
        4,
    )

    # Reject steep angles outside safe horizon range or low-confidence scenes
    if confidence < float(min_confidence) or abs(dominant_slope_deg) > (_CANDIDATE_MAX_ANGLE_DEG - 0.5):
        return 0.0, confidence

    # Sign conversion:
    # If horizon slopes DOWN left->right (dy > 0 => dominant_slope_deg > 0 CW),
    # we must rotate CCW to level it. In Mirrormere's ParametricRecipe, positive
    # straighten_deg rotates CW, so the leveling correction is `-dominant_slope_deg`.
    correction_deg = -dominant_slope_deg
    correction_deg = max(-MAX_HORIZON_ANGLE_DEG, min(MAX_HORIZON_ANGLE_DEG, correction_deg))

    if abs(correction_deg) < _MIN_ACTIONABLE_ANGLE_DEG:
        return 0.0, confidence

    return round(float(correction_deg), 2), confidence


def detect_horizon_for_asset(
    db: Database,
    config: BootstrapConfig,
    asset_id: int,
    *,
    min_confidence: float = _DEFAULT_MIN_CONFIDENCE,
) -> tuple[float, float]:
    """Load an asset proxy (or original strictly read-only) and return `(angle_deg, confidence)`."""
    from mirrormere.worker.handlers.proxies import ensure_proxy

    with db.read_conn() as rconn:
        row = rconn.execute(
            """
            SELECT a.id, a.rel_path, a.media_type, a.is_raw, l.root_path
            FROM assets a
            JOIN libraries l ON l.id = a.library_id
            WHERE a.id = ?
            """,
            (int(asset_id),),
        ).fetchone()
    if row is None:
        raise ValueError(f"Asset {asset_id} not found")

    # Prefer fast grid_640 / loupe_2560 proxy; generate grid_640 on demand if missing
    img_path: Path | None = None
    with db.read_conn() as rconn:
        prows = rconn.execute(
            """
            SELECT tier, rel_path
            FROM asset_proxies
            WHERE asset_id = ? AND tier IN ('grid_640', 'loupe_2560', 'micro_320')
            """,
            (int(asset_id),),
        ).fetchall()
    by_tier = {str(r["tier"]): str(r["rel_path"]) for r in prows}
    for tier in ("grid_640", "loupe_2560", "micro_320"):
        rel = by_tier.get(tier)
        if rel:
            cand = config.proxies_dir / rel
            if cand.is_file() and cand.stat().st_size > 0:
                img_path = cand
                break

    if img_path is None:
        try:
            img_path = ensure_proxy(db, config, int(asset_id), "grid_640")
        except Exception:
            orig = Path(str(row["root_path"])).expanduser().resolve() / str(row["rel_path"])
            if orig.is_file() and str(row["media_type"]) == "photo" and not bool(row["is_raw"]):
                img_path = orig

    if img_path is None or not img_path.is_file():
        return 0.0, 0.0

    with Image.open(img_path) as im:
        oriented = ImageOps.exif_transpose(im).convert("RGB")
        rgb = np.asarray(oriented, dtype=np.uint8)
    return detect_horizon_angle(rgb, min_confidence=min_confidence)
