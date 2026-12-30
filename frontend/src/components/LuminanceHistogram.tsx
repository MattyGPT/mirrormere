import { useEffect, useMemo, useState } from 'react';
import type { ParametricRecipe } from '../api/types';

const BIN_COUNT = 64;
const SAMPLE_SIDE = 128;

export interface LuminanceHistogramProps {
  imageUrl: string | null;
  recipe: ParametricRecipe;
  className?: string;
}

/**
 * Compute a 64-bin square-root-scaled luminance histogram (0..1) and median bin index
 * from an array of 0..255 sRGB luminance values transformed by the active parametric recipe.
 */
export function computeRecipeLuminanceBins(
  rawLuma: Uint8Array,
  recipe: ParametricRecipe,
): { bins: number[]; medianBin: number; clippedLowPct: number; clippedHighPct: number } {
  const counts = new Float64Array(BIN_COUNT);
  const expGain = Math.max(0.0625, Math.min(16, Math.pow(2, recipe.exposure_ev ?? 0)));
  const cRaw = Math.max(-1, Math.min(1, (recipe.contrast ?? 0) / 100));
  const cFactor = cRaw * (cRaw > 0 ? 0.48 : 0.88);
  const hiScale = ((recipe.highlights ?? 0) / 100) * 0.28;
  const shScale = ((recipe.shadows ?? 0) / 100) * 0.28;
  const blackPt = -((recipe.blacks ?? 0) / 100) * 0.12;
  const whitePt = 1 - ((recipe.whites ?? 0) / 100) * 0.12;
  const span = Math.max(0.15, whitePt - blackPt);

  let lowClip = 0;
  let highClip = 0;
  const n = rawLuma.length;

  for (let i = 0; i < n; i += 1) {
    let x = rawLuma[i]! / 255;

    // 1. Exposure with smooth highlight rolloff above 0.62
    if (Math.abs(expGain - 1) > 1e-4) {
      x *= expGain;
      if (expGain > 1 && x > 0.62) {
        const excess = x - 0.62;
        const u = excess / Math.max(expGain - 0.62, 1e-5);
        x = 0.62 + excess / (1 + ((expGain - 1) * u) / 0.38);
      }
      if (x < 0) x = 0;
      else if (x > 1) x = 1;
    }

    // 2. Highlights & Shadows
    if (Math.abs(hiScale) > 1e-4) {
      const t = Math.max(0, Math.min(1, (x - 0.45) / 0.55));
      const hiMask = t * t * (3 - 2 * t);
      const delta = hiScale * hiMask;
      x = Math.max(0, Math.min(1, x + delta * (1 - 0.35 * x)));
    }
    if (Math.abs(shScale) > 1e-4) {
      const t = Math.max(0, Math.min(1, x / 0.55));
      const shMask = 1 - t * t * (3 - 2 * t);
      const delta = shScale * shMask;
      x = Math.max(0, Math.min(1, x + delta * (1 - 0.75 * x)));
    }

    // 3. Whites / Blacks
    if (Math.abs(blackPt) > 1e-4 || Math.abs(span - 1) > 1e-4) {
      x = Math.max(0, Math.min(1, (x - blackPt) / span));
    }

    // 4. Midtone-anchored cubic contrast
    if (Math.abs(cFactor) > 1e-4) {
      x = Math.max(0, Math.min(1, x + cFactor * 4 * x * (1 - x) * (x - 0.5)));
    }

    if (x < 0.015) lowClip += 1;
    else if (x > 0.985) highClip += 1;

    const bin = Math.min(BIN_COUNT - 1, Math.max(0, Math.floor(x * BIN_COUNT)));
    counts[bin] = (counts[bin] ?? 0) + 1;
  }

  let peak = 1;
  for (let b = 0; b < BIN_COUNT; b += 1) {
    if (counts[b]! > peak) peak = counts[b]!;
  }

  const bins: number[] = new Array<number>(BIN_COUNT);
  let totalWeight = 0;
  for (let b = 0; b < BIN_COUNT; b += 1) {
    const val = Math.sqrt(counts[b]! / peak);
    bins[b] = val;
    totalWeight += counts[b]!;
  }

  let running = 0;
  let medianBin = Math.floor(BIN_COUNT / 2);
  for (let b = 0; b < BIN_COUNT; b += 1) {
    running += counts[b]!;
    if (running >= totalWeight * 0.5) {
      medianBin = b;
      break;
    }
  }

  return {
    bins,
    medianBin,
    clippedLowPct: n > 0 ? Math.round((lowClip / n) * 100) : 0,
    clippedHighPct: n > 0 ? Math.round((highClip / n) * 100) : 0,
  };
}

