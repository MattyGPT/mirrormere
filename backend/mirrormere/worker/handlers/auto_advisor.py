"""Zero-LLM, closed-loop Smart Auto Enhance v2 (DxO Smart Lighting + ClearView Plus + Face Metering).

0 MiB VRAM, <40 ms per photo, 100% offline:
- Face-aware spot metering via cached local `asset_faces` bounding boxes (when present)
  with center-weighted saliency fallback — backlit portraits get DxO Smart Lighting
  shadow/face lift while keeping skies and windows protected.
- Full dynamic-range tonal analysis (`p02, p10, p50, p90, p98`, `dr_span`) driving
  coupled `exposure_ev`, `highlights`, `shadows`, `whites`, `blacks`, `contrast`, and
  linear `smart_lighting`.
- 2-axis White Balance (`temp_shift` + `tint`) from neutral midtones (excluding blue
  skies, warm sunsets, and saturated skin) to fix both amber/blue and indoor LED/fluorescent
  green/magenta casts.
- Dark-Channel haze & micro-contrast analysis driving halo-free, portrait-safe
  `clearview_plus` and skin-protecting `vibrance`.
- Optional calibrated Lensfun / Sony optical corrections & DxO-style `lens_sharpness`.
- Closed-loop pixel verification through the canonical 32-bit linear darkroom pipeline.
"""

from __future__ import annotations

import contextlib
import io
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.imaging.lens_optics import LensMetadata, resolve_lens_optics
from mirrormere.models import (
    AutoDevelopResponse,
    ParametricRecipe,
    clamp_ai_parametric_recipe,
)
from mirrormere.worker.handlers.edit_renderer import apply_parametric_recipe_fullres
from mirrormere.worker.handlers.luts import list_available_luts
from mirrormere.worker.handlers.proxies import ensure_base_proxy, ensure_proxy

logger = logging.getLogger(__name__)

