import type React from 'react';
import {
  type ColorGradingWheels,
  DEFAULT_PARAMETRIC_RECIPE,
  type HslAdjustments,
  type HslChannelAdjustment,
  type LutInfoOut,
  type ParametricRecipe,
  type ToneCurveParametric,
} from '../api/types';

export const COPIED_RECIPE_STORAGE_KEY = 'mm_copied_recipe';

export const HSL_CHANNEL_KEYS = [
  'red',
  'orange',
  'yellow',
  'green',
  'aqua',
  'blue',
  'purple',
  'magenta',
] as const;

export type HslChannelKey = (typeof HSL_CHANNEL_KEYS)[number];

export const DEFAULT_HSL_CHANNEL: HslChannelAdjustment = {
  hue: 0,
  saturation: 0,
  luminance: 0,
};

export function createDefaultToneCurve(): ToneCurveParametric {
  return {
    highlights: 0,
    lights: 0,
    darks: 0,
    shadows: 0,
  };
}

export function createDefaultHsl(): HslAdjustments {
  return {
    red: { ...DEFAULT_HSL_CHANNEL },
    orange: { ...DEFAULT_HSL_CHANNEL },
    yellow: { ...DEFAULT_HSL_CHANNEL },
    green: { ...DEFAULT_HSL_CHANNEL },
    aqua: { ...DEFAULT_HSL_CHANNEL },
    blue: { ...DEFAULT_HSL_CHANNEL },
    purple: { ...DEFAULT_HSL_CHANNEL },
    magenta: { ...DEFAULT_HSL_CHANNEL },
  };
}

export function createDefaultColorGrading(): ColorGradingWheels {
  return {
    shadows: { hue: 0, saturation: 0, luminance: 0 },
    midtones: { hue: 0, saturation: 0, luminance: 0 },
    highlights: { hue: 0, saturation: 0, luminance: 0 },
    blending: 50,
    balance: 0,
  };
}

export function normalizeRecipe(recipe?: Partial<ParametricRecipe> | null): ParametricRecipe {
  return {
    ...DEFAULT_PARAMETRIC_RECIPE,
    ...(recipe ?? {}),
    masks: recipe?.masks ? recipe.masks.map((m) => ({ ...m })) : [],
    spot_heals: recipe?.spot_heals ? recipe.spot_heals.map((s) => ({ ...s })) : [],
  };
}

export function cloneRecipe(recipe: ParametricRecipe): ParametricRecipe {
  return JSON.parse(JSON.stringify(recipe)) as ParametricRecipe;
}

export function isRecipeNeutral(recipe: ParametricRecipe): boolean {
  return JSON.stringify(normalizeRecipe(recipe)) === JSON.stringify(normalizeRecipe(DEFAULT_PARAMETRIC_RECIPE));
}

// ============================================================================
// Exact Bradford LMS Chromatic Adaptation White Balance Matrix
// Matches backend/mirrormere/imaging/linear_pipeline.py:bradford_wb_matrix
// ============================================================================

const SRGB_TO_XYZ: readonly [number, number, number][] = [
  [0.4124564, 0.3575761, 0.1804375],
  [0.2126729, 0.7151522, 0.072175],
  [0.0193339, 0.119192, 0.9503041],
];

const XYZ_TO_SRGB: readonly [number, number, number][] = [
  [3.2404542, -1.5371385, -0.4985314],
  [-0.969266, 1.8760108, 0.041556],
  [0.0556434, -0.2040259, 1.0572252],
];

const BRADFORD: readonly [number, number, number][] = [
  [0.8951, 0.2664, -0.1614],
  [-0.7502, 1.7135, 0.0367],
  [0.0389, -0.0685, 1.0296],
];

const BRADFORD_INV: readonly [number, number, number][] = [
  [0.9869929, -0.1470543, 0.1599627],
  [0.4323053, 0.5183603, 0.0492912],
  [-0.0085287, 0.0400428, 0.9684867],
];

