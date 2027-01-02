import React, { useRef, useState } from 'react';
import { Compass, Loader2, RotateCcw } from 'lucide-react';
import { studioApi } from '../api/studio';
import type { ParametricRecipe } from '../api/types';

export interface CropAspectOption {
  id: string;
  label: string;
  ratio: number | null;
}

export const CROP_ASPECT_OPTIONS: ReadonlyArray<CropAspectOption> = [
  { id: 'original', label: 'Original', ratio: -1 },
  { id: 'free', label: 'Free', ratio: null },
  { id: '1:1', label: '1:1', ratio: 1 },
  { id: '4:3', label: '4:3', ratio: 4 / 3 },
  { id: '3:2', label: '3:2', ratio: 3 / 2 },
  { id: '16:9', label: '16:9', ratio: 16 / 9 },
  { id: '5:4', label: '5:4', ratio: 5 / 4 },
  { id: '4:5', label: '4:5', ratio: 4 / 5 },
];

type DragHandle = 'move' | 'nw' | 'n' | 'ne' | 'e' | 'se' | 's' | 'sw' | 'w';

const MIN_CROP = 0.08;

export interface CropStraightenOverlayProps {
  assetId: number;
  imageAspectRatio: number;
  recipe: ParametricRecipe;
  interactive: boolean;
  onChangeRecipe: (patch: Partial<ParametricRecipe>, historyLabel?: string) => void;
  onDone?: () => void;
}

function clamp(v: number, lo: number, hi: number): number {
  return Math.max(lo, Math.min(hi, v));
}

export function resolveAspectRatioValue(
  aspectKey: string | null | undefined,
  imageAspectRatio: number,
): number | null {
  if (aspectKey === 'free') return null;
  if (!aspectKey || aspectKey === 'original') {
    return imageAspectRatio > 0 ? imageAspectRatio : 1.5;
  }
  const found = CROP_ASPECT_OPTIONS.find((o) => o.id === aspectKey || o.label === aspectKey);
  if (!found || found.ratio === null) return null;
  return found.ratio < 0 ? (imageAspectRatio > 0 ? imageAspectRatio : 1.5) : found.ratio;
}

export function computeCropBoxForAspect(
  targetRatio: number | null,
  imageAspectRatio: number,
): { crop_x: number; crop_y: number; crop_w: number; crop_h: number } {
  if (targetRatio === null || targetRatio <= 0) {
    return { crop_x: 0, crop_y: 0, crop_w: 1, crop_h: 1 };
  }
  const imgRatio = imageAspectRatio > 0 ? imageAspectRatio : 1.5;
  let w = 1;
  let h = 1;
  if (targetRatio > imgRatio) {
    h = Math.min(1, imgRatio / targetRatio);
  } else {
    w = Math.min(1, targetRatio / imgRatio);
  }
  return {
    crop_w: Number(w.toFixed(4)),
    crop_h: Number(h.toFixed(4)),
    crop_x: Number(((1 - w) / 2).toFixed(4)),
    crop_y: Number(((1 - h) / 2).toFixed(4)),
  };
}