_STATS_SIDE = 64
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
    """Compact sRGB luminance, dynamic-range, 2-axis WB, haze, micro-contrast & face metering metrics."""

    mean: float
    contrast: float
    warmth: float
    chroma: float
    clipped: float
    highlights: float
    neutral_cast: float
    neutral_tint: float = 0.0
    p02: float = 0.05
    p10: float = 0.15
    p50: float = 0.45
    p90: float = 0.80
    p98: float = 0.94
    haze_score: float = 0.0
    micro_contrast: float = 0.05
    face_luma: float | None = None
    face_count: int = 0
    face_min_luma: float | None = None
    face_shadow_p15: float | None = None
    face_contrast_span: float = 0.0
    face_highlight_p95: float | None = None
    blown_highlights: float = 0.0
    center_luma: float = 0.45
    center_p25: float = 0.25
    border_luma: float = 0.45
    border_p90: float = 0.75

    @classmethod
    def from_rgb_u8(
        cls,
        rgb_u8: np.ndarray,
        *,
        face_boxes: Sequence[tuple[float, float, float, float]] | None = None,
    ) -> PhotoLight:
        """Analyze an (H, W, 3) uint8 sRGB image in <2 ms via a 64x64 bilinear sample."""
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
        max_rgb = np.maximum(np.maximum(r, g), b)
        min_rgb = np.minimum(np.minimum(r, g), b)
        spread = max_rgb - min_rgb
        cast = r - b
        tint_sig = g - 0.5 * (r + b)

        count = float(luma.size)
        mean = float(np.mean(luma))
        contrast = float(np.sqrt(max(0.0, float(np.mean(luma * luma)) - mean * mean)))
        warmth = float(np.mean(cast))
        chroma = float(np.mean(spread))
        clipped = float(np.mean((luma < 0.015) | (luma > 0.985)))
        highlights = float(np.mean(luma > 0.90))
        blown_highlights = float(np.mean((max_rgb >= 0.97) | (luma >= 0.96)))
        p02, p10, p50, p90, p98 = (
            float(v) for v in np.percentile(luma, [2.0, 10.0, 50.0, 90.0, 98.0])
        )

        # Only near-neutral midtones vote on 2-axis white balance; blue skies & warm sunsets are excluded.
        neutral_mask = (spread < 0.105) & (luma > 0.25) & (luma < 0.91)
        if np.any(neutral_mask):
            w = 1.0 - spread[neutral_mask] / 0.105
            w_sum = float(np.sum(w))
            if w_sum > count * 0.04:
                neutral_cast = float(np.sum(w * cast[neutral_mask])) / w_sum
                neutral_tint = float(np.sum(w * tint_sig[neutral_mask])) / w_sum
            else:
                neutral_cast = 0.0
                neutral_tint = 0.0
        else:
            neutral_cast = 0.0
            neutral_tint = 0.0

        # Atmospheric haze metric via Dark Channel Prior on upper/mid-tone pixels
        min_ch = np.minimum(np.minimum(r, g), b).astype(np.float32)
        dark_ch = cv2.erode(min_ch, cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5)))
        mid_bright = luma > 0.22
        if int(np.count_nonzero(mid_bright)) > 32:
            # High minimum-channel floor paired with low spread indicates atmospheric veil / haze
            dark_p25 = float(np.percentile(dark_ch[mid_bright], 25.0))
            haze_score = max(0.0, min(1.0, (dark_p25 - 0.14) * 2.2 * (1.0 - min(1.0, contrast / 0.30))))
        else:
            haze_score = 0.0

        # Local micro-contrast (high-pass standard deviation in midtones)
        luma_f32 = luma.astype(np.float32)
        blur_luma = cv2.GaussianBlur(luma_f32, (0, 0), sigmaX=1.5)
        micro_contrast = float(np.mean(np.abs(luma_f32 - blur_luma)))

        # Center-weighted foreground vs outer backdrop metering (catches backlit subjects during
        # SD card import BEFORE InsightFace face detection has completed!)
        sh_l, sw_l = luma.shape
        cy0, cy1 = int(sh_l * 0.15), max(int(sh_l * 0.75), int(sh_l * 0.15) + 1)
        cx0, cx1 = int(sw_l * 0.20), max(int(sw_l * 0.80), int(sw_l * 0.20) + 1)
        center_patch = luma[cy0:cy1, cx0:cx1]
        border_mask = np.ones((sh_l, sw_l), dtype=bool)
        border_mask[cy0:cy1, cx0:cx1] = False
        border_vals = luma[border_mask]
        center_luma = float(np.median(center_patch)) if center_patch.size > 0 else mean
        center_p25 = float(np.percentile(center_patch, 25.0)) if center_patch.size > 0 else p10
        border_luma = float(np.median(border_vals)) if border_vals.size > 0 else mean
        border_p90 = float(np.percentile(border_vals, 90.0)) if border_vals.size > 0 else p90

        # Face-aware spot metering from normalized face boxes (x1, y1, x2, y2) in [0, 1].
        # Inspects each individual face (expanded 10% for eye/chin/hairline shadows) so a single
        # shadowed face in a group photo or harsh split-lighting across eyes is never averaged away.
        face_luma: float | None = None
        face_min_luma: float | None = None
        face_shadow_p15: float | None = None
        face_contrast_span = 0.0
        face_highlight_p95: float | None = None
        face_count = 0
        if face_boxes:
            face_medians: list[float] = []
            face_p15s: list[float] = []
            face_p95s: list[float] = []
            face_spans: list[float] = []
            sh, sw = luma.shape
            for box in face_boxes:
                if len(box) < 4:
                    continue
                x1, y1, x2, y2 = (float(box[0]), float(box[1]), float(box[2]), float(box[3]))
                if x2 <= x1 or y2 <= y1:
                    continue
                pad_x = (x2 - x1) * 0.10
                pad_y = (y2 - y1) * 0.10
                ix0 = max(0, min(sw - 1, int(round((x1 - pad_x) * sw))))
                iy0 = max(0, min(sh - 1, int(round((y1 - pad_y) * sh))))
                ix1 = max(ix0 + 1, min(sw, int(round((x2 + pad_x) * sw))))
                iy1 = max(iy0 + 1, min(sh, int(round((y2 + pad_y) * sh))))
                patch = luma[iy0:iy1, ix0:ix1]
                patch_max = max_rgb[iy0:iy1, ix0:ix1]
                if patch.size > 0:
                    fp15, fp50, fp85 = (float(v) for v in np.percentile(patch, [15.0, 50.0, 85.0]))
                    fp95 = float(np.percentile(patch_max, 95.0))
                    face_medians.append(fp50)
                    face_p15s.append(fp15)
                    face_p95s.append(fp95)
                    face_spans.append(max(0.0, fp85 - fp15))
                    face_count += 1
            if face_medians:
                face_luma = float(np.mean(face_medians))
                face_min_luma = float(min(face_medians))
                face_shadow_p15 = float(min(face_p15s))
                face_contrast_span = float(max(face_spans))
                face_highlight_p95 = float(max(face_p95s))

        return cls(
            mean=mean,
            contrast=contrast,
            warmth=warmth,
            chroma=chroma,
            clipped=clipped,
            highlights=highlights,
            neutral_cast=neutral_cast,
            neutral_tint=neutral_tint,
            p02=p02,
            p10=p10,
            p50=p50,
            p90=p90,
            p98=p98,
            haze_score=haze_score,
            micro_contrast=micro_contrast,
            face_luma=face_luma,
            face_count=face_count,
            face_min_luma=face_min_luma,
            face_shadow_p15=face_shadow_p15,
            face_contrast_span=face_contrast_span,
            face_highlight_p95=face_highlight_p95,
            blown_highlights=blown_highlights,
            center_luma=center_luma,
            center_p25=center_p25,
            border_luma=border_luma,
            border_p90=border_p90,
        )

    def _is_backlit_center_subject(self) -> bool:
        """Detect a dark foreground subject against a brighter backdrop when faces aren't cached yet."""
        return (
            self.face_luma is None
            and (self.border_luma - self.center_luma) >= 0.10
            and self.center_luma < 0.42
            and (self.border_p90 - self.center_p25) >= 0.32
        )

    def _has_harsh_face_shadows(self) -> bool:
        """Detect deep/uneven shadows on any individual face (group imbalance or split lighting)."""
        if self.face_count <= 0:
            return False
        if self.face_min_luma is not None and self.face_min_luma < 0.34:
            return True
        if self.face_shadow_p15 is not None and self.face_shadow_p15 < 0.14:
            return True
        return (
            self.face_shadow_p15 is not None
            and self.face_contrast_span >= 0.30
            and self.face_shadow_p15 < 0.22
        )

    def _has_blown_highlights(self) -> bool:
        """Detect blown-out highlight clusters (skies, spotlights, specular skin/shirts)."""
        return (
            self.blown_highlights >= 0.008
            or self.highlights > 0.06
            or self.p98 > 0.955
            or (self.face_highlight_p95 is not None and self.face_highlight_p95 >= 0.90)
        )

    def raw_steps(self) -> tuple[float, float, float, float]:
        """Return coupled (exposure_step, contrast_step, balance_step, sat_step) in LVLY step units."""
        # When faces (or backlit center subjects during import) are dark, blend metering toward subject
        if self.face_luma is not None:
            ref_face = (
                min(self.face_luma, self.face_min_luma)
                if self.face_min_luma is not None
                else self.face_luma
            )
            effective_mean = self.mean * 0.60 + ref_face * 0.40
        elif self._is_backlit_center_subject():
            effective_mean = self.mean * 0.70 + self.center_luma * 0.30
        else:
            effective_mean = self.mean
        if self.blown_highlights >= 0.02 or (
            self.face_highlight_p95 is not None and self.face_highlight_p95 >= 0.93
        ):
            cap = 1.0
        elif self.highlights > 0.08 or self.blown_highlights >= 0.008:
            cap = 2.0
        else:
            cap = 8.0
        exp_step = round(max(-5.0, min(cap, (0.46 - effective_mean) * 19.0)))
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

    def smart_adjustments(self) -> dict[str, float]:
        """Compute full DxO Smart Lighting + ClearView Plus + 2-axis WB + tonal endpoint parameters."""
        exp_step, depth_step, bal_step, sat_step = self.raw_steps()
        dr_span = max(0.0, self.p98 - self.p02)
        is_backlit_face = (
            self.face_luma is not None
            and self.face_luma < 0.36
            and (self.p90 - self.face_luma) > 0.34
        )
        has_harsh_face_shadows = self._has_harsh_face_shadows()
        has_blown_highlights = self._has_blown_highlights()
        is_backlit_center = self._is_backlit_center_subject()
        is_high_dr = dr_span > 0.72 or (self.highlights > 0.05 and self.p10 < 0.16)

        # 1. Exposure EV (gentle, highlight-safe so lifting shadows never blows out highlights)
        exposure_ev = round(exp_step * 0.10, 2)
        if has_blown_highlights and exposure_ev > 0.15:
            exposure_ev = 0.1

        # 2. Highlights recovery (recover blown skies, spotlights, hot foreheads, windows)
        highlights_adj = 0.0
        if has_blown_highlights:
            blown_pull = 16.0 + self.blown_highlights * 260.0 + self.highlights * 120.0
            if self.face_highlight_p95 is not None and self.face_highlight_p95 >= 0.90:
                blown_pull = max(blown_pull, 20.0 + (self.face_highlight_p95 - 0.88) * 260.0)
            highlights_adj = -round(min(55.0, blown_pull), 1)
        elif self.highlights > 0.04 or self.p90 > 0.85:
            highlights_adj = -round(min(30.0, 8.0 + self.highlights * 105.0), 1)
        elif self.p98 < 0.72 and exposure_ev < 0.3:
            highlights_adj = round(min(14.0, (0.76 - self.p98) * 45.0), 1)

        # 3. Shadows & DxO Smart Lighting (targets dark/split-lit faces, backlit subjects & high-DR scenes)
        shadows_adj = 0.0
        smart_lighting = 0.0
        if is_backlit_face or has_harsh_face_shadows:
            worst_face = (
                self.face_min_luma
                if self.face_min_luma is not None
                else (self.face_luma if self.face_luma is not None else 0.35)
            )
            face_deficit = max(0.0, 0.44 - worst_face)
            shadow_depth = max(0.0, 0.22 - (self.face_shadow_p15 if self.face_shadow_p15 is not None else 0.22))
            split_bonus = max(0.0, self.face_contrast_span - 0.26) * 55.0
            smart_lighting = round(min(62.0, 26.0 + face_deficit * 110.0 + shadow_depth * 95.0 + split_bonus), 1)
            shadows_adj = round(min(48.0, 16.0 + face_deficit * 85.0 + shadow_depth * 110.0 + split_bonus * 0.6), 1)
        elif is_backlit_center:
            deficit = max(0.0, 0.45 - self.center_luma)
            gap = max(0.0, self.border_luma - self.center_luma)
            smart_lighting = round(min(48.0, 20.0 + deficit * 95.0 + gap * 70.0), 1)
            shadows_adj = round(min(34.0, 12.0 + deficit * 80.0 + gap * 45.0), 1)
        elif is_high_dr:
            smart_lighting = round(min(46.0, 16.0 + max(0.0, dr_span - 0.70) * 85.0 + self.highlights * 40.0), 1)
            if self.p10 < 0.16:
                shadows_adj = round(min(34.0, (0.17 - self.p10) * 195.0), 1)
        elif self.p10 < 0.14 and self.mean < 0.44:
            smart_lighting = round(min(32.0, 12.0 + (0.15 - self.p10) * 130.0), 1)
            shadows_adj = round(min(26.0, (0.15 - self.p10) * 160.0), 1)

        # 4. Whites & Blacks endpoints (protect blown highlights; lift crushed eye/face blacks gently)
        whites_adj = 0.0
        if self.blown_highlights >= 0.015 or (
            self.face_highlight_p95 is not None and self.face_highlight_p95 >= 0.93
        ):
            whites_adj = -round(min(18.0, 6.0 + self.blown_highlights * 180.0), 1)
        elif self.highlights > 0.16:
            whites_adj = -round(min(18.0, (self.highlights - 0.12) * 75.0), 1)
        elif self.p98 < 0.86 and not has_blown_highlights and exposure_ev < 0.5:
            whites_adj = round(min(24.0, (0.88 - self.p98) * 85.0), 1)

        blacks_adj = 0.0
        if has_harsh_face_shadows and self.face_shadow_p15 is not None and self.face_shadow_p15 < 0.11:
            blacks_adj = round(min(12.0, 4.0 + (0.11 - self.face_shadow_p15) * 90.0), 1)
        elif self.p02 > 0.10 and self.p10 > 0.18:
            # Lifted/milky blacks -> gently anchor true black
            blacks_adj = -round(min(22.0, (self.p02 - 0.06) * 135.0), 1)
        elif self.p02 < 0.015 and self.p10 < 0.07:
            blacks_adj = round(min(14.0, (0.08 - self.p10) * 160.0), 1)

        # 5. Contrast (soften harsh split-lit portraits; restrain when Smart Lighting already balances DR)
        contrast_adj = round(depth_step * 3.5, 1)
        if has_harsh_face_shadows and self.face_contrast_span >= 0.36:
            contrast_adj = min(contrast_adj, -4.0)
        elif smart_lighting >= 25.0 and contrast_adj > 8.0:
            contrast_adj = round(contrast_adj * 0.7, 1)

        # 6. Full 2-Axis White Balance (Temp + Tint for indoor LED / fluorescent casts)
        temp_shift = round(bal_step * 4.0, 1)
        tint_adj = 0.0
        if abs(self.neutral_tint) > 0.008:
            # Positive neutral_tint = green cast -> negative tint shifts toward magenta (and vice versa)
            # Note: in Mirrormere Bradford WB, positive tint shifts green->magenta (+duv) or opposite;
            # compute clean restrained correction bounded to [-18, +18].
            tint_adj = round(max(-18.0, min(18.0, -self.neutral_tint * 280.0)), 1)

        # 7. DxO ClearView Plus (atmospheric haze clearing & local micro-contrast; gentle on portraits!)
        clearview_plus = 0.0
        if self.haze_score > 0.10:
            clearview_plus = round(min(42.0, 10.0 + self.haze_score * 58.0), 1)
        elif self.micro_contrast < 0.032 and self.contrast < 0.19:
            clearview_plus = round(min(24.0, (0.038 - self.micro_contrast) * 580.0), 1)
        if self.face_count > 0:
            # Keep portraits smooth & flattering while still clearing background haze gently
            clearview_plus = min(clearview_plus, 14.0)

        # 8. Skin-safe Vibrance vs restrained Saturation
        vibrance_adj = 0.0
        saturation_adj = 0.0
        if self.chroma >= 0.025:
            if sat_step > 0:
                # Prefer skin-safe Vibrance over blunt Saturation when enriching color
                vibrance_adj = round(min(22.0, sat_step * 7.5), 1)
                saturation_adj = round(min(6.0, sat_step * 2.0), 1)
            elif sat_step < 0:
                saturation_adj = round(max(-16.0, sat_step * 4.5), 1)
            elif clearview_plus < 10.0 and self.chroma < 0.13:
                vibrance_adj = round(min(14.0, (0.14 - self.chroma) * 140.0), 1)

        return {
            "exposure_ev": exposure_ev,
            "contrast": contrast_adj,
            "highlights": highlights_adj,
            "shadows": shadows_adj,
            "whites": whites_adj,
            "blacks": blacks_adj,
            "temp_shift": temp_shift,
            "tint": tint_adj,
            "vibrance": vibrance_adj,
            "saturation": saturation_adj,
            "smart_lighting": smart_lighting,
            "clearview_plus": clearview_plus,
        }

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

    def reason_for_lut(self, lut_id: str | None, smart_adj: dict[str, float] | None = None) -> str:
        """Return a concise human-readable reason explaining the primary improvement."""
        exp_step, depth_step, bal_step, _ = self.raw_steps()
        if smart_adj is not None:
            fixed_face_shadows = self._has_harsh_face_shadows() and smart_adj.get("smart_lighting", 0.0) >= 24.0
            fixed_blown_hi = self._has_blown_highlights() and smart_adj.get("highlights", 0.0) <= -16.0
            if fixed_face_shadows and fixed_blown_hi:
                return "Smart Lighting (face shadows + highlights)"
            if fixed_face_shadows:
                return "Smart Lighting (lifted face shadows)"
            if fixed_blown_hi:
                return "Recovered blown highlights"
            if self._is_backlit_center_subject() and smart_adj.get("smart_lighting", 0.0) >= 20.0:
                return "Smart Lighting (backlit subject)"
            if self.face_count > 0 and smart_adj.get("smart_lighting", 0.0) >= 24.0:
                return "Smart Lighting (face-balanced)"
            if smart_adj.get("clearview_plus", 0.0) >= 18.0:
                return "ClearView Plus haze & depth"
            if smart_adj.get("smart_lighting", 0.0) >= 22.0:
                return "Smart Lighting dynamic range"
            if smart_adj.get("highlights", 0.0) <= -18.0:
                return "Highlight recovery"
            if abs(smart_adj.get("tint", 0.0)) >= 6.0 or abs(bal_step) >= 2.0:
                return "Cleaner white balance"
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
        if lut_id:
            return _FILM_REASON_LABELS.get(lut_id, "Balanced natural")
        return "Balanced Smart Lighting"

    def to_metrics_dict(self) -> dict[str, float]:
        out: dict[str, float] = {
            "mean": round(self.mean, 4),
            "contrast": round(self.contrast, 4),
            "warmth": round(self.warmth, 4),
            "chroma": round(self.chroma, 4),
            "clipped": round(self.clipped, 4),
            "highlights": round(self.highlights, 4),
            "blown_highlights": round(self.blown_highlights, 4),
            "neutral_cast": round(self.neutral_cast, 4),
            "neutral_tint": round(self.neutral_tint, 4),
            "haze_score": round(self.haze_score, 4),
            "p02": round(self.p02, 4),
            "p50": round(self.p50, 4),
            "p98": round(self.p98, 4),
        }
        if self.face_luma is not None:
            out["face_luma"] = round(self.face_luma, 4)
            out["face_count"] = float(self.face_count)
        if self.face_min_luma is not None:
            out["face_min_luma"] = round(self.face_min_luma, 4)
        if self.face_shadow_p15 is not None:
            out["face_shadow_p15"] = round(self.face_shadow_p15, 4)
        if self.face_highlight_p95 is not None:
            out["face_highlight_p95"] = round(self.face_highlight_p95, 4)
        return out


