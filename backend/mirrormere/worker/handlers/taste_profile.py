"""Pure NumPy (0 MiB VRAM, <5 ms) Personal Taste Profile & Edit-Style Predictor (Sprint 2C T3.2)."""

from __future__ import annotations

import logging
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries.briefing_taste import list_accepted_edit_samples
from mirrormere.models import (
    ParametricRecipe,
    TastePredictResponse,
    TasteProfileResponse,
    clamp_ai_parametric_recipe,
)
from mirrormere.worker.handlers.proxies import ensure_proxy

logger = logging.getLogger(__name__)

MIN_EDITS_RECOMMENDED = 3
LUMA_HIST_BINS = 16
MAX_NEIGHBORS = 8

_TONAL_SLIDERS: tuple[str, ...] = (
    "exposure_ev",
    "contrast",
    "highlights",
    "shadows",
    "whites",
    "blacks",
    "temp_shift",
    "tint",
    "vibrance",
    "saturation",
    "clarity",
)

_ROUND_DECIMALS: dict[str, int] = {
    "exposure_ev": 2,
    "straighten_deg": 2,
    "lut_strength": 2,
}

_VALID_RECIPE_FIELDS: frozenset[str] = frozenset(ParametricRecipe.model_fields.keys())
_LUMA_BIN_CENTERS_SRGB = ((np.arange(LUMA_HIST_BINS, dtype=np.float64) + 0.5) / float(LUMA_HIST_BINS))
_LUMA_BIN_CENTERS_LINEAR = np.where(
    _LUMA_BIN_CENTERS_SRGB <= 0.04045,
    _LUMA_BIN_CENTERS_SRGB / 12.92,
    np.power((_LUMA_BIN_CENTERS_SRGB + 0.055) / 1.055, 2.4),
)


def _decode_luma_hist_blob(blob: bytes | memoryview | None) -> np.ndarray | None:
    """Decode a cached 16-byte uint8[16] (or 64-byte float32[16]) luma_hist_16 blob to L1-normalized float32[16]."""
    if blob is None:
        return None
    raw = bytes(blob)
    if len(raw) == LUMA_HIST_BINS:
        arr = np.frombuffer(raw, dtype=np.uint8).astype(np.float32)
    elif len(raw) == LUMA_HIST_BINS * 4:
        arr = np.frombuffer(raw, dtype=np.float32).copy()
    else:
        return None
    total = float(arr.sum())
    if total <= 0.0 or not np.all(np.isfinite(arr)):
        return None
    return (arr / np.float32(total)).astype(np.float32, copy=False)


def _load_cached_luma_hists(
    db: Database,
    asset_ids: list[int],
) -> dict[int, np.ndarray]:
    """Batch-load cached 16-bin luminance histograms directly from `assets.luma_hist_16` (0 disk I/O)."""
    if not asset_ids:
        return {}
    uniq = list(dict.fromkeys(int(aid) for aid in asset_ids))
    result: dict[int, np.ndarray] = {}
    with db.read_conn() as rconn:
        for idx in range(0, len(uniq), 500):
            chunk = uniq[idx : idx + 500]
            ph = ",".join("?" for _ in chunk)
            rows = rconn.execute(
                f"""
                SELECT id, luma_hist_16
                FROM assets
                WHERE id IN ({ph})
                  AND luma_hist_16 IS NOT NULL
                """,
                chunk,
            ).fetchall()
            for r in rows:
                hist = _decode_luma_hist_blob(r["luma_hist_16"])
                if hist is not None:
                    result[int(r["id"])] = hist
    return result


def _hist_tonal_stats(hist: np.ndarray) -> tuple[float, float]:
    """Return `(linear_mean_luma, perceptual_std)` from a normalized 16-bin luminance histogram."""
    h = np.asarray(hist, dtype=np.float64)
    mu_lin = float(np.dot(h, _LUMA_BIN_CENTERS_LINEAR))
    mu_srgb = float(np.dot(h, _LUMA_BIN_CENTERS_SRGB))
    var_srgb = float(np.dot(h, np.square(_LUMA_BIN_CENTERS_SRGB - mu_srgb)))
    sigma_srgb = float(np.sqrt(max(var_srgb, 0.0)))
    return max(0.012, mu_lin), max(0.03, sigma_srgb)


