import React, { useRef, useState } from 'react';
import { MoveHorizontal } from 'lucide-react';

interface BeforeAfterSliderProps {
  originalSrc: string;
  variantSrc: string;
  alt: string;
  originalLabel?: string;
  variantLabel?: string;
  imageStyle?: React.CSSProperties;
  fittedSize?: { width: number; height: number } | null;
}

export function BeforeAfterSlider({
  originalSrc,
  variantSrc,
  alt,
  originalLabel = 'Original',
  variantLabel = 'Cleaned',
  imageStyle,
  fittedSize = null,
}: BeforeAfterSliderProps) {
  const [position, setPosition] = useState(50);
  const containerRef = useRef<HTMLDivElement | null>(null);
  const draggingRef = useRef(false);

  const updateFromClientX = (clientX: number) => {
    const el = containerRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0) return;
    const pct = ((clientX - rect.left) / rect.width) * 100;
    setPosition(Math.max(0, Math.min(100, Math.round(pct))));
  };

  return (
    <div
      ref={containerRef}
      data-testid="before-after-slider"
      onPointerDown={(e) => {
        draggingRef.current = true;
        updateFromClientX(e.clientX);
      }}
      onPointerMove={(e) => {
        if (draggingRef.current) {
          updateFromClientX(e.clientX);
        }
      }}
      onPointerUp={() => {
        draggingRef.current = false;
      }}
      onPointerCancel={() => {
        draggingRef.current = false;
      }}
      style={
        fittedSize && fittedSize.width > 0 && fittedSize.height > 0
          ? { width: `${fittedSize.width}px`, height: `${fittedSize.height}px` }
          : undefined
      }
      className={
        fittedSize && fittedSize.width > 0 && fittedSize.height > 0
          ? 'relative inline-block select-none touch-none overflow-hidden mm-radius border border-[var(--mm-border)] cursor-ew-resize'
          : 'relative inline-block max-w-full max-h-[calc(100vh-110px)] select-none touch-none overflow-hidden mm-radius border border-[var(--mm-border)] cursor-ew-resize'
      }
    >
      {/* Base Layer: Cleaned / Variant */}
      <img
        src={variantSrc}
        alt={`${alt} (${variantLabel})`}
        draggable={false}
        style={imageStyle}
        className={
          fittedSize && fittedSize.width > 0 && fittedSize.height > 0
            ? 'block w-full h-full object-contain'
            : 'block max-w-full max-h-[calc(100vh-110px)] object-contain'
        }
      />

      {/* Clipped Top Layer: Original (left side up to position%) */}
      <div
        data-testid="before-after-clip"
        style={{ clipPath: `inset(0 ${100 - position}% 0 0)` }}
        className="absolute inset-0 pointer-events-none"
      >
        <img
          src={originalSrc}
          alt={`${alt} (${originalLabel})`}
          draggable={false}
          style={imageStyle}
          className="w-full h-full object-contain"
        />
      </div>

      {/* Vertical Divider Line + Handle */}
      <div
        style={{ left: `${position}%` }}
        className="absolute inset-y-0 w-0.5 bg-[var(--mm-accent)] shadow-[0_0_8px_rgba(0,0,0,0.9)] pointer-events-none"
      >
        <div className="absolute top-1/2 -translate-x-1/2 -translate-y-1/2 w-7 h-7 rounded-full bg-[var(--mm-bg-elevated)] border-2 border-[var(--mm-accent)] text-[var(--mm-accent)] flex items-center justify-center shadow-lg">
          <MoveHorizontal className="w-3.5 h-3.5" />
        </div>
      </div>

      {/* Corner Labels */}
      <span className="absolute top-2.5 left-2.5 px-2 py-0.5 text-[10px] font-mono-tabular uppercase bg-black/75 text-white rounded pointer-events-none">
        {originalLabel}
      </span>
      <span className="absolute top-2.5 right-2.5 px-2 py-0.5 text-[10px] font-mono-tabular uppercase bg-[var(--mm-accent)] text-[#11121a] font-semibold rounded pointer-events-none">
        {variantLabel}
      </span>

      {/* Accessible Range Input Overlay for keyboard & unit tests */}
      <input
        type="range"
        min={0}
        max={100}
        value={position}
        onChange={(e) => setPosition(Number(e.target.value))}
        aria-label="Before and after split position"
        className="absolute bottom-2 left-1/2 -translate-x-1/2 w-40 opacity-85 accent-[var(--mm-accent)] cursor-ew-resize"
        onClick={(e) => e.stopPropagation()}
        onPointerDown={(e) => e.stopPropagation()}
      />
    </div>
  );
}
