import { useEffect, useMemo, useRef, useState } from 'react';
import { Activity, AlertTriangle, ChevronDown, ChevronRight } from 'lucide-react';
import type { ParametricRecipe } from '../api/types';
import type { SampledPreviewPixels } from './WebGLDarkroomCanvas';
import { canProbeCanvasContext } from './webglShader';

const HIST_BINS = 256;
const SAMPLE_SIDE = 96;

export interface RgbHistogram256 {
  r: number[];
  g: number[];
  b: number[];
  luma: number[];
  clippedLowPct: number;
  clippedHighPct: number;
  hasLowClip: boolean;
  hasHighClip: boolean;
}

export interface VectorscopeSample {
  /** Normalized Cb in [-0.5, 0.5] */
  cb: number;
  /** Normalized Cr in [-0.5, 0.5] */
  cr: number;
  r: number;
  g: number;
  b: number;
}

// Broadcast 75% saturation targets in BT.709 / Rec.601 Cb-Cr plane
export const VECTORSCOPE_TARGETS: ReadonlyArray<{
  label: string;
  cb: number;
  cr: number;
  color: string;
}> = [
  { label: 'R', cb: -0.1265, cr: 0.375, color: '#f87171' },
  { label: 'Mg', cb: 0.2485, cr: 0.314, color: '#e879f9' },
  { label: 'B', cb: 0.375, cr: -0.061, color: '#60a5fa' },
  { label: 'Cy', cb: 0.1265, cr: -0.375, color: '#22d3ee' },
  { label: 'G', cb: -0.2485, cr: -0.314, color: '#4ade80' },
  { label: 'Yl', cb: -0.375, cr: 0.061, color: '#facc15' },
];

/**
 * Compute 256-bin square-root-scaled RGB + Luminance histograms directly from RGBA pixel data.
 */
export function computeRgbHistogram256(
  rgba: Uint8ClampedArray | Uint8Array,
): RgbHistogram256 {
  const rCounts = new Float64Array(HIST_BINS);
  const gCounts = new Float64Array(HIST_BINS);
  const bCounts = new Float64Array(HIST_BINS);
  const lCounts = new Float64Array(HIST_BINS);

  const pixelCount = Math.floor(rgba.length / 4);
  let lowClip = 0;
  let highClip = 0;

  for (let i = 0; i < pixelCount * 4; i += 4) {
    const r = rgba[i] ?? 0;
    const g = rgba[i + 1] ?? 0;
    const b = rgba[i + 2] ?? 0;
    const l = Math.min(255, Math.max(0, Math.round(0.2126 * r + 0.7152 * g + 0.0722 * b)));

    rCounts[r] = (rCounts[r] ?? 0) + 1;
    gCounts[g] = (gCounts[g] ?? 0) + 1;
    bCounts[b] = (bCounts[b] ?? 0) + 1;
    lCounts[l] = (lCounts[l] ?? 0) + 1;

    if (r <= 2 && g <= 2 && b <= 2) lowClip += 1;
    if (r >= 253 || g >= 253 || b >= 253) highClip += 1;
  }

  // Exclude absolute endpoints [0, 255] from peak normalization so clipped borders don't crush midtones
  let peak = 1;
  for (let bin = 2; bin < HIST_BINS - 2; bin += 1) {
    peak = Math.max(peak, rCounts[bin]!, gCounts[bin]!, bCounts[bin]!, lCounts[bin]!);
  }
  if (peak <= 1) {
    for (let bin = 0; bin < HIST_BINS; bin += 1) {
      peak = Math.max(peak, rCounts[bin]!, gCounts[bin]!, bCounts[bin]!, lCounts[bin]!);
    }
  }

  const norm = (arr: Float64Array): number[] => {
    const out = new Array<number>(HIST_BINS);
    for (let i = 0; i < HIST_BINS; i += 1) {
      out[i] = Math.min(1, Math.sqrt((arr[i] ?? 0) / peak));
    }
    return out;
  };

  const clippedLowPct = pixelCount > 0 ? Math.round((lowClip / pixelCount) * 1000) / 10 : 0;
  const clippedHighPct = pixelCount > 0 ? Math.round((highClip / pixelCount) * 1000) / 10 : 0;

  return {
    r: norm(rCounts),
    g: norm(gCounts),
    b: norm(bCounts),
    luma: norm(lCounts),
    clippedLowPct,
    clippedHighPct,
    hasLowClip: clippedLowPct >= 0.5,
    hasHighClip: clippedHighPct >= 0.5,
  };
}