function mat3MulVec(
  m: readonly [number, number, number][],
  v: readonly [number, number, number],
): [number, number, number] {
  return [
    m[0]![0] * v[0] + m[0]![1] * v[1] + m[0]![2] * v[2],
    m[1]![0] * v[0] + m[1]![1] * v[1] + m[1]![2] * v[2],
    m[2]![0] * v[0] + m[2]![1] * v[1] + m[2]![2] * v[2],
  ];
}

function mat3Mul(
  a: readonly [number, number, number][],
  b: readonly [number, number, number][],
): [number, number, number][] {
  const out: [number, number, number][] = [
    [0, 0, 0],
    [0, 0, 0],
    [0, 0, 0],
  ];
  for (let r = 0; r < 3; r += 1) {
    for (let c = 0; c < 3; c += 1) {
      out[r]![c] =
        a[r]![0] * b[0]![c]! + a[r]![1] * b[1]![c]! + a[r]![2] * b[2]![c]!;
    }
  }
  return out;
}

function kelvinToXy(tempK: number, tintDuv = 0): [number, number] {
  const t = Math.max(2000, Math.min(15000, tempK));
  let x: number;
  if (t <= 4000) {
    x = -0.2661239e9 / (t * t * t) - 0.2343589e6 / (t * t) + 0.8776956e3 / t + 0.17991;
  } else {
    x = -3.0258469e9 / (t * t * t) + 2.1070379e6 / (t * t) + 0.2226347e3 / t + 0.24039;
  }

  let y: number;
  if (t <= 2222) {
    y = -1.1063814 * x * x * x - 1.3481102 * x * x + 2.18555832 * x - 0.20219683;
  } else if (t <= 4000) {
    y = -0.9549476 * x * x * x - 1.37418593 * x * x + 2.09137015 * x - 0.16748867;
  } else {
    y = 3.081758 * x * x * x - 5.8733867 * x * x + 3.75112997 * x - 0.37001483;
  }

  y = Math.max(0.05, Math.min(0.85, y + tintDuv));
  return [x, y];
}

function xyToXyz(x: number, y: number): [number, number, number] {
  return [x / y, 1.0, (1.0 - x - y) / y];
}

/**
 * Compute column-major Float32Array(9) Bradford LMS chromatic-adaptation matrix
 * for WebGL2 `gl.uniformMatrix3fv(loc, false, mat)`.
 */
export function computeBradfordWbMatrixColMajor(
  tempShift = 0,
  tint = 0,
  temperatureK: number | null = null,
  refKelvin = 5500,
): Float32Array {
  const warmNorm = tempShift / 100;
  let srcK = refKelvin;
  if (Math.abs(warmNorm) > 1e-4) {
    const refMired = 1_000_000 / refKelvin;
    const srcMired = Math.max(85, Math.min(420, refMired - warmNorm * 105));
    srcK = 1_000_000 / srcMired;
  } else if (temperatureK !== null && Number.isFinite(temperatureK)) {
    srcK = Math.max(2000, Math.min(12000, temperatureK));
  }

  const tintNorm = tint / 100;
  if (Math.abs(srcK - refKelvin) < 1 && Math.abs(tintNorm) < 1e-4) {
    return new Float32Array([1, 0, 0, 0, 1, 0, 0, 0, 1]);
  }

  const [sx, sy] = kelvinToXy(srcK, tintNorm * 0.045);
  const [dx, dy] = kelvinToXy(refKelvin, 0);
  const lmsSrc = mat3MulVec(BRADFORD, xyToXyz(sx, sy));
  const lmsDst = mat3MulVec(BRADFORD, xyToXyz(dx, dy));

  const scale: [number, number, number] = [
    Math.max(0.25, Math.min(4, lmsDst[0] / Math.max(lmsSrc[0], 1e-6))),
    Math.max(0.25, Math.min(4, lmsDst[1] / Math.max(lmsSrc[1], 1e-6))),
    Math.max(0.25, Math.min(4, lmsDst[2] / Math.max(lmsSrc[2], 1e-6))),
  ];

  const diag: [number, number, number][] = [
    [scale[0], 0, 0],
    [0, scale[1], 0],
    [0, 0, scale[2]],
  ];

  const adaptXyz = mat3Mul(mat3Mul(BRADFORD_INV, diag), BRADFORD);
  const matRgb = mat3Mul(mat3Mul(XYZ_TO_SRGB, adaptXyz), SRGB_TO_XYZ);

  // Column-major order for WebGL2 uniformMatrix3fv(..., transpose=false)
  return new Float32Array([
    matRgb[0]![0],
    matRgb[1]![0],
    matRgb[2]![0],
    matRgb[0]![1],
    matRgb[1]![1],
    matRgb[2]![1],
    matRgb[0]![2],
    matRgb[1]![2],
    matRgb[2]![2],
  ]);
}