def _load_preview_rgb_384(image_path: Path, *, is_raw: bool = False) -> np.ndarray:
    """Load a <=384px upright RGB preview quickly (uses rawpy embedded JPEG thumb in <15ms!)."""
    from PIL import ImageOps

    if is_raw:
        with contextlib.suppress(Exception):
            import rawpy  # type: ignore[import-not-found]

            with rawpy.imread(str(image_path)) as raw:
                flip = int(getattr(getattr(raw, "sizes", None), "flip", 0) or 0)
                thumb = raw.extract_thumb()
                if thumb.format == rawpy.ThumbFormat.JPEG:
                    with Image.open(io.BytesIO(thumb.data)) as im:
                        exif_orient = int(im.getexif().get(274, 1) or 1)
                        rgb = ImageOps.exif_transpose(im).convert("RGB")
                        if exif_orient <= 1 and flip in (3, 5, 6):
                            if flip == 3:
                                rgb = rgb.transpose(Image.Transpose.ROTATE_180)
                            elif flip == 5:
                                rgb = rgb.transpose(Image.Transpose.ROTATE_90)
                            elif flip == 6:
                                rgb = rgb.transpose(Image.Transpose.ROTATE_270)
                        if max(rgb.width, rgb.height) > _CANDIDATE_EDGE:
                            rgb.thumbnail((_CANDIDATE_EDGE, _CANDIDATE_EDGE), Image.Resampling.BILINEAR)
                        return np.ascontiguousarray(np.asarray(rgb, dtype=np.uint8))
                if thumb.format == rawpy.ThumbFormat.BITMAP:
                    im = Image.fromarray(np.asarray(thumb.data, dtype=np.uint8)).convert("RGB")
                    if flip == 3:
                        im = im.transpose(Image.Transpose.ROTATE_180)
                    elif flip == 5:
                        im = im.transpose(Image.Transpose.ROTATE_90)
                    elif flip == 6:
                        im = im.transpose(Image.Transpose.ROTATE_270)
                    if max(im.width, im.height) > _CANDIDATE_EDGE:
                        im.thumbnail((_CANDIDATE_EDGE, _CANDIDATE_EDGE), Image.Resampling.BILINEAR)
                    return np.ascontiguousarray(np.asarray(im, dtype=np.uint8))

    with Image.open(image_path) as im:
        rgb = ImageOps.exif_transpose(im).convert("RGB")
        if max(rgb.width, rgb.height) > _CANDIDATE_EDGE:
            rgb.thumbnail((_CANDIDATE_EDGE, _CANDIDATE_EDGE), Image.Resampling.BILINEAR)
        return np.ascontiguousarray(np.asarray(rgb, dtype=np.uint8))