/**
 * Extract Cb/Cr chroma coordinates for vectorscope scatter plotting.
 */
export function computeVectorscopePoints(
  rgba: Uint8ClampedArray | Uint8Array,
  maxSamples = 2500,
): VectorscopeSample[] {
  const pixelCount = Math.floor(rgba.length / 4);
  if (pixelCount === 0) return [];
  const stride = Math.max(1, Math.floor(pixelCount / maxSamples));
  const points: VectorscopeSample[] = [];
  for (let p = 0; p < pixelCount; p += stride) {
    const idx = p * 4;
    const r = (rgba[idx] ?? 0) / 255;
    const g = (rgba[idx + 1] ?? 0) / 255;
    const b = (rgba[idx + 2] ?? 0) / 255;
    const cb = -0.168736 * r - 0.331264 * g + 0.5 * b;
    const cr = 0.5 * r - 0.418688 * g - 0.081312 * b;
    points.push({ cb, cr, r: rgba[idx] ?? 0, g: rgba[idx + 1] ?? 0, b: rgba[idx + 2] ?? 0 });
  }
  return points;
}

/**
 * Approximate recipe tone/color response on raw RGB bytes when WebGL2 readback isn't available.
 */
function transformRgbaForRecipeFallback(
  raw: Uint8ClampedArray,
  recipe: ParametricRecipe,
): Uint8ClampedArray {
  const out = new Uint8ClampedArray(raw.length);
  const expGain = Math.max(0.0625, Math.min(16, Math.pow(2, recipe.exposure_ev ?? 0)));
  const cRaw = Math.max(-1, Math.min(1, (recipe.contrast ?? 0) / 100));
  const cFactor = cRaw * (cRaw > 0 ? 0.48 : 0.88);
  const hiScale = ((recipe.highlights ?? 0) / 100) * 0.25;
  const shScale = ((recipe.shadows ?? 0) / 100) * 0.25;
  const blackPt = -((recipe.blacks ?? 0) / 100) * 0.12;
  const whitePt = 1 - ((recipe.whites ?? 0) / 100) * 0.12;
  const span = Math.max(0.15, whitePt - blackPt);
  const warm = ((recipe.temp_shift ?? 0) / 100) * 0.15;
  const tint = ((recipe.tint ?? 0) / 100) * 0.12;
  const satScale = Math.max(0, 1 + ((recipe.saturation ?? 0) + (recipe.vibrance ?? 0) * 0.5) / 100);

  const applyTone = (v: number): number => {
    let x = v * expGain;
    if (expGain > 1 && x > 0.62) {
      const ex = x - 0.62;
      x = 0.62 + ex / (1 + ex / 0.38);
    }
    x = Math.max(0, Math.min(1, x));
    if (Math.abs(hiScale) > 1e-4) {
      const t = Math.max(0, Math.min(1, (x - 0.45) / 0.55));
      x = Math.max(0, Math.min(1, x + hiScale * t * t * (3 - 2 * t)));
    }
    if (Math.abs(shScale) > 1e-4) {
      const t = Math.max(0, Math.min(1, x / 0.55));
      x = Math.max(0, Math.min(1, x + shScale * (1 - t * t * (3 - 2 * t))));
    }
    if (Math.abs(blackPt) > 1e-4 || Math.abs(span - 1) > 1e-4) {
      x = Math.max(0, Math.min(1, (x - blackPt) / span));
    }
    if (Math.abs(cFactor) > 1e-4) {
      x = Math.max(0, Math.min(1, x + cFactor * 4 * x * (1 - x) * (x - 0.5)));
    }
    return x;
  };

  for (let i = 0; i < raw.length; i += 4) {
    let r = applyTone((raw[i] ?? 0) / 255) * (1 + warm) * (1 + tint * 0.5);
    let g = applyTone((raw[i + 1] ?? 0) / 255) * (1 - tint * 0.5);
    let b = applyTone((raw[i + 2] ?? 0) / 255) * (1 - warm) * (1 + tint * 0.5);
    const l = 0.2126 * r + 0.7152 * g + 0.0722 * b;
    r = Math.max(0, Math.min(1, l + (r - l) * satScale));
    g = Math.max(0, Math.min(1, l + (g - l) * satScale));
    b = Math.max(0, Math.min(1, l + (b - l) * satScale));
    out[i] = Math.round(r * 255);
    out[i + 1] = Math.round(g * 255);
    out[i + 2] = Math.round(b * 255);
    out[i + 3] = 255;
  }
  return out;
}