def _normalize_vec(vec: np.ndarray | None) -> np.ndarray | None:
    if vec is None:
        return None
    arr = np.asarray(vec, dtype=np.float32).reshape(-1)
    if arr.size == 0:
        return None
    norm = float(np.linalg.norm(arr))
    if norm <= 1e-8:
        return None
    return (arr / np.float32(norm)).astype(np.float32, copy=False)


def _compute_luma_histogram_16(image_path: Path) -> np.ndarray | None:
    """Compute an L1-normalized 16-bin luminance histogram from a micro_320 proxy (<1 ms)."""
    if not image_path.is_file():
        return None
    try:
        with Image.open(image_path) as im:
            gray = im.convert("L")
            if max(gray.width, gray.height) > 64:
                gray.thumbnail((64, 64), Image.Resampling.BILINEAR)
            arr = np.asarray(gray, dtype=np.uint8)
    except Exception as exc:
        logger.debug("Could not compute luminance histogram for %s: %s", image_path, exc)
        return None

    hist, _ = np.histogram(arr, bins=LUMA_HIST_BINS, range=(0, 256))
    hist_f = hist.astype(np.float32)
    total = float(hist_f.sum())
    if total <= 0.0:
        return None
    return hist_f / np.float32(total)


def _fmt_signed(val: float, decimals: int = 0) -> str:
    if decimals == 0:
        iv = int(round(val))
        return f"+{iv}" if iv > 0 else str(iv)
    fv = round(val, decimals)
    sign = "+" if fv > 0 else ""
    return f"{sign}{fv:.{decimals}f}"


def _build_style_summary(
    recipe: ParametricRecipe,
    top_luts: list[dict[str, Any]],
) -> str:
    """Generate a concise, plain-English editorial summary of a user's editing style."""
    phrases: list[str] = []

    if abs(recipe.exposure_ev) >= 0.08:
        verb = "gentle exposure lift" if recipe.exposure_ev > 0 else "slightly moody exposure"
        phrases.append(f"{verb} ({_fmt_signed(recipe.exposure_ev, 2)} EV)")

    if abs(recipe.contrast) >= 3.0:
        adj = "subtle contrast" if abs(recipe.contrast) <= 15.0 else "crisp contrast"
        if recipe.contrast < 0:
            adj = "softened contrast"
        phrases.append(f"{adj} ({_fmt_signed(recipe.contrast)})")

    if recipe.highlights <= -5.0:
        phrases.append(f"gentle highlight recovery ({_fmt_signed(recipe.highlights)})")
    elif recipe.highlights >= 5.0:
        phrases.append(f"brightened highlights ({_fmt_signed(recipe.highlights)})")

    if recipe.shadows >= 5.0:
        phrases.append(f"lifted shadows ({_fmt_signed(recipe.shadows)})")
    elif recipe.shadows <= -5.0:
        phrases.append(f"deepened shadows ({_fmt_signed(recipe.shadows)})")

    if recipe.temp_shift >= 3.0:
        phrases.append(f"natural warmth ({_fmt_signed(recipe.temp_shift)})")
    elif recipe.temp_shift <= -3.0:
        phrases.append(f"cool tonal balance ({_fmt_signed(recipe.temp_shift)})")

    if abs(recipe.vibrance) >= 4.0:
        label = "restrained vibrance" if recipe.vibrance > 0 else "muted vibrance"
        phrases.append(f"{label} ({_fmt_signed(recipe.vibrance)})")
    elif abs(recipe.saturation) >= 4.0:
        label = "richer color" if recipe.saturation > 0 else "desaturated palette"
        phrases.append(f"{label} ({_fmt_signed(recipe.saturation)})")

    if abs(recipe.clarity) >= 4.0:
        label = "light micro-contrast" if recipe.clarity > 0 else "softened clarity"
        phrases.append(f"{label} ({_fmt_signed(recipe.clarity)})")

    if top_luts:
        fav = top_luts[0]
        if float(fav.get("share", 0.0)) >= 0.3:
            phrases.append(f"favors {fav['lut_id']} look")

    if not phrases:
        return "Balanced, restrained natural finish"

    head = phrases[0][0].upper() + phrases[0][1:]
    if len(phrases) == 1:
        return head
    return ", ".join([head, *phrases[1:4]])


