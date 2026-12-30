"""Zero-LLM, closed-loop local Auto-Develop & Film Look Advisor (0 MiB VRAM, <50 ms).

Measures sRGB light/color statistics (including neutral-pixel white balance that ignores
blue skies and warm sunsets), derives coupled exposure/contrast/temperature/saturation
corrections, renders candidate OKLab film looks at 384px through the exact export pipeline,
verifies rendered pixels (rejecting looks whose tone curve undoes an exposure fix and
penalizing newly clipped pixels), and returns the best recipe + ranked film looks.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.models import (
    AutoDevelopResponse,
    ParametricRecipe,
    clamp_ai_parametric_recipe,
)
from mirrormere.worker.handlers.edit_renderer import apply_parametric_recipe_fullres
from mirrormere.worker.handlers.luts import list_available_luts
from mirrormere.worker.handlers.proxies import ensure_proxy

logger = logging.getLogger(__name__)

_STATS_SIDE = 48
_CANDIDATE_EDGE = 384
_VALID_RECIPE_FIELDS: frozenset[str] = frozenset(ParametricRecipe.model_fields.keys())

_FILM_REASON_LABELS: dict[str, str] = {
    "film_trix_bw": "Monochrome",
    "film_cinestill_night": "Cool cinema",
    "film_classic_chrome": "Vivid depth",
    "film_gold_400": "Warm glow",
    "film_portra_subtle": "Natural warmth",
    "film_nord_100": "Crisp clarity",
    "film_fade_200": "Soft matte",
    "film_studio_natural": "Balanced natural",
}


@dataclass(frozen=True, slots=True)
class PhotoLight:
    """Compact 48x48 sRGB luminance, contrast, warmth, chroma, clipping & neutral-cast metrics."""

    mean: float
    contrast: float
    warmth: float
    chroma: float
    clipped: float
    highlights: float
    neutral_cast: float

    @classmethod
    def from_rgb_u8(cls, rgb_u8: np.ndarray) -> PhotoLight:
        """Analyze an (H, W, 3) uint8 sRGB image in <1 ms via a 48x48 bilinear sample."""
        if rgb_u8.ndim != 3 or rgb_u8.shape[2] != 3:
            raise ValueError(f"Expected (H, W, 3) RGB uint8 array, got shape {rgb_u8.shape}")
        if rgb_u8.shape[0] != _STATS_SIDE or rgb_u8.shape[1] != _STATS_SIDE:
            with Image.fromarray(np.ascontiguousarray(rgb_u8, dtype=np.uint8), mode="RGB") as im:
                small = im.resize((_STATS_SIDE, _STATS_SIDE), Image.Resampling.BILINEAR)
                arr = np.asarray(small, dtype=np.float64) / 255.0
        else:
            arr = rgb_u8.astype(np.float64) / 255.0

        r = arr[..., 0]
        g = arr[..., 1]
        b = arr[..., 2]
        luma = 0.2126 * r + 0.7152 * g + 0.0722 * b
        spread = np.maximum(np.maximum(r, g), b) - np.minimum(np.minimum(r, g), b)
        cast = r - b

        count = float(luma.size)
        mean = float(np.mean(luma))
        contrast = float(np.sqrt(max(0.0, float(np.mean(luma * luma)) - mean * mean)))
        warmth = float(np.mean(cast))
        chroma = float(np.mean(spread))
        clipped = float(np.mean((luma < 0.015) | (luma > 0.985)))
        highlights = float(np.mean(luma > 0.90))

        # Only near-neutral midtones vote on white balance; blue skies & orange sunsets are excluded.
        neutral_mask = (spread < 0.105) & (luma > 0.25) & (luma < 0.91)
        if np.any(neutral_mask):
            w = 1.0 - spread[neutral_mask] / 0.105
            w_sum = float(np.sum(w))
            neutral_cast = (
                float(np.sum(w * cast[neutral_mask])) / w_sum
                if w_sum > count * 0.04
                else 0.0
            )
        else:
            neutral_cast = 0.0

        return cls(
            mean=mean,
            contrast=contrast,
            warmth=warmth,
            chroma=chroma,
            clipped=clipped,
            highlights=highlights,
            neutral_cast=neutral_cast,
        )

    def raw_steps(self) -> tuple[float, float, float, float]:
        """Return coupled (exposure_step, contrast_step, balance_step, sat_step) in LVLY step units."""
        cap = 2.0 if self.highlights > 0.08 else 8.0
        exp_step = round(max(-5.0, min(cap, (0.46 - self.mean) * 19.0)))
        # Protect shadow/highlight headroom before boosting contrast alongside exposure changes.
        depth_cap = max(0.0, 5.0 - abs(exp_step))
        depth_step = round(max(-3.0, min(depth_cap, (0.20 - self.contrast) * 34.0)))
        bal_step = round(max(-3.0, min(3.0, -self.neutral_cast * 51.0)))
        sat_step = (
            0.0
            if self.chroma < 0.025
            else round(max(-3.0, min(2.0, (0.16 - self.chroma) * 15.0)))
        )
        return (
            0.0 if exp_step == 0 else float(exp_step),
            0.0 if depth_step == 0 else float(depth_step),
            0.0 if bal_step == 0 else float(bal_step),
            0.0 if sat_step == 0 else float(sat_step),
        )

    def candidate_lut_ids(self) -> list[str]:
        """Select 4 context-appropriate built-in OKLab film looks in priority order."""
        if self.mean < 0.30:
            return ["film_studio_natural", "film_cinestill_night", "film_gold_400", "film_nord_100"]
        if self.mean > 0.65:
            return ["film_nord_100", "film_fade_200", "film_studio_natural", "film_classic_chrome"]
        if self.chroma < 0.025:
            return ["film_trix_bw", "film_studio_natural", "film_fade_200", "film_nord_100"]
        if self.contrast < 0.14:
            return ["film_classic_chrome", "film_studio_natural", "film_gold_400", "film_cinestill_night"]
        if self.chroma > 0.26:
            return ["film_fade_200", "film_nord_100", "film_studio_natural", "film_cinestill_night"]
        if self.warmth > 0.07:
            return ["film_nord_100", "film_studio_natural", "film_cinestill_night", "film_fade_200"]
        if self.warmth < -0.035:
            return ["film_gold_400", "film_cinestill_night", "film_studio_natural", "film_classic_chrome"]
        return ["film_portra_subtle", "film_gold_400", "film_classic_chrome", "film_studio_natural"]

    def reason_for_lut(self, lut_id: str | None) -> str:
        """Return a concise human-readable reason explaining the primary improvement."""
        exp_step, depth_step, bal_step, _ = self.raw_steps()
        if exp_step >= 2.0:
            return "More light"
        if exp_step <= -2.0:
            return "Less light"
        if depth_step >= 2.0:
            return "More contrast"
        if depth_step <= -2.0:
            return "Softer contrast"
        if self.chroma > 0.26:
            return "Mute colors"
        if abs(bal_step) >= 2.0:
            return "Cleaner white balance"
        return _FILM_REASON_LABELS.get(lut_id or "", "Balanced natural")

    def to_metrics_dict(self) -> dict[str, float]:
        return {
            "mean": round(self.mean, 4),
            "contrast": round(self.contrast, 4),
            "warmth": round(self.warmth, 4),
            "chroma": round(self.chroma, 4),
            "clipped": round(self.clipped, 4),
            "highlights": round(self.highlights, 4),
            "neutral_cast": round(self.neutral_cast, 4),
        }


def _load_preview_rgb_384(image_path: Path) -> np.ndarray:
    with Image.open(image_path) as im:
        rgb = im.convert("RGB")
        if max(rgb.width, rgb.height) > _CANDIDATE_EDGE:
            rgb.thumbnail((_CANDIDATE_EDGE, _CANDIDATE_EDGE), Image.Resampling.BILINEAR)
        return np.ascontiguousarray(np.asarray(rgb, dtype=np.uint8))


def _resolve_advisor_proxy(db: Database, config: BootstrapConfig, asset_id: int) -> Path:
    with db.read_conn() as rconn:
        rows = rconn.execute(
            """
            SELECT tier, rel_path
            FROM asset_proxies
            WHERE asset_id = ? AND tier IN ('grid_640', 'micro_320', 'loupe_2560')
            """,
            (asset_id,),
        ).fetchall()
    by_tier = {str(r["tier"]): str(r["rel_path"]) for r in rows}
    for tier in ("grid_640", "micro_320", "loupe_2560"):
        rel = by_tier.get(tier)
        if rel:
            cand = config.proxies_dir / rel
            if cand.is_file() and cand.stat().st_size > 0:
                return cand
    return ensure_proxy(db, config, asset_id, "micro_320")


def suggest_recipe_from_rgb(
    source_rgb: np.ndarray,
    *,
    current_recipe: ParametricRecipe | None = None,
    locked_sliders: list[str] | None = None,
    aesthetic_scorer: Callable[[np.ndarray], float | None] | None = None,
    include_film_look: bool = True,
) -> tuple[ParametricRecipe, str, list[str], dict[str, float]]:
    """Run closed-loop local Auto-Develop on an RGB array and return (recipe, reason, ranked_luts, metrics)."""
    light = PhotoLight.from_rgb_u8(source_rgb)
    exp_step, depth_step, bal_step, sat_step = light.raw_steps()

    # Map LVLY step units onto Mirrormere's ParametricRecipe scales
    base_updates: dict[str, Any] = {
        "exposure_ev": round(exp_step * 0.1, 2),
        "contrast": round(depth_step * 4.0, 1),
        "temp_shift": round(bal_step * 4.0, 1),
        "saturation": round(sat_step * 4.0, 1),
    }

    restrained = light.chroma > 0.26 or light.contrast > 0.31
    candidates = light.candidate_lut_ids() if include_film_look else [None]
    baseline_aesthetic = aesthetic_scorer(source_rgb) if aesthetic_scorer is not None else None

    evaluated: list[tuple[float, ParametricRecipe, str | None]] = []
    for idx, lut_id in enumerate(candidates):
        if lut_id in ("film_trix_bw", "film_studio_natural"):
            strength = 1.0
        elif lut_id in ("film_cinestill_night", "film_fade_200"):
            strength = 0.42 if restrained else 0.64
        elif lut_id is None:
            strength = 0.0
        else:
            strength = 0.56 if restrained else 0.78

        cand_recipe = clamp_ai_parametric_recipe(
            ParametricRecipe(
                **base_updates,
                lut_id=lut_id,
                lut_strength=round(strength, 2),
            )
        )
        rendered = apply_parametric_recipe_fullres(source_rgb, cand_recipe)
        adjusted = PhotoLight.from_rgb_u8(rendered)

        # Reject looks whose tone curve toe/shoulder undoes a material exposure correction.
        if exp_step >= 2.0 and adjusted.mean <= light.mean:
            continue
        if exp_step <= -2.0 and adjusted.mean >= light.mean:
            continue

        delta_aest = 0.0
        if baseline_aesthetic is not None and aesthetic_scorer is not None:
            cand_aest = aesthetic_scorer(rendered)
            if cand_aest is not None:
                delta_aest = float(cand_aest - baseline_aesthetic)

        loss = (
            abs(0.46 - adjusted.mean) * 0.20
            + abs(0.21 - adjusted.contrast) * 0.22
            + max(0.0, adjusted.clipped - light.clipped) * 1.5
            + idx * 0.012
        )
        evaluated.append((delta_aest - loss, cand_recipe, lut_id))

    if not evaluated:
        # Fallback to tonal corrections without a film LUT if every candidate overrode exposure.
        fallback_recipe = clamp_ai_parametric_recipe(ParametricRecipe(**base_updates))
        evaluated.append((0.0, fallback_recipe, None))

    evaluated.sort(key=lambda item: item[0], reverse=True)
    _, best_recipe, best_lut = evaluated[0]

    # Merge onto current_recipe to preserve crop/rotation/straighten/masks & locked sliders
    base = current_recipe.model_copy(deep=True) if current_recipe is not None else ParametricRecipe()
    update_fields: dict[str, Any] = {
        "exposure_ev": best_recipe.exposure_ev,
        "contrast": best_recipe.contrast,
        "temp_shift": best_recipe.temp_shift,
        "saturation": best_recipe.saturation,
        "lut_id": best_recipe.lut_id,
        "lut_strength": best_recipe.lut_strength,
    }
    merged = clamp_ai_parametric_recipe(base.model_copy(update=update_fields))
    locked_set = {
        str(name).strip()
        for name in (locked_sliders or [])
        if str(name).strip() in _VALID_RECIPE_FIELDS
    }
    if locked_set:
        merged = merged.model_copy(
            update={field: getattr(base, field) for field in locked_set}
        )

    ranked_luts = [lut for _, _, lut in evaluated if lut]
    all_builtin_ids = [item.id for item in list_available_luts(None)]
    for lid in all_builtin_ids:
        if lid not in ranked_luts:
            ranked_luts.append(lid)

    reason = light.reason_for_lut(best_lut)
    return merged, reason, ranked_luts, light.to_metrics_dict()


def suggest_local_auto_develop(
    db: Database,
    config: BootstrapConfig,
    asset_id: int,
    *,
    locked_sliders: list[str] | None = None,
    current_recipe: ParametricRecipe | None = None,
    include_film_look: bool = True,
    aesthetic_scorer: Callable[[np.ndarray], float | None] | None = None,
) -> AutoDevelopResponse:
    """Compute a verified local Auto-Develop recipe for `asset_id` (0 MiB VRAM, 100% offline)."""
    with db.read_conn() as rconn:
        row = rconn.execute(
            "SELECT id, status FROM assets WHERE id = ?",
            (int(asset_id),),
        ).fetchone()
    if row is None or str(row["status"]) != "active":
        raise ValueError(f"Asset {asset_id} not found")

    proxy_path = _resolve_advisor_proxy(db, config, int(asset_id))
    source_rgb = _load_preview_rgb_384(proxy_path)
    recipe, reason, ranked_luts, metrics = suggest_recipe_from_rgb(
        source_rgb,
        current_recipe=current_recipe,
        locked_sliders=locked_sliders,
        aesthetic_scorer=aesthetic_scorer,
        include_film_look=include_film_look,
    )
    return AutoDevelopResponse(
        asset_id=int(asset_id),
        recipe=recipe,
        reason=reason,
        ranked_lut_ids=ranked_luts,
        metrics=metrics,
    )
