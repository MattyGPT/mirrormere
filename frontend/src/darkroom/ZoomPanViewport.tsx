import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  Check,
  ChevronLeft,
  ChevronRight,
  Columns2,
  EyeOff,
  Pause,
  Play,
  UserCheck,
  X,
} from 'lucide-react';
import type {
  AssetSummary,
  AssetVariantOut,
  FaceDetectionOut,
  LutInfoOut,
  ParametricRecipe,
  PersonSummaryOut,
  PointClickIn,
} from '../api/types';
import { BeforeAfterSlider } from '../components/BeforeAfterSlider';
import { formatCloudModelName } from '../utils/labels';
import { CropStraightenOverlay } from './CropStraightenOverlay';
import type { SpotHealToolConfig } from './DevelopPanel';
import {
  type SampledPreviewPixels,
  WebGLDarkroomCanvas,
} from './WebGLDarkroomCanvas';

// Session memory: if this browser fails to decode H.264 MP4 (e.g. Linux Vivaldi/Chromium without
// proprietary libffmpeg codecs), remember to go straight to royalty-free VP9/Opus WebM on subsequent videos.
let sessionPreferWebmVideo = false;

export function getSessionPreferWebmVideo(): boolean {
  return sessionPreferWebmVideo;
}

export function setSessionPreferWebmVideo(prefer: boolean): void {
  sessionPreferWebmVideo = prefer;
}

export function appendWebmFormatQuery(url: string): string {
  if (url.includes('format=webm')) return url;
  return url.includes('?') ? `${url}&format=webm` : `${url}?format=webm`;
}

export interface ZoomPanViewportProps {
  asset: AssetSummary;
  isVideo: boolean;
  videoCandidates: string[];
  matchedTimestampSec: number | null;
  videoRef: React.RefObject<HTMLVideoElement | null>;
  liveMotionUrl: string | null;
  liveMotionKind: 'live' | 'motion' | null;
  playingLive: boolean;
  onSetPlayingLive: (playing: boolean) => void;
  imageUrl: string | null;
  displayImageUrl: string | null;
  originalUrl: string | null;
  progressiveUnderlayUrl: string | null;
  activeVariant: AssetVariantOut | null;
  activeCompareMode: 'original' | 'variant' | 'split';
  isViewingRenderedExport: boolean;
  isParametricCompareOriginal: boolean;
  hasParametricChanges: boolean;
  showEditPanel: boolean;
  recipeDraft: ParametricRecipe;
  selectedLut: LutInfoOut | null;
  previewStyle: React.CSSProperties;
  showSharpenMask: boolean;
  showClipping: boolean;
  cropModeActive: boolean;
  pointSelectActive: boolean;
  pointSelectPoints: PointClickIn[];
  spotHealTool: SpotHealToolConfig;
  activeRubyMaskUrl: string | null;
  overlayMaskType: string | null;
  showFacesOverlay: boolean;
  visibleFaces: FaceDetectionOut[];
  activeFace: FaceDetectionOut | null;
  assignNameDraft: string;
  faceActionBusy: boolean;
  peopleList: PersonSummaryOut[];
  hasPrev: boolean;
  hasNext: boolean;
  autoSaveNotice: string | null;
  cleanupPending: boolean;
  zoomLevel: number;
  panOffset: { x: number; y: number };
  onZoomChange: (zoom: number, pan?: { x: number; y: number }) => void;
  onPanChange: (pan: { x: number; y: number }) => void;
  onPrev: () => void;
  onNext: () => void;
  onClose: () => void;
  onSetCompareMode: (mode: 'original' | 'variant' | 'split') => void;
  onImageLoad: (e: React.SyntheticEvent<HTMLImageElement>) => void;
  onImageError: (url: string) => void;
  onUnderlayError: (url: string) => void;
  onSampledPixels: (pixels: SampledPreviewPixels) => void;
  onChangeRecipe: (patch: Partial<ParametricRecipe>, historyLabel?: string) => void;
  onCropDone: () => void;
  onPointSelectClick: (pt: PointClickIn) => void;
  onSpotHealClick: (normX: number, normY: number, altKey: boolean) => void;
  onSelectFace: (face: FaceDetectionOut | null) => void;
  onAssignNameDraftChange: (val: string) => void;
  onConfirmFace: (face: FaceDetectionOut) => void;
  onRejectFace: (face: FaceDetectionOut) => void;
  onIgnoreFace: (face: FaceDetectionOut) => void;
  onAssignFaceSubmit: (face: FaceDetectionOut, e: React.FormEvent) => void;
  onOpenPerson?: (personId: number) => void;
  onHoldCompareChange: (holding: boolean) => void;
  holdCompareOriginal: boolean;
  effectiveAspectRatio: number | null;
}

export function clampPanOffset(
  pan: { x: number; y: number },
  zoom: number,
  fittedBox: { width: number; height: number } | null,
  stageSize: { width: number; height: number },
): { x: number; y: number } {
  if (zoom <= 1) return { x: 0, y: 0 };
  // In jsdom / unmeasured containers skip clamping so unit tests with synthetic drags work
  if (!fittedBox || stageSize.width <= 0 || stageSize.height <= 0) {
    return pan;
  }
  const maxX = Math.max(0, (fittedBox.width * zoom - stageSize.width) / 2 + fittedBox.width * 0.25);
  const maxY = Math.max(0, (fittedBox.height * zoom - stageSize.height) / 2 + fittedBox.height * 0.25);
  return {
    x: Math.max(-maxX, Math.min(maxX, pan.x)),
    y: Math.max(-maxY, Math.min(maxY, pan.y)),
  };
}

