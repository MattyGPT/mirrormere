import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  Award,
  Check,
  CheckCircle2,
  Clock,
  Columns2,
  Crosshair,
  ExternalLink,
  FastForward,
  Flag,
  Maximize2,
  Minus,
  Plus,
  ScanEye,
  Sparkles,
  Star,
  Trash2,
  Wand2,
  X,
  XCircle,
  ZoomIn,
} from 'lucide-react';
import { apiClient } from '../api/client';
import type { AssetDetail, AssetFlag, AssetSummary, FaceDetectionOut } from '../api/types';

export interface CompareSelectedModalProps {
  isOpen: boolean;
  assets: AssetSummary[];
  mode: 'inbox' | 'library';
  stagedTrashIds?: ReadonlySet<number>;
  onClose: () => void;
  onOpenAsset?: (asset: AssetSummary, list: AssetSummary[]) => void;
  onPickWinner?: (
    winnerId: number,
    otherIds: number[],
    rejectOrTrashOthers: boolean,
  ) => Promise<void> | void;
  onStageTrashIds?: (assetIds: number[]) => void;
  onRejectAsset?: (assetId: number) => Promise<void> | void;
  onAskAiPickBest?: (assetIds: number[]) => void;
  onSynthesizeBestTake?: (assetIds: number[]) => void;
  onAssetPatched?: (assetId: number, patch: { flag?: AssetFlag; rating?: number }) => void;
}

type ZoomMode = 'fit' | '100%';

export interface EyeFocusAnchor {
  x: number;
  y: number;
  source: 'face' | 'fallback';
}

export const DEFAULT_EYE_FOCUS_ANCHOR: EyeFocusAnchor = {
  x: 0.5,
  y: 0.42,
  source: 'fallback',
};

function clampUnit(val: number, min = 0.04, max = 0.96): number {
  return Math.max(min, Math.min(max, val));
}

/**
 * Compute normalized eye-line focus anchor (0..1, 0..1) from detected faces,
 * falling back cleanly to portrait eye-line (0.5, 0.42) when no faces exist.
 */
export function extractEyeFocusCenter(
  faces?: ReadonlyArray<Pick<FaceDetectionOut, 'bbox_x' | 'bbox_y' | 'bbox_w' | 'bbox_h' | 'det_score'>> | null,
): EyeFocusAnchor {
  if (!faces || faces.length === 0) {
    return DEFAULT_EYE_FOCUS_ANCHOR;
  }
  let best = faces[0]!;
  let bestScore = -1;
  for (const f of faces) {
    const area = Math.max(0, f.bbox_w) * Math.max(0, f.bbox_h);
    const score = area * (Number.isFinite(f.det_score) ? Math.max(0.1, f.det_score) : 1);
    if (score > bestScore) {
      bestScore = score;
      best = f;
    }
  }
  const cx = clampUnit(best.bbox_x + best.bbox_w * 0.5);
  const cy = clampUnit(best.bbox_y + best.bbox_h * 0.38);
  return { x: Number(cx.toFixed(4)), y: Number(cy.toFixed(4)), source: 'face' };
}

/**
 * Pure Sobel + Laplacian high-frequency focus-peaking edge detector over RGBA pixels.
 * Highlights crisp edges in neon cyan and peak-focus micro-edges in vivid crimson/red.
 */
export function applyFocusPeakingToImageData(
  src: Uint8ClampedArray,
  width: number,
  height: number,
  threshold = 42,
): { output: Uint8ClampedArray<ArrayBuffer>; sharpPixelCount: number; peakScore: number } {
  const pixelCount = width * height;
  const output = new Uint8ClampedArray(new ArrayBuffer(pixelCount * 4));
  if (width < 3 || height < 3 || src.length < pixelCount * 4) {
    return { output, sharpPixelCount: 0, peakScore: 0 };
  }

  const lum = new Float32Array(pixelCount);
  for (let i = 0; i < pixelCount; i += 1) {
    const off = i * 4;
    lum[i] = 0.299 * src[off]! + 0.587 * src[off + 1]! + 0.114 * src[off + 2]!;
  }

  let sharpPixelCount = 0;
  let peakSum = 0;
  const strongThreshold = threshold * 1.8;

  for (let y = 1; y < height - 1; y += 1) {
    const rowUp = (y - 1) * width;
    const row = y * width;
    const rowDown = (y + 1) * width;
    for (let x = 1; x < width - 1; x += 1) {
      const tl = lum[rowUp + x - 1]!;
      const tc = lum[rowUp + x]!;
      const tr = lum[rowUp + x + 1]!;
      const ml = lum[row + x - 1]!;
      const mc = lum[row + x]!;
      const mr = lum[row + x + 1]!;
      const bl = lum[rowDown + x - 1]!;
      const bc = lum[rowDown + x]!;
      const br = lum[rowDown + x + 1]!;

      const gx = -tl + tr - 2 * ml + 2 * mr - bl + br;
      const gy = -tl - 2 * tc - tr + bl + 2 * bc + br;
      const sobel = Math.hypot(gx, gy) * 0.25;
      const laplacian = Math.abs(4 * mc - tc - bc - ml - mr) * 0.65;
      const mag = sobel * 0.7 + laplacian * 0.3;

      if (mag >= threshold) {
        sharpPixelCount += 1;
        peakSum += mag;
        const outOff = (row + x) * 4;
        if (mag >= strongThreshold) {
          // Ultra-sharp peak focus edge -> vivid crimson red
          output[outOff] = 255;
          output[outOff + 1] = 42;
          output[outOff + 2] = 92;
          output[outOff + 3] = 240;
        } else {
          // Crisp focus edge -> glowing neon cyan
          output[outOff] = 0;
          output[outOff + 1] = 245;
          output[outOff + 2] = 255;
          output[outOff + 3] = 220;
        }
      }
    }
  }

  const interior = Math.max(1, (width - 2) * (height - 2));
  return {
    output,
    sharpPixelCount,
    peakScore: Number((peakSum / interior).toFixed(2)),
  };
}

export interface FocusPeakingCanvasProps {
  assetId: number;
  getImageEl: () => HTMLImageElement | null;
  active: boolean;
  imgSrc: string;
  transform?: string;
  transition?: string;
  testIdPrefix?: string;
}