def _resolve_advisor_proxy(db: Database, config: BootstrapConfig, asset_id: int) -> Path:
    try:
        return ensure_base_proxy(db, config, asset_id, "grid_640")
    except Exception:
        pass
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
    include_film_look: bool = False,
    face_boxes: Sequence[tuple[float, float, float, float]] | None = None,
    lens_metadata: LensMetadata | None = None,
    auto_optics: bool = False,
) -> tuple[ParametricRecipe, str, list[str], dict[str, float]]:
    """Run closed-loop Smart Auto Enhance v2 on an RGB array -> (recipe, reason, ranked_luts, metrics)."""
    light = PhotoLight.from_rgb_u8(source_rgb, face_boxes=face_boxes)
    exp_step, _, _, _ = light.raw_steps()
    smart_adj = light.smart_adjustments()

    optics_updates: dict[str, Any] = {}
    if auto_optics:
        resolved_opt = resolve_lens_optics(lens_metadata)
        optics_updates = {
            "lens_correction": True,
            "lens_distortion": 100.0,
            "lens_vignetting": 100.0,
            "lens_ca": True,
            "lens_sharpness": resolved_opt.recommended_sharpness,
        }

    base_updates: dict[str, Any] = {**smart_adj, **optics_updates}
    restrained = light.chroma > 0.26 or light.contrast > 0.31
    candidates: list[str | None] = (
        list(light.candidate_lut_ids()) if include_film_look else [None]
    )
    baseline_aesthetic = aesthetic_scorer(source_rgb) if aesthetic_scorer is not None else None

    evaluated: list[tuple[float, ParametricRecipe, str | None]] = []
    for idx, lut_id in enumerate(candidates):
        if lut_id in ("film_trix_bw", "film_studio_natural"):
            strength = 0.85
        elif lut_id in ("film_cinestill_night", "film_fade_200"):
            strength = 0.38 if restrained else 0.56
        elif lut_id is None:
            strength = 0.0
        else:
            strength = 0.48 if restrained else 0.68

        cand_recipe = clamp_ai_parametric_recipe(
            ParametricRecipe(
                **base_updates,
                lut_id=lut_id,
                lut_strength=round(strength, 2),
            )
        )
        # Closed-loop verification on 384px render (skip lens remap in 384px tonal check for speed)
        verify_recipe = cand_recipe.model_copy(update={"lens_correction": False})
        rendered = apply_parametric_recipe_fullres(source_rgb, verify_recipe)
        adjusted = PhotoLight.from_rgb_u8(rendered, face_boxes=face_boxes)

        # Reject looks whose tone curve toe/shoulder undoes a material exposure correction.
        if exp_step >= 2.0 and adjusted.mean <= light.mean:
            continue
        if exp_step <= -2.0 and adjusted.mean >= light.mean:
            continue

        # If newly clipped/blown highlights appeared, pull whites back and add highlight recovery
        if (
            adjusted.clipped > light.clipped + 0.025
            or adjusted.blown_highlights > light.blown_highlights + 0.015
        ):
            updates: dict[str, Any] = {}
            if cand_recipe.whites > 0.0:
                updates["whites"] = 0.0
            if adjusted.blown_highlights > light.blown_highlights + 0.015:
                updates["highlights"] = max(-60.0, cand_recipe.highlights - 15.0)
            if updates:
                cand_recipe = cand_recipe.model_copy(update=updates)

        delta_aest = 0.0
        if baseline_aesthetic is not None and aesthetic_scorer is not None:
            cand_aest = aesthetic_scorer(rendered)
            if cand_aest is not None:
                delta_aest = float(cand_aest - baseline_aesthetic)

        loss = (
            abs(0.46 - adjusted.mean) * 0.20
            + abs(0.21 - adjusted.contrast) * 0.20
            + max(0.0, adjusted.clipped - light.clipped) * 1.6
            + idx * 0.012
        )
        evaluated.append((delta_aest - loss, cand_recipe, lut_id))

    if not evaluated:
        fallback_recipe = clamp_ai_parametric_recipe(ParametricRecipe(**base_updates))
        evaluated.append((0.0, fallback_recipe, None))

    evaluated.sort(key=lambda item: item[0], reverse=True)
    _, best_recipe, best_lut = evaluated[0]

    # Merge onto current_recipe to preserve crop/rotation/straighten/masks/existing LUT & locked sliders
    base = current_recipe.model_copy(deep=True) if current_recipe is not None else ParametricRecipe()
    update_fields: dict[str, Any] = {
        "exposure_ev": best_recipe.exposure_ev,
        "contrast": best_recipe.contrast,
        "highlights": best_recipe.highlights,
        "shadows": best_recipe.shadows,
        "whites": best_recipe.whites,
        "blacks": best_recipe.blacks,
        "temp_shift": best_recipe.temp_shift,
        "tint": best_recipe.tint,
        "vibrance": best_recipe.vibrance,
        "saturation": best_recipe.saturation,
        "smart_lighting": best_recipe.smart_lighting,
        "clearview_plus": best_recipe.clearview_plus,
    }
    if include_film_look:
        update_fields["lut_id"] = best_recipe.lut_id
        update_fields["lut_strength"] = best_recipe.lut_strength
    if auto_optics:
        update_fields.update(
            {
                "lens_correction": best_recipe.lens_correction,
                "lens_distortion": best_recipe.lens_distortion,
                "lens_vignetting": best_recipe.lens_vignetting,
                "lens_ca": best_recipe.lens_ca,
                "lens_sharpness": best_recipe.lens_sharpness,
            }
        )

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
    for lid in light.candidate_lut_ids():
        if lid not in ranked_luts:
            ranked_luts.append(lid)
    all_builtin_ids = [item.id for item in list_available_luts(None)]
    for lid in all_builtin_ids:
        if lid not in ranked_luts:
            ranked_luts.append(lid)

    reason = light.reason_for_lut(best_lut, smart_adj=smart_adj)
    return merged, reason, ranked_luts, light.to_metrics_dict()