export function CropStraightenOverlay({
  assetId,
  imageAspectRatio,
  recipe,
  interactive,
  onChangeRecipe,
  onDone,
}: CropStraightenOverlayProps) {
  const overlayRef = useRef<HTMLDivElement | null>(null);
  const dragRef = useRef<{
    handle: DragHandle;
    startX: number;
    startY: number;
    initX: number;
    initY: number;
    initW: number;
    initH: number;
  } | null>(null);

  const [autoHorizonBusy, setAutoHorizonBusy] = useState(false);
  const [horizonNote, setHorizonNote] = useState<string | null>(null);
  const [modifierLockActive, setModifierLockActive] = useState(false);

  const activeAspectKey = recipe.aspect_ratio ?? 'original';
  const lockedRatio = resolveAspectRatioValue(activeAspectKey, imageAspectRatio);
  const imgRatio = imageAspectRatio > 0 ? imageAspectRatio : 1.5;

  const isCropped =
    recipe.crop_x > 0.001 ||
    recipe.crop_y > 0.001 ||
    recipe.crop_w < 0.999 ||
    recipe.crop_h < 0.999;

  if (!interactive && !isCropped) {
    return null;
  }

  const startDrag = (handle: DragHandle, e: React.PointerEvent) => {
    if (!interactive) return;
    e.stopPropagation();
    e.preventDefault();
    try {
      (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
    } catch {
      // ignore in jsdom
    }
    dragRef.current = {
      handle,
      startX: e.clientX,
      startY: e.clientY,
      initX: recipe.crop_x,
      initY: recipe.crop_y,
      initW: recipe.crop_w,
      initH: recipe.crop_h,
    };
    setModifierLockActive(handle !== 'move' && (e.ctrlKey || e.altKey || e.shiftKey));
  };

  const handlePointerMove = (e: React.PointerEvent) => {
    const drag = dragRef.current;
    const container = overlayRef.current;
    if (!drag || !container) return;
    const rect = container.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;

    const dx = (e.clientX - drag.startX) / rect.width;
    const dy = (e.clientY - drag.startY) / rect.height;

    let x = drag.initX;
    let y = drag.initY;
    let w = drag.initW;
    let h = drag.initH;

    if (drag.handle === 'move') {
      x = clamp(drag.initX + dx, 0, 1 - drag.initW);
      y = clamp(drag.initY + dy, 0, 1 - drag.initH);
    } else {
      const rightEdge = drag.initX + drag.initW;
      const bottomEdge = drag.initY + drag.initH;
      const midX = drag.initX + drag.initW / 2;
      const midY = drag.initY + drag.initH / 2;

      if (drag.handle.includes('w')) {
        x = clamp(drag.initX + dx, 0, rightEdge - MIN_CROP);
        w = rightEdge - x;
      }
      if (drag.handle.includes('e')) {
        w = clamp(drag.initW + dx, MIN_CROP, 1 - drag.initX);
      }
      if (drag.handle.includes('n')) {
        y = clamp(drag.initY + dy, 0, bottomEdge - MIN_CROP);
        h = bottomEdge - y;
      }
      if (drag.handle.includes('s')) {
        h = clamp(drag.initH + dy, MIN_CROP, 1 - drag.initY);
      }

      // Holding Ctrl, Alt, or Shift while dragging any handle constrains to Original aspect ratio
      const modifierConstrainOriginal = e.ctrlKey || e.altKey || e.shiftKey;
      setModifierLockActive(modifierConstrainOriginal);
      const effectiveLockedRatio = modifierConstrainOriginal ? imgRatio : lockedRatio;

      // Enforce aspect ratio lock: (w * imgRatio) / h == effectiveLockedRatio
      if (effectiveLockedRatio && effectiveLockedRatio > 0) {
        const normRatio = effectiveLockedRatio / imgRatio;
        if (drag.handle === 'n' || drag.handle === 's') {
          const maxH = drag.handle === 'n' ? bottomEdge : 1 - drag.initY;
          const maxHByWidth = 1 / normRatio;
          h = clamp(h, MIN_CROP, Math.min(maxH, maxHByWidth));
          w = clamp(h * normRatio, MIN_CROP, 1);
          h = w / normRatio;
          x = clamp(midX - w / 2, 0, 1 - w);
          if (drag.handle === 'n') {
            y = clamp(bottomEdge - h, 0, 1 - h);
          }
        } else if (drag.handle === 'e' || drag.handle === 'w') {
          const maxW = drag.handle === 'w' ? rightEdge : 1 - drag.initX;
          const maxWByHeight = normRatio;
          w = clamp(w, MIN_CROP, Math.min(maxW, maxWByHeight));
          h = clamp(w / normRatio, MIN_CROP, 1);
          w = h * normRatio;
          y = clamp(midY - h / 2, 0, 1 - h);
          if (drag.handle === 'w') {
            x = clamp(rightEdge - w, 0, 1 - w);
          }
        } else {
          // Corner handle: keep the opposite corner firmly anchored inside [0, 1]
          const maxW = drag.handle.includes('w') ? rightEdge : 1 - drag.initX;
          const maxH = drag.handle.includes('n') ? bottomEdge : 1 - drag.initY;
          w = clamp(w, MIN_CROP, Math.min(maxW, maxH * normRatio));
          h = clamp(w / normRatio, MIN_CROP, maxH);
          w = h * normRatio;
          if (drag.handle.includes('w')) {
            x = clamp(rightEdge - w, 0, 1 - w);
          }
          if (drag.handle.includes('n')) {
            y = clamp(bottomEdge - h, 0, 1 - h);
          }
        }
      }
    }

    onChangeRecipe({
      crop_x: Number(clamp(x, 0, 1 - MIN_CROP).toFixed(4)),
      crop_y: Number(clamp(y, 0, 1 - MIN_CROP).toFixed(4)),
      crop_w: Number(clamp(w, MIN_CROP, 1 - x).toFixed(4)),
      crop_h: Number(clamp(h, MIN_CROP, 1 - y).toFixed(4)),
    });
  };

  const endDrag = () => {
    dragRef.current = null;
    setModifierLockActive(false);
  };

  const handleAutoHorizon = async () => {
    if (autoHorizonBusy) return;
    setAutoHorizonBusy(true);
    setHorizonNote(null);
    try {
      const res = await studioApi.batchAutoHorizon({
        asset_ids: [assetId],
        apply: false,
      });
      const item = res.items?.[0];
      if (item && Number.isFinite(item.angle_deg)) {
        const clamped = Math.max(-45, Math.min(45, Number(item.angle_deg.toFixed(1))));
        onChangeRecipe(
          { straighten_deg: clamped },
          `Auto-Horizon ${clamped >= 0 ? '+' : ''}${clamped.toFixed(1)}°`,
        );
        setHorizonNote(
          `${clamped >= 0 ? '+' : ''}${clamped.toFixed(1)}° (${Math.round((item.confidence ?? 0) * 100)}% conf)`,
        );
      } else {
        setHorizonNote('Horizon level');
      }
    } catch {
      setHorizonNote('Could not detect horizon');
    } finally {
      setAutoHorizonBusy(false);
    }
  };

  const handles: Array<{ id: DragHandle; cls: string; cursor: string }> = [
    { id: 'nw', cls: '-top-1.5 -left-1.5', cursor: 'cursor-nwse-resize' },
    { id: 'n', cls: '-top-1.5 left-1/2 -translate-x-1/2', cursor: 'cursor-ns-resize' },
    { id: 'ne', cls: '-top-1.5 -right-1.5', cursor: 'cursor-nesw-resize' },
    { id: 'e', cls: 'top-1/2 -translate-y-1/2 -right-1.5', cursor: 'cursor-ew-resize' },
    { id: 'se', cls: '-bottom-1.5 -right-1.5', cursor: 'cursor-nwse-resize' },
    { id: 's', cls: '-bottom-1.5 left-1/2 -translate-x-1/2', cursor: 'cursor-ns-resize' },
    { id: 'sw', cls: '-bottom-1.5 -left-1.5', cursor: 'cursor-nesw-resize' },
    { id: 'w', cls: 'top-1/2 -translate-y-1/2 -left-1.5', cursor: 'cursor-ew-resize' },
  ];

  return (
    <div
      ref={overlayRef}
      onPointerMove={handlePointerMove}
      onPointerUp={endDrag}
      onPointerCancel={endDrag}
      className={`absolute inset-0 ${interactive ? 'z-20' : 'pointer-events-none z-10'}`}
    >
      {/* Crop Frame Box */}
      <div
        data-testid="loupe-crop-overlay"
        onPointerDown={(e) => startDrag('move', e)}
        style={{
          left: `${recipe.crop_x * 100}%`,
          top: `${recipe.crop_y * 100}%`,
          width: `${recipe.crop_w * 100}%`,
          height: `${recipe.crop_h * 100}%`,
        }}
        className={`absolute border-2 border-[var(--mm-accent)] shadow-[0_0_0_9999px_rgba(0,0,0,0.48)] ${
          interactive ? 'cursor-move pointer-events-auto' : 'pointer-events-none'
        }`}
      >
        {/* Rule-of-Thirds Overlay Grid */}
        <div className="absolute inset-0 pointer-events-none">
          <div className="absolute top-1/3 inset-x-0 h-px bg-white/35" />
          <div className="absolute top-2/3 inset-x-0 h-px bg-white/35" />
          <div className="absolute left-1/3 inset-y-0 w-px bg-white/35" />
          <div className="absolute left-2/3 inset-y-0 w-px bg-white/35" />
        </div>

        {/* Interactive Corner & Edge Drag Handles */}
        {interactive &&
          handles.map((h) => (
            <button
              key={h.id}
              type="button"
              data-testid={`crop-handle-${h.id}`}
              aria-label={`Resize crop ${h.id}`}
              title="Drag to resize · Hold Ctrl or Alt to constrain to Original ratio"
              onPointerDown={(e) => startDrag(h.id, e)}
              className={`absolute w-3.5 h-3.5 rounded-xs bg-[var(--mm-accent)] border border-[#11121a] shadow ${h.cls} ${h.cursor}`}
            />
          ))}
      </div>

      {/* Floating Straighten Dial & Auto-Horizon HUD when Interactive Crop is Active */}
      {interactive && (
        <div
          data-testid="crop-straighten-hud"
          onPointerDown={(e) => e.stopPropagation()}
          onClick={(e) => e.stopPropagation()}
          className="absolute bottom-3 left-1/2 -translate-x-1/2 z-30 flex flex-wrap items-center justify-center gap-2 px-3 py-1.5 bg-[#0f111a]/92 backdrop-blur-xs border border-[var(--mm-border)] rounded-full shadow-2xl text-[11px]"
        >
          <select
            aria-label="Crop aspect ratio"
            data-testid="crop-hud-aspect-select"
            value={activeAspectKey}
            onChange={(e) => {
              const id = e.target.value;
              const target = resolveAspectRatioValue(id, imageAspectRatio);
              const box = computeCropBoxForAspect(target, imageAspectRatio);
              const optLabel = CROP_ASPECT_OPTIONS.find((o) => o.id === id)?.label ?? id;
              onChangeRecipe(
                {
                  aspect_ratio: id === 'original' ? null : id,
                  ...(id === 'free' ? {} : box),
                },
                `Crop Aspect ${optLabel}`,
              );
            }}
            className="px-2 py-0.5 rounded-full border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg)] text-[11px] focus:border-[var(--mm-accent)] focus:outline-none"
          >
            {CROP_ASPECT_OPTIONS.map((opt) => (
              <option key={opt.id} value={opt.id}>
                {opt.label}
              </option>
            ))}
          </select>
          {modifierLockActive && activeAspectKey !== 'original' && (
            <span
              data-testid="crop-original-lock-badge"
              className="px-1.5 py-0.5 rounded-full bg-[var(--mm-accent)]/20 border border-[var(--mm-accent)]/50 text-[var(--mm-accent)] text-[10px] font-medium"
            >
              Original lock
            </span>
          )}
          <span className="font-mono-tabular text-[var(--mm-fg-muted)]">
            {recipe.straighten_deg.toFixed(1)}°
          </span>
          {Math.abs(recipe.straighten_deg) >= 0.05 && (
            <span
              data-testid="crop-auto-inscribed-badge"
              title="Automatically cropped inward to eliminate black diagonal edges"
              className="px-1.5 py-0.5 rounded-full bg-emerald-500/15 border border-emerald-400/40 text-emerald-300 text-[10px] font-medium"
            >
              Auto-fit
            </span>
          )}
          <input
            type="range"
            min={-45}
            max={45}
            step={0.1}
            value={recipe.straighten_deg}
            aria-label="Straighten dial"
            data-testid="crop-straighten-dial"
            onChange={(e) =>
              onChangeRecipe({ straighten_deg: Number(e.target.value) })
            }
            onDoubleClick={() => onChangeRecipe({ straighten_deg: 0 }, 'Reset Straighten')}
            className="w-28 accent-[var(--mm-accent)]"
          />
          <button
            type="button"
            data-testid="crop-hud-auto-horizon-btn"
            disabled={autoHorizonBusy}
            onClick={() => void handleAutoHorizon()}
            className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/25 disabled:opacity-50"
          >
            {autoHorizonBusy ? (
              <Loader2 className="w-3 h-3 animate-spin" />
            ) : (
              <Compass className="w-3 h-3" />
            )}
            <span>Auto-Horizon</span>
          </button>
          {horizonNote && (
            <span className="text-[10px] font-mono-tabular text-[var(--mm-success)]">
              {horizonNote}
            </span>
          )}
          <button
            type="button"
            data-testid="crop-hud-reset-btn"
            onClick={() =>
              onChangeRecipe(
                {
                  crop_x: 0,
                  crop_y: 0,
                  crop_w: 1,
                  crop_h: 1,
                  aspect_ratio: null,
                  straighten_deg: 0,
                },
                'Reset Crop & Straighten',
              )
            }
            className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full border border-[var(--mm-border)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
          >
            <RotateCcw className="w-3 h-3" />
            <span>Reset</span>
          </button>
          {onDone && (
            <button
              type="button"
              data-testid="crop-hud-done-btn"
              onClick={onDone}
              className="px-2.5 py-0.5 rounded-full bg-[var(--mm-accent)] text-[#11121a] font-semibold"
            >
              Done
            </button>
          )}
        </div>
      )}
    </div>
  );
}