// ============================================================================
// CSS Filter Fallback Style (for non-WebGL2 browsers & jsdom tests)
// ============================================================================

/**
 * Exact uniform zoom scale required to inscribe the largest same-aspect-ratio rectangle inside
 * an image rotated by `straightenDeg`, eliminating all diagonal black wedges on all four edges.
 * Matches backend `_largest_rotated_inscribed_rect` (`cos(θ) + max(r, 1/r) * sin(θ)`).
 */
export function computeStraightenInscribedScale(
  straightenDeg: number,
  aspectRatio: number = 1.5,
): number {
  const theta = (Math.abs(straightenDeg) * Math.PI) / 180;
  if (!Number.isFinite(theta) || theta < 1e-5) return 1;
  const safeAspect =
    Number.isFinite(aspectRatio) && aspectRatio > 0 ? aspectRatio : 1.5;
  const r = Math.max(safeAspect, 1 / safeAspect);
  // 0.25% safety margin prevents 1-subpixel dark corner seams under CSS/GPU compositing
  return (Math.cos(theta) + r * Math.sin(theta)) * 1.0025;
}

/**
 * Build CSS transform string matching backend `_apply_geometry` order:
 * 1) rotation_90 -> 2) flip_h/flip_v -> 3) straighten_deg -> 4) inscribed auto-crop zoom.
 * (CSS applies transforms right-to-left.)
 */
export function buildGeometryTransform(
  recipe: Pick<ParametricRecipe, 'rotation_90' | 'straighten_deg' | 'flip_h' | 'flip_v'>,
  aspectRatio: number = 1.5,
): { transform: string | undefined; inscribedScale: number } {
  const inscribedScale = computeStraightenInscribedScale(recipe.straighten_deg, aspectRatio);
  const parts: string[] = [];
  if (inscribedScale > 1.0001) {
    parts.push(`scale(${inscribedScale.toFixed(5)})`);
  }
  if (Math.abs(recipe.straighten_deg) > 1e-4) {
    parts.push(`rotate(${recipe.straighten_deg}deg)`);
  }
  if (recipe.flip_h || recipe.flip_v) {
    parts.push(`scale(${recipe.flip_h ? -1 : 1}, ${recipe.flip_v ? -1 : 1})`);
  }
  if (recipe.rotation_90 !== 0) {
    parts.push(`rotate(${recipe.rotation_90}deg)`);
  }
  return {
    transform: parts.length > 0 ? parts.join(' ') : undefined,
    inscribedScale,
  };
}