export function ZoomPanViewport({
  asset,
  isVideo,
  videoCandidates,
  matchedTimestampSec,
  videoRef,
  liveMotionUrl,
  liveMotionKind,
  playingLive,
  onSetPlayingLive,
  imageUrl,
  displayImageUrl,
  originalUrl,
  progressiveUnderlayUrl,
  activeVariant,
  activeCompareMode,
  isViewingRenderedExport,
  isParametricCompareOriginal,
  hasParametricChanges,
  showEditPanel,
  recipeDraft,
  selectedLut,
  previewStyle,
  showSharpenMask,
  showClipping,
  cropModeActive,
  pointSelectActive,
  pointSelectPoints,
  spotHealTool,
  activeRubyMaskUrl,
  overlayMaskType,
  showFacesOverlay,
  visibleFaces,
  activeFace,
  assignNameDraft,
  faceActionBusy,
  peopleList,
  hasPrev,
  hasNext,
  autoSaveNotice,
  cleanupPending,
  zoomLevel,
  panOffset,
  onZoomChange,
  onPanChange,
  onPrev,
  onNext,
  onClose,
  onSetCompareMode,
  onImageLoad,
  onImageError,
  onUnderlayError,
  onSampledPixels,
  onChangeRecipe,
  onCropDone,
  onPointSelectClick,
  onSpotHealClick,
  onSelectFace,
  onAssignNameDraftChange,
  onConfirmFace,
  onRejectFace,
  onIgnoreFace,
  onAssignFaceSubmit,
  onOpenPerson,
  onHoldCompareChange,
  holdCompareOriginal,
  effectiveAspectRatio,
}: ZoomPanViewportProps) {
  const stageRef = useRef<HTMLDivElement | null>(null);
  const zoomContainerRef = useRef<HTMLDivElement | null>(null);
  const fullImageFrameRef = useRef<HTMLDivElement | null>(null);
  const [stageSize, setStageSize] = useState<{ width: number; height: number }>({
    width: 0,
    height: 0,
  });
  const [isPanning, setIsPanning] = useState(false);
  const [videoFallbackIdx, setVideoFallbackIdx] = useState(0);
  const [videoReady, setVideoReady] = useState(false);
  const [liveForceWebm, setLiveForceWebm] = useState(false);
  const [originalFailedForAsset, setOriginalFailedForAsset] = useState<number | null>(null);

  const panStartRef = useRef<{ x: number; y: number; originX: number; originY: number } | null>(
    null,
  );
  const panMovedRef = useRef(false);
  const holdTimerRef = useRef<number | null>(null);
  const holdOriginRef = useRef<{ x: number; y: number } | null>(null);
  const touchStartRef = useRef<{ x: number; y: number } | null>(null);
  const pinchStartRef = useRef<{ dist: number; initialZoom: number } | null>(null);

  // Reset video fallback index when candidate list changes; reset loading pill only when activeVideoSrc changes
  useEffect(() => {
    setVideoFallbackIdx(0);
    setLiveForceWebm(false);
  }, [asset.id, videoCandidates.join('|')]);

  // Measure Loupe stage dimensions via ResizeObserver for true viewport Fit sizing
  useEffect(() => {
    const el = stageRef.current;
    if (!el) return;

    const updateSize = (w: number, h: number) => {
      const nextW = Math.max(0, Math.floor(w));
      const nextH = Math.max(0, Math.floor(h));
      setStageSize((prev) =>
        prev.width === nextW && prev.height === nextH ? prev : { width: nextW, height: nextH },
      );
    };

    const rect = el.getBoundingClientRect();
    if (rect.width > 0 && rect.height > 0) {
      updateSize(rect.width, rect.height);
    }

    if (typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver((entries) => {
      const entry = entries[0];
      if (!entry) return;
      updateSize(entry.contentRect.width, entry.contentRect.height);
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  const effectiveCompareOriginal = isParametricCompareOriginal || holdCompareOriginal;
  const bypassWebGL = isViewingRenderedExport || effectiveCompareOriginal;

  const hasUserCrop = Boolean(
    !bypassWebGL &&
      (recipeDraft.crop_x > 0.001 ||
        recipeDraft.crop_y > 0.001 ||
        recipeDraft.crop_w < 0.999 ||
        recipeDraft.crop_h < 0.999),
  );
  const applyVisualCrop = hasUserCrop && !cropModeActive;

  const rotatedAspectRatio = useMemo(() => {
    if (!effectiveAspectRatio || effectiveAspectRatio <= 0) return effectiveAspectRatio;
    const quarterTurn = recipeDraft.rotation_90 === 90 || recipeDraft.rotation_90 === 270;
    return quarterTurn ? 1 / effectiveAspectRatio : effectiveAspectRatio;
  }, [effectiveAspectRatio, recipeDraft.rotation_90]);

  const displayAspectRatio = useMemo(() => {
    if (!rotatedAspectRatio || rotatedAspectRatio <= 0) return rotatedAspectRatio;
    if (!applyVisualCrop) return rotatedAspectRatio;
    const cw = Math.max(0.05, recipeDraft.crop_w);
    const ch = Math.max(0.05, recipeDraft.crop_h);
    return rotatedAspectRatio * (cw / ch);
  }, [rotatedAspectRatio, applyVisualCrop, recipeDraft.crop_w, recipeDraft.crop_h]);

  const fittedBox = useMemo<{ width: number; height: number } | null>(() => {
    const availW = stageSize.width;
    const availH = stageSize.height;
    if (availW <= 0 || availH <= 0 || !displayAspectRatio || displayAspectRatio <= 0) {
      return null;
    }
    const stageRatio = availW / availH;
    if (stageRatio > displayAspectRatio) {
      const height = Math.max(1, Math.round(availH));
      const width = Math.max(1, Math.round(availH * displayAspectRatio));
      return { width, height };
    }
    const width = Math.max(1, Math.round(availW));
    const height = Math.max(1, Math.round(availW / displayAspectRatio));
    return { width, height };
  }, [stageSize.width, stageSize.height, displayAspectRatio]);

  const cropFrameStyle = useMemo<React.CSSProperties | undefined>(() => {
    if (!applyVisualCrop) return undefined;
    const cw = Math.max(0.05, recipeDraft.crop_w);
    const ch = Math.max(0.05, recipeDraft.crop_h);
    return {
      position: 'absolute',
      width: `${(100 / cw).toFixed(4)}%`,
      height: `${(100 / ch).toFixed(4)}%`,
      left: `${((-recipeDraft.crop_x / cw) * 100).toFixed(4)}%`,
      top: `${((-recipeDraft.crop_y / ch) * 100).toFixed(4)}%`,
    };
  }, [applyVisualCrop, recipeDraft.crop_x, recipeDraft.crop_y, recipeDraft.crop_w, recipeDraft.crop_h]);

  // True 1:1 Native Pixel Zoom: swap smoothly to original_url when zoomed >= 100% (scale >= 2)
  const useNativeOriginal = Boolean(
    zoomLevel >= 2 &&
      !activeVariant &&
      originalUrl &&
      originalFailedForAsset !== asset.id,
  );
  const resolvedPrimaryImageUrl = useNativeOriginal ? originalUrl! : displayImageUrl;
  const resolvedUnderlayUrl = useNativeOriginal
    ? displayImageUrl && displayImageUrl !== originalUrl
      ? displayImageUrl
      : progressiveUnderlayUrl
    : progressiveUnderlayUrl;

  const activeVideoSrc =
    videoCandidates[Math.min(videoFallbackIdx, Math.max(0, videoCandidates.length - 1))] ?? '';

  useEffect(() => {
    setVideoReady(false);
  }, [activeVideoSrc]);

  const zoomAtPoint = (nextZoomRaw: number, clientX?: number, clientY?: number) => {
    const nextZoom = Math.max(1, Math.min(4, Number(nextZoomRaw.toFixed(2))));
    if (nextZoom <= 1) {
      onZoomChange(1, { x: 0, y: 0 });
      return;
    }
    let nextPan = panOffset;
    if (
      clientX !== undefined &&
      clientY !== undefined &&
      stageRef.current &&
      stageSize.width > 0 &&
      stageSize.height > 0
    ) {
      const rect = stageRef.current.getBoundingClientRect();
      const cx = rect.left + rect.width / 2;
      const cy = rect.top + rect.height / 2;
      const relX = clientX - cx;
      const relY = clientY - cy;
      // Center zoomed viewport smoothly around click coordinates
      nextPan = clampPanOffset(
        { x: Math.round(-relX * (nextZoom - 1) * 0.65), y: Math.round(-relY * (nextZoom - 1) * 0.65) },
        nextZoom,
        fittedBox,
        stageSize,
      );
    } else {
      nextPan = clampPanOffset(panOffset, nextZoom, fittedBox, stageSize);
    }
    onZoomChange(nextZoom, nextPan);
  };

  const handleStageWheel = (e: React.WheelEvent<HTMLDivElement>) => {
    if (isVideo || playingLive || (activeVariant && activeCompareMode === 'split')) return;
    if (e.deltaY === 0) return;
    e.preventDefault();
    const factor = e.deltaY < 0 ? 1.25 : 0.8;
    const raw = zoomLevel * factor;
    const next = raw <= 1.03 ? 1 : Math.min(4, Number(raw.toFixed(2)));
    zoomAtPoint(next, e.clientX, e.clientY);
  };

  const handleStageTouchStart = (e: React.TouchEvent<HTMLDivElement>) => {
    const target = e.target as HTMLElement | null;
    if (target && (target.tagName === 'INPUT' || target.tagName === 'VIDEO')) {
      touchStartRef.current = null;
      return;
    }
    // Two-finger pinch-to-zoom support
    if (e.touches.length === 2) {
      const t0 = e.touches[0]!;
      const t1 = e.touches[1]!;
      pinchStartRef.current = {
        dist: Math.hypot(t1.clientX - t0.clientX, t1.clientY - t0.clientY),
        initialZoom: zoomLevel,
      };
      touchStartRef.current = null;
      return;
    }
    const touch = e.touches[0];
    if (touch) {
      touchStartRef.current = { x: touch.clientX, y: touch.clientY };
    }
  };

  const handleStageTouchMove = (e: React.TouchEvent<HTMLDivElement>) => {
    if (e.touches.length === 2 && pinchStartRef.current) {
      const t0 = e.touches[0]!;
      const t1 = e.touches[1]!;
      const dist = Math.hypot(t1.clientX - t0.clientX, t1.clientY - t0.clientY);
      if (pinchStartRef.current.dist > 10) {
        const scale = (dist / pinchStartRef.current.dist) * pinchStartRef.current.initialZoom;
        zoomAtPoint(scale <= 1.05 ? 1 : scale);
      }
    }
  };

  const handleStageTouchEnd = (e: React.TouchEvent<HTMLDivElement>) => {
    if (pinchStartRef.current && e.touches.length < 2) {
      pinchStartRef.current = null;
      return;
    }
    const start = touchStartRef.current;
    touchStartRef.current = null;
    if (!start) return;
    const touch = e.changedTouches[0];
    if (!touch) return;
    const dx = touch.clientX - start.x;
    const dy = touch.clientY - start.y;
    if (Math.abs(dx) >= 50 && Math.abs(dx) > Math.abs(dy) * 1.2) {
      if (dx < 0 && hasNext) onNext();
      else if (dx > 0 && hasPrev) onPrev();
    } else if (zoomLevel <= 1 && dy >= 80 && Math.abs(dy) > Math.abs(dx) * 1.3) {
      onClose();
    }
  };

  const getNormalizedClickCoord = (clientX: number, clientY: number): { x: number; y: number } | null => {
    const frameRect = applyVisualCrop ? fullImageFrameRef.current?.getBoundingClientRect() : null;
    if (frameRect && frameRect.width > 0 && frameRect.height > 0) {
      return {
        x: Math.max(0, Math.min(1, Number(((clientX - frameRect.left) / frameRect.width).toFixed(4)))),
        y: Math.max(0, Math.min(1, Number(((clientY - frameRect.top) / frameRect.height).toFixed(4)))),
      };
    }
    const el = zoomContainerRef.current;
    if (!el) return null;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return null;
    const relX = (clientX - rect.left) / rect.width;
    const relY = (clientY - rect.top) / rect.height;
    const mappedX = applyVisualCrop ? recipeDraft.crop_x + relX * recipeDraft.crop_w : relX;
    const mappedY = applyVisualCrop ? recipeDraft.crop_y + relY * recipeDraft.crop_h : relY;
    return {
      x: Math.max(0, Math.min(1, Number(mappedX.toFixed(4)))),
      y: Math.max(0, Math.min(1, Number(mappedY.toFixed(4)))),
    };
  };

  const handleMediaPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    const target = e.target as HTMLElement | null;
    if (target && target.closest('button, input, textarea, form')) return;

    // Interactive Click-to-Mask Point Select Mode
    if (pointSelectActive && !cropModeActive) {
      e.preventDefault();
      e.stopPropagation();
      const coord = getNormalizedClickCoord(e.clientX, e.clientY);
      if (coord) {
        const label: 0 | 1 = e.shiftKey || e.button === 2 ? 0 : 1;
        onPointSelectClick({ x: coord.x, y: coord.y, label });
      }
      return;
    }

    // Interactive Spot Heal / Clone Stamp Brush Mode
    if (spotHealTool.active && !cropModeActive) {
      e.preventDefault();
      e.stopPropagation();
      const coord = getNormalizedClickCoord(e.clientX, e.clientY);
      if (coord) {
        onSpotHealClick(coord.x, coord.y, e.altKey);
      }
      return;
    }

    if (cropModeActive) return;

    if (zoomLevel <= 1) {
      if (showEditPanel && !isViewingRenderedExport) {
        holdOriginRef.current = { x: e.clientX, y: e.clientY };
        if (holdTimerRef.current !== null) window.clearTimeout(holdTimerRef.current);
        holdTimerRef.current = window.setTimeout(() => {
          onHoldCompareChange(true);
        }, 190);
      }
      return;
    }

    e.preventDefault();
    panStartRef.current = {
      x: e.clientX,
      y: e.clientY,
      originX: panOffset.x,
      originY: panOffset.y,
    };
    panMovedRef.current = false;
    setIsPanning(true);
  };

  const handleMediaPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (holdOriginRef.current) {
      const hdx = Math.abs(e.clientX - holdOriginRef.current.x);
      const hdy = Math.abs(e.clientY - holdOriginRef.current.y);
      if (hdx > 9 || hdy > 9) {
        holdOriginRef.current = null;
        if (holdTimerRef.current !== null) {
          window.clearTimeout(holdTimerRef.current);
          holdTimerRef.current = null;
        }
        onHoldCompareChange(false);
      }
    }
    const start = panStartRef.current;
    if (!start) return;
    const dx = e.clientX - start.x;
    const dy = e.clientY - start.y;
    if (Math.abs(dx) > 3 || Math.abs(dy) > 3) {
      panMovedRef.current = true;
    }
    onPanChange(
      clampPanOffset(
        { x: start.originX + dx, y: start.originY + dy },
        zoomLevel,
        fittedBox,
        stageSize,
      ),
    );
  };

  const handleMediaPointerEnd = () => {
    holdOriginRef.current = null;
    if (holdTimerRef.current !== null) {
      window.clearTimeout(holdTimerRef.current);
      holdTimerRef.current = null;
    }
    onHoldCompareChange(false);
    panStartRef.current = null;
    setIsPanning(false);
  };

  const stageCursorClass = pointSelectActive || spotHealTool.active
    ? 'cursor-crosshair'
    : zoomLevel > 1
      ? isPanning
        ? 'cursor-grabbing'
        : 'cursor-grab'
      : 'cursor-zoom-in';

  return (
    <div
      data-testid="loupe-stage"
      onTouchStart={handleStageTouchStart}
      onTouchMove={handleStageTouchMove}
      onTouchEnd={handleStageTouchEnd}
      onWheel={handleStageWheel}
      className="flex-1 relative flex items-center justify-center overflow-hidden select-none"
    >
      {/* Prev Button */}
      <button
        type="button"
        onClick={onPrev}
        disabled={!hasPrev}
        aria-label="Previous photo"
        className="absolute left-3 z-10 p-2 rounded-full bg-black/55 hover:bg-black/80 text-white disabled:opacity-20 transition-colors border border-white/10"
      >
        <ChevronLeft className="w-5 h-5" />
      </button>

      {/* Auto-Save Edits / AI Cleanup Ready Toast */}
      {autoSaveNotice && (
        <div
          role="status"
          data-testid="loupe-autosave-toast"
          className="absolute top-3 left-1/2 -translate-x-1/2 z-20 inline-flex items-center gap-1.5 px-3 py-1 text-[11px] font-medium bg-[var(--mm-bg-elevated)]/95 border border-[var(--mm-success)]/50 text-[var(--mm-success)] shadow-lg rounded-full"
        >
          <Check className="w-3 h-3" />
          <span>{autoSaveNotice}</span>
        </div>
      )}

      {/* Generating AI Cleanup Status Pill */}
      {!autoSaveNotice && cleanupPending && (
        <div
          role="status"
          data-testid="loupe-cleanup-pending-pill"
          className="absolute top-3 left-1/2 -translate-x-1/2 z-20 inline-flex items-center gap-2 px-3 py-1 text-[11px] font-medium bg-[var(--mm-bg-elevated)]/95 border border-[var(--mm-accent)]/50 text-[var(--mm-accent)] shadow-lg rounded-full"
        >
          <span className="w-2 h-2 rounded-full bg-[var(--mm-accent)] animate-pulse" />
          <span>Generating AI cleanup…</span>
        </div>
      )}

      {/* Active Mode Badges (Pick/Reject Flag, Parametric Original/Edited, Sharpening Mask, Clipping Zebras) */}
      <div className="absolute top-3 left-3 z-20 flex items-center gap-1.5">
        {asset.flag === 'reject' && (
          <span
            data-testid="loupe-flag-badge"
            className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-semibold uppercase tracking-wider rounded-full shadow-lg bg-[var(--mm-danger)]/90 text-white border border-white/20"
          >
            <X className="w-3 h-3" />
            <span>Rejected</span>
          </span>
        )}
        {asset.flag === 'pick' && (
          <span
            data-testid="loupe-flag-badge"
            className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-semibold uppercase tracking-wider rounded-full shadow-lg bg-[var(--mm-success)]/90 text-[#11121a] border border-white/20"
          >
            <Check className="w-3 h-3" />
            <span>Picked</span>
          </span>
        )}
        {!isVideo &&
          !playingLive &&
          !activeVariant &&
          (isParametricCompareOriginal || hasParametricChanges) && (
            <button
              type="button"
              data-testid="parametric-compare-badge"
              onClick={() =>
                onSetCompareMode(isParametricCompareOriginal ? 'original' : 'split')
              }
              title="Toggle Original / Edited (\\)"
              className={`inline-flex items-center gap-1.5 px-2.5 py-1 text-[11px] font-semibold uppercase tracking-wider rounded-full shadow-lg border transition-colors ${
                isParametricCompareOriginal
                  ? 'bg-black/80 text-white border-white/25 hover:border-white/50'
                  : 'bg-[var(--mm-accent)] text-[#11121a] border-[var(--mm-accent)] hover:opacity-90'
              }`}
            >
              <Columns2 className="w-3 h-3" />
              <span>{isParametricCompareOriginal ? 'Original' : 'Edited'}</span>
            </button>
          )}

        {showSharpenMask && (
          <span
            data-testid="sharpen-mask-active-badge"
            className="px-2.5 py-1 text-[10px] font-mono-tabular uppercase tracking-wider rounded-full bg-black/85 text-white border border-white/30 shadow-lg"
          >
            Sharpening Mask Preview
          </span>
        )}

        {showClipping && (
          <span
            data-testid="clipping-zebras-active-badge"
            className="px-2.5 py-1 text-[10px] font-mono-tabular uppercase tracking-wider rounded-full bg-[var(--mm-warning)]/20 text-[var(--mm-warning)] border border-[var(--mm-warning)]/60 shadow-lg"
          >
            Clipping Zebras (J)
          </span>
        )}

        {/* Crisp Live / Motion Photo Badge with Hover/Click Video Player */}
        {!isVideo && liveMotionUrl && liveMotionKind && (
          <button
            type="button"
            data-testid="loupe-motion-badge"
            onMouseEnter={() => onSetPlayingLive(true)}
            onMouseLeave={() => onSetPlayingLive(false)}
            onClick={() => onSetPlayingLive(!playingLive)}
            title={`Hover or click to play ${liveMotionKind === 'motion' ? 'Motion Photo' : 'Live Photo'} (Space)`}
            className={`inline-flex items-center gap-1 px-2.5 py-1 text-[10px] font-mono-tabular font-semibold uppercase tracking-wider rounded-full border shadow-lg transition-colors ${
              playingLive
                ? 'bg-[var(--mm-warning)] text-[#11121a] border-[var(--mm-warning)]'
                : 'bg-black/75 text-white border-white/25 hover:border-[var(--mm-warning)]'
            }`}
          >
            {playingLive ? <Pause className="w-3 h-3" /> : <Play className="w-3 h-3" />}
            <span>{liveMotionKind === 'motion' ? 'MOTION' : 'LIVE'}</span>
          </button>
        )}
      </div>

      {/* Media Renderer */}
      <div className="w-full h-full p-4">
        <div
          ref={stageRef}
          data-testid="loupe-stage-area"
          className="w-full h-full flex items-center justify-center"
        >
          {isVideo ? (
            <div className="relative w-full h-full min-h-0 flex items-center justify-center">
              <video
                ref={videoRef}
                key={activeVideoSrc}
                src={activeVideoSrc}
                poster={imageUrl ?? progressiveUnderlayUrl ?? undefined}
                controls
                playsInline
                preload="auto"
                data-testid="loupe-video-player"
                onLoadedMetadata={(e) => {
                  const vid = e.currentTarget;
                  if (matchedTimestampSec !== null && matchedTimestampSec >= 0) {
                    vid.currentTime = matchedTimestampSec;
                  }
                  // Audio-only decode (video track unsupported, e.g. HEVC or missing H.264 codec): advance fallback
                  if (
                    Number.isFinite(vid.duration) &&
                    vid.duration > 0 &&
                    vid.videoWidth === 0 &&
                    videoFallbackIdx + 1 < videoCandidates.length
                  ) {
                    const nextSrc = videoCandidates[videoFallbackIdx + 1] ?? '';
                    if (
                      activeVideoSrc.includes('/media/video-proxy/') &&
                      !activeVideoSrc.includes('format=webm') &&
                      nextSrc.includes('format=webm')
                    ) {
                      setSessionPreferWebmVideo(true);
                    }
                    setVideoReady(false);
                    setVideoFallbackIdx((i) => i + 1);
                  }
                }}
                onLoadedData={(e) => {
                  const vid = e.currentTarget;
                  if (
                    Number.isFinite(vid.duration) &&
                    vid.duration > 0 &&
                    vid.videoWidth === 0 &&
                    videoFallbackIdx + 1 < videoCandidates.length
                  ) {
                    setVideoReady(false);
                    setVideoFallbackIdx((i) => i + 1);
                    return;
                  }
                  setVideoReady(true);
                }}
                onCanPlay={() => setVideoReady(true)}
                onPlaying={() => setVideoReady(true)}
                onError={() => {
                  if (videoFallbackIdx + 1 < videoCandidates.length) {
                    const nextSrc = videoCandidates[videoFallbackIdx + 1] ?? '';
                    if (
                      activeVideoSrc.includes('/media/video-proxy/') &&
                      !activeVideoSrc.includes('format=webm') &&
                      nextSrc.includes('format=webm')
                    ) {
                      setSessionPreferWebmVideo(true);
                    } else if (activeVideoSrc.includes('format=webm')) {
                      setSessionPreferWebmVideo(false);
                    }
                    setVideoReady(false);
                    setVideoFallbackIdx((i) => i + 1);
                  } else {
                    setVideoReady(true);
                  }
                }}
                className="max-w-full max-h-full object-contain mm-radius shadow-2xl"
              />
              {!videoReady && activeVideoSrc?.includes('/media/video-proxy/') && (
                <div
                  data-testid="loupe-video-transcoding-pill"
                  className="pointer-events-none absolute top-3 left-1/2 -translate-x-1/2 px-3 py-1 rounded-full bg-black/75 border border-white/20 text-white text-xs font-medium shadow-lg backdrop-blur-xs"
                >
                  Preparing HD playback…
                </div>
              )}
            </div>
          ) : playingLive && liveMotionUrl ? (
            <video
              ref={videoRef}
              key={
                liveForceWebm && liveMotionUrl.includes('/media/video-proxy/')
                  ? appendWebmFormatQuery(liveMotionUrl)
                  : liveMotionUrl
              }
              src={
                liveForceWebm && liveMotionUrl.includes('/media/video-proxy/')
                  ? appendWebmFormatQuery(liveMotionUrl)
                  : liveMotionUrl
              }
              autoPlay
              loop
              playsInline
              controls
              onError={() => {
                if (
                  !liveForceWebm &&
                  liveMotionUrl.includes('/media/video-proxy/') &&
                  !liveMotionUrl.includes('format=webm')
                ) {
                  setSessionPreferWebmVideo(true);
                  setLiveForceWebm(true);
                }
              }}
              data-testid="loupe-motion-video-player"
              className="max-w-full max-h-full object-contain mm-radius shadow-2xl"
            />
          ) : imageUrl && activeVariant && activeCompareMode === 'split' ? (
            <BeforeAfterSlider
              originalSrc={imageUrl}
              variantSrc={activeVariant.variant_url}
              alt={asset.filename}
              fittedSize={fittedBox}
              originalLabel="Original"
              variantLabel={
                activeVariant.variant_type === 'best_take_synthesis'
                  ? 'Synthesized Best Photo'
                  : activeVariant.variant_type === 'rendered_export'
                    ? activeVariant.prompt_text ||
                      activeVariant.instruction_prompt ||
                      'Edited Version'
                    : activeVariant.model_id
                      ? formatCloudModelName(activeVariant.model_id)
                      : 'Cleaned'
              }
              imageStyle={
                activeVariant.variant_type === 'rendered_export' ? undefined : previewStyle
              }
            />
          ) : resolvedPrimaryImageUrl ? (
            <div
              ref={zoomContainerRef}
              data-testid="loupe-zoom-container"
              data-zoom-scale={zoomLevel}
              data-native-original={useNativeOriginal ? 'true' : 'false'}
              onPointerDown={handleMediaPointerDown}
              onPointerMove={handleMediaPointerMove}
              onPointerUp={handleMediaPointerEnd}
              onPointerCancel={handleMediaPointerEnd}
              onContextMenu={(e) => {
                if (pointSelectActive) {
                  e.preventDefault();
                  const coord = getNormalizedClickCoord(e.clientX, e.clientY);
                  if (coord) onPointSelectClick({ x: coord.x, y: coord.y, label: 0 });
                }
              }}
              onDoubleClick={(e) => {
                if (cropModeActive || pointSelectActive || spotHealTool.active) return;
                zoomAtPoint(zoomLevel > 1 ? 1 : 2, e.clientX, e.clientY);
              }}
              onClick={() => {
                if (!panMovedRef.current) onSelectFace(null);
              }}
              style={{
                width: fittedBox ? `${fittedBox.width}px` : undefined,
                height: fittedBox ? `${fittedBox.height}px` : undefined,
                transform:
                  zoomLevel > 1
                    ? `translate3d(${panOffset.x}px, ${panOffset.y}px, 0) scale(${zoomLevel})`
                    : undefined,
                transformOrigin: 'center center',
                transition: isPanning ? 'none' : 'transform 140ms ease-out',
              }}
              className={`relative inline-flex ${
                fittedBox ? '' : 'max-w-full max-h-full'
              } items-center justify-center ${stageCursorClass}`}
            >
              {/* Clipped Media Frame: eliminates diagonal black wedges on straighten AND cleanly crops outside Interactive Crop */}
              <div
                data-testid="loupe-media-clip-frame"
                data-cropped={applyVisualCrop ? 'true' : 'false'}
                className={`relative overflow-hidden ${
                  fittedBox ? 'w-full h-full' : 'inline-flex max-w-full max-h-full'
                }`}
              >
                <div
                  ref={fullImageFrameRef}
                  data-testid="loupe-crop-frame"
                  style={cropFrameStyle}
                  className={
                    applyVisualCrop
                      ? 'overflow-hidden'
                      : fittedBox
                        ? 'relative w-full h-full overflow-hidden'
                        : 'relative inline-flex max-w-full max-h-full overflow-hidden'
                  }
                >
                  <WebGLDarkroomCanvas
                    assetId={asset.id}
                    imageUrl={resolvedPrimaryImageUrl}
                    underlayUrl={resolvedUnderlayUrl}
                    alt={asset.filename}
                    recipe={recipeDraft}
                    selectedLut={selectedLut}
                    bypassEdits={bypassWebGL}
                    showSharpenMask={showSharpenMask}
                    showClipping={showClipping}
                    fittedBox={fittedBox}
                    imageAspectRatio={effectiveAspectRatio ?? 1.5}
                    onImageLoad={onImageLoad}
                    onImageError={(failedUrl) => {
                      if (useNativeOriginal && failedUrl === originalUrl) {
                        setOriginalFailedForAsset(asset.id);
                      } else {
                        onImageError(failedUrl);
                      }
                    }}
                    onUnderlayError={onUnderlayError}
                    onSampledPixels={onSampledPixels}
                  />

                  {/* Translucent Ruby Overlay for Active Selective Mask */}
                  {activeRubyMaskUrl && (
                    <div
                      data-testid="loupe-mask-ruby-overlay"
                      data-mask-type={overlayMaskType ?? ''}
                      style={{
                        backgroundColor: 'rgba(225, 29, 72, 0.38)',
                        maskImage: `url(${activeRubyMaskUrl})`,
                        WebkitMaskImage: `url(${activeRubyMaskUrl})`,
                        maskSize: '100% 100%',
                        WebkitMaskSize: '100% 100%',
                        maskRepeat: 'no-repeat',
                        WebkitMaskRepeat: 'no-repeat',
                      }}
                      className="absolute inset-0 pointer-events-none transition-opacity"
                    />
                  )}

                  {/* Click-to-Mask Point Select Markers */}
                  {pointSelectActive && pointSelectPoints.length > 0 && (
                    <div
                      data-testid="point-select-markers"
                      className="absolute inset-0 pointer-events-none z-20"
                    >
                      {pointSelectPoints.map((pt, i) => (
                        <span
                          key={`${pt.x}-${pt.y}-${i}`}
                          style={{ left: `${pt.x * 100}%`, top: `${pt.y * 100}%` }}
                          className={`absolute -translate-x-1/2 -translate-y-1/2 w-4 h-4 rounded-full border-2 border-white shadow-lg flex items-center justify-center text-[9px] font-bold ${
                            pt.label === 0 ? 'bg-red-500 text-white' : 'bg-emerald-400 text-[#11121a]'
                          }`}
                        >
                          {pt.label === 0 ? '−' : '+'}
                        </span>
                      ))}
                    </div>
                  )}

                  {/* Spot Heal / Clone Stamp Stroke Pins */}
                  {spotHealTool.active && (recipeDraft.spot_heals?.length ?? 0) > 0 && (
                    <div
                      data-testid="spot-heal-overlay"
                      className="absolute inset-0 pointer-events-none z-20"
                    >
                      {(recipeDraft.spot_heals ?? []).map((stroke, idx) => (
                        <div
                          key={`${stroke.x}-${stroke.y}-${idx}`}
                          style={{
                            left: `${stroke.x * 100}%`,
                            top: `${stroke.y * 100}%`,
                            width: `${Math.max(1.5, stroke.radius * 200)}%`,
                            height: `${Math.max(1.5, stroke.radius * 200)}%`,
                          }}
                          className={`absolute -translate-x-1/2 -translate-y-1/2 rounded-full border ${
                            stroke.mode === 'clone'
                              ? 'border-cyan-300 bg-cyan-400/15'
                              : 'border-amber-300 bg-amber-400/15'
                          }`}
                        />
                      ))}
                    </div>
                  )}

                  {/* Face Bounding-Box Overlay (f) */}
                  {showFacesOverlay && visibleFaces.length > 0 && (
                    <div
                      data-testid="loupe-face-overlay"
                      className="absolute inset-0 pointer-events-none"
                    >
                      {visibleFaces.map((face) => {
                        const isAssigned =
                          face.assignment_state === 'user_confirmed' ||
                          face.assignment_state === 'confirmed' ||
                          face.assignment_state === 'auto_assigned';
                        const isSuggested = face.assignment_state === 'auto_suggested';
                        const borderClass = isAssigned
                          ? 'border-2 border-[var(--mm-accent)]'
                          : isSuggested
                            ? 'border-2 border-dashed border-[var(--mm-warning)]'
                            : 'border border-white/60';
                        const label = isAssigned
                          ? face.person_name ?? 'Assigned'
                          : isSuggested
                            ? `Suggested: ${face.suggested_person_name ?? 'Person'}`
                            : 'Unknown';

                        return (
                          <button
                            key={face.id}
                            type="button"
                            data-testid={`face-box-${face.id}`}
                            data-state={face.assignment_state}
                            onClick={(e) => {
                              e.stopPropagation();
                              onSelectFace(face);
                            }}
                            style={{
                              left: `${face.bbox_x * 100}%`,
                              top: `${face.bbox_y * 100}%`,
                              width: `${face.bbox_w * 100}%`,
                              height: `${face.bbox_h * 100}%`,
                            }}
                            className={`absolute pointer-events-auto cursor-pointer rounded-sm transition-colors hover:bg-[var(--mm-accent)]/10 ${borderClass}`}
                          >
                            <span
                              className={`absolute -bottom-5 left-1/2 -translate-x-1/2 whitespace-nowrap px-1.5 py-0.5 text-[10px] font-medium rounded shadow ${
                                isAssigned
                                  ? 'bg-[var(--mm-accent)] text-[#11121a]'
                                  : isSuggested
                                    ? 'bg-[var(--mm-warning)] text-[#11121a]'
                                    : 'bg-black/80 text-white/90'
                              }`}
                            >
                              {label}
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  )}
                </div>
              </div>

              {/* Interactive Crop & Straighten Overlay (outside overflow-hidden so handles & HUD are never clipped) */}
              {!isViewingRenderedExport && !isParametricCompareOriginal && cropModeActive && (
                <CropStraightenOverlay
                  assetId={asset.id}
                  imageAspectRatio={effectiveAspectRatio ?? 1.5}
                  recipe={recipeDraft}
                  interactive={cropModeActive}
                  onChangeRecipe={onChangeRecipe}
                  onDone={onCropDone}
                />
              )}

              {/* Anchored Face Popover */}
              {showFacesOverlay && activeFace && (
                <div
                  data-testid="face-popover"
                  onClick={(e) => e.stopPropagation()}
                  style={{
                    left: `${Math.min(72, Math.max(4, activeFace.bbox_x * 100))}%`,
                    top: `${Math.min(75, Math.max(4, (activeFace.bbox_y + activeFace.bbox_h) * 100 + 2))}%`,
                  }}
                  className="absolute z-20 w-64 border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-2xl mm-radius p-3 text-xs space-y-2.5"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold truncate">
                      {activeFace.person_name
                        ? activeFace.person_name
                        : activeFace.suggested_person_name
                          ? `Suggested: ${activeFace.suggested_person_name}`
                          : 'Unknown Face'}
                    </span>
                    <button
                      type="button"
                      onClick={() => onSelectFace(null)}
                      className="text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                    >
                      <X className="w-3.5 h-3.5" />
                    </button>
                  </div>

                  <div className="flex flex-wrap gap-1.5">
                    {activeFace.assignment_state === 'auto_suggested' && (
                      <button
                        type="button"
                        disabled={faceActionBusy}
                        onClick={() => onConfirmFace(activeFace)}
                        className="inline-flex items-center gap-1 px-2 py-1 text-[11px] font-medium bg-[var(--mm-success)] text-[#11121a] rounded"
                      >
                        <Check className="w-3 h-3" />
                        <span>Confirm</span>
                      </button>
                    )}
                    {(activeFace.person_id || activeFace.suggested_person_id) && (
                      <button
                        type="button"
                        disabled={faceActionBusy}
                        onClick={() => onRejectFace(activeFace)}
                        className="inline-flex items-center gap-1 px-2 py-1 text-[11px] border border-[var(--mm-danger)]/50 text-[var(--mm-danger)] hover:bg-[var(--mm-danger)]/12 rounded"
                      >
                        <X className="w-3 h-3" />
                        <span>Not This Person</span>
                      </button>
                    )}
                    {activeFace.person_id && onOpenPerson && (
                      <button
                        type="button"
                        onClick={() => {
                          if (activeFace.person_id) onOpenPerson(activeFace.person_id);
                        }}
                        className="inline-flex items-center gap-1 px-2 py-1 text-[11px] border border-[var(--mm-accent)]/50 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/12 rounded"
                      >
                        <UserCheck className="w-3 h-3" />
                        <span>View Person</span>
                      </button>
                    )}
                  </div>

                  <form
                    onSubmit={(e) => onAssignFaceSubmit(activeFace, e)}
                    className="flex gap-1.5"
                  >
                    <input
                      type="text"
                      list="loupe-people-datalist"
                      value={assignNameDraft}
                      onChange={(e) => onAssignNameDraftChange(e.target.value)}
                      placeholder="Assign or name person…"
                      aria-label="Assign face to person"
                      className="flex-1 h-7 px-2 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                    />
                    <datalist id="loupe-people-datalist">
                      {peopleList.map((p) => (
                        <option key={p.id} value={p.name} />
                      ))}
                    </datalist>
                    <button
                      type="submit"
                      disabled={!assignNameDraft.trim() || faceActionBusy}
                      className="px-2.5 h-7 text-[11px] font-medium bg-[var(--mm-accent)] text-[#11121a] disabled:opacity-40 mm-radius"
                    >
                      Assign
                    </button>
                  </form>

                  <div className="pt-1 border-t border-[var(--mm-border)]/70">
                    <button
                      type="button"
                      disabled={faceActionBusy}
                      onClick={() => onIgnoreFace(activeFace)}
                      className="inline-flex items-center gap-1 text-[11px] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                    >
                      <EyeOff className="w-3 h-3" />
                      <span>Not a Face</span>
                    </button>
                  </div>
                </div>
              )}
            </div>
          ) : (
            <div className="text-xs text-[var(--mm-fg-muted)] font-mono-tabular">
              Preview unavailable for {asset.filename}
            </div>
          )}
        </div>
      </div>

      {/* Compact Zoom Controls Pill (Fit / 100% / 200%) */}
      {!isVideo &&
        !playingLive &&
        displayImageUrl &&
        !(activeVariant && activeCompareMode === 'split') && (
          <div
            data-testid="loupe-zoom-controls"
            role="group"
            aria-label="Zoom controls"
            className="absolute bottom-3 right-3 z-20 flex items-center gap-0.5 p-0.5 bg-black/75 backdrop-blur-xs border border-white/15 rounded-full shadow-lg text-[11px] font-mono-tabular"
          >
            {(
              [
                { id: 'fit', label: 'Fit', scale: 1 },
                { id: '100', label: '100%', scale: 2 },
                { id: '200', label: '200%', scale: 4 },
              ] as const
            ).map((preset) => {
              const active = Math.abs(zoomLevel - preset.scale) < 0.05;
              return (
                <button
                  key={preset.id}
                  type="button"
                  data-testid={`loupe-zoom-${preset.id}`}
                  aria-pressed={active}
                  onClick={() => zoomAtPoint(preset.scale)}
                  className={`px-2 py-0.5 rounded-full transition-colors ${
                    active
                      ? 'bg-[var(--mm-accent)] text-[#11121a] font-semibold'
                      : 'text-white/80 hover:text-white hover:bg-white/10'
                  }`}
                >
                  {preset.label}
                </button>
              );
            })}
          </div>
        )}

      {/* Next Button */}
      <button
        type="button"
        onClick={onNext}
        disabled={!hasNext}
        aria-label="Next photo"
        className="absolute right-3 z-10 p-2 rounded-full bg-black/55 hover:bg-black/80 text-white disabled:opacity-20 transition-colors border border-white/10"
      >
        <ChevronRight className="w-5 h-5" />
      </button>
    </div>
  );
}