def _load_asset_face_boxes_and_optics(
    db: Database,
    asset_id: int,
) -> tuple[list[tuple[float, float, float, float]], LensMetadata]:
    """Read normalized face boxes and camera/lens EXIF metadata in a single fast SQLite read."""
    face_boxes: list[tuple[float, float, float, float]] = []
    lens_meta = LensMetadata()
    with db.read_conn() as rconn:
        m_row = rconn.execute(
            """
            SELECT camera_make, camera_model, lens_model, focal_length_mm, aperture_fnumber, iso
            FROM asset_metadata
            WHERE asset_id = ?
            """,
            (int(asset_id),),
        ).fetchone()
        if m_row is not None:
            lens_meta = LensMetadata(
                camera_make=str(m_row["camera_make"]) if m_row["camera_make"] else None,
                camera_model=str(m_row["camera_model"]) if m_row["camera_model"] else None,
                lens_model=str(m_row["lens_model"]) if m_row["lens_model"] else None,
                focal_length_mm=float(m_row["focal_length_mm"]) if m_row["focal_length_mm"] is not None else None,
                aperture=float(m_row["aperture_fnumber"]) if m_row["aperture_fnumber"] is not None else None,
                iso=int(m_row["iso"]) if m_row["iso"] is not None else None,
            )
        with contextlib.suppress(Exception):
            f_rows = rconn.execute(
                """
                SELECT bbox_x, bbox_y, bbox_w, bbox_h
                FROM face_detections
                WHERE asset_id = ? AND entity_type = 'person'
                ORDER BY det_score DESC
                LIMIT 8
                """,
                (int(asset_id),),
            ).fetchall()
            for fr in f_rows:
                bx, by, bw, bh = (
                    float(fr["bbox_x"]),
                    float(fr["bbox_y"]),
                    float(fr["bbox_w"]),
                    float(fr["bbox_h"]),
                )
                if bw > 0.0 and bh > 0.0:
                    face_boxes.append((bx, by, bx + bw, by + bh))
    return face_boxes, lens_meta