export function buildParametricPreviewStyle(
  recipe: ParametricRecipe,
  selectedLut?: LutInfoOut | null,
  aspectRatio: number = 1.5,
): React.CSSProperties {
  let brightness = Math.max(
    0.2,
    Math.pow(2, recipe.exposure_ev * 0.45) +
      recipe.highlights * 0.0015 +
      recipe.shadows * 0.002 +
      recipe.whites * 0.0015 +
      recipe.blacks * 0.0015 +
      (recipe.smart_lighting ?? 0) * 0.0012,
  );
  let contrast = Math.max(
    0.2,
    1 +
      (recipe.contrast + (recipe.dehaze ?? 0) * 0.25 + (recipe.clearview_plus ?? 0) * 0.28) / 100,
  );
  let saturate = Math.max(
    0,
    1 + (recipe.saturation + recipe.vibrance * 0.6 + (recipe.clearview_plus ?? 0) * 0.12) / 100,
  );
  let hueDeg = recipe.tint * 0.25 + recipe.temp_shift * 0.12;
  let sepia = recipe.temp_shift > 0 ? Math.min(0.35, recipe.temp_shift / 250) : 0;
  let grayscale = 0;

  if (recipe.lut_id) {
    const strength = Math.max(0, Math.min(1, recipe.lut_strength ?? 1));
    const lutKey = `${recipe.lut_id} ${selectedLut?.name ?? ''} ${selectedLut?.category ?? ''}`.toLowerCase();
    if (lutKey.includes('tri') || lutKey.includes('bw') || lutKey.includes('b&w') || lutKey.includes('mono')) {
      grayscale = strength;
      contrast *= 1 + 0.18 * strength;
    } else if (lutKey.includes('gold')) {
      sepia = Math.min(0.45, sepia + 0.22 * strength);
      saturate *= 1 + 0.1 * strength;
      brightness *= 1 + 0.05 * strength;
    } else if (lutKey.includes('portra') || lutKey.includes('warm')) {
      sepia = Math.min(0.45, sepia + 0.16 * strength);
      saturate *= 1 + 0.08 * strength;
      brightness *= 1 + 0.04 * strength;
    } else if (lutKey.includes('nord')) {
      hueDeg -= 6 * strength;
      saturate *= Math.max(0.4, 1 - 0.12 * strength);
      contrast *= 1 + 0.08 * strength;
    } else if (lutKey.includes('fade')) {
      contrast *= Math.max(0.65, 1 - 0.14 * strength);
      saturate *= Math.max(0.4, 1 - 0.18 * strength);
      brightness *= 1 + 0.06 * strength;
    } else if (lutKey.includes('studio')) {
      contrast *= 1 + 0.06 * strength;
      brightness *= 1 + 0.02 * strength;
    } else if (lutKey.includes('chrome') || lutKey.includes('classic')) {
      saturate *= Math.max(0.2, 1 - 0.1 * strength);
      contrast *= 1 + 0.16 * strength;
    } else if (lutKey.includes('tungsten') || lutKey.includes('night') || lutKey.includes('cine')) {
      hueDeg -= 12 * strength;
      contrast *= 1 + 0.12 * strength;
      saturate *= 1 + 0.06 * strength;
    } else {
      contrast *= 1 + 0.08 * strength;
      saturate *= 1 + 0.08 * strength;
    }
  }

  const { transform } = buildGeometryTransform(recipe, aspectRatio);

  const filterParts = [
    `brightness(${brightness.toFixed(3)})`,
    `contrast(${contrast.toFixed(3)})`,
    `saturate(${saturate.toFixed(3)})`,
    `sepia(${sepia.toFixed(3)})`,
    `hue-rotate(${hueDeg.toFixed(1)}deg)`,
  ];
  if (grayscale > 0) {
    filterParts.push(`grayscale(${grayscale.toFixed(3)})`);
  }

  return {
    filter: filterParts.join(' '),
    transform,
    transition: 'filter 80ms linear, transform 120ms ease-out',
  };
}

// ============================================================================
// SessionStorage Copy/Paste Settings (interoperable with Grid Batch Develop)
// ============================================================================

export function copyRecipeToSession(recipe: ParametricRecipe): void {
  try {
    sessionStorage.setItem(COPIED_RECIPE_STORAGE_KEY, JSON.stringify(recipe));
  } catch {
    // ignore storage quota errors
  }
}