function buildAreaPath(bins: number[], height = 56): string {
  if (bins.length === 0) return '';
  const parts: string[] = [`M 0 ${height}`];
  for (let i = 0; i < bins.length; i += 1) {
    const y = height - Math.max(0.5, (bins[i] ?? 0) * (height - 2));
    parts.push(`L ${i} ${y.toFixed(1)}`);
  }
  parts.push(`L ${bins.length - 1} ${height} Z`);
  return parts.join(' ');
}

export interface HistogramAndScopesProps {
  imageUrl: string | null;
  recipe: ParametricRecipe;
  sampledPixels?: SampledPreviewPixels | null;
  showClipping: boolean;
  onToggleClipping: () => void;
  className?: string;
}

export function HistogramAndScopes({
  imageUrl,
  recipe,
  sampledPixels = null,
  showClipping,
  onToggleClipping,
  className = '',
}: HistogramAndScopesProps) {
  const [fallbackRawRgba, setFallbackRawRgba] = useState<Uint8ClampedArray | null>(null);
  const [vectorscopeOpen, setVectorscopeOpen] = useState(false);
  const vectorCanvasRef = useRef<HTMLCanvasElement | null>(null);

  // Fallback image sampling when WebGL2 readback is not available (e.g. non-WebGL browser)
  useEffect(() => {
    if (sampledPixels || !imageUrl || typeof document === 'undefined' || typeof Image === 'undefined') {
      return;
    }
    let cancelled = false;
    const img = new Image();
    img.crossOrigin = 'anonymous';
    img.onload = () => {
      if (cancelled) return;
      try {
        const c = document.createElement('canvas');
        if (!canProbeCanvasContext(c)) return;
        c.width = SAMPLE_SIDE;
        c.height = SAMPLE_SIDE;
        const ctx = c.getContext('2d', { willReadFrequently: true });
        if (!ctx) return;
        ctx.drawImage(img, 0, 0, SAMPLE_SIDE, SAMPLE_SIDE);
        const data = ctx.getImageData(0, 0, SAMPLE_SIDE, SAMPLE_SIDE).data;
        if (!cancelled) setFallbackRawRgba(data);
      } catch {
        if (!cancelled) setFallbackRawRgba(null);
      }
    };
    img.onerror = () => {
      if (!cancelled) setFallbackRawRgba(null);
    };
    img.src = imageUrl;
    return () => {
      cancelled = true;
    };
  }, [imageUrl, sampledPixels]);

  const activeRgba = useMemo(() => {
    if (sampledPixels && sampledPixels.rgba.length >= 4) {
      return sampledPixels.rgba;
    }
    if (fallbackRawRgba) {
      return transformRgbaForRecipeFallback(fallbackRawRgba, recipe);
    }
    return null;
  }, [sampledPixels, fallbackRawRgba, recipe]);

  const histogram = useMemo(() => {
    if (!activeRgba) return null;
    return computeRgbHistogram256(activeRgba);
  }, [activeRgba]);

  const vectorPoints = useMemo(() => {
    if (!vectorscopeOpen || !activeRgba) return [];
    return computeVectorscopePoints(activeRgba, 2400);
  }, [vectorscopeOpen, activeRgba]);

  // Draw Vectorscope Cb/Cr scatter canvas with R/Mg/B/Cy/G/Yl targets and skin-tone I-line
  useEffect(() => {
    if (!vectorscopeOpen) return;
    const canvas = vectorCanvasRef.current;
    if (!canvas || !canProbeCanvasContext(canvas)) return;
    let ctx: CanvasRenderingContext2D | null = null;
    try {
      ctx = canvas.getContext('2d');
    } catch {
      return;
    }
    if (!ctx) return;

    const size = canvas.width;
    const cx = size / 2;
    const cy = size / 2;
    const radius = size * 0.44;

    ctx.clearRect(0, 0, size, size);
    ctx.fillStyle = '#0b0d14';
    ctx.beginPath();
    ctx.arc(cx, cy, radius + 4, 0, Math.PI * 2);
    ctx.fill();

    // Outer & inner graticule rings
    ctx.strokeStyle = 'rgba(255,255,255,0.14)';
    ctx.lineWidth = 1;
    for (const frac of [0.25, 0.5, 0.75, 1.0]) {
      ctx.beginPath();
      ctx.arc(cx, cy, radius * frac, 0, Math.PI * 2);
      ctx.stroke();
    }

    // Crosshairs
    ctx.beginPath();
    ctx.moveTo(cx - radius, cy);
    ctx.lineTo(cx + radius, cy);
    ctx.moveTo(cx, cy - radius);
    ctx.lineTo(cx, cy + radius);
    ctx.stroke();

    // Skin-tone I-line (~123° in standard Cb/Cr vectorscope coordinates)
    const skinRad = (123 * Math.PI) / 180;
    ctx.strokeStyle = 'rgba(245, 184, 130, 0.65)';
    ctx.setLineDash([3, 3]);
    ctx.beginPath();
    ctx.moveTo(cx, cy);
    ctx.lineTo(cx + Math.cos(skinRad) * radius, cy - Math.sin(skinRad) * radius);
    ctx.stroke();
    ctx.setLineDash([]);

    // R / Mg / B / Cy / G / Yl broadcast targets
    ctx.font = 'bold 9px monospace';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    for (const target of VECTORSCOPE_TARGETS) {
      const tx = cx + target.cb * 2 * radius;
      const ty = cy - target.cr * 2 * radius;
      ctx.strokeStyle = target.color;
      ctx.lineWidth = 1;
      ctx.strokeRect(tx - 4, ty - 4, 8, 8);
      ctx.fillStyle = target.color;
      ctx.fillText(target.label, tx, ty - 9);
    }

    // Chroma scatter cloud
    for (const pt of vectorPoints) {
      const px = cx + pt.cb * 2 * radius;
      const py = cy - pt.cr * 2 * radius;
      ctx.fillStyle = `rgba(${pt.r}, ${pt.g}, ${pt.b}, 0.55)`;
      ctx.fillRect(px, py, 1.6, 1.6);
    }
  }, [vectorscopeOpen, vectorPoints]);

  return (
    <div
      data-testid="loupe-luminance-histogram"
      className={`p-2 border border-[var(--mm-border)] bg-[var(--mm-bg)]/90 mm-radius space-y-1.5 ${className}`}
    >
      {/* Header Row: Shadow Clip Triangle | Title | Highlight Clip Triangle + J Zebra Toggle */}
      <div className="flex items-center justify-between gap-1 text-[10px] font-mono-tabular text-[var(--mm-fg-muted)]">
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            data-testid="clip-indicator-shadows"
            onClick={onToggleClipping}
            title={`Shadow clipping (${histogram?.clippedLowPct ?? 0}%) — Press J to toggle zebras`}
            aria-label="Toggle shadow clipping overlay"
            aria-pressed={showClipping}
            className={`w-4 h-4 flex items-center justify-center rounded border transition-colors ${
              histogram?.hasLowClip
                ? 'border-blue-400/70 bg-blue-500/25 text-blue-300'
                : 'border-[var(--mm-border)] text-[var(--mm-fg-muted)]/60 hover:text-[var(--mm-fg)]'
            }`}
          >
            <span className="text-[9px] leading-none">▲</span>
          </button>
          <span className="uppercase tracking-wider font-semibold text-[var(--mm-fg)]">
            RGB Histogram
          </span>
        </div>

        <div className="flex items-center gap-1.5">
          {histogram && (
            <span className="text-[9px] text-[var(--mm-fg-muted)]">
              S {histogram.clippedLowPct}% · H {histogram.clippedHighPct}%
            </span>
          )}
          <button
            type="button"
            data-testid="toggle-clipping-zebras"
            aria-pressed={showClipping}
            onClick={onToggleClipping}
            title="Toggle Highlight & Shadow Clipping Zebras (J)"
            className={`inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded border text-[9px] transition-colors ${
              showClipping
                ? 'border-[var(--mm-warning)] bg-[var(--mm-warning)]/20 text-[var(--mm-warning)] font-semibold'
                : 'border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
            }`}
          >
            <AlertTriangle className="w-2.5 h-2.5" />
            <span>J</span>
          </button>
          <button
            type="button"
            data-testid="clip-indicator-highlights"
            onClick={onToggleClipping}
            title={`Highlight clipping (${histogram?.clippedHighPct ?? 0}%) — Press J to toggle zebras`}
            aria-label="Toggle highlight clipping overlay"
            aria-pressed={showClipping}
            className={`w-4 h-4 flex items-center justify-center rounded border transition-colors ${
              histogram?.hasHighClip
                ? 'border-red-400/70 bg-red-500/25 text-red-300'
                : 'border-[var(--mm-border)] text-[var(--mm-fg-muted)]/60 hover:text-[var(--mm-fg)]'
            }`}
          >
            <span className="text-[9px] leading-none">▲</span>
          </button>
        </div>
      </div>

      {/* 256-bin RGB + Luminance SVG Histogram */}
      <div className="relative h-14 w-full bg-[#090b10] rounded border border-white/5 overflow-hidden">
        <svg
          viewBox="0 0 255 56"
          preserveAspectRatio="none"
          role="img"
          aria-label="256-bin RGB and Luminance Histogram"
          className="w-full h-full block"
        >
          {/* Subtle Exposure Zone Guides */}
          <line x1="64" y1="0" x2="64" y2="56" stroke="rgba(255,255,255,0.06)" strokeWidth="1" />
          <line x1="128" y1="0" x2="128" y2="56" stroke="rgba(255,255,255,0.08)" strokeWidth="1" />
          <line x1="192" y1="0" x2="192" y2="56" stroke="rgba(255,255,255,0.06)" strokeWidth="1" />

          {histogram ? (
            <>
              <path d={buildAreaPath(histogram.r)} fill="rgba(239, 68, 68, 0.42)" />
              <path d={buildAreaPath(histogram.g)} fill="rgba(34, 197, 94, 0.42)" />
              <path d={buildAreaPath(histogram.b)} fill="rgba(59, 130, 246, 0.48)" />
              <path
                d={buildAreaPath(histogram.luma)}
                fill="rgba(241, 245, 249, 0.25)"
                stroke="rgba(248, 250, 252, 0.65)"
                strokeWidth="0.9"
              />
            </>
          ) : (
            <rect x="0" y="50" width="255" height="6" fill="rgba(255,255,255,0.08)" />
          )}
        </svg>
      </div>

      {/* Collapsible Vectorscope (Cb/Cr Chroma Scatter) */}
      <div className="pt-0.5">
        <button
          type="button"
          data-testid="toggle-vectorscope"
          aria-expanded={vectorscopeOpen}
          onClick={() => setVectorscopeOpen((v) => !v)}
          className="w-full flex items-center justify-between text-[10px] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] py-0.5 transition-colors"
        >
          <span className="inline-flex items-center gap-1 uppercase tracking-wider font-medium">
            <Activity className="w-3 h-3 text-[var(--mm-accent)]" />
            <span>Vectorscope (Cb/Cr)</span>
          </span>
          {vectorscopeOpen ? (
            <ChevronDown className="w-3 h-3" />
          ) : (
            <ChevronRight className="w-3 h-3" />
          )}
        </button>

        {vectorscopeOpen && (
          <div
            data-testid="vectorscope-panel"
            className="mt-1.5 flex flex-col items-center gap-1 p-2 rounded bg-[#090b10] border border-white/10"
          >
            <canvas
              ref={vectorCanvasRef}
              width={164}
              height={164}
              data-testid="vectorscope-canvas"
              aria-label="Vectorscope Cb Cr chroma scatter plot"
              className="w-40 h-40 block"
            />
            <div className="flex items-center justify-between w-full text-[9px] font-mono-tabular text-[var(--mm-fg-muted)] px-1">
              <span>Skin-Tone I-Line</span>
              <span>75% Broadcast Targets</span>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
