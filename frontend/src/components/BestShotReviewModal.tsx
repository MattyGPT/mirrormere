import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  Award,
  Check,
  CheckCircle2,
  Crosshair,
  Crown,
  ExternalLink,
  FastForward,
  Loader2,
  ScanEye,
  Sparkles,
  Star,
  Trash2,
  Wand2,
  X,
  XCircle,
} from 'lucide-react';
import { apiClient } from '../api/client';
import type {
  AssetDetail,
  AssetFlag,
  AssetSummary,
  CloudBurstScoreRankingItem,
  CloudBurstScoreResult,
} from '../api/types';
import { formatCloudModelName, formatCloudProvider } from '../utils/labels';
import {
  DEFAULT_EYE_FOCUS_ANCHOR,
  type EyeFocusAnchor,
  extractEyeFocusCenter,
  FocusPeakingCanvas,
  isEditableKeyboardTarget,
} from './CompareSelectedModal';

export interface BestShotReviewModalProps {
  open: boolean;
  approvalId?: number | null;
  assets: AssetSummary[];
  burstGroupId?: number | null;
  initialResult?: CloudBurstScoreResult | null;
  sourceContext?: 'loupe' | 'inbox' | 'timeline' | 'folders' | 'duplicates';
  pollIntervalMs?: number;
  onClose: () => void;
  onResultReady?: (result: CloudBurstScoreResult) => void;
  onOpenWinnerInLoupe?: (winnerAsset: AssetSummary, allAssets: AssetSummary[]) => void;
  onAssetsPatched?: (assetIds: number[], patch: { flag?: AssetFlag; rating?: number }) => void;
  onStageOthersForTrash?: (otherAssetIds: number[], winnerAssetId: number) => void;
  onSynthesizeBest?: (
    winnerAsset: AssetSummary,
    allAssets: AssetSummary[],
    burstGroupId?: number | null,
  ) => void;
}

const POLL_TIMEOUT_MS = 120_000;

function formatShortCapture(iso: string | null | undefined): string {
  if (!iso) return '—';
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return iso;
  return parsed.toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    year: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
    second: '2-digit',
  });
}

function previewUrlForAsset(asset: AssetSummary): string {
  return asset.grid_url || asset.micro_url || `/media/proxy/${asset.id}/grid_640`;
}

function largePreviewUrlForAsset(asset: AssetSummary): string {
  return `/media/proxy/${asset.id}/loupe_2560`;
}

function originalUrlForAsset(asset: AssetSummary, map: Record<number, string>): string {
  const fromMap = map[asset.id];
  if (fromMap) return fromMap;
  const fromDetail = (asset as Partial<AssetDetail>).original_url;
  if (fromDetail) return fromDetail;
  return `/media/original/${asset.id}`;
}