/**
 * Compact 64-bin square-root-scaled luminance histogram with accented median bar.
 */
export function LuminanceHistogram({ imageUrl, recipe, className = '' }: LuminanceHistogramProps) {
  const [rawLuma, setRawLuma] = useState<Uint8Array | null>(null);

  useEffect(() => {
    if (!imageUrl || typeof document === 'undefined' || typeof Image === 'undefined') {
      setRawLuma(null);
      return;
    }
    let cancelled = false;
    const img = new Image();
    img.crossOrigin = 'anonymous';
    img.onload = () => {
      if (cancelled) return;
      try {
        const canvas = document.createElement('canvas');
        canvas.width = SAMPLE_SIDE;
        canvas.height = SAMPLE_SIDE;
        const ctx = canvas.getContext('2d', { willReadFrequently: true });
        if (!ctx) return;
        ctx.drawImage(img, 0, 0, SAMPLE_SIDE, SAMPLE_SIDE);
        const { data } = ctx.getImageData(0, 0, SAMPLE_SIDE, SAMPLE_SIDE);
        const luma = new Uint8Array(SAMPLE_SIDE * SAMPLE_SIDE);
        for (let i = 0, p = 0; i < data.length; i += 4, p += 1) {
          luma[p] = Math.round(0.2126 * data[i]! + 0.7152 * data[i + 1]! + 0.0722 * data[i + 2]!);
        }
        if (!cancelled) setRawLuma(luma);
      } catch {
        if (!cancelled) setRawLuma(null);
      }
    };
    img.onerror = () => {
      if (!cancelled) setRawLuma(null);
    };
    img.src = imageUrl;
    return () => {
      cancelled = true;
    };
  }, [imageUrl]);

  const computed = useMemo(() => {
    if (!rawLuma) return null;
    return computeRecipeLuminanceBins(rawLuma, recipe);
  }, [rawLuma, recipe]);

  return (
    <div
      data-testid="loupe-luminance-histogram"
      className={`p-2 border border-[var(--mm-border)] bg-[var(--mm-bg)]/90 mm-radius space-y-1 ${className}`}
    >
      <div className="flex items-center justify-between text-[10px] font-mono-tabular text-[var(--mm-fg-muted)]">
        <span className="uppercase tracking-wider font-semibold">Luminance</span>
        {computed ? (
          <div className="flex items-center gap-2">
            <span
              title="Clipped shadows (<1.5%)"
              className={computed.clippedLowPct >= 8 ? 'text-[var(--mm-warning)]' : ''}
            >
              S {computed.clippedLowPct}%
            </span>
            <span
              title="Clipped highlights (>98.5%)"
              className={computed.clippedHighPct >= 8 ? 'text-[var(--mm-warning)]' : ''}
            >
              H {computed.clippedHighPct}%
            </span>
          </div>
        ) : (
          <span>64-bin</span>
        )}
      </div>

      <svg
        viewBox={`0 0 ${BIN_COUNT * 3} 40`}
        preserveAspectRatio="none"
        role="img"
        aria-label="Luminance Histogram"
        className="w-full h-11 block"
      >
        {(computed?.bins ?? Array.from({ length: BIN_COUNT }, () => 0.08)).map((val, i) => {
          const h = Math.max(2, val * 38);
          const isMedian = computed !== null && i === computed.medianBin;
          return (
            <rect
              key={i}
              x={i * 3 + 0.4}
              y={40 - h}
              width={2}
              height={h}
              rx={0.8}
              fill={isMedian ? 'var(--mm-accent)' : 'currentColor'}
              opacity={isMedian ? 0.95 : computed ? 0.36 : 0.14}
            />
          );
        })}
      </svg>
    </div>
  );
}