def compute_taste_profile(db: Database) -> TasteProfileResponse:
    """Summarize the user's accepted parametric edit history in pure NumPy (0 MiB VRAM, <5 ms)."""
    with db.read_conn() as rconn:
        samples = list_accepted_edit_samples(rconn, limit=500)

    edit_count = len(samples)
    if edit_count == 0:
        return TasteProfileResponse(
            edit_count=0,
            ready=False,
            min_edits_recommended=MIN_EDITS_RECOMMENDED,
            median_recipe=None,
            style_summary="",
            top_luts=[],
        )

    recipes: list[ParametricRecipe] = [s["recipe"] for s in samples]
    median_values: dict[str, Any] = {}
    for slider in _TONAL_SLIDERS:
        vals = np.array([float(getattr(r, slider)) for r in recipes], dtype=np.float64)
        med = float(np.median(vals))
        decimals = _ROUND_DECIMALS.get(slider, 1)
        median_values[slider] = round(med, decimals)

    lut_counts = Counter(
        str(r.lut_id).strip()
        for r in recipes
        if r.lut_id is not None and str(r.lut_id).strip()
    )
    top_luts: list[dict[str, Any]] = [
        {
            "lut_id": lid,
            "count": int(cnt),
            "share": round(cnt / float(edit_count), 3),
        }
        for lid, cnt in sorted(lut_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
    ]

    median_lut_id: str | None = None
    median_lut_strength = 0.5
    if top_luts and float(top_luts[0]["share"]) >= 0.4:
        median_lut_id = str(top_luts[0]["lut_id"])
        strengths = [
            float(r.lut_strength) for r in recipes if r.lut_id == median_lut_id
        ]
        if strengths:
            median_lut_strength = round(float(np.median(np.array(strengths, dtype=np.float64))), 2)

    median_recipe = clamp_ai_parametric_recipe(
        ParametricRecipe(
            **median_values,
            lut_id=median_lut_id,
            lut_strength=median_lut_strength,
        )
    )
    style_summary = _build_style_summary(median_recipe, top_luts)

    return TasteProfileResponse(
        edit_count=edit_count,
        ready=edit_count >= MIN_EDITS_RECOMMENDED,
        min_edits_recommended=MIN_EDITS_RECOMMENDED,
        median_recipe=median_recipe,
        style_summary=style_summary,
        top_luts=top_luts,
    )


def _lookup_cached_micro_proxies(
    db: Database,
    config: BootstrapConfig,
    asset_ids: list[int],
) -> dict[int, Path]:
    """Return existing on-disk micro_320 (or grid_640 fallback) proxy paths for a batch of assets."""
    if not asset_ids:
        return {}
    uniq = list(dict.fromkeys(int(aid) for aid in asset_ids))
    by_asset: dict[int, dict[str, str]] = {}
    with db.read_conn() as rconn:
        for idx in range(0, len(uniq), 500):
            chunk = uniq[idx : idx + 500]
            ph = ",".join("?" for _ in chunk)
            rows = rconn.execute(
                f"""
                SELECT asset_id, tier, rel_path
                FROM asset_proxies
                WHERE asset_id IN ({ph})
                  AND tier IN ('micro_320', 'grid_640')
                """,
                chunk,
            ).fetchall()
            for r in rows:
                by_asset.setdefault(int(r["asset_id"]), {})[str(r["tier"])] = str(r["rel_path"])

    resolved: dict[int, Path] = {}
    for aid, tiers in by_asset.items():
        for tier in ("micro_320", "grid_640"):
            rel = tiers.get(tier)
            if rel:
                p = config.proxies_dir / rel
                if p.is_file() and p.stat().st_size > 0:
                    resolved[aid] = p
                    break
    return resolved


def predict_personal_style(
    db: Database,
    config: BootstrapConfig,
    asset_id: int,
    *,
    locked_sliders: list[str] | None = None,
    current_recipe: ParametricRecipe | None = None,
) -> TastePredictResponse:
    """Predict a restrained personal-style ParametricRecipe for `asset_id` via pure NumPy (<5 ms)."""
    with db.read_conn() as rconn:
        asset_row = rconn.execute(
            """
            SELECT
                a.id,
                am.camera_make,
                am.camera_model,
                v.lighting,
                v.setting
            FROM assets a
            LEFT JOIN asset_metadata am ON am.asset_id = a.id
            LEFT JOIN vlm_annotations v ON v.asset_id = a.id AND v.is_active = 1
            WHERE a.id = ?
            """,
            (asset_id,),
        ).fetchone()
        if asset_row is None:
            raise ValueError(f"Asset {asset_id} not found")

        emb_row = rconn.execute(
            "SELECT embedding FROM vec_image_embeddings WHERE asset_id = ?",
            (asset_id,),
        ).fetchone()
        samples = list_accepted_edit_samples(rconn, limit=500)

    target_vec = (
        _normalize_vec(np.frombuffer(bytes(emb_row["embedding"]), dtype=np.float32).copy())
        if emb_row is not None and emb_row["embedding"] is not None
        else None
    )
    target_make = str(asset_row["camera_make"] or "").strip().lower()
    target_model = str(asset_row["camera_model"] or "").strip().lower()
    target_lighting = str(asset_row["lighting"] or "").strip().lower()

    base_recipe = current_recipe.model_copy(deep=True) if current_recipe is not None else ParametricRecipe()
    locked_set = {str(name).strip() for name in (locked_sliders or []) if str(name).strip() in _VALID_RECIPE_FIELDS}

    # Prefer other edited assets as references; fall back to all samples if only self exists
    peer_samples = [s for s in samples if int(s["asset_id"]) != int(asset_id)]
    pool = peer_samples if peer_samples else samples

    if not pool:
        return TastePredictResponse(
            asset_id=asset_id,
            recipe=base_recipe,
            confidence=0.0,
            reference_asset_ids=[],
            explanation="No accepted edit history yet; starting from neutral recipe.",
        )

    # 1. Batch-read cached `assets.luma_hist_16` across ALL 500 samples in ONE query (zero disk decode!)
    all_asset_ids = [int(asset_id), *[int(s["asset_id"]) for s in pool]]
    hist_map = _load_cached_luma_hists(db, all_asset_ids)

    # Fallback to on-disk micro_320 ONLY for target or legacy samples whose `luma_hist_16` is NULL
    missing_hist_ids = [aid for aid in all_asset_ids if aid not in hist_map]
    proxy_map = _lookup_cached_micro_proxies(db, config, missing_hist_ids[:64]) if missing_hist_ids else {}

    target_hist = hist_map.get(int(asset_id))
    if target_hist is None:
        target_proxy = proxy_map.get(int(asset_id))
        if target_proxy is None:
            try:
                target_proxy = ensure_proxy(db, config, asset_id, "micro_320")
            except Exception:
                target_proxy = None
        if target_proxy is not None:
            target_hist = _compute_luma_histogram_16(target_proxy)
            if target_hist is not None:
                hist_map[int(asset_id)] = target_hist

    scored: list[tuple[float, dict[str, Any], dict[str, bool]]] = []
    for sample in pool:
        s_aid = int(sample["asset_id"])
        weighted_sum = 0.0
        weight_total = 0.0
        signals = {"embedding": False, "luma": False, "camera": False}

        # 1. Visual embedding cosine similarity
        s_vec = _normalize_vec(sample.get("embedding"))
        if target_vec is not None and s_vec is not None and target_vec.shape == s_vec.shape:
            cos_sim = float(np.dot(target_vec, s_vec))
            emb_score = max(0.0, min(1.0, (cos_sim + 1.0) * 0.5))
            weighted_sum += 0.55 * emb_score
            weight_total += 0.55
            signals["embedding"] = True

        # 2. 16-bin luminance histogram intersection similarity (from cached DB blob across all 500!)
        s_hist = hist_map.get(s_aid)
        if s_hist is None and s_aid in proxy_map:
            s_hist = _compute_luma_histogram_16(proxy_map[s_aid])
            if s_hist is not None:
                hist_map[s_aid] = s_hist

        if target_hist is not None and s_hist is not None:
            hist_sim = float(np.minimum(target_hist, s_hist).sum())
            weighted_sum += 0.30 * max(0.0, min(1.0, hist_sim))
            weight_total += 0.30
            signals["luma"] = True

        base_sim = (weighted_sum / weight_total) if weight_total > 0.0 else 0.5

        # 3. Camera & lighting match bonus
        s_make = str(sample.get("camera_make") or "").strip().lower()
        s_model = str(sample.get("camera_model") or "").strip().lower()
        bonus = 0.0
        if target_model and s_model and target_model == s_model:
            bonus += 0.15
            signals["camera"] = True
        elif target_make and s_make and target_make == s_make:
            bonus += 0.07
            signals["camera"] = True

        s_lighting = str(sample.get("lighting") or "").strip().lower()
        if target_lighting and s_lighting and target_lighting == s_lighting:
            bonus += 0.05

        total_sim = max(0.01, min(1.0, base_sim + bonus))
        scored.append((total_sim, sample, signals))

    scored.sort(key=lambda item: (-item[0], int(item[1]["asset_id"])))
    top_neighbors = scored[:MAX_NEIGHBORS]

    sims = np.array([item[0] for item in top_neighbors], dtype=np.float64)
    # Sharpen weights so closest visual/tonal neighbors dominate while staying smooth
    raw_weights = np.power(sims, 3.0) + 1e-4
    weights = raw_weights / float(raw_weights.sum())

    target_stats = _hist_tonal_stats(target_hist) if target_hist is not None else None

    predicted_updates: dict[str, Any] = {}
    for slider in _TONAL_SLIDERS:
        if slider == "exposure_ev" and target_stats is not None:
            t_mu_lin, _ = target_stats
            t_log2 = float(np.log2(t_mu_lin))
            adj_vals: list[float] = []
            for _, sample, _ in top_neighbors:
                s_ev = float(sample["recipe"].exposure_ev)
                s_hist = hist_map.get(int(sample["asset_id"]))
                if s_hist is not None:
                    s_mu_lin, _ = _hist_tonal_stats(s_hist)
                    # Delta-aware target brightness: reach neighbor's post-edit linear luminance
                    # without overexposing an already well-exposed target photo!
                    target_log2_i = float(np.log2(s_mu_lin)) + s_ev
                    raw_delta = target_log2_i - t_log2
                    # Prevent opposite-sign overshoot when a dark-rescue neighbor (+EV) meets an
                    # already well-exposed target (or vice versa)
                    if 0.12 <= t_mu_lin <= 0.45 and s_ev * raw_delta < 0.0:
                        raw_delta = 0.0
                    adj_vals.append(float(np.clip(raw_delta, -1.5, 1.5)))
                else:
                    adj_vals.append(s_ev)
            vals = np.array(adj_vals, dtype=np.float64)
        elif slider == "contrast" and target_stats is not None:
            _, t_sigma = target_stats
            adj_c: list[float] = []
            for _, sample, _ in top_neighbors:
                s_c = float(sample["recipe"].contrast)
                s_hist = hist_map.get(int(sample["asset_id"]))
                if s_hist is not None:
                    _, s_sigma = _hist_tonal_stats(s_hist)
                    # Stable additive contrast delta with 16-bin quantization deadzone (+/- 0.025):
                    # avoids amplifying histogram binning jitter on flat/similar shots while
                    # preventing excessive contrast boost on already punchy high-contrast photos.
                    sigma_diff = s_sigma - t_sigma
                    if abs(sigma_diff) <= 0.025:
                        adj_c.append(s_c)
                    else:
                        signed_excess = sigma_diff - (0.025 if sigma_diff > 0 else -0.025)
                        delta_c = s_c + float(np.clip(signed_excess * 110.0, -25.0, 25.0))
                        adj_c.append(float(np.clip(delta_c, -35.0, 35.0)))
                else:
                    adj_c.append(s_c)
            vals = np.array(adj_c, dtype=np.float64)
        else:
            vals = np.array(
                [float(getattr(item[1]["recipe"], slider)) for item in top_neighbors],
                dtype=np.float64,
            )
        blended = float(np.dot(weights, vals))
        decimals = _ROUND_DECIMALS.get(slider, 1)
        predicted_updates[slider] = round(blended, decimals)

    # Weighted LUT preference across neighbors
    lut_weight_by_id: dict[str, float] = {}
    lut_strength_acc: dict[str, float] = {}
    for w, (_, sample, _) in zip(weights, top_neighbors, strict=True):
        rec: ParametricRecipe = sample["recipe"]
        if rec.lut_id:
            lid = str(rec.lut_id)
            lut_weight_by_id[lid] = lut_weight_by_id.get(lid, 0.0) + float(w)
            lut_strength_acc[lid] = lut_strength_acc.get(lid, 0.0) + float(w) * float(rec.lut_strength)

    if lut_weight_by_id:
        best_lut, best_lut_w = max(lut_weight_by_id.items(), key=lambda kv: (kv[1], kv[0]))
        if best_lut_w >= 0.45:
            predicted_updates["lut_id"] = best_lut
            predicted_updates["lut_strength"] = round(
                max(0.0, min(1.0, lut_strength_acc[best_lut] / best_lut_w)),
                2,
            )

    # Start from current_recipe geometry/masks so tone prediction never clobbers crop/rotation
    merged = base_recipe.model_copy(update=predicted_updates)
    clamped = clamp_ai_parametric_recipe(merged)

    # Strictly preserve any slider listed in locked_sliders verbatim from current_recipe (or default 0)
    if locked_set:
        locked_restore = {field: getattr(base_recipe, field) for field in locked_set}
        final_recipe = clamped.model_copy(update=locked_restore)
    else:
        final_recipe = clamped

    ref_asset_ids = [int(item[1]["asset_id"]) for item in top_neighbors[:5]]
    maturity = min(1.0, len(pool) / float(MIN_EDITS_RECOMMENDED))
    top_sim_avg = float(np.mean(sims[: min(3, len(sims))]))
    confidence = round(max(0.0, min(1.0, maturity * top_sim_avg)), 3)

    matched_signals: list[str] = []
    if any(item[2]["embedding"] for item in top_neighbors[:3]):
        matched_signals.append("visual similarity")
    if any(item[2]["luma"] for item in top_neighbors[:3]):
        matched_signals.append("luminance distribution")
    if any(item[2]["camera"] for item in top_neighbors[:3]):
        matched_signals.append("matching camera profile")
    signal_desc = ", ".join(matched_signals) if matched_signals else "your recent edit history"
    locked_note = (
        f" (preserved {len(locked_set)} locked slider{'s' if len(locked_set) != 1 else ''})"
        if locked_set
        else ""
    )
    explanation = (
        f"Matched {len(ref_asset_ids)} similar accepted edit{'s' if len(ref_asset_ids) != 1 else ''} "
        f"using {signal_desc}{locked_note}."
    )

    return TastePredictResponse(
        asset_id=asset_id,
        recipe=final_recipe,
        confidence=confidence,
        reference_asset_ids=ref_asset_ids,
        explanation=explanation,
    )
