import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  Award,
  Check,
  CheckCircle2,
  Clock,
  Columns2,
  ExternalLink,
  Flag,
  Maximize2,
  Minus,
  Plus,
  Sparkles,
  Star,
  Trash2,
  Wand2,
  X,
  XCircle,
  ZoomIn,
} from 'lucide-react';
import type { AssetFlag, AssetSummary } from '../api/types';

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
}

type ZoomMode = 'fit' | '100%';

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
}: CompareSelectedModalProps) {
  const [zoomMode, setZoomMode] = useState<ZoomMode>('fit');
  const [zoomScale, setZoomScale] = useState<number>(1);
  const [zoomCenter, setZoomCenter] = useState<{ x: number; y: number }>({ x: 0.5, y: 0.5 });
  const [anchorBestMode, setAnchorBestMode] = useState<boolean>(false);
  const [alternateIndex, setAlternateIndex] = useState<number>(0);
  const [exactBytes, setExactBytes] = useState<boolean>(false);
  const [isDraggingPan, setIsDraggingPan] = useState<boolean>(false);
  const dragPanRef = useRef<{
    startX: number;
    startY: number;
    originCenter: { x: number; y: number };
    width: number;
    height: number;
  } | null>(null);
  const [fallbackImgIds, setFallbackImgIds] = useState<Set<number>>(() => new Set());
  const [localFlags, setLocalFlags] = useState<Record<number, AssetFlag>>({});
  const [localTrashedIds, setLocalTrashedIds] = useState<Set<number>>(() => new Set());
  const [actionBusy, setActionBusy] = useState(false);
  const [actionFeedback, setActionFeedback] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const viewportRefs = useRef<Map<number, HTMLDivElement>>(new Map());
  const syncingScrollRef = useRef(false);

  const assetIdsKey = useMemo(() => assets.map((a) => a.id).join(','), [assets]);

  // Reset transient modal state whenever opened or target selection changes
  useEffect(() => {
    if (!isOpen) return;
    setZoomMode('fit');
    setZoomScale(1);
    setZoomCenter({ x: 0.5, y: 0.5 });
    setAnchorBestMode(false);
    setAlternateIndex(0);
    setExactBytes(false);
    setIsDraggingPan(false);
    dragPanRef.current = null;
    setFallbackImgIds(new Set());
    setLocalFlags({});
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
      setZoomCenter({ x: 0.5, y: 0.5 });
    } else if (nextCenter) {
      setZoomCenter({
        x: Math.max(0, Math.min(1, nextCenter.x)),
        y: Math.max(0, Math.min(1, nextCenter.y)),
      });
    }
  }, []);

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

  // Close on Escape; step alternates with ArrowLeft/ArrowRight in Anchor Best mode
  useEffect(() => {
    if (!isOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        onClose();
      } else if (anchorBestMode && alternateAssets.length > 1) {
        if (e.key === 'ArrowRight') {
          e.preventDefault();
          setAlternateIndex((i) => (i + 1) % alternateAssets.length);
        } else if (e.key === 'ArrowLeft') {
          e.preventDefault();
          setAlternateIndex((i) => (i - 1 + alternateAssets.length) % alternateAssets.length);
        }
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [isOpen, onClose, anchorBestMode, alternateAssets.length]);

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
    setZoomCenter({
      x: Math.max(0, Math.min(1, drag.originCenter.x - dx)),
      y: Math.max(0, Math.min(1, drag.originCenter.y - dy)),
    });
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
            className={`grid gap-3.5 ${gridClassForCount(visibleAssets.length)}`}
          >
            {visibleAssets.map((asset) => {
              const isSharpest =
                sharpestScore !== null &&
                typeof asset.sharpness_score === 'number' &&
                asset.sharpness_score === sharpestScore;
              const effectiveFlag: AssetFlag = localFlags[asset.id] ?? asset.flag;
              const isTrashed = mode === 'inbox' && isAssetTrashed(asset.id);
              const isRejected = effectiveFlag === 'reject';
              const captureTime = formatCaptureTime(asset.captured_at);
              const byteLabel = formatByteLabel(asset.byte_size ?? asset.file_size, exactBytes);
              const imgSrc = fallbackImgIds.has(asset.id)
                ? fallbackUrl(asset)
                : highResUrl(asset);
              const normalizedTransform =
                zoomScale > 1.01
                  ? `scale(${zoomScale}) translate(${((0.5 - zoomCenter.x) * 100).toFixed(2)}%, ${((0.5 - zoomCenter.y) * 100).toFixed(2)}%)`
                  : undefined;

              const cardBorderClass = isTrashed || isRejected
                ? 'border-[var(--mm-danger)]/70 ring-1 ring-[var(--mm-danger)]/35'
                : effectiveFlag === 'pick'
                  ? 'border-emerald-400/75 ring-1 ring-emerald-400/45'
                  : isSharpest
                    ? 'border-emerald-500/45'
                    : 'border-[var(--mm-border)]';

              return (
                <article
                  key={asset.id}
                  data-testid={`compare-card-${asset.id}`}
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
                      className={`w-full aspect-[4/3] overflow-hidden flex items-center justify-center ${
                        zoomMode === '100%'
                          ? isDraggingPan
                            ? 'cursor-grabbing'
                            : 'cursor-grab'
                          : 'cursor-zoom-in'
                      }`}
                    >
                      <img
                        src={imgSrc}
                        alt={asset.filename}
                        draggable={false}
                        data-testid={`compare-img-${asset.id}`}
                        data-zoom-mode={zoomMode}
                        style={{
                          transform: normalizedTransform,
                          transformOrigin: 'center center',
                          transition: isDraggingPan ? 'none' : 'transform 120ms ease-out',
                        }}
                        onError={() => {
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
                        onClick={() => {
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
                        {asset.rating > 0 && (
                          <span
                            data-testid={`compare-rating-${asset.id}`}
                            className="inline-flex items-center gap-0.5 px-1.5 py-0.5 text-[10px] font-mono-tabular bg-amber-500/15 border border-amber-400/35 text-amber-300 rounded shrink-0"
                          >
                            <Star className="w-2.5 h-2.5 fill-amber-300" />
                            <span>{asset.rating}</span>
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
                            onClick={() => setExactBytes((v) => !v)}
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
                          onClick={() => void handlePickWinnerClick(asset, false)}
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
                              onClick={() => void handlePickWinnerClick(asset, true)}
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
                              onClick={() => handleToggleTrashOne(asset)}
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
                              onClick={() => void handlePickWinnerClick(asset, true)}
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
                              onClick={() => void handleRejectOne(asset)}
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
        </div>
      </div>
    </div>
  );
}