export function FocusPeakingCanvas({
  assetId,
  getImageEl,
  active,
  imgSrc,
  transform,
  transition,
  testIdPrefix = 'compare',
}: FocusPeakingCanvasProps) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const [sharpCount, setSharpCount] = useState(0);

  useEffect(() => {
    if (!active) return;
    const canvas = canvasRef.current;
    if (!canvas) return;
    const imageEl = getImageEl();

    const renderPeaking = () => {
      const targetImg = getImageEl();
      if (
        !targetImg ||
        !targetImg.complete ||
        targetImg.naturalWidth <= 0 ||
        targetImg.naturalHeight <= 0
      ) {
        return;
      }
      try {
        const ctx = canvas.getContext('2d', { willReadFrequently: true });
        if (!ctx) return;

        const maxEdge = 320;
        const scale = Math.min(
          1,
          maxEdge / Math.max(targetImg.naturalWidth, targetImg.naturalHeight),
        );
        const w = Math.max(4, Math.round(targetImg.naturalWidth * scale));
        const h = Math.max(4, Math.round(targetImg.naturalHeight * scale));
        if (canvas.width !== w || canvas.height !== h) {
          canvas.width = w;
          canvas.height = h;
        }

        ctx.clearRect(0, 0, w, h);
        ctx.drawImage(targetImg, 0, 0, w, h);
        const raw = ctx.getImageData(0, 0, w, h);
        const { output, sharpPixelCount } = applyFocusPeakingToImageData(raw.data, w, h, 38);
        const nextImg =
          typeof ImageData !== 'undefined'
            ? new ImageData(output, w, h)
            : (() => {
                const created = ctx.createImageData(w, h);
                created.data.set(output);
                return created;
              })();
        ctx.putImageData(nextImg, 0, 0);
        setSharpCount(sharpPixelCount);
      } catch {
        // Safe guard when canvas 2D pixels are unavailable (jsdom / CORS tainted image)
      }
    };

    renderPeaking();
    if (imageEl) {
      imageEl.addEventListener('load', renderPeaking);
      return () => imageEl.removeEventListener('load', renderPeaking);
    }
    return undefined;
  }, [active, getImageEl, imgSrc]);

  if (!active) return null;

  return (
    <canvas
      ref={canvasRef}
      data-testid={`${testIdPrefix}-focus-peaking-canvas-${assetId}`}
      data-peaking-active="true"
      data-sharp-pixels={sharpCount}
      aria-hidden="true"
      style={{
        transform,
        transformOrigin: 'center center',
        transition,
        mixBlendMode: 'screen',
      }}
      className="pointer-events-none absolute inset-0 w-full h-full object-contain z-[5]"
    />
  );
}

export function isEditableKeyboardTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  return (
    tag === 'INPUT' ||
    tag === 'TEXTAREA' ||
    tag === 'SELECT' ||
    target.isContentEditable
  );
}

function originalAssetUrl(
  asset: AssetSummary,
  originalUrlMap: Record<number, string>,
): string {
  const fromMap = originalUrlMap[asset.id];
  if (fromMap) return fromMap;
  const fromDetail = (asset as Partial<AssetDetail>).original_url;
  if (fromDetail) return fromDetail;
  return `/media/original/${asset.id}`;
}

function highResUrl(asset: AssetSummary): string {
  return `/media/proxy/${asset.id}/loupe_2560`;
}

function fallbackUrl(asset: AssetSummary): string {
  return asset.grid_url || asset.micro_url || `/media/proxy/${asset.id}/grid_640`;
}

function formatCaptureTime(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const parsed = new Date(iso);
  if (!Number.isNaN(parsed.getTime())) {
    const hh = String(parsed.getUTCHours()).padStart(2, '0');
    const mm = String(parsed.getUTCMinutes()).padStart(2, '0');
    const ss = String(parsed.getUTCSeconds()).padStart(2, '0');
    return `${hh}:${mm}:${ss}`;
  }
  const match = iso.match(/(\d{2}:\d{2}:\d{2})/);
  return match?.[1] ?? null;
}

function gridClassForCount(count: number): string {
  if (count <= 2) return 'grid-cols-2';
  if (count === 3) return 'grid-cols-3';
  return 'grid-cols-2 lg:grid-cols-3';
}

function formatByteLabel(bytes: number | null | undefined, exact: boolean): string | null {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes) || bytes <= 0) return null;
  if (exact || bytes < 1000) return `${bytes.toLocaleString()} bytes`;
  if (bytes < 1_000_000) return `${(bytes / 1000).toFixed(1)} KB`;
  return `${(bytes / 1_000_000).toFixed(2)} MB`;
}