export function BestShotReviewModal({
  open,
  approvalId = null,
  assets,
  burstGroupId = null,
  initialResult = null,
  sourceContext,
  pollIntervalMs = 1500,
  onClose,
  onResultReady,
  onOpenWinnerInLoupe,
  onAssetsPatched,
  onStageOthersForTrash,
  onSynthesizeBest,
}: BestShotReviewModalProps) {
  const [pollStatus, setPollStatus] = useState<'pending' | 'running' | 'succeeded' | 'failed'>(
    initialResult ? 'succeeded' : 'pending',
  );
  const [result, setResult] = useState<CloudBurstScoreResult | null>(initialResult);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [previewAssetId, setPreviewAssetId] = useState<number | null>(
    initialResult?.best_asset_id ?? assets[0]?.id ?? null,
  );
  const [largeImgFallbackIds, setLargeImgFallbackIds] = useState<Set<number>>(() => new Set());
  const [origFailedIds, setOrigFailedIds] = useState<Set<number>>(() => new Set());
  const [localFlags, setLocalFlags] = useState<Record<number, AssetFlag>>({});
  const [localRatings, setLocalRatings] = useState<Record<number, number>>({});
  const [actionBusy, setActionBusy] = useState(false);
  const [actionFeedback, setActionFeedback] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [retrySeq, setRetrySeq] = useState(0);

  // Eye-Lock 1:1 + Focus Peaking + Auto-Advance Burst Culling state
  const [eyeLockActive, setEyeLockActive] = useState(false);
  const [eyeAnchors, setEyeAnchors] = useState<Record<number, EyeFocusAnchor>>({});
  const [eyePanDelta, setEyePanDelta] = useState<{ x: number; y: number }>({ x: 0, y: 0 });
  const [originalUrlMap, setOriginalUrlMap] = useState<Record<number, string>>({});
  const [focusPeaking, setFocusPeaking] = useState(false);
  const [autoAdvance, setAutoAdvance] = useState(true);
  const [isDraggingPan, setIsDraggingPan] = useState(false);

  const mainImgRef = useRef<HTMLImageElement | null>(null);
  const stripImgRefs = useRef<Map<number, HTMLImageElement>>(new Map());
  const fetchedDetailIdsRef = useRef<Set<number>>(new Set());
  const dragPanRef = useRef<{
    startX: number;
    startY: number;
    originEyeDelta: { x: number; y: number };
    width: number;
    height: number;
  } | null>(null);

  const onResultReadyRef = useRef(onResultReady);
  onResultReadyRef.current = onResultReady;
  const notifiedApprovalRef = useRef<string | null>(null);

  // Sync state when modal opens or switches target
  useEffect(() => {
    if (!open) return;
    setActionBusy(false);
    setActionFeedback(null);
    setActionError(null);
    setLocalFlags({});
    setLocalRatings({});
    setLargeImgFallbackIds(new Set());
    setOrigFailedIds(new Set());
    setEyeLockActive(false);
    setEyeAnchors({});
    setEyePanDelta({ x: 0, y: 0 });
    setOriginalUrlMap({});
    setFocusPeaking(false);
    setIsDraggingPan(false);
    dragPanRef.current = null;
    fetchedDetailIdsRef.current = new Set();

    if (initialResult) {
      setResult(initialResult);
      setPollStatus('succeeded');
      setErrorMsg(null);
      setPreviewAssetId(initialResult.best_asset_id);
      notifiedApprovalRef.current = `initial:${initialResult.best_asset_id}`;
    } else {
      setResult(null);
      setPollStatus('pending');
      setErrorMsg(null);
      setPreviewAssetId(assets[0]?.id ?? null);
      notifiedApprovalRef.current = null;
    }
  }, [open, approvalId, initialResult]);

  // Poll GET /api/cloud/approvals/{approvalId}/result every 1.5s until succeeded or failed
  useEffect(() => {
    if (!open || initialResult || approvalId === null || approvalId === undefined) return;

    let cancelled = false;
    let inFlight = false;
    let timerId: number | null = null;
    const startedAt = Date.now();

    const stopPolling = () => {
      if (timerId !== null) {
        window.clearInterval(timerId);
        timerId = null;
      }
    };

    const pollOnce = async () => {
      if (cancelled || inFlight) return;
      if (Date.now() - startedAt > POLL_TIMEOUT_MS) {
        stopPolling();
        if (!cancelled) {
          setPollStatus('failed');
          setErrorMsg('Timed out waiting for AI Best Shot result. Check Pipeline status or retry.');
        }
        return;
      }
      inFlight = true;
      try {
        const res = await apiClient.getCloudApprovalResult(approvalId);
        if (cancelled) return;
        setPollStatus(res.status);
        if (res.status === 'succeeded' && res.result && 'best_asset_id' in res.result) {
          stopPolling();
          setResult(res.result);
          setErrorMsg(null);
          setPreviewAssetId(res.result.best_asset_id);
          const key = `approval:${approvalId}`;
          if (notifiedApprovalRef.current !== key) {
            notifiedApprovalRef.current = key;
            onResultReadyRef.current?.(res.result);
          }
        } else if (res.status === 'failed') {
          stopPolling();
          setErrorMsg(res.error || 'AI Best Shot scoring failed.');
        }
      } catch (err) {
        if (!cancelled && Date.now() - startedAt > POLL_TIMEOUT_MS) {
          stopPolling();
          setPollStatus('failed');
          setErrorMsg(err instanceof Error ? err.message : String(err));
        }
      } finally {
        inFlight = false;
      }
    };

    void pollOnce();
    timerId = window.setInterval(() => {
      void pollOnce();
    }, Math.max(250, pollIntervalMs));

    return () => {
      cancelled = true;
      stopPolling();
    };
  }, [open, approvalId, initialResult, pollIntervalMs, retrySeq]);

  const assetsById = useMemo(() => {
    const map = new Map<number, AssetSummary>();
    for (const a of assets) {
      map.set(a.id, a);
    }
    return map;
  }, [assets]);

  const rankingById = useMemo(() => {
    const map = new Map<number, CloudBurstScoreRankingItem>();
    for (const entry of result?.ranking ?? []) {
      map.set(entry.asset_id, entry);
    }
    return map;
  }, [result]);

  const orderedAssets = useMemo(() => {
    const baseList: AssetSummary[] = [];
    const seen = new Set<number>();

    const addIfPresent = (id: number) => {
      if (seen.has(id)) return;
      const found = assetsById.get(id);
      if (found) {
        seen.add(id);
        baseList.push(found);
      }
    };

    if (result) {
      addIfPresent(result.best_asset_id);
      for (const entry of result.ranking ?? []) {
        addIfPresent(entry.asset_id);
      }
      for (const id of result.asset_ids ?? []) {
        addIfPresent(id);
      }
    }
    for (const a of assets) {
      addIfPresent(a.id);
    }
    return baseList;
  }, [assets, assetsById, result]);

  const winnerAsset = useMemo(() => {
    if (!result) return null;
    return assetsById.get(result.best_asset_id) ?? orderedAssets[0] ?? null;
  }, [result, assetsById, orderedAssets]);

  const otherAssets = useMemo(() => {
    if (!winnerAsset) return [];
    return orderedAssets.filter((a) => a.id !== winnerAsset.id);
  }, [orderedAssets, winnerAsset]);

  const inspectedAsset = useMemo(() => {
    if (previewAssetId !== null) {
      const found = orderedAssets.find((a) => a.id === previewAssetId);
      if (found) return found;
    }
    return winnerAsset ?? orderedAssets[0] ?? null;
  }, [previewAssetId, orderedAssets, winnerAsset]);

  const hydrateEyeAnchors = useCallback(() => {
    const immediate: Record<number, EyeFocusAnchor> = {};
    const toFetch: AssetSummary[] = [];
    for (const a of orderedAssets) {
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

    for (const a of toFetch) {
      fetchedDetailIdsRef.current.add(a.id);
      void Promise.resolve(apiClient.getAsset(a.id))
        .then((detail) => {
          if (!detail) return;
          setEyeAnchors((prev) => ({ ...prev, [a.id]: extractEyeFocusCenter(detail.faces) }));
          if (detail.original_url) {
            setOriginalUrlMap((prev) => ({ ...prev, [a.id]: detail.original_url! }));
          }
        })
        .catch(() => {
          // Safe fallback to (0.5, 0.42)
        });
    }
  }, [orderedAssets, eyeAnchors]);

  const handleToggleEyeLock = useCallback(() => {
    setEyeLockActive((prev) => {
      const next = !prev;
      setEyePanDelta({ x: 0, y: 0 });
      if (next) hydrateEyeAnchors();
      return next;
    });
  }, [hydrateEyeAnchors]);

  const commitQuickCull = useCallback(
    async (patch: { flag?: AssetFlag; rating?: number }) => {
      if (!inspectedAsset || actionBusy) return;
      setActionBusy(true);
      setActionError(null);
      try {
        await apiClient.patchAsset(inspectedAsset.id, patch);
        if (patch.flag !== undefined) {
          setLocalFlags((prev) => ({ ...prev, [inspectedAsset.id]: patch.flag! }));
        }
        if (patch.rating !== undefined) {
          setLocalRatings((prev) => ({ ...prev, [inspectedAsset.id]: patch.rating! }));
        }
        onAssetsPatched?.([inspectedAsset.id], patch);

        const label =
          patch.flag === 'pick'
            ? `Picked ${inspectedAsset.filename}`
            : patch.flag === 'reject'
              ? `Rejected ${inspectedAsset.filename}`
              : `Rated ${inspectedAsset.filename} ${patch.rating}★`;

        if (autoAdvance && orderedAssets.length > 1) {
          const curIdx = orderedAssets.findIndex((a) => a.id === inspectedAsset.id);
          const nextShot = orderedAssets[curIdx + 1];
          if (nextShot) {
            setPreviewAssetId(nextShot.id);
            setActionFeedback(`${label} · Advanced to ${nextShot.filename}`);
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
    [inspectedAsset, actionBusy, autoAdvance, orderedAssets, onAssetsPatched],
  );

  // Hotkeys: Escape, Z (Eye-Lock 1:1), F (Focus Peaking), P/X/1-5 (Auto-Advance Cull), Arrows
  useEffect(() => {
    if (!open) return;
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
      if (orderedAssets.length > 1 && inspectedAsset) {
        const idx = orderedAssets.findIndex((a) => a.id === inspectedAsset.id);
        if (e.key === 'ArrowRight' && idx >= 0 && idx + 1 < orderedAssets.length) {
          e.preventDefault();
          setPreviewAssetId(orderedAssets[idx + 1]!.id);
        } else if (e.key === 'ArrowLeft' && idx > 0) {
          e.preventDefault();
          setPreviewAssetId(orderedAssets[idx - 1]!.id);
        }
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, onClose, handleToggleEyeLock, commitQuickCull, orderedAssets, inspectedAsset]);

  if (!open) return null;

  const effectiveBurstGroupId = result?.burst_group_id ?? burstGroupId ?? null;
  const inspectedIsWinner = Boolean(
    winnerAsset && inspectedAsset && inspectedAsset.id === winnerAsset.id,
  );
  const inspectedRanking = inspectedAsset ? rankingById.get(inspectedAsset.id) ?? null : null;
  const winnerFlag: AssetFlag = winnerAsset
    ? (localFlags[winnerAsset.id] ?? winnerAsset.flag)
    : 'none';
  const inspectedFlag: AssetFlag = inspectedAsset
    ? (localFlags[inspectedAsset.id] ?? inspectedAsset.flag)
    : 'none';
  const inspectedRating = inspectedAsset
    ? (localRatings[inspectedAsset.id] ?? inspectedAsset.rating)
    : 0;

  const providerLabel = result?.provider ? formatCloudProvider(result.provider) : null;
  const modelLabel = result?.model_id
    ? result.provider === 'gemini'
      ? formatCloudModelName(result.model_id)
      : result.model_id
    : null;

  const eyeLockScale = eyeLockActive ? 3 : 1;
  const transformForAsset = (assetId: number): { transform?: string; centerStr: string } => {
    const anchor = eyeAnchors[assetId] ?? DEFAULT_EYE_FOCUS_ANCHOR;
    const cx = Math.max(0, Math.min(1, anchor.x + eyePanDelta.x));
    const cy = Math.max(0, Math.min(1, anchor.y + eyePanDelta.y));
    const centerStr = `${cx.toFixed(2)},${cy.toFixed(2)}`;
    if (!eyeLockActive) return { transform: undefined, centerStr };
    return {
      transform: `scale(${eyeLockScale}) translate(${((0.5 - cx) * 100).toFixed(2)}%, ${((0.5 - cy) * 100).toFixed(2)}%)`,
      centerStr,
    };
  };

  const handleEyePanStart = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!eyeLockActive) return;
    const rect = e.currentTarget.getBoundingClientRect();
    e.preventDefault();
    dragPanRef.current = {
      startX: e.clientX,
      startY: e.clientY,
      originEyeDelta: eyePanDelta,
      width: Math.max(1, rect.width),
      height: Math.max(1, rect.height),
    };
    setIsDraggingPan(true);
  };

  const handleEyePanMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const drag = dragPanRef.current;
    if (!drag) return;
    const dx = (e.clientX - drag.startX) / (drag.width * eyeLockScale);
    const dy = (e.clientY - drag.startY) / (drag.height * eyeLockScale);
    setEyePanDelta({
      x: Math.max(-0.5, Math.min(0.5, drag.originEyeDelta.x - dx)),
      y: Math.max(-0.5, Math.min(0.5, drag.originEyeDelta.y - dy)),
    });
  };

  const handleEyePanEnd = () => {
    dragPanRef.current = null;
    setIsDraggingPan(false);
  };

  const handlePickWinner = async () => {
    if (!winnerAsset || actionBusy) return;
    setActionBusy(true);
    setActionError(null);
    setActionFeedback(null);
    try {
      await apiClient.patchAsset(winnerAsset.id, { flag: 'pick' });
      setLocalFlags((prev) => ({ ...prev, [winnerAsset.id]: 'pick' }));
      onAssetsPatched?.([winnerAsset.id], { flag: 'pick' });
      setActionFeedback(`Marked ${winnerAsset.filename} as Pick.`);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setActionBusy(false);
    }
  };

  const handlePickWinnerAndRejectOthers = async () => {
    if (!winnerAsset || actionBusy) return;
    setActionBusy(true);
    setActionError(null);
    setActionFeedback(null);
    try {
      const otherIds = otherAssets.map((a) => a.id);
      await Promise.all([
        apiClient.patchAsset(winnerAsset.id, { flag: 'pick' }),
        ...otherIds.map((id) => apiClient.patchAsset(id, { flag: 'reject' })),
      ]);
      setLocalFlags((prev) => {
        const next = { ...prev, [winnerAsset.id]: 'pick' as AssetFlag };
        for (const id of otherIds) {
          next[id] = 'reject';
        }
        return next;
      });
      onAssetsPatched?.([winnerAsset.id], { flag: 'pick' });
      if (otherIds.length > 0) {
        onAssetsPatched?.(otherIds, { flag: 'reject' });
      }
      setActionFeedback(
        otherIds.length > 0
          ? `Picked ${winnerAsset.filename} & rejected ${otherIds.length} other ${otherIds.length === 1 ? 'shot' : 'shots'}.`
          : `Picked ${winnerAsset.filename}.`,
      );
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setActionBusy(false);
    }
  };

  const handleStageOthersForTrash = async () => {
    if (!winnerAsset || !onStageOthersForTrash || actionBusy) return;
    const otherIds = otherAssets.map((a) => a.id);
    if (otherIds.length === 0) return;
    setActionBusy(true);
    setActionError(null);
    setActionFeedback(null);
    try {
      await apiClient.patchAsset(winnerAsset.id, { flag: 'pick' });
      setLocalFlags((prev) => ({ ...prev, [winnerAsset.id]: 'pick' }));
      onAssetsPatched?.([winnerAsset.id], { flag: 'pick' });
      onStageOthersForTrash(otherIds, winnerAsset.id);
      setActionFeedback(
        `Picked ${winnerAsset.filename} & staged ${otherIds.length} other ${otherIds.length === 1 ? 'shot' : 'shots'} for Trash.`,
      );
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setActionBusy(false);
    }
  };

  const inspectedImgSrc = inspectedAsset
    ? eyeLockActive && !origFailedIds.has(inspectedAsset.id)
      ? originalUrlForAsset(inspectedAsset, originalUrlMap)
      : largeImgFallbackIds.has(inspectedAsset.id)
        ? previewUrlForAsset(inspectedAsset)
        : largePreviewUrlForAsset(inspectedAsset)
    : '';
  const inspectedTransformInfo = inspectedAsset
    ? transformForAsset(inspectedAsset.id)
    : { transform: undefined, centerStr: '0.50,0.42' };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 backdrop-blur-xs p-4"
      role="dialog"
      aria-modal="true"
      aria-label="AI Best Shot Review"
      data-testid="best-shot-review-modal"
      data-eye-lock={eyeLockActive ? 'true' : 'false'}
      data-focus-peaking={focusPeaking ? 'true' : 'false'}
      onClick={onClose}
    >
      <div
        className="w-full max-w-4xl max-h-[92vh] flex flex-col border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-2xl mm-radius overflow-hidden text-xs text-[var(--mm-fg)]"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="px-4 py-3 border-b border-[var(--mm-border)] flex flex-wrap items-center justify-between gap-2.5 bg-[var(--mm-bg)]/60">
          <div className="flex items-center gap-2.5 min-w-0">
            <span className="w-7 h-7 rounded-full bg-emerald-500/15 border border-emerald-400/50 text-emerald-300 flex items-center justify-center shrink-0">
              <Crown className="w-4 h-4" />
            </span>
            <div className="min-w-0">
              <div className="flex items-center gap-2 flex-wrap">
                <h2 className="text-sm font-semibold tracking-tight">AI Best Shot Review</h2>
                <span className="px-2 py-0.5 text-[10px] font-mono-tabular border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)] mm-radius">
                  {orderedAssets.length} {orderedAssets.length === 1 ? 'shot' : 'shots'}
                </span>
                {(providerLabel || modelLabel) && (
                  <span
                    data-testid="best-shot-model-badge"
                    className="inline-flex items-center gap-1 px-2 py-0.5 text-[10px] border border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] mm-radius truncate max-w-[260px]"
                  >
                    <Sparkles className="w-2.5 h-2.5 shrink-0" />
                    <span className="truncate">
                      {[providerLabel, modelLabel].filter(Boolean).join(' · ')}
                    </span>
                  </span>
                )}
              </div>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            {result && (
              <>
                <button
                  type="button"
                  data-testid="best-shot-eye-lock-btn"
                  aria-pressed={eyeLockActive}
                  onClick={handleToggleEyeLock}
                  title="Zoom all burst frames 1:1 locked to detected eyes/faces (Hotkey: Z)"
                  className={`inline-flex items-center gap-1 h-7 px-2 text-[11px] font-medium border mm-radius transition-colors ${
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
                  data-testid="best-shot-focus-peaking-btn"
                  aria-pressed={focusPeaking}
                  onClick={() => setFocusPeaking((v) => !v)}
                  title="Highlight sharpest edges in neon cyan/red (Hotkey: F)"
                  className={`inline-flex items-center gap-1 h-7 px-2 text-[11px] font-medium border mm-radius transition-colors ${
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
                  data-testid="best-shot-auto-advance-btn"
                  aria-pressed={autoAdvance}
                  onClick={() => setAutoAdvance((v) => !v)}
                  title="Auto-advance to the next shot when pressing P, X, or 1–5"
                  className={`inline-flex items-center gap-1 h-7 px-2 text-[11px] font-medium border mm-radius transition-colors ${
                    autoAdvance
                      ? 'border-emerald-400/60 bg-emerald-500/15 text-emerald-300'
                      : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                  }`}
                >
                  <FastForward className="w-3 h-3" />
                  <span>Auto-Advance</span>
                </button>
              </>
            )}

            <button
              type="button"
              onClick={onClose}
              aria-label="Close AI Best Shot Review"
              data-testid="best-shot-close-btn"
              className="p-1.5 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:bg-[var(--mm-bg-elevated)] mm-radius shrink-0"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto p-4 space-y-4">
          {/* State 1: Analyzing / Polling Spinner */}
          {!result && pollStatus !== 'failed' && (
            <div
              data-testid="best-shot-analyzing"
              className="py-10 px-4 flex flex-col items-center justify-center text-center space-y-4"
            >
              <div className="relative w-14 h-14 rounded-full border border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/12 flex items-center justify-center">
                <Loader2 className="w-7 h-7 text-[var(--mm-accent)] animate-spin" />
              </div>
              <div className="space-y-1">
                <h3 className="text-base font-semibold text-[var(--mm-fg)]">
                  Analyzing {orderedAssets.length}{' '}
                  {orderedAssets.length === 1 ? 'shot' : 'shots'} with AI…
                </h3>
                <p className="text-xs text-[var(--mm-fg-muted)] max-w-md">
                  Comparing sharpness, open eyes, facial expressions, and framing using
                  EXIF-stripped previews. This usually takes 3–5 seconds.
                </p>
              </div>

              {orderedAssets.length > 0 && (
                <div className="flex items-center justify-center gap-2 flex-wrap pt-2">
                  {orderedAssets.slice(0, 8).map((a) => (
                    <div
                      key={a.id}
                      className="w-16 h-12 overflow-hidden mm-radius border border-[var(--mm-border)] bg-[var(--mm-bg)] opacity-85"
                    >
                      <img
                        src={a.micro_url || a.grid_url || `/media/proxy/${a.id}/micro_320`}
                        alt={a.filename}
                        className="w-full h-full object-cover"
                      />
                    </div>
                  ))}
                </div>
              )}

              <span className="text-[11px] font-mono-tabular text-[var(--mm-fg-muted)]">
                Status: {pollStatus === 'running' ? 'Scoring in progress…' : 'Queued for AI…'}
              </span>
            </div>
          )}

          {/* State 2: Failed */}
          {!result && pollStatus === 'failed' && (
            <div
              data-testid="best-shot-error"
              className="py-8 px-4 flex flex-col items-center justify-center text-center space-y-3"
            >
              <div className="w-11 h-11 rounded-full bg-[var(--mm-danger)]/15 border border-[var(--mm-danger)]/50 text-[var(--mm-danger)] flex items-center justify-center">
                <AlertTriangle className="w-5 h-5" />
              </div>
              <div className="space-y-1 max-w-md">
                <h3 className="text-sm font-semibold text-[var(--mm-danger)]">
                  Could not complete AI Best Shot review
                </h3>
                <p className="text-xs text-[var(--mm-fg-muted)]">
                  {errorMsg || 'An unexpected error occurred while scoring these photos.'}
                </p>
              </div>
              {approvalId !== null && (
                <button
                  type="button"
                  onClick={() => {
                    setPollStatus('pending');
                    setErrorMsg(null);
                    setRetrySeq((s) => s + 1);
                  }}
                  className="px-3 py-1.5 text-xs font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] mm-radius"
                >
                  Check Again
                </button>
              )}
            </div>
          )}

          {/* State 3: Winner Banner + Rationale + Side-by-Side Comparison Strip */}
          {result && winnerAsset && inspectedAsset && (
            <>
              {/* AI Pick Winner Banner */}
              <div
                data-testid="best-shot-winner-banner"
                className="grid grid-cols-1 md:grid-cols-12 gap-4 p-3.5 border border-emerald-500/35 bg-gradient-to-br from-emerald-950/35 via-[var(--mm-bg)]/85 to-[var(--mm-bg)]/95 mm-radius"
              >
                {/* Large Crisp Preview */}
                <div className="md:col-span-7 flex flex-col gap-2">
                  <div
                    onPointerDown={handleEyePanStart}
                    onPointerMove={handleEyePanMove}
                    onPointerUp={handleEyePanEnd}
                    onPointerCancel={handleEyePanEnd}
                    data-testid="best-shot-main-viewport"
                    data-eye-center={inspectedTransformInfo.centerStr}
                    className={`relative aspect-[4/3] w-full overflow-hidden mm-radius border border-[var(--mm-border)] bg-black/70 flex items-center justify-center ${
                      eyeLockActive ? (isDraggingPan ? 'cursor-grabbing' : 'cursor-grab') : ''
                    }`}
                  >
                    <img
                      ref={mainImgRef}
                      src={inspectedImgSrc}
                      crossOrigin="anonymous"
                      draggable={false}
                      onError={() => {
                        if (eyeLockActive && !origFailedIds.has(inspectedAsset.id)) {
                          setOrigFailedIds((prev) => {
                            const next = new Set(prev);
                            next.add(inspectedAsset.id);
                            return next;
                          });
                          return;
                        }
                        setLargeImgFallbackIds((prev) => {
                          if (prev.has(inspectedAsset.id)) return prev;
                          const next = new Set(prev);
                          next.add(inspectedAsset.id);
                          return next;
                        });
                      }}
                      alt={inspectedAsset.filename}
                      data-testid="best-shot-main-preview"
                      data-eye-lock={eyeLockActive ? 'true' : 'false'}
                      style={{
                        transform: inspectedTransformInfo.transform,
                        transformOrigin: 'center center',
                        transition: isDraggingPan ? 'none' : 'transform 120ms ease-out',
                      }}
                      className="w-full h-full object-contain select-none"
                    />
                    <FocusPeakingCanvas
                      assetId={inspectedAsset.id}
                      getImageEl={() => mainImgRef.current}
                      active={focusPeaking}
                      imgSrc={inspectedImgSrc}
                      transform={inspectedTransformInfo.transform}
                      transition={isDraggingPan ? 'none' : 'transform 120ms ease-out'}
                      testIdPrefix="best-shot-main"
                    />

                    {/* Top-left AI Pick / Comparing Badge */}
                    <div className="absolute top-2.5 left-2.5 z-10 flex flex-wrap items-center gap-1.5">
                      {inspectedIsWinner ? (
                        <span
                          data-testid="best-shot-winner-badge"
                          className="inline-flex items-center gap-1.5 px-2.5 py-1 text-[11px] font-semibold bg-gradient-to-r from-emerald-500 to-amber-400 text-[#0c120e] rounded-full shadow-lg"
                        >
                          <Crown className="w-3.5 h-3.5" />
                          <span>AI Pick</span>
                        </span>
                      ) : (
                        <>
                          <span className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-medium bg-black/75 border border-white/20 text-white rounded-full">
                            <span>Comparing Other Shot</span>
                          </span>
                          <button
                            type="button"
                            onClick={() => setPreviewAssetId(winnerAsset.id)}
                            className="inline-flex items-center gap-1 px-2 py-1 text-[11px] font-semibold bg-emerald-500/90 text-[#0c120e] hover:bg-emerald-400 rounded-full shadow"
                          >
                            <Crown className="w-3 h-3" />
                            <span>Back to AI Pick</span>
                          </button>
                        </>
                      )}
                      {eyeLockActive && (
                        <span className="inline-flex items-center gap-1 px-2 py-0.5 text-[10px] font-mono-tabular font-semibold border border-cyan-400/60 bg-cyan-950/85 text-cyan-200 rounded-full shadow">
                          <ScanEye className="w-3 h-3" />
                          <span>1:1 Eye-Lock</span>
                        </span>
                      )}
                    </div>

                    {/* Top-right Flag / Rating indicators */}
                    <div className="absolute top-2.5 right-2.5 z-10 flex items-center gap-1">
                      {inspectedRating > 0 && (
                        <span
                          data-testid={`best-shot-preview-rating-${inspectedAsset.id}`}
                          className="inline-flex items-center gap-0.5 px-2 py-0.5 text-[10px] font-mono-tabular font-semibold bg-amber-500/90 text-[#11121a] rounded-full shadow"
                        >
                          <Star className="w-2.5 h-2.5 fill-[#11121a]" />
                          <span>{inspectedRating}</span>
                        </span>
                      )}
                      {inspectedFlag !== 'none' && (
                        <span
                          data-testid={`best-shot-preview-flag-${inspectedAsset.id}`}
                          className={`inline-flex items-center gap-1 px-2 py-0.5 text-[10px] font-semibold uppercase rounded-full shadow ${
                            inspectedFlag === 'pick'
                              ? 'bg-emerald-500/90 text-[#0c120e]'
                              : 'bg-rose-500/90 text-white'
                          }`}
                        >
                          {inspectedFlag === 'pick' ? (
                            <Check className="w-3 h-3" />
                          ) : (
                            <XCircle className="w-3 h-3" />
                          )}
                          <span>{inspectedFlag}</span>
                        </span>
                      )}
                    </div>
                  </div>
                </div>

                {/* Winner Details & Full AI Rationale */}
                <div className="md:col-span-5 flex flex-col justify-between gap-3 min-w-0">
                  <div className="space-y-3">
                    {/* Metadata Header */}
                    <div className="space-y-1">
                      <div className="flex items-center gap-1.5 text-[10px] uppercase tracking-wider font-semibold text-emerald-300">
                        <Award className="w-3.5 h-3.5" />
                        <span>{inspectedIsWinner ? 'Winning Shot' : 'Candidate Shot'}</span>
                      </div>
                      <h3
                        data-testid="best-shot-inspected-filename"
                        className="text-sm font-semibold font-mono-tabular text-[var(--mm-fg)] truncate"
                        title={inspectedAsset.filename}
                      >
                        {inspectedAsset.filename}
                      </h3>
                      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-[var(--mm-fg-muted)] font-mono-tabular">
                        <span>{formatShortCapture(inspectedAsset.captured_at)}</span>
                        {inspectedAsset.sharpness_score !== undefined &&
                          inspectedAsset.sharpness_score !== null && (
                            <span>Sharpness {inspectedAsset.sharpness_score.toFixed(2)}</span>
                          )}
                        {inspectedAsset.width && inspectedAsset.height && (
                          <span>
                            {inspectedAsset.width}×{inspectedAsset.height}
                          </span>
                        )}
                      </div>
                    </div>

                    {/* Full AI Rationale Prose */}
                    <div className="p-3 border border-emerald-500/30 bg-[var(--mm-bg-elevated)]/90 mm-radius space-y-1.5">
                      <div className="flex items-center gap-1.5 text-[11px] font-semibold text-emerald-300">
                        <Sparkles className="w-3.5 h-3.5" />
                        <span>Why AI Picked {winnerAsset.filename}</span>
                      </div>
                      <p
                        data-testid="best-shot-rationale"
                        className="text-xs leading-relaxed text-[var(--mm-fg)] whitespace-pre-wrap"
                      >
                        {result.rationale}
                      </p>
                    </div>

                    {/* Per-frame AI score / note when inspecting a ranked shot */}
                    {inspectedRanking &&
                      (inspectedRanking.score !== null || inspectedRanking.notes) && (
                        <div
                          data-testid="best-shot-frame-note"
                          className="p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/70 mm-radius space-y-1"
                        >
                          <div className="flex items-center justify-between gap-2 text-[11px]">
                            <span className="font-medium text-[var(--mm-fg)]">
                              Frame Assessment ({inspectedAsset.filename})
                            </span>
                            {inspectedRanking.score !== null &&
                              inspectedRanking.score !== undefined && (
                                <span className="font-mono-tabular font-semibold text-[var(--mm-accent)]">
                                  {inspectedRanking.score.toFixed(1)} / 10
                                </span>
                              )}
                          </div>
                          {inspectedRanking.notes && (
                            <p className="text-[11px] text-[var(--mm-fg-muted)] leading-snug">
                              {inspectedRanking.notes}
                            </p>
                          )}
                        </div>
                      )}
                  </div>

                  {/* Action feedback */}
                  {actionFeedback && (
                    <div
                      data-testid="best-shot-action-feedback"
                      className="flex items-center gap-1.5 px-2.5 py-2 text-[11px] border border-emerald-500/45 bg-emerald-500/12 text-emerald-300 mm-radius"
                    >
                      <CheckCircle2 className="w-3.5 h-3.5 shrink-0" />
                      <span>{actionFeedback}</span>
                    </div>
                  )}

                  {actionError && (
                    <div className="flex items-center gap-1.5 px-2.5 py-2 text-[11px] border border-[var(--mm-danger)]/45 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)] mm-radius">
                      <AlertTriangle className="w-3.5 h-3.5 shrink-0" />
                      <span>{actionError}</span>
                    </div>
                  )}
                </div>
              </div>

              {/* Side-by-Side Comparison Strip */}
              <div className="space-y-2">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                    Side-by-Side Comparison · click any shot to inspect
                  </span>
                  <span className="text-[11px] text-[var(--mm-fg-muted)]">
                    1 winner · {otherAssets.length} other{' '}
                    {otherAssets.length === 1 ? 'shot' : 'shots'}
                  </span>
                </div>

                <div
                  data-testid="best-shot-comparison-strip"
                  className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 gap-2.5"
                >
                  {orderedAssets.map((shot, idx) => {
                    const isWinner = shot.id === winnerAsset.id;
                    const isSelected = shot.id === inspectedAsset.id;
                    const shotFlag = localFlags[shot.id] ?? shot.flag;
                    const shotRating = localRatings[shot.id] ?? shot.rating;
                    const rankInfo = rankingById.get(shot.id);
                    const shotTransform = transformForAsset(shot.id);
                    const shotSrc =
                      eyeLockActive && !origFailedIds.has(shot.id)
                        ? originalUrlForAsset(shot, originalUrlMap)
                        : eyeLockActive
                          ? largePreviewUrlForAsset(shot)
                          : previewUrlForAsset(shot);

                    return (
                      <button
                        key={shot.id}
                        type="button"
                        data-testid={`best-shot-card-${shot.id}`}
                        onClick={() => setPreviewAssetId(shot.id)}
                        className={`group text-left overflow-hidden mm-radius border transition-all bg-[var(--mm-bg)] ${
                          isWinner
                            ? isSelected
                              ? 'border-amber-400 ring-2 ring-emerald-400/75 shadow-lg'
                              : 'border-emerald-400/70 hover:border-amber-400'
                            : isSelected
                              ? 'border-[var(--mm-accent)] ring-2 ring-[var(--mm-accent)]/70'
                              : 'border-[var(--mm-border)] hover:border-[var(--mm-accent)]/60 opacity-85 hover:opacity-100'
                        }`}
                      >
                        <div className="relative aspect-[4/3] w-full overflow-hidden bg-black/50">
                          <img
                            ref={(el) => {
                              if (el) {
                                stripImgRefs.current.set(shot.id, el);
                              } else {
                                stripImgRefs.current.delete(shot.id);
                              }
                            }}
                            src={shotSrc}
                            crossOrigin="anonymous"
                            alt={shot.filename}
                            data-testid={`best-shot-card-img-${shot.id}`}
                            data-eye-center={shotTransform.centerStr}
                            style={{
                              transform: shotTransform.transform,
                              transformOrigin: 'center center',
                              transition: isDraggingPan ? 'none' : 'transform 120ms ease-out',
                            }}
                            onError={() => {
                              if (eyeLockActive && !origFailedIds.has(shot.id)) {
                                setOrigFailedIds((prev) => {
                                  const next = new Set(prev);
                                  next.add(shot.id);
                                  return next;
                                });
                              }
                            }}
                            className="w-full h-full object-cover"
                          />
                          <FocusPeakingCanvas
                            assetId={shot.id}
                            getImageEl={() => stripImgRefs.current.get(shot.id) ?? null}
                            active={focusPeaking}
                            imgSrc={shotSrc}
                            transform={shotTransform.transform}
                            transition={isDraggingPan ? 'none' : 'transform 120ms ease-out'}
                            testIdPrefix="best-shot-strip"
                          />
                          {isWinner ? (
                            <span className="absolute top-1.5 left-1.5 z-10 inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] font-semibold bg-gradient-to-r from-emerald-500 to-amber-400 text-[#0c120e] rounded shadow">
                              <Crown className="w-2.5 h-2.5" />
                              <span>Winner</span>
                            </span>
                          ) : (
                            <span className="absolute top-1.5 left-1.5 z-10 px-1.5 py-0.5 text-[10px] font-mono-tabular bg-black/70 text-white/85 rounded">
                              Other #{idx + 1}
                            </span>
                          )}

                          {rankInfo?.score !== null && rankInfo?.score !== undefined && (
                            <span className="absolute top-1.5 right-1.5 z-10 px-1.5 py-0.5 text-[10px] font-mono-tabular bg-black/75 text-amber-300 rounded">
                              {rankInfo.score.toFixed(1)}
                            </span>
                          )}

                          <div className="absolute bottom-1.5 right-1.5 z-10 flex items-center gap-1">
                            {shotRating > 0 && (
                              <span className="inline-flex items-center gap-0.5 px-1 py-0.5 text-[9px] font-mono-tabular font-semibold bg-amber-500/90 text-[#11121a] rounded">
                                <Star className="w-2 h-2 fill-[#11121a]" />
                                {shotRating}
                              </span>
                            )}
                            {shotFlag !== 'none' && (
                              <span
                                className={`px-1.5 py-0.5 text-[9px] font-semibold uppercase rounded ${
                                  shotFlag === 'pick'
                                    ? 'bg-emerald-600/90 text-white'
                                    : 'bg-rose-600/90 text-white'
                                }`}
                              >
                                {shotFlag}
                              </span>
                            )}
                          </div>
                        </div>

                        <div className="p-2 space-y-0.5">
                          <div
                            className="font-mono-tabular text-[11px] font-medium truncate text-[var(--mm-fg)]"
                            title={shot.filename}
                          >
                            {shot.filename}
                          </div>
                          {rankInfo?.notes ? (
                            <div
                              className="text-[10px] text-[var(--mm-fg-muted)] truncate"
                              title={rankInfo.notes}
                            >
                              {rankInfo.notes}
                            </div>
                          ) : shot.sharpness_score !== undefined &&
                            shot.sharpness_score !== null ? (
                            <div className="text-[10px] font-mono-tabular text-[var(--mm-fg-muted)]">
                              Sharpness {shot.sharpness_score.toFixed(2)}
                            </div>
                          ) : null}
                        </div>
                      </button>
                    );
                  })}
                </div>
              </div>
            </>
          )}
        </div>

        {/* Footer 1-Click Actions */}
        <div className="px-4 py-3 border-t border-[var(--mm-border)] bg-[var(--mm-bg)]/70 flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            {result && winnerAsset && onOpenWinnerInLoupe && (
              <button
                type="button"
                data-testid="best-shot-open-loupe-btn"
                onClick={() => {
                  onOpenWinnerInLoupe(winnerAsset, orderedAssets);
                  onClose();
                }}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 mm-radius"
              >
                <ExternalLink className="w-3.5 h-3.5" />
                <span>Open Winner in Loupe</span>
              </button>
            )}

            {result && winnerAsset && (
              <button
                type="button"
                disabled={actionBusy}
                data-testid="best-shot-pick-winner-btn"
                onClick={() => void handlePickWinner()}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium border border-emerald-500/55 bg-emerald-500/15 text-emerald-300 hover:bg-emerald-500/25 disabled:opacity-45 mm-radius"
              >
                <Check className="w-3.5 h-3.5" />
                <span>{winnerFlag === 'pick' ? 'Picked Winner (✓)' : 'Pick Winner (✓)'}</span>
              </button>
            )}

            {result && winnerAsset && otherAssets.length > 0 && (
              <button
                type="button"
                disabled={actionBusy}
                data-testid="best-shot-pick-and-reject-btn"
                onClick={() => void handlePickWinnerAndRejectOthers()}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium border border-[var(--mm-warning)]/55 bg-[var(--mm-warning)]/12 text-[var(--mm-warning)] hover:bg-[var(--mm-warning)]/22 disabled:opacity-45 mm-radius"
              >
                <XCircle className="w-3.5 h-3.5" />
                <span>Pick Winner &amp; Reject Others</span>
              </button>
            )}

            {result &&
              winnerAsset &&
              otherAssets.length > 0 &&
              onStageOthersForTrash &&
              sourceContext === 'inbox' && (
                <button
                  type="button"
                  disabled={actionBusy}
                  data-testid="best-shot-stage-trash-btn"
                  onClick={() => void handleStageOthersForTrash()}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium border border-[var(--mm-danger)]/55 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)] hover:bg-[var(--mm-danger)]/22 disabled:opacity-45 mm-radius"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                  <span>Stage Others for Trash</span>
                </button>
              )}

            {result &&
              winnerAsset &&
              orderedAssets.length >= 2 &&
              onSynthesizeBest && (
                <button
                  type="button"
                  disabled={actionBusy}
                  data-testid="best-shot-synthesize-btn"
                  onClick={() => {
                    onSynthesizeBest(winnerAsset, orderedAssets.slice(0, 6), effectiveBurstGroupId);
                    onClose();
                  }}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium border border-[var(--mm-accent)]/55 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/22 disabled:opacity-45 mm-radius"
                  title="Blend the best expressions and details across these shots using Nano Banana 3"
                >
                  <Wand2 className="w-3.5 h-3.5" />
                  <span>Synthesize Best Take</span>
                </button>
              )}
          </div>

          <button
            type="button"
            onClick={onClose}
            className="px-3 py-1.5 text-xs border border-[var(--mm-border)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
          >
            Close
          </button>
        </div>
      </div>
    </div>
  );
}