export function readCopiedRecipeFromSession(): ParametricRecipe | null {
  try {
    const raw = sessionStorage.getItem(COPIED_RECIPE_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<ParametricRecipe>;
    if (!parsed || typeof parsed !== 'object') return null;
    return normalizeRecipe(parsed);
  } catch {
    return null;
  }
}

// ============================================================================
// Human-Readable History Step Labels
// ============================================================================

function signed(n: number, decimals = 0): string {
  const formatted = decimals > 0 ? n.toFixed(decimals) : String(Math.round(n));
  return n > 0 ? `+${formatted}` : formatted;
}

export function describeRecipeChange(prev: ParametricRecipe, next: ParametricRecipe): {
  key: string;
  label: string;
} {
  if (prev.exposure_ev !== next.exposure_ev) {
    return { key: 'exposure_ev', label: `Exposure ${signed(next.exposure_ev, 2)} EV` };
  }
  if (prev.contrast !== next.contrast) {
    return { key: 'contrast', label: `Contrast ${signed(next.contrast)}` };
  }
  if (prev.highlights !== next.highlights) {
    return { key: 'highlights', label: `Highlights ${signed(next.highlights)}` };
  }
  if (prev.shadows !== next.shadows) {
    return { key: 'shadows', label: `Shadows ${signed(next.shadows)}` };
  }
  if (prev.whites !== next.whites) {
    return { key: 'whites', label: `Whites ${signed(next.whites)}` };
  }
  if (prev.blacks !== next.blacks) {
    return { key: 'blacks', label: `Blacks ${signed(next.blacks)}` };
  }
  if (prev.temp_shift !== next.temp_shift) {
    return { key: 'temp_shift', label: `Temperature ${signed(next.temp_shift)}` };
  }
  if (prev.tint !== next.tint) {
    return { key: 'tint', label: `Tint ${signed(next.tint)}` };
  }
  if (prev.vibrance !== next.vibrance) {
    return { key: 'vibrance', label: `Vibrance ${signed(next.vibrance)}` };
  }
  if (prev.saturation !== next.saturation) {
    return { key: 'saturation', label: `Saturation ${signed(next.saturation)}` };
  }
  if (prev.straighten_deg !== next.straighten_deg) {
    return { key: 'straighten_deg', label: `Straighten ${signed(next.straighten_deg, 1)}°` };
  }
  if (
    prev.crop_x !== next.crop_x ||
    prev.crop_y !== next.crop_y ||
    prev.crop_w !== next.crop_w ||
    prev.crop_h !== next.crop_h
  ) {
    return { key: 'crop', label: 'Crop Adjusted' };
  }
  if (prev.rotation_90 !== next.rotation_90) {
    return { key: 'rotation_90', label: `Rotate ${next.rotation_90}°` };
  }
  if (prev.flip_h !== next.flip_h || prev.flip_v !== next.flip_v) {
    return { key: 'flip', label: 'Flip Image' };
  }
  if ((prev.dehaze ?? 0) !== (next.dehaze ?? 0)) {
    return { key: 'dehaze', label: `Dehaze ${signed(next.dehaze ?? 0)}` };
  }
  if ((prev.texture ?? 0) !== (next.texture ?? 0)) {
    return { key: 'texture', label: `Texture ${signed(next.texture ?? 0)}` };
  }
  if ((prev.clarity ?? 0) !== (next.clarity ?? 0)) {
    return { key: 'clarity', label: `Clarity ${signed(next.clarity ?? 0)}` };
  }
  if ((prev.sharpen_amount ?? 0) !== (next.sharpen_amount ?? 0)) {
    return { key: 'sharpen_amount', label: `Sharpening ${Math.round(next.sharpen_amount ?? 0)}` };
  }
  if ((prev.sharpen_masking ?? 20) !== (next.sharpen_masking ?? 20)) {
    return { key: 'sharpen_masking', label: `Sharpen Masking ${Math.round(next.sharpen_masking ?? 20)}` };
  }
  if ((prev.defringe ?? 0) !== (next.defringe ?? 0)) {
    return { key: 'defringe', label: `Defringe ${Math.round(next.defringe ?? 0)}` };
  }
  if ((prev.vignette_amount ?? 0) !== (next.vignette_amount ?? 0)) {
    return { key: 'vignette_amount', label: `Vignette ${signed(next.vignette_amount ?? 0)}` };
  }
  if ((prev.grain_amount ?? 0) !== (next.grain_amount ?? 0)) {
    return { key: 'grain_amount', label: `Film Grain ${Math.round(next.grain_amount ?? 0)}` };
  }
  if (prev.lut_id !== next.lut_id) {
    return { key: 'lut_id', label: next.lut_id ? `Look: ${next.lut_id}` : 'Cleared Film Look' };
  }
  if ((prev.lut_strength ?? 1) !== (next.lut_strength ?? 1)) {
    return { key: 'lut_strength', label: `Look Strength ${Math.round((next.lut_strength ?? 1) * 100)}%` };
  }
  if (JSON.stringify(prev.tone_curve) !== JSON.stringify(next.tone_curve)) {
    return { key: 'tone_curve', label: 'Tone Curve' };
  }
  if (JSON.stringify(prev.hsl_adjustments) !== JSON.stringify(next.hsl_adjustments)) {
    return { key: 'hsl', label: 'HSL Color Mixer' };
  }
  if (JSON.stringify(prev.color_grading) !== JSON.stringify(next.color_grading)) {
    return { key: 'color_grading', label: 'Color Grading' };
  }
  if ((prev.spot_heals?.length ?? 0) !== (next.spot_heals?.length ?? 0)) {
    return { key: 'spot_heals', label: `Spot Heal (${next.spot_heals?.length ?? 0})` };
  }
  if (JSON.stringify(prev.masks) !== JSON.stringify(next.masks)) {
    return { key: 'masks', label: 'Local Mask Adjustment' };
  }
  if ((prev.denoise_ai_amount ?? 0) !== (next.denoise_ai_amount ?? 0)) {
    return { key: 'denoise', label: `AI Denoise ${Math.round(next.denoise_ai_amount ?? 0)}%` };
  }
  if ((prev.smart_lighting ?? 0) !== (next.smart_lighting ?? 0)) {
    return { key: 'smart_lighting', label: `Smart Lighting ${Math.round(next.smart_lighting ?? 0)}` };
  }
  if ((prev.clearview_plus ?? 0) !== (next.clearview_plus ?? 0)) {
    return { key: 'clearview_plus', label: `ClearView Plus ${Math.round(next.clearview_plus ?? 0)}` };
  }
  if (Boolean(prev.lens_correction) !== Boolean(next.lens_correction)) {
    return {
      key: 'lens_correction',
      label: next.lens_correction ? 'Enabled Lens Optics' : 'Disabled Lens Optics',
    };
  }
  if ((prev.lens_distortion ?? 100) !== (next.lens_distortion ?? 100)) {
    return {
      key: 'lens_distortion',
      label: `Lens Distortion ${Math.round(next.lens_distortion ?? 100)}%`,
    };
  }
  if ((prev.lens_vignetting ?? 100) !== (next.lens_vignetting ?? 100)) {
    return {
      key: 'lens_vignetting',
      label: `Lens Vignetting ${Math.round(next.lens_vignetting ?? 100)}%`,
    };
  }
  if ((prev.lens_ca ?? true) !== (next.lens_ca ?? true)) {
    return {
      key: 'lens_ca',
      label: next.lens_ca ? 'Enabled Lateral CA Fix' : 'Disabled Lateral CA Fix',
    };
  }
  if ((prev.lens_sharpness ?? 0) !== (next.lens_sharpness ?? 0)) {
    return {
      key: 'lens_sharpness',
      label: `Lens Sharpness ${Math.round(next.lens_sharpness ?? 0)}`,
    };
  }
  return { key: 'edit', label: 'Adjustment' };
}