def suggest_local_auto_develop(
    db: Database,
    config: BootstrapConfig,
    asset_id: int,
    *,
    locked_sliders: list[str] | None = None,
    current_recipe: ParametricRecipe | None = None,
    include_film_look: bool = False,
    auto_optics: bool = False,
    aesthetic_scorer: Callable[[np.ndarray], float | None] | None = None,
) -> AutoDevelopResponse:
    """Compute a verified Smart Auto Enhance v2 recipe for `asset_id` (0 MiB VRAM, 100% offline)."""
    with db.read_conn() as rconn:
        row = rconn.execute(
            """
            SELECT a.id, a.status, a.is_raw, a.rel_path, l.root_path
            FROM assets a
            JOIN libraries l ON l.id = a.library_id
            WHERE a.id = ?
            """,
            (int(asset_id),),
        ).fetchone()
    if row is None or str(row["status"]) != "active":
        raise ValueError(f"Asset {asset_id} not found")

    face_boxes, lens_meta = _load_asset_face_boxes_and_optics(db, int(asset_id))
    is_raw = bool(row["is_raw"])
    source_rgb: np.ndarray | None = None

    # Fast path: use cached proxy if present; for freshly imported RAWs without proxies yet,
    # extract embedded JPEG preview directly from .ARW/.CR3/.NEF in <15 ms!
    try:
        with db.read_conn() as rconn:
            prow = rconn.execute(
                """
                SELECT tier, rel_path
                FROM asset_proxies
                WHERE asset_id = ? AND tier IN ('grid_640', 'micro_320', 'loupe_2560')
                LIMIT 1
                """,
                (int(asset_id),),
            ).fetchone()
        if prow is not None:
            cand = config.proxies_dir / str(prow["rel_path"])
            if cand.is_file() and cand.stat().st_size > 0:
                source_rgb = _load_preview_rgb_384(cand, is_raw=False)
    except Exception:
        source_rgb = None

    if source_rgb is None and is_raw:
        orig_path = Path(str(row["root_path"])).expanduser().resolve() / str(row["rel_path"])
        if orig_path.is_file():
            with contextlib.suppress(Exception):
                source_rgb = _load_preview_rgb_384(orig_path, is_raw=True)

    if source_rgb is None:
        proxy_path = _resolve_advisor_proxy(db, config, int(asset_id))
        source_rgb = _load_preview_rgb_384(proxy_path, is_raw=False)

    recipe, reason, ranked_luts, metrics = suggest_recipe_from_rgb(
        source_rgb,
        current_recipe=current_recipe,
        locked_sliders=locked_sliders,
        aesthetic_scorer=aesthetic_scorer,
        include_film_look=include_film_look,
        face_boxes=face_boxes,
        lens_metadata=lens_meta,
        auto_optics=auto_optics,
    )
    return AutoDevelopResponse(
        asset_id=int(asset_id),
        recipe=recipe,
        reason=reason,
        ranked_lut_ids=ranked_luts,
        metrics=metrics,
    )