export function CompareSelectedModal({
  isOpen,
  assets,
  mode,
  stagedTrashIds,
  onClose,
  onOpenAsset,
  onPickWinner,
  onStageTrashIds,
  onRejectAsset,
  onAskAiPickBest,
  onSynthesizeBestTake,
  onAssetPatched,
}: CompareSelectedModalProps) {
  const [zoomMode, setZoomMode] = useState<ZoomMode>('fit');
  const [zoomScale, setZoomScale] = useState<number>(1);
  const [zoomCenter, setZoomCenter] = useState<{ x: number; y: number }>({ x: 0.5, y: 0.5 });
  const [eyeLockActive, setEyeLockActive] = useState<boolean>(false);
  const [eyeAnchors, setEyeAnchors] = useState<Record<number, EyeFocusAnchor>>({});
  const [eyePanDelta, setEyePanDelta] = useState<{ x: number; y: number }>({ x: 0, y: 0 });
  const [originalUrlMap, setOriginalUrlMap] = useState<Record<number, string>>({});
  const [origFailedIds, setOrigFailedIds] = useState<Set<number>>(() => new Set());
  const [focusPeaking, setFocusPeaking] = useState<boolean>(false);
  const [autoAdvance, setAutoAdvance] = useState<boolean>(true);
  const [activeIndex, setActiveIndex] = useState<number>(0);

  const [anchorBestMode, setAnchorBestMode] = useState<boolean>(false);
  const [alternateIndex, setAlternateIndex] = useState<number>(0);
  const [exactBytes, setExactBytes] = useState<boolean>(false);
  const [isDraggingPan, setIsDraggingPan] = useState<boolean>(false);
  const dragPanRef = useRef<{
    startX: number;
    startY: number;
    originCenter: { x: number; y: number };
    originEyeDelta: { x: number; y: number };
    width: number;
    height: number;
  } | null>(null);
  const [fallbackImgIds, setFallbackImgIds] = useState<Set<number>>(() => new Set());
  const [localFlags, setLocalFlags] = useState<Record<number, AssetFlag>>({});
  const [localRatings, setLocalRatings] = useState<Record<number, number>>({});
  const [localTrashedIds, setLocalTrashedIds] = useState<Set<number>>(() => new Set());
  const [actionBusy, setActionBusy] = useState(false);
  const [actionFeedback, setActionFeedback] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const viewportRefs = useRef<Map<number, HTMLDivElement>>(new Map());
  const imgRefs = useRef<Map<number, HTMLImageElement>>(new Map());
  const fetchedDetailIdsRef = useRef<Set<number>>(new Set());
  const syncingScrollRef = useRef(false);

  const assetIdsKey = useMemo(() => assets.map((a) => a.id).join(','), [assets]);

  // Reset transient modal state whenever opened or target selection changes
  useEffect(() => {
    if (!isOpen) return;
    setZoomMode('fit');
    setZoomScale(1);
    setZoomCenter({ x: 0.5, y: 0.5 });
    setEyeLockActive(false);
    setEyeAnchors({});
    setEyePanDelta({ x: 0, y: 0 });
    setOriginalUrlMap({});
    setOrigFailedIds(new Set());
    setFocusPeaking(false);
    setActiveIndex(0);
    setAnchorBestMode(false);
    setAlternateIndex(0);
    setExactBytes(false);
    setIsDraggingPan(false);
    dragPanRef.current = null;
    fetchedDetailIdsRef.current = new Set();
    setFallbackImgIds(new Set());
    setLocalFlags({});
    setLocalRatings({});
    setLocalTrashedIds(new Set());
    setActionBusy(false);
    setActionFeedback(null);
    setActionError(null);
  }, [isOpen, assetIdsKey]);

  const applyNormalizedZoom = useCallback((nextScale: number, nextCenter?: { x: number; y: number }) => {
    const clamped = Math.max(1, Math.min(8, Number(nextScale.toFixed(2))));
    setZoomScale(clamped);
    setZoomMode(clamped > 1.01 ? '100%' : 'fit');
    if (clamped <= 1.01) {
      setEyeLockActive(false);
      setEyePanDelta({ x: 0, y: 0 });
      setZoomCenter({ x: 0.5, y: 0.5 });
    } else if (nextCenter) {
      setZoomCenter({
        x: Math.max(0, Math.min(1, nextCenter.x)),
        y: Math.max(0, Math.min(1, nextCenter.y)),
      });
    }
  }, []);

  // Lazily fetch face bounding boxes + original_url when Eye-Lock 1:1 is activated
  const hydrateEyeAnchors = useCallback(() => {
    const immediate: Record<number, EyeFocusAnchor> = {};
    const toFetch: AssetSummary[] = [];

    for (const a of assets) {
      const detail = a as Partial<AssetDetail>;
      if (Array.isArray(detail.faces) && detail.faces.length > 0) {
        immediate[a.id] = extractEyeFocusCenter(detail.faces);
        fetchedDetailIdsRef.current.add(a.id);
      } else {
        immediate[a.id] = eyeAnchors[a.id] ?? DEFAULT_EYE_FOCUS_ANCHOR;
        if (!fetchedDetailIdsRef.current.has(a.id)) {
          toFetch.push(a);
        }
      }
    }
    setEyeAnchors((prev) => ({ ...immediate, ...prev }));

    if (toFetch.length === 0) return;

    for (const a of toFetch) {
      fetchedDetailIdsRef.current.add(a.id);
      void Promise.resolve(apiClient.getAsset(a.id))
        .then((detail) => {
          if (!detail) return;
          const anchor = extractEyeFocusCenter(detail.faces);
          setEyeAnchors((prev) => ({ ...prev, [a.id]: anchor }));
          if (detail.original_url) {
            setOriginalUrlMap((prev) => ({ ...prev, [a.id]: detail.original_url! }));
          }
        })
        .catch(() => {
          // Graceful fallback to portrait eye-line (0.5, 0.42) when detail endpoint unavailable
        });
    }
  }, [assets, eyeAnchors]);

  const handleToggleEyeLock = useCallback(() => {
    if (eyeLockActive) {
      setEyeLockActive(false);
      setEyePanDelta({ x: 0, y: 0 });
      setZoomScale(1);
      setZoomMode('fit');
      setZoomCenter({ x: 0.5, y: 0.5 });
    } else {
      setEyeLockActive(true);
      setEyePanDelta({ x: 0, y: 0 });
      setZoomScale(3);
      setZoomMode('100%');
      hydrateEyeAnchors();
    }
  }, [eyeLockActive, hydrateEyeAnchors]);

  // Center scroll position when switching into 100% zoom so detail inspection starts cleanly
  useEffect(() => {
    if (!isOpen || zoomMode !== '100%') return;
    for (const el of viewportRefs.current.values()) {
      const maxX = Math.max(0, el.scrollWidth - el.clientWidth);
      const maxY = Math.max(0, el.scrollHeight - el.clientHeight);
      el.scrollLeft = Math.round(maxX / 2);
      el.scrollTop = Math.round(maxY / 2);
    }
  }, [isOpen, zoomMode]);

  const handleSyncedScroll = useCallback(
    (sourceId: number) => {
      if (zoomMode !== '100%' || syncingScrollRef.current) return;
      const source = viewportRefs.current.get(sourceId);
      if (!source) return;
      const maxX = Math.max(1, source.scrollWidth - source.clientWidth);
      const maxY = Math.max(1, source.scrollHeight - source.clientHeight);
      const pctX = source.scrollLeft / maxX;
      const pctY = source.scrollTop / maxY;

      syncingScrollRef.current = true;
      for (const [id, el] of viewportRefs.current.entries()) {
        if (id === sourceId) continue;
        const targetMaxX = Math.max(0, el.scrollWidth - el.clientWidth);
        const targetMaxY = Math.max(0, el.scrollHeight - el.clientHeight);
        el.scrollLeft = Math.round(pctX * targetMaxX);
        el.scrollTop = Math.round(pctY * targetMaxY);
      }
      syncingScrollRef.current = false;
    },
    [zoomMode],
  );

  const sharpestScore = useMemo(() => {
    const scores = assets
      .map((a) => a.sharpness_score)
      .filter((s): s is number => typeof s === 'number' && Number.isFinite(s));
    if (scores.length === 0) return null;
    const max = Math.max(...scores);
    const min = Math.min(...scores);
    // Avoid highlighting every card when all scores are identical across multiple shots
    if (scores.length > 1 && max === min) return null;
    return max;
  }, [assets]);

  const anchoredBestAsset = useMemo(() => {
    if (assets.length === 0) return null;
    if (sharpestScore !== null) {
      const sharpest = assets.find((a) => a.sharpness_score === sharpestScore);
      if (sharpest) return sharpest;
    }
    return assets[0] ?? null;
  }, [assets, sharpestScore]);

  const alternateAssets = useMemo(() => {
    if (!anchoredBestAsset) return [];
    return assets.filter((a) => a.id !== anchoredBestAsset.id);
  }, [assets, anchoredBestAsset]);

  const visibleAssets = useMemo(() => {
    if (!anchorBestMode || !anchoredBestAsset || alternateAssets.length === 0) {
      return assets;
    }
    const safeIdx = Math.max(0, Math.min(alternateIndex, alternateAssets.length - 1));
    return [anchoredBestAsset, alternateAssets[safeIdx]!];
  }, [anchorBestMode, anchoredBestAsset, alternateAssets, alternateIndex, assets]);

  const safeActiveIndex = Math.max(0, Math.min(activeIndex, Math.max(0, visibleAssets.length - 1)));
  const activeAsset = useMemo(() => {
    if (anchorBestMode && visibleAssets.length >= 2 && activeIndex === 0) {
      return visibleAssets[1]!;
    }
    return visibleAssets[safeActiveIndex] ?? visibleAssets[0] ?? null;
  }, [anchorBestMode, visibleAssets, activeIndex, safeActiveIndex]);

  const commitQuickCull = useCallback(
    async (patch: { flag?: AssetFlag; rating?: number }) => {
      if (!activeAsset || actionBusy) return;
      setActionBusy(true);
      setActionError(null);
      try {
        await apiClient.patchAsset(activeAsset.id, patch);
        if (patch.flag !== undefined) {
          setLocalFlags((prev) => ({ ...prev, [activeAsset.id]: patch.flag! }));
        }
        if (patch.rating !== undefined) {
          setLocalRatings((prev) => ({ ...prev, [activeAsset.id]: patch.rating! }));
        }
        onAssetPatched?.(activeAsset.id, patch);

        const label =
          patch.flag === 'pick'
            ? `Picked ${activeAsset.filename}`
            : patch.flag === 'reject'
              ? `Rejected ${activeAsset.filename}`
              : `Rated ${activeAsset.filename} ${patch.rating}★`;

        if (autoAdvance) {
          if (anchorBestMode && alternateAssets.length > 1) {
            const nextAltIdx = (alternateIndex + 1) % alternateAssets.length;
            setAlternateIndex(nextAltIdx);
            setActionFeedback(`${label} · Advanced to ${alternateAssets[nextAltIdx]!.filename}`);
          } else if (safeActiveIndex + 1 < visibleAssets.length) {
            const nextIdx = safeActiveIndex + 1;
            setActiveIndex(nextIdx);
            setActionFeedback(`${label} · Advanced to ${visibleAssets[nextIdx]!.filename}`);
          } else {
            setActionFeedback(label);
          }
        } else {
          setActionFeedback(label);
        }
      } catch (err) {
        setActionError(err instanceof Error ? err.message : String(err));
      } finally {
        setActionBusy(false);
      }
    },
    [
      activeAsset,
      actionBusy,
      autoAdvance,
      anchorBestMode,
      alternateAssets,
      alternateIndex,
      safeActiveIndex,
      visibleAssets,
      onAssetPatched,
    ],
  );

  // Keyboard shortcuts: Escape, Z (Eye-Lock 1:1), F (Focus Peaking), P/X/1-5 (Cull + Auto-Advance), Arrows
  useEffect(() => {
    if (!isOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        onClose();
        return;
      }
      if (e.ctrlKey || e.metaKey || e.altKey || isEditableKeyboardTarget(e.target)) {
        return;
      }
      const lower = e.key.toLowerCase();
      if (lower === 'z') {
        e.preventDefault();
        handleToggleEyeLock();
        return;
      }
      if (lower === 'f') {
        e.preventDefault();
        setFocusPeaking((v) => !v);
        return;
      }
      if (lower === 'p') {
        e.preventDefault();
        void commitQuickCull({ flag: 'pick' });
        return;
      }
      if (lower === 'x') {
        e.preventDefault();
        void commitQuickCull({ flag: 'reject' });
        return;
      }
      if (e.key >= '1' && e.key <= '5') {
        e.preventDefault();
        void commitQuickCull({ rating: Number(e.key) });
        return;
      }
      if (anchorBestMode && alternateAssets.length > 1) {
        if (e.key === 'ArrowRight') {
          e.preventDefault();
          setAlternateIndex((i) => (i + 1) % alternateAssets.length);
        } else if (e.key === 'ArrowLeft') {
          e.preventDefault();
          setAlternateIndex((i) => (i - 1 + alternateAssets.length) % alternateAssets.length);
        }
      } else if (visibleAssets.length > 1) {
        if (e.key === 'ArrowRight') {
          e.preventDefault();
          setActiveIndex((i) => Math.min(visibleAssets.length - 1, i + 1));
        } else if (e.key === 'ArrowLeft') {
          e.preventDefault();
          setActiveIndex((i) => Math.max(0, i - 1));
        }
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [
    isOpen,
    onClose,
    handleToggleEyeLock,
    commitQuickCull,
    anchorBestMode,
    alternateAssets.length,
    visibleAssets.length,
  ]);

  const allAssetIds = useMemo(() => assets.map((a) => a.id), [assets]);

  if (!isOpen || assets.length === 0) return null;

  const isAssetTrashed = (assetId: number): boolean =>
    stagedTrashIds ? stagedTrashIds.has(assetId) : localTrashedIds.has(assetId);

  const handlePickWinnerClick = async (winner: AssetSummary, rejectOrTrashOthers: boolean) => {
    if (!onPickWinner || actionBusy) return;
    const otherIds = assets.filter((a) => a.id !== winner.id).map((a) => a.id);
    setActionBusy(true);
    setActionError(null);
    setActionFeedback(null);
    try {
      await onPickWinner(winner.id, otherIds, rejectOrTrashOthers);
      if (mode === 'library') {
        setLocalFlags((prev) => {
          const next: Record<number, AssetFlag> = { ...prev, [winner.id]: 'pick' };
          if (rejectOrTrashOthers) {
            for (const id of otherIds) next[id] = 'reject';
          }
          return next;
        });
        setActionFeedback(
          rejectOrTrashOthers && otherIds.length > 0
            ? `Picked ${winner.filename} & rejected ${otherIds.length} other ${otherIds.length === 1 ? 'photo' : 'photos'}.`
            : `Picked ${winner.filename}.`,
        );
      } else {
        if (!stagedTrashIds) {
          setLocalTrashedIds((prev) => {
            const next = new Set(prev);
            next.delete(winner.id);
            if (rejectOrTrashOthers) {
              for (const id of otherIds) next.add(id);
            }
            return next;
          });
        }
        setActionFeedback(
          rejectOrTrashOthers && otherIds.length > 0
            ? `Kept ${winner.filename} & staged ${otherIds.length} other ${otherIds.length === 1 ? 'photo' : 'photos'} for Trash.`
            : `Kept ${winner.filename}.`,
        );
      }
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setActionBusy(false);
    }
  };

  const handleToggleTrashOne = (asset: AssetSummary) => {
    if (!onStageTrashIds || actionBusy) return;
    const wasTrashed = isAssetTrashed(asset.id);
    onStageTrashIds([asset.id]);
    if (!stagedTrashIds) {
      setLocalTrashedIds((prev) => {
        const next = new Set(prev);
        if (next.has(asset.id)) {
          next.delete(asset.id);
        } else {
          next.add(asset.id);
        }
        return next;
      });
    }
    setActionFeedback(
      wasTrashed
        ? `Removed ${asset.filename} from Trash staging.`
        : `Staged ${asset.filename} for Trash.`,
    );
  };

  const handleRejectOne = async (asset: AssetSummary) => {
    if (!onRejectAsset || actionBusy) return;
    setActionBusy(true);
    setActionError(null);
    setActionFeedback(null);
    try {
      await onRejectAsset(asset.id);
      setLocalFlags((prev) => ({ ...prev, [asset.id]: 'reject' }));
      setActionFeedback(`Rejected ${asset.filename}.`);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setActionBusy(false);
    }
  };

  const handlePanePointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (zoomScale <= 1.01) return;
    const rect = e.currentTarget.getBoundingClientRect();
    e.preventDefault();
    dragPanRef.current = {
      startX: e.clientX,
      startY: e.clientY,
      originCenter: zoomCenter,
      originEyeDelta: eyePanDelta,
      width: Math.max(1, rect.width),
      height: Math.max(1, rect.height),
    };
    setIsDraggingPan(true);
  };

  const handlePanePointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const drag = dragPanRef.current;
    if (!drag) return;
    const dx = (e.clientX - drag.startX) / (drag.width * zoomScale);
    const dy = (e.clientY - drag.startY) / (drag.height * zoomScale);
    if (eyeLockActive) {
      setEyePanDelta({
        x: Math.max(-0.5, Math.min(0.5, drag.originEyeDelta.x - dx)),
        y: Math.max(-0.5, Math.min(0.5, drag.originEyeDelta.y - dy)),
      });
    } else {
      setZoomCenter({
        x: Math.max(0, Math.min(1, drag.originCenter.x - dx)),
        y: Math.max(0, Math.min(1, drag.originCenter.y - dy)),
      });
    }
  };

  const handlePanePointerEnd = () => {
    dragPanRef.current = null;
    setIsDraggingPan(false);
  };

  const handlePaneWheel = (e: React.WheelEvent<HTMLDivElement>) => {
    if (e.deltaY === 0) return;
    e.preventDefault();
    const factor = e.deltaY < 0 ? 1.25 : 0.8;
    applyNormalizedZoom(zoomScale * factor <= 1.04 ? 1 : zoomScale * factor);
  };

  const handlePaneDoubleClick = (e: React.MouseEvent<HTMLDivElement>) => {
    if (zoomScale > 1.01) {
      applyNormalizedZoom(1);
    } else {
      const rect = e.currentTarget.getBoundingClientRect();
      const relX = (e.clientX - rect.left) / Math.max(1, rect.width);
      const relY = (e.clientY - rect.top) / Math.max(1, rect.height);
      applyNormalizedZoom(2.5, { x: relX, y: relY });
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/85 backdrop-blur-xs p-3 sm:p-5"
      role="dialog"
      aria-modal="true"
      aria-label="Compare Selected Photos"
      data-testid="compare-selected-modal"
      onClick={onClose}
    >
      <div
        className="w-full max-w-[1600px] max-h-[94vh] flex flex-col border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-2xl mm-radius overflow-hidden text-xs text-[var(--mm-fg)]"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Editorial Header */}
        <header className="shrink-0 px-4 py-3 border-b border-[var(--mm-border)] bg-[var(--mm-bg)]/80 flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2.5 min-w-0">
            <span className="w-7 h-7 rounded-lg bg-[var(--mm-accent)]/15 border border-[var(--mm-accent)]/45 text-[var(--mm-accent)] flex items-center justify-center shrink-0">
              <Columns2 className="w-4 h-4" />
            </span>
            <div className="min-w-0">
              <div className="flex items-center gap-2 flex-wrap">
                <h2 className="text-sm font-semibold tracking-tight text-[var(--mm-fg)]">
                  Compare Selected Photos
                </h2>
                <span
                  data-testid="compare-photo-count"
                  className="px-2 py-0.5 text-[10px] font-mono-tabular border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)] mm-radius"
                >
                  {assets.length} {assets.length === 1 ? 'photo' : 'photos'}
                </span>
                <span className="px-2 py-0.5 text-[10px] uppercase tracking-wider font-medium border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)] mm-radius">
                  {mode === 'inbox' ? 'Phone Inbox' : 'Library'}
                </span>
              </div>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {/* Eye-Lock 1:1 Focus-Peaking Culler Controls */}
            <button
              type="button"
              data-testid="compare-eye-lock-btn"
              aria-pressed={eyeLockActive}
              onClick={handleToggleEyeLock}
              title="Zoom all frames 1:1 locked directly onto each photo's detected eyes/face (Hotkey: Z)"
              className={`inline-flex items-center gap-1 h-7 px-2.5 text-[11px] font-medium border mm-radius transition-colors ${
                eyeLockActive
                  ? 'border-cyan-400 bg-cyan-500/20 text-cyan-200'
                  : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
              }`}
            >
              <ScanEye className="w-3.5 h-3.5" />
              <span>Eye-Lock 1:1 (Z)</span>
            </button>

            <button
              type="button"
              data-testid="compare-focus-peaking-btn"
              aria-pressed={focusPeaking}
              onClick={() => setFocusPeaking((v) => !v)}
              title="Highlight sharpest edges in neon cyan/red over photos (Hotkey: F)"
              className={`inline-flex items-center gap-1 h-7 px-2.5 text-[11px] font-medium border mm-radius transition-colors ${
                focusPeaking
                  ? 'border-rose-400 bg-rose-500/20 text-rose-200'
                  : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
              }`}
            >
              <Crosshair className="w-3.5 h-3.5" />
              <span>Focus Peaking (F)</span>
            </button>

            <button
              type="button"
              data-testid="compare-auto-advance-btn"
              aria-pressed={autoAdvance}
              onClick={() => setAutoAdvance((v) => !v)}
              title="Automatically advance to the next frame when pressing P (Pick), X (Reject), or 1-5 (Stars)"
              className={`inline-flex items-center gap-1 h-7 px-2 text-[11px] font-medium border mm-radius transition-colors ${
                autoAdvance
                  ? 'border-emerald-400/60 bg-emerald-500/15 text-emerald-300'
                  : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
              }`}
            >
              <FastForward className="w-3 h-3" />
              <span>Auto-Advance</span>
            </button>

            {/* Anchor Best vs Multi-Grid Toggle */}
            {assets.length >= 3 && (
              <button
                type="button"
                data-testid="compare-anchor-best-btn"
                aria-pressed={anchorBestMode}
                onClick={() => setAnchorBestMode((v) => !v)}
                title="Pin the sharpest shot on the left and step through alternates on the right"
                className={`inline-flex items-center gap-1 h-7 px-2.5 text-[11px] font-medium border mm-radius transition-colors ${
                  anchorBestMode
                    ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/20 text-[var(--mm-accent)]'
                    : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                }`}
              >
                <Award className="w-3 h-3" />
                <span>Anchor Best</span>
              </button>
            )}

            {/* Synchronized Normalized Fit / 100%+ Zoom Control (1x–8x) */}
            <div
              role="group"
              aria-label="Synchronized preview zoom"
              data-testid="compare-zoom-control"
              className="inline-flex items-center h-7 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius overflow-hidden"
            >
              <button
                type="button"
                data-testid="compare-zoom-fit-btn"
                aria-pressed={zoomMode === 'fit'}
                onClick={() => applyNormalizedZoom(1)}
                className={`inline-flex items-center gap-1 px-2.5 h-full text-[11px] font-medium transition-colors ${
                  zoomMode === 'fit'
                    ? 'bg-[var(--mm-accent)]/20 text-[var(--mm-accent)]'
                    : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                }`}
              >
                <Maximize2 className="w-3 h-3" />
                <span>Fit</span>
              </button>
              <span className="w-px h-4 bg-[var(--mm-border)]" aria-hidden="true" />
              <button
                type="button"
                data-testid="compare-zoom-100-btn"
                aria-pressed={zoomMode === '100%'}
                onClick={() => applyNormalizedZoom(zoomScale > 1.01 ? zoomScale : 2.2)}
                className={`inline-flex items-center gap-1 px-2.5 h-full text-[11px] font-medium transition-colors ${
                  zoomMode === '100%'
                    ? 'bg-[var(--mm-accent)]/20 text-[var(--mm-accent)]'
                    : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                }`}
              >
                <ZoomIn className="w-3 h-3" />
                <span>{zoomScale > 1.01 ? `${zoomScale.toFixed(1)}×` : '100% Zoom'}</span>
              </button>
              <span className="w-px h-4 bg-[var(--mm-border)]" aria-hidden="true" />
              <button
                type="button"
                aria-label="Zoom out comparison"
                disabled={zoomScale <= 1.01}
                onClick={() => applyNormalizedZoom(zoomScale / 1.4 <= 1.05 ? 1 : zoomScale / 1.4)}
                className="px-1.5 h-full text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] disabled:opacity-35"
              >
                <Minus className="w-3 h-3" />
              </button>
              <button
                type="button"
                aria-label="Zoom in comparison"
                disabled={zoomScale >= 8}
                onClick={() => applyNormalizedZoom(zoomScale * 1.4)}
                className="px-1.5 h-full text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] disabled:opacity-35"
              >
                <Plus className="w-3 h-3" />
              </button>
            </div>

            {/* Integrated AI Header Actions */}
            {onAskAiPickBest && assets.length >= 2 && (
              <button
                type="button"
                data-testid="compare-ask-ai-best-btn"
                onClick={() => {
                  onAskAiPickBest(allAssetIds);
                  onClose();
                }}
                className="inline-flex items-center gap-1.5 h-7 px-2.5 text-[11px] font-semibold border border-amber-400/55 bg-amber-500/15 text-amber-300 hover:bg-amber-500/25 transition-colors mm-radius whitespace-nowrap"
              >
                <Sparkles className="w-3.5 h-3.5" />
                <span>Ask AI to Pick Best</span>
              </button>
            )}

            {onSynthesizeBestTake && assets.length >= 2 && (
              <button
                type="button"
                data-testid="compare-synthesize-best-btn"
                onClick={() => {
                  onSynthesizeBestTake(allAssetIds);
                  onClose();
                }}
                title="Combine the best faces and details into one photo using Nano Banana 3"
                className="inline-flex items-center gap-1.5 h-7 px-2.5 text-[11px] font-semibold border border-purple-400/55 bg-purple-500/15 text-purple-200 hover:bg-purple-500/25 transition-colors mm-radius whitespace-nowrap"
              >
                <Wand2 className="w-3.5 h-3.5" />
                <span>Synthesize Best Take</span>
              </button>
            )}

            <button
              type="button"
              onClick={onClose}
              aria-label="Close Compare Modal"
              data-testid="compare-close-btn"
              className="p-1.5 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:bg-[var(--mm-bg-elevated)] mm-radius"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </header>

        {/* Feedback / Error Strip */}
        {(actionFeedback || actionError) && (
          <div className="shrink-0 px-4 pt-2.5">
            {actionError ? (
              <div
                data-testid="compare-action-error"
                className="flex items-center gap-2 px-3 py-1.5 text-xs border border-[var(--mm-danger)]/45 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)] mm-radius"
              >
                <AlertTriangle className="w-3.5 h-3.5 shrink-0" />
                <span>{actionError}</span>
              </div>
            ) : (
              <div
                data-testid="compare-action-feedback"
                className="flex items-center justify-between gap-2 px-3 py-1.5 text-xs border border-emerald-500/45 bg-emerald-500/12 text-emerald-300 mm-radius"
              >
                <span className="inline-flex items-center gap-1.5">
                  <CheckCircle2 className="w-3.5 h-3.5 shrink-0" />
                  <span>{actionFeedback}</span>
                </span>
                <button
                  type="button"
                  onClick={onClose}
                  className="px-2 py-0.5 text-[11px] font-medium border border-emerald-500/45 hover:bg-emerald-500/20 mm-radius"
                >
                  Done
                </button>
              </div>
            )}
          </div>
        )}

        {/* Side-by-Side Comparison Grid */}
        <div className="flex-1 overflow-y-auto p-4 space-y-3">
          <div
            data-testid="compare-grid"
            data-zoom-mode={zoomMode}
            data-zoom-scale={zoomScale}
            data-eye-lock={eyeLockActive ? 'true' : 'false'}
            data-focus-peaking={focusPeaking ? 'true' : 'false'}
            className={`grid gap-3.5 ${gridClassForCount(visibleAssets.length)}`}
          >
            {visibleAssets.map((asset, cardIdx) => {
              const isSharpest =
                sharpestScore !== null &&
                typeof asset.sharpness_score === 'number' &&
                asset.sharpness_score === sharpestScore;
              const isActiveCard = activeAsset?.id === asset.id;
              const effectiveFlag: AssetFlag = localFlags[asset.id] ?? asset.flag;
              const effectiveRating = localRatings[asset.id] ?? asset.rating;
              const isTrashed = mode === 'inbox' && isAssetTrashed(asset.id);
              const isRejected = effectiveFlag === 'reject';
              const captureTime = formatCaptureTime(asset.captured_at);
              const byteLabel = formatByteLabel(asset.byte_size ?? asset.file_size, exactBytes);

              const imgSrc =
                eyeLockActive && !origFailedIds.has(asset.id)
                  ? originalAssetUrl(asset, originalUrlMap)
                  : fallbackImgIds.has(asset.id)
                    ? fallbackUrl(asset)
                    : highResUrl(asset);

              const anchor = eyeAnchors[asset.id] ?? DEFAULT_EYE_FOCUS_ANCHOR;
              const effectiveCenter = eyeLockActive
                ? {
                    x: Math.max(0, Math.min(1, anchor.x + eyePanDelta.x)),
                    y: Math.max(0, Math.min(1, anchor.y + eyePanDelta.y)),
                  }
                : zoomCenter;

              const normalizedTransform =
                zoomScale > 1.01
                  ? `scale(${zoomScale}) translate(${((0.5 - effectiveCenter.x) * 100).toFixed(2)}%, ${((0.5 - effectiveCenter.y) * 100).toFixed(2)}%)`
                  : undefined;
              const transformTransition = isDraggingPan ? 'none' : 'transform 120ms ease-out';

              const cardBorderClass = isTrashed || isRejected
                ? 'border-[var(--mm-danger)]/70 ring-1 ring-[var(--mm-danger)]/35'
                : effectiveFlag === 'pick'
                  ? 'border-emerald-400/75 ring-1 ring-emerald-400/45'
                  : isActiveCard
                    ? 'border-[var(--mm-accent)] ring-1 ring-[var(--mm-accent)]/50'
                    : isSharpest
                      ? 'border-emerald-500/45'
                      : 'border-[var(--mm-border)]';

              return (
                <article
                  key={asset.id}
                  data-testid={`compare-card-${asset.id}`}
                  data-active-cull={isActiveCard ? 'true' : 'false'}
                  onClick={() => setActiveIndex(cardIdx)}
                  className={`flex flex-col overflow-hidden bg-[var(--mm-bg)] border mm-radius transition-colors ${cardBorderClass}`}
                >
                  {/* Image Viewport */}
                  <div className="relative bg-black/85 border-b border-[var(--mm-border)]/70">
                    <div
                      ref={(el) => {
                        if (el) {
                          viewportRefs.current.set(asset.id, el);
                        } else {
                          viewportRefs.current.delete(asset.id);
                        }
                      }}
                      onScroll={() => handleSyncedScroll(asset.id)}
                      onWheel={handlePaneWheel}
                      onDoubleClick={handlePaneDoubleClick}
                      onPointerDown={handlePanePointerDown}
                      onPointerMove={handlePanePointerMove}
                      onPointerUp={handlePanePointerEnd}
                      onPointerCancel={handlePanePointerEnd}
                      data-testid={`compare-viewport-${asset.id}`}
                      data-zoom-mode={zoomMode}
                      data-eye-center={`${effectiveCenter.x.toFixed(2)},${effectiveCenter.y.toFixed(2)}`}
                      className={`relative w-full aspect-[4/3] overflow-hidden flex items-center justify-center ${
                        zoomMode === '100%'
                          ? isDraggingPan
                            ? 'cursor-grabbing'
                            : 'cursor-grab'
                          : 'cursor-zoom-in'
                      }`}
                    >
                      <img
                        ref={(el) => {
                          if (el) {
                            imgRefs.current.set(asset.id, el);
                          } else {
                            imgRefs.current.delete(asset.id);
                          }
                        }}
                        src={imgSrc}
                        alt={asset.filename}
                        crossOrigin="anonymous"
                        draggable={false}
                        data-testid={`compare-img-${asset.id}`}
                        data-zoom-mode={zoomMode}
                        data-eye-anchor-source={eyeLockActive ? anchor.source : undefined}
                        style={{
                          transform: normalizedTransform,
                          transformOrigin: 'center center',
                          transition: transformTransition,
                        }}
                        onError={() => {
                          if (eyeLockActive && !origFailedIds.has(asset.id)) {
                            setOrigFailedIds((prev) => {
                              const next = new Set(prev);
                              next.add(asset.id);
                              return next;
                            });
                            return;
                          }
                          setFallbackImgIds((prev) => {
                            if (prev.has(asset.id)) return prev;
                            const next = new Set(prev);
                            next.add(asset.id);
                            return next;
                          });
                        }}
                        className={`select-none w-full h-full object-contain transition-opacity ${
                          isTrashed || isRejected ? 'opacity-45 grayscale' : 'opacity-100'
                        }`}
                      />
                      <FocusPeakingCanvas
                        assetId={asset.id}
                        getImageEl={() => imgRefs.current.get(asset.id) ?? null}
                        active={focusPeaking}
                        imgSrc={imgSrc}
                        transform={normalizedTransform}
                        transition={transformTransition}
                        testIdPrefix="compare"
                      />
                    </div>

                    {/* Top-Left Status Pills */}
                    <div className="absolute top-2 left-2 z-10 flex flex-wrap items-center gap-1.5 pointer-events-none">
                      {isSharpest && (
                        <span
                          data-testid={`compare-sharpest-badge-${asset.id}`}
                          className="inline-flex items-center gap-1 px-2 py-0.5 text-[10px] font-semibold border border-emerald-400/60 bg-emerald-950/85 text-emerald-300 rounded-full shadow"
                        >
                          <Award className="w-3 h-3" />
                          <span>Sharpest</span>
                        </span>
                      )}
                      {eyeLockActive && (
                        <span
                          data-testid={`compare-eyelock-badge-${asset.id}`}
                          className="inline-flex items-center gap-1 px-2 py-0.5 text-[10px] font-mono-tabular font-semibold border border-cyan-400/60 bg-cyan-950/85 text-cyan-200 rounded-full shadow"
                        >
                          <ScanEye className="w-3 h-3" />
                          <span>{anchor.source === 'face' ? 'Eye-Lock · Face' : 'Eye-Lock · 1:1'}</span>
                        </span>
                      )}
                      {effectiveFlag !== 'none' && (
                        <span
                          data-testid={`compare-flag-badge-${asset.id}`}
                          className={`inline-flex items-center gap-1 px-2 py-0.5 text-[10px] font-semibold uppercase rounded-full shadow ${
                            effectiveFlag === 'pick'
                              ? 'bg-emerald-500/90 text-[#0c120e]'
                              : 'bg-rose-600/90 text-white'
                          }`}
                        >
                          {effectiveFlag === 'pick' ? (
                            <Check className="w-3 h-3" />
                          ) : (
                            <XCircle className="w-3 h-3" />
                          )}
                          <span>{effectiveFlag}</span>
                        </span>
                      )}
                      {isTrashed && (
                        <span
                          data-testid={`compare-trashed-badge-${asset.id}`}
                          className="inline-flex items-center gap-1 px-2 py-0.5 text-[10px] font-semibold bg-rose-600/90 text-white rounded-full shadow"
                        >
                          <Trash2 className="w-3 h-3" />
                          <span>Staged for Trash</span>
                        </span>
                      )}
                    </div>

                    {/* Top-Right Open in Loupe Button */}
                    {onOpenAsset && (
                      <button
                        type="button"
                        data-testid={`compare-open-loupe-${asset.id}`}
                        aria-label={`Open ${asset.filename} in Loupe`}
                        title="Open in Loupe"
                        onClick={(e) => {
                          e.stopPropagation();
                          onOpenAsset(asset, assets);
                          onClose();
                        }}
                        className="absolute top-2 right-2 z-10 w-7 h-7 rounded-full bg-black/75 hover:bg-[var(--mm-accent)] text-white hover:text-[#11121a] border border-white/20 flex items-center justify-center shadow transition-colors"
                      >
                        <ExternalLink className="w-3.5 h-3.5" />
                      </button>
                    )}
                  </div>

                  {/* Local Comparison Badges + 1-Click Actions */}
                  <div className="p-3 flex flex-col gap-2.5 flex-1 justify-between">
                    <div className="space-y-1.5">
                      <div className="flex items-center justify-between gap-2">
                        <span
                          data-testid={`compare-filename-${asset.id}`}
                          className="font-mono-tabular text-xs font-semibold text-[var(--mm-fg)] truncate"
                          title={asset.filename}
                        >
                          {asset.filename}
                        </span>
                        {effectiveRating > 0 && (
                          <span
                            data-testid={`compare-rating-${asset.id}`}
                            className="inline-flex items-center gap-0.5 px-1.5 py-0.5 text-[10px] font-mono-tabular bg-amber-500/15 border border-amber-400/35 text-amber-300 rounded shrink-0"
                          >
                            <Star className="w-2.5 h-2.5 fill-amber-300" />
                            <span>{effectiveRating}</span>
                          </span>
                        )}
                      </div>

                      <div className="flex flex-wrap items-center gap-1.5 text-[10px] font-mono-tabular text-[var(--mm-fg-muted)]">
                        {typeof asset.sharpness_score === 'number' &&
                          Number.isFinite(asset.sharpness_score) && (
                            <span
                              data-testid={`compare-sharpness-${asset.id}`}
                              className={`px-1.5 py-0.5 border rounded ${
                                isSharpest
                                  ? 'border-emerald-500/45 bg-emerald-500/12 text-emerald-300 font-medium'
                                  : 'border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)]'
                              }`}
                            >
                              Sharpness {asset.sharpness_score.toFixed(2)}
                            </span>
                          )}
                        {asset.width && asset.height && (
                          <span
                            data-testid={`compare-dimensions-${asset.id}`}
                            className="px-1.5 py-0.5 border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] rounded"
                          >
                            {asset.width}×{asset.height}
                          </span>
                        )}
                        {byteLabel && (
                          <button
                            type="button"
                            data-testid={`compare-filesize-${asset.id}`}
                            onClick={(e) => {
                              e.stopPropagation();
                              setExactBytes((v) => !v);
                            }}
                            title="Click to toggle exact byte count"
                            className="px-1.5 py-0.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] rounded transition-colors cursor-pointer"
                          >
                            {byteLabel}
                          </button>
                        )}
                        {captureTime && (
                          <span
                            data-testid={`compare-time-${asset.id}`}
                            className="inline-flex items-center gap-1 px-1.5 py-0.5 border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] rounded"
                          >
                            <Clock className="w-2.5 h-2.5" />
                            <span>{captureTime}</span>
                          </span>
                        )}
                        {effectiveFlag !== 'none' && (
                          <span className="inline-flex items-center gap-0.5 px-1.5 py-0.5 border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] uppercase rounded">
                            <Flag className="w-2.5 h-2.5" />
                            <span>{effectiveFlag}</span>
                          </span>
                        )}
                      </div>
                    </div>

                    {/* 1-Click Manual Decision Actions */}
                    <div className="flex flex-wrap items-center gap-1.5 pt-1 border-t border-[var(--mm-border)]/60">
                      {onPickWinner && (
                        <button
                          type="button"
                          disabled={actionBusy}
                          data-testid={`compare-keep-one-${asset.id}`}
                          onClick={(e) => {
                            e.stopPropagation();
                            void handlePickWinnerClick(asset, false);
                          }}
                          className="inline-flex items-center gap-1 px-2.5 py-1.5 text-[11px] font-medium border border-emerald-500/50 bg-emerald-500/12 text-emerald-300 hover:bg-emerald-500/22 disabled:opacity-45 transition-colors mm-radius"
                        >
                          <Check className="w-3 h-3" />
                          <span>Keep This One</span>
                        </button>
                      )}

                      {mode === 'inbox' ? (
                        <>
                          {onPickWinner && assets.length >= 2 && (
                            <button
                              type="button"
                              disabled={actionBusy}
                              data-testid={`compare-keep-trash-others-${asset.id}`}
                              onClick={(e) => {
                                e.stopPropagation();
                                void handlePickWinnerClick(asset, true);
                              }}
                              className="inline-flex items-center gap-1 px-2.5 py-1.5 text-[11px] font-semibold bg-emerald-500 text-[#0d1410] hover:bg-emerald-400 disabled:opacity-45 transition-colors mm-radius"
                            >
                              <Check className="w-3 h-3" />
                              <span>Keep This &amp; Trash Others</span>
                            </button>
                          )}
                          {onStageTrashIds && (
                            <button
                              type="button"
                              disabled={actionBusy}
                              data-testid={`compare-stage-trash-${asset.id}`}
                              onClick={(e) => {
                                e.stopPropagation();
                                handleToggleTrashOne(asset);
                              }}
                              className={`inline-flex items-center gap-1 px-2.5 py-1.5 text-[11px] font-medium border transition-colors mm-radius disabled:opacity-45 ${
                                isTrashed
                                  ? 'border-[var(--mm-danger)] bg-[var(--mm-danger)]/20 text-[var(--mm-danger)]'
                                  : 'border-[var(--mm-danger)]/45 bg-[var(--mm-danger)]/10 text-[var(--mm-danger)] hover:bg-[var(--mm-danger)]/20'
                              }`}
                            >
                              <Trash2 className="w-3 h-3" />
                              <span>{isTrashed ? 'Undo Trash' : 'Stage for Trash'}</span>
                            </button>
                          )}
                        </>
                      ) : (
                        <>
                          {onPickWinner && assets.length >= 2 && (
                            <button
                              type="button"
                              disabled={actionBusy}
                              data-testid={`compare-pick-reject-others-${asset.id}`}
                              onClick={(e) => {
                                e.stopPropagation();
                                void handlePickWinnerClick(asset, true);
                              }}
                              className="inline-flex items-center gap-1 px-2.5 py-1.5 text-[11px] font-semibold bg-emerald-500 text-[#0d1410] hover:bg-emerald-400 disabled:opacity-45 transition-colors mm-radius"
                            >
                              <Check className="w-3 h-3" />
                              <span>Pick This &amp; Reject Others</span>
                            </button>
                          )}
                          {onRejectAsset && (
                            <button
                              type="button"
                              disabled={actionBusy}
                              data-testid={`compare-reject-${asset.id}`}
                              onClick={(e) => {
                                e.stopPropagation();
                                void handleRejectOne(asset);
                              }}
                              className="inline-flex items-center gap-1 px-2.5 py-1.5 text-[11px] font-medium border border-[var(--mm-danger)]/45 bg-[var(--mm-danger)]/10 text-[var(--mm-danger)] hover:bg-[var(--mm-danger)]/20 disabled:opacity-45 transition-colors mm-radius"
                            >
                              <XCircle className="w-3 h-3" />
                              <span>{isRejected ? 'Rejected' : 'Reject'}</span>
                            </button>
                          )}
                        </>
                      )}
                    </div>
                  </div>
                </article>
              );
            })}
          </div>

          {/* Alternate Filmstrip when in Anchor Best 2-pane mode */}
          {anchorBestMode && alternateAssets.length > 1 && (
            <div
              data-testid="compare-anchor-filmstrip"
              className="flex items-center justify-center gap-2 pt-1 overflow-x-auto"
            >
              <span className="text-[10px] uppercase tracking-wider text-[var(--mm-fg-muted)] mr-1">
                Alternates ({alternateIndex + 1}/{alternateAssets.length}):
              </span>
              {alternateAssets.map((alt, idx) => {
                const isActive = idx === alternateIndex;
                return (
                  <button
                    key={alt.id}
                    type="button"
                    onClick={() => setAlternateIndex(idx)}
                    className={`w-14 h-10 overflow-hidden mm-radius border transition-all shrink-0 ${
                      isActive
                        ? 'border-[var(--mm-accent)] ring-2 ring-[var(--mm-accent)]/60'
                        : 'border-[var(--mm-border)] opacity-70 hover:opacity-100'
                    }`}
                    title={alt.filename}
                  >
                    <img
                      src={fallbackUrl(alt)}
                      alt={alt.filename}
                      className="w-full h-full object-cover"
                    />
                  </button>
                );
              })}
            </div>
          )}

          {/* Hotkey Hint Footer */}
          <div className="pt-1 flex flex-wrap items-center justify-between gap-2 text-[10px] font-mono-tabular text-[var(--mm-fg-muted)]">
            <span>
              Shortcuts: <kbd className="px-1 border border-[var(--mm-border)] rounded">Z</kbd>{' '}
              Eye-Lock 1:1 · <kbd className="px-1 border border-[var(--mm-border)] rounded">F</kbd>{' '}
              Focus Peaking · <kbd className="px-1 border border-[var(--mm-border)] rounded">P</kbd>{' '}
              Pick · <kbd className="px-1 border border-[var(--mm-border)] rounded">X</kbd> Reject ·{' '}
              <kbd className="px-1 border border-[var(--mm-border)] rounded">1–5</kbd> Stars
            </span>
            {eyeLockActive && (
              <span className="text-cyan-300">Drag any zoomed frame to pan all eyes in lockstep</span>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
