import { useEffect, useRef, useState } from 'react';
import {
  ArrowLeft,
  Camera,
  Check,
  ChevronLeft,
  ChevronRight,
  Crown,
  EyeOff,
  FolderPlus,
  Info,
  Layers,
  MapPin,
  Pause,
  Play,
  RefreshCw,
  ScanFace,
  Sparkles,
  Star,
  UserCheck,
  X,
} from 'lucide-react';
import { apiClient } from '../api/client';
import type {
  AssetDetail,
  AssetFlag,
  AssetSummary,
  BurstFrameItem,
  BurstGroupDetail,
  CollectionOut,
  FaceDetectionOut,
  LocationSource,
  PersonSummaryOut,
} from '../api/types';

interface LoupeViewProps {
  summary: AssetSummary;
  detail: AssetDetail | null;
  loadingDetail: boolean;
  index: number;
  totalCount: number;
  hasPrev: boolean;
  hasNext: boolean;
  inspectorOpen: boolean;
  playToggleSeq: number;
  onClose: () => void;
  onPrev: () => void;
  onNext: () => void;
  onToggleInspector: () => void;
  onRate: (rating: number) => void;
  onFlag: (flag: AssetFlag) => void;
  onSaveCaption: (caption: string) => Promise<void> | void;
  onRetagVlm: (assetId: number) => Promise<void> | void;
  burstDetail?: BurstGroupDetail | null;
  onBurstUpdated?: (updated: BurstGroupDetail) => void;
  burstStepSignal?: { dir: -1 | 1; seq: number } | null;
  burstPickSignal?: number;
  manualCollections?: CollectionOut[];
  onAddToCollection?: (collectionId: number, assetId: number) => Promise<void> | void;
  facesOverlayOpen?: boolean;
  onToggleFacesOverlay?: () => void;
  peopleList?: PersonSummaryOut[];
  onViewPerson?: (personId: number) => void;
  onFacesChanged?: () => void;
}

function formatBytes(bytes: number | null): string {
  if (bytes === null || !Number.isFinite(bytes)) return '—';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

function formatLocationBadge(source: LocationSource | null): {
  label: string;
  tone: string;
} {
  const s = (source ?? '').toLowerCase();
  if (s === 'manual' || s === 'user_override') {
    return {
      label: 'Manual',
      tone: 'border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]',
    };
  }
  if (s === 'vlm' || s === 'vlm_inferred') {
    return {
      label: 'VLM',
      tone: 'border-[var(--mm-warning)]/50 bg-[var(--mm-warning)]/15 text-[var(--mm-warning)]',
    };
  }
  return {
    label: 'GPS',
    tone: 'border-[var(--mm-success)]/50 bg-[var(--mm-success)]/15 text-[var(--mm-success)]',
  };
}

function qualityTone(val: string | null): string {
  const v = (val ?? '').toLowerCase();
  if (v.includes('sharp') || v.includes('good') || v.includes('well') || v.includes('balanced') || v.includes('strong')) {
    return 'border-[var(--mm-success)]/40 bg-[var(--mm-success)]/12 text-[var(--mm-success)]';
  }
  if (v.includes('blur') || v.includes('poor') || v.includes('over') || v.includes('under') || v.includes('bad')) {
    return 'border-[var(--mm-danger)]/40 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)]';
  }
  return 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)]';
}

export function LoupeView({
  summary,
  detail,
  loadingDetail,
  index,
  totalCount,
  hasPrev,
  hasNext,
  inspectorOpen,
  playToggleSeq,
  onClose,
  onPrev,
  onNext,
  onToggleInspector,
  onRate,
  onFlag,
  onSaveCaption,
  onRetagVlm,
  burstDetail: externalBurstDetail = null,
  onBurstUpdated,
  burstStepSignal = null,
  burstPickSignal = 0,
  manualCollections = [],
  onAddToCollection,
  facesOverlayOpen = false,
  onToggleFacesOverlay,
  peopleList = [],
  onViewPerson,
  onFacesChanged,
}: LoupeViewProps) {
  const baseAsset = detail ?? summary;
  const burstGroupId = baseAsset.burst_group_id ?? null;

  const [fetchedBurst, setFetchedBurst] = useState<BurstGroupDetail | null>(null);
  const [activeBurstFrameId, setActiveBurstFrameId] = useState<number | null>(null);
  const [pickingWinner, setPickingWinner] = useState(false);
  const [collectionMenuOpen, setCollectionMenuOpen] = useState(false);
  const [collectedNotice, setCollectedNotice] = useState<string | null>(null);

  // Face Overlay & Popover State
  const [internalFacesOpen, setInternalFacesOpen] = useState(false);
  const showFacesOverlay = onToggleFacesOverlay ? facesOverlayOpen : internalFacesOpen;
  const handleToggleFaces = () => {
    if (onToggleFacesOverlay) {
      onToggleFacesOverlay();
    } else {
      setInternalFacesOpen((v) => !v);
    }
  };
  const [faces, setFaces] = useState<FaceDetectionOut[]>(detail?.faces ?? []);
  const [activeFaceId, setActiveFaceId] = useState<number | null>(null);
  const [assignNameDraft, setAssignNameDraft] = useState('');
  const [faceActionBusy, setFaceActionBusy] = useState(false);

  const activeBurst = externalBurstDetail ?? fetchedBurst;
  const activeBurstFrame: BurstFrameItem | null =
    activeBurst && activeBurstFrameId !== null
      ? (activeBurst.frames.find((f) => f.id === activeBurstFrameId) ?? null)
      : null;

  const asset = activeBurstFrame ?? baseAsset;
  const isVideo = asset.media_type === 'video';
  const liveVideoUrl = detail?.live_video_url ?? null;
  const hasLivePlayback = Boolean(asset.has_live_photo && liveVideoUrl);

  const [playingLive, setPlayingLive] = useState(false);
  const [captionDraft, setCaptionDraft] = useState<string>(detail?.user_caption ?? '');
  const [savingCaption, setSavingCaption] = useState(false);
  const [captionSaved, setCaptionSaved] = useState(false);
  const [retagging, setRetagging] = useState(false);
  const [retagQueued, setRetagQueued] = useState(false);

  const videoRef = useRef<HTMLVideoElement | null>(null);
  const lastPlaySeqRef = useRef<number>(playToggleSeq);
  const lastBurstStepSeqRef = useRef<number>(burstStepSignal?.seq ?? 0);
  const lastBurstPickSeqRef = useRef<number>(burstPickSignal);

  // Load burst filmstrip when asset belongs to a burst group
  useEffect(() => {
    setActiveBurstFrameId(summary.id);
    if (!burstGroupId || externalBurstDetail) {
      setFetchedBurst(null);
      return;
    }
    let cancelled = false;
    apiClient
      .getBurstGroup(burstGroupId)
      .then((res) => {
        if (!cancelled) setFetchedBurst(res);
      })
      .catch(() => {
        if (!cancelled) setFetchedBurst(null);
      });
    return () => {
      cancelled = true;
    };
  }, [burstGroupId, summary.id, externalBurstDetail]);

  const handlePickBurstWinner = async (frameId?: number) => {
    if (!activeBurst) return;
    const targetAssetId = frameId ?? activeBurstFrameId ?? asset.id;
    setPickingWinner(true);
    try {
      const updated = await apiClient.pickBurstWinner(activeBurst.group.id, targetAssetId);
      setFetchedBurst(updated);
      onBurstUpdated?.(updated);
    } finally {
      setPickingWinner(false);
    }
  };

  // Handle [ and ] keyboard stepping across burst frames
  useEffect(() => {
    if (!burstStepSignal || burstStepSignal.seq === lastBurstStepSeqRef.current) return;
    lastBurstStepSeqRef.current = burstStepSignal.seq;
    if (!activeBurst || activeBurst.frames.length === 0) return;
    const curIdx = activeBurst.frames.findIndex(
      (f) => f.id === (activeBurstFrameId ?? summary.id),
    );
    const start = curIdx >= 0 ? curIdx : 0;
    const nextIdx = Math.max(0, Math.min(activeBurst.frames.length - 1, start + burstStepSignal.dir));
    const nextFrame = activeBurst.frames[nextIdx];
    if (nextFrame) {
      setActiveBurstFrameId(nextFrame.id);
    }
  }, [burstStepSignal, activeBurst, activeBurstFrameId, summary.id]);

  // Handle 'b' keyboard Pick Burst Winner
  useEffect(() => {
    if (burstPickSignal === lastBurstPickSeqRef.current) return;
    lastBurstPickSeqRef.current = burstPickSignal;
    if (activeBurst) {
      void handlePickBurstWinner();
    }
  }, [burstPickSignal]);

  // Sync draft caption & reset live state on asset change
  useEffect(() => {
    setPlayingLive(false);
    setRetagQueued(false);
    setCaptionSaved(false);
    setCaptionDraft(detail?.user_caption ?? '');
  }, [summary.id, detail?.user_caption]);

  // Sync faces from AssetDetail or fetch on demand when overlay is toggled
  useEffect(() => {
    setActiveFaceId(null);
    setAssignNameDraft('');
    if (detail?.faces) {
      setFaces(detail.faces);
    } else {
      setFaces([]);
    }
  }, [summary.id, detail?.faces]);

  useEffect(() => {
    if (!showFacesOverlay || detail?.faces) return;
    let cancelled = false;
    apiClient
      .getAssetFaces(asset.id)
      .then((res) => {
        if (!cancelled) setFaces(res.faces ?? []);
      })
      .catch(() => {
        // ignore if faces endpoint unavailable
      });
    return () => {
      cancelled = true;
    };
  }, [showFacesOverlay, asset.id, detail?.faces]);

  const updateLocalFace = (updated: FaceDetectionOut) => {
    setFaces((prev) => prev.map((f) => (f.id === updated.id ? updated : f)));
    onFacesChanged?.();
  };

  const handleConfirmFace = async (face: FaceDetectionOut) => {
    setFaceActionBusy(true);
    try {
      const res = await apiClient.confirmFace(face.id);
      updateLocalFace(res.face);
      setActiveFaceId(null);
    } finally {
      setFaceActionBusy(false);
    }
  };

  const handleRejectFaceBox = async (face: FaceDetectionOut) => {
    setFaceActionBusy(true);
    try {
      const targetPersonId = face.person_id ?? face.suggested_person_id ?? undefined;
      const res = await apiClient.rejectFace(face.id, targetPersonId ? { person_id: targetPersonId } : {});
      updateLocalFace(res.face);
      setActiveFaceId(null);
    } finally {
      setFaceActionBusy(false);
    }
  };

  const handleIgnoreFaceBox = async (face: FaceDetectionOut) => {
    setFaceActionBusy(true);
    try {
      const res = await apiClient.ignoreFace(face.id);
      updateLocalFace(res.face);
      setActiveFaceId(null);
    } finally {
      setFaceActionBusy(false);
    }
  };

  const handleAssignFaceSubmit = async (face: FaceDetectionOut, e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = assignNameDraft.trim();
    if (!trimmed) return;
    const exactMatch = peopleList.find((p) => p.name.toLowerCase() === trimmed.toLowerCase());
    setFaceActionBusy(true);
    try {
      const res = await apiClient.assignFace(
        face.id,
        exactMatch ? { person_id: exactMatch.id } : { new_person_name: trimmed },
      );
      updateLocalFace(res.face);
      setAssignNameDraft('');
      setActiveFaceId(null);
    } finally {
      setFaceActionBusy(false);
    }
  };

  const visibleFaces = faces.filter((f) => f.assignment_state !== 'ignored_non_face');
  const activeFace = visibleFaces.find((f) => f.id === activeFaceId) ?? null;

  // Handle Space shortcut toggle for video or Live Photo companion
  useEffect(() => {
    if (playToggleSeq === lastPlaySeqRef.current) return;
    lastPlaySeqRef.current = playToggleSeq;

    if (isVideo) {
      const vid = videoRef.current;
      if (vid) {
        if (vid.paused) {
          void vid.play().catch(() => {});
        } else {
          vid.pause();
        }
      }
      return;
    }

    if (hasLivePlayback) {
      setPlayingLive((prev) => !prev);
    }
  }, [playToggleSeq, isVideo, hasLivePlayback]);

  const handleSaveCaption = async () => {
    setSavingCaption(true);
    try {
      await onSaveCaption(captionDraft);
      setCaptionSaved(true);
      setTimeout(() => setCaptionSaved(false), 1800);
    } finally {
      setSavingCaption(false);
    }
  };

  const handleRetag = async () => {
    setRetagging(true);
    try {
      await onRetagVlm(summary.id);
      setRetagQueued(true);
    } finally {
      setRetagging(false);
    }
  };

  const imageUrl = activeBurstFrame
    ? activeBurstFrame.grid_url || activeBurstFrame.micro_url
    : detail?.loupe_url || detail?.original_url || summary.grid_url || summary.micro_url;
  const videoSrc = detail?.original_url || detail?.loupe_url || '';

  const locationParts = detail?.location
    ? [
        detail.location.country,
        detail.location.region,
        detail.location.city,
        detail.location.locality,
      ].filter((p): p is string => Boolean(p && p.trim()))
    : [];

  return (
    <div
      className="fixed inset-0 z-30 flex flex-col bg-[var(--mm-bg)] text-[var(--mm-fg)]"
      data-testid="loupe-view"
    >
      {/* Top Loupe Toolbar */}
      <header className="shrink-0 h-11 px-3 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/85 flex items-center justify-between gap-3 select-none">
        <div className="flex items-center gap-2 min-w-0">
          <button
            type="button"
            onClick={onClose}
            className="flex items-center gap-1.5 px-2 py-1 text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius"
            title="Back to Grid (Esc)"
          >
            <ArrowLeft className="w-3.5 h-3.5" />
            <span>Grid</span>
          </button>

          <span className="text-xs font-medium truncate" title={asset.rel_path}>
            {asset.filename}
          </span>
          <span className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)] shrink-0">
            {index + 1} / {Math.max(totalCount, index + 1).toLocaleString()}
          </span>
        </div>

        {/* Center Curation Controls */}
        <div className="flex items-center gap-2 shrink-0">
          {/* Star Rating */}
          <div className="flex items-center gap-0.5 px-2 py-1 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius">
            {[1, 2, 3, 4, 5].map((star) => (
              <button
                key={star}
                type="button"
                onClick={() => onRate(asset.rating === star ? 0 : star)}
                aria-label={`Rate ${star} stars`}
                className="p-0.5 hover:scale-110 transition-transform"
              >
                <Star
                  className={`w-3.5 h-3.5 ${
                    star <= asset.rating
                      ? 'fill-[var(--mm-warning)] text-[var(--mm-warning)]'
                      : 'text-[var(--mm-fg-muted)]/50'
                  }`}
                />
              </button>
            ))}
          </div>

          {/* Pick / Reject / Clear */}
          <div className="flex items-center gap-1">
            <button
              type="button"
              onClick={() => onFlag(asset.flag === 'pick' ? 'none' : 'pick')}
              aria-label="Flag as Pick"
              title="Pick (p)"
              className={`px-2 py-1 text-xs border mm-radius flex items-center gap-1 transition-colors ${
                asset.flag === 'pick'
                  ? 'border-[var(--mm-success)] bg-[var(--mm-success)]/20 text-[var(--mm-success)]'
                  : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
              }`}
            >
              <Check className="w-3.5 h-3.5" />
              <span>Pick</span>
            </button>
            <button
              type="button"
              onClick={() => onFlag(asset.flag === 'reject' ? 'none' : 'reject')}
              aria-label="Flag as Reject"
              title="Reject (x)"
              className={`px-2 py-1 text-xs border mm-radius flex items-center gap-1 transition-colors ${
                asset.flag === 'reject'
                  ? 'border-[var(--mm-danger)] bg-[var(--mm-danger)]/20 text-[var(--mm-danger)]'
                  : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
              }`}
            >
              <X className="w-3.5 h-3.5" />
              <span>Reject</span>
            </button>
          </div>

          {/* Live Photo Toggle */}
          {hasLivePlayback && (
            <button
              type="button"
              onClick={() => setPlayingLive((p) => !p)}
              title="Play/Pause Live Photo (Space)"
              className={`px-2 py-1 text-xs font-mono-tabular border mm-radius flex items-center gap-1 ${
                playingLive
                  ? 'border-[var(--mm-warning)] bg-[var(--mm-warning)]/20 text-[var(--mm-warning)]'
                  : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg)]'
              }`}
            >
              {playingLive ? <Pause className="w-3 h-3" /> : <Play className="w-3 h-3" />}
              <span>LIVE</span>
            </button>
          )}
        </div>

        {/* Right: Faces Overlay Toggle + Add to Collection + Inspector Toggle */}
        <div className="flex items-center gap-1.5 shrink-0">
          {!isVideo && (
            <button
              type="button"
              onClick={handleToggleFaces}
              aria-label="Toggle Face Boxes"
              aria-pressed={showFacesOverlay}
              title="Toggle Face Bounding-Box Overlay (f)"
              className={`flex items-center gap-1 px-2 py-1 text-xs border mm-radius transition-colors ${
                showFacesOverlay
                  ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                  : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
              }`}
            >
              <ScanFace className="w-3.5 h-3.5" />
              <span>Faces</span>
              {visibleFaces.length > 0 && (
                <span className="font-mono-tabular text-[10px] opacity-80">
                  {visibleFaces.length}
                </span>
              )}
            </button>
          )}

          {onAddToCollection && manualCollections.length > 0 && (
            <div className="relative">
              <button
                type="button"
                onClick={() => setCollectionMenuOpen((o) => !o)}
                className="flex items-center gap-1 px-2 py-1 text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
              >
                <FolderPlus className="w-3.5 h-3.5" />
                <span>{collectedNotice ?? 'Add to Collection'}</span>
              </button>
              {collectionMenuOpen && (
                <div className="absolute right-0 mt-1 w-48 z-30 border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-xl mm-radius py-1">
                  {manualCollections.map((col) => (
                    <button
                      key={col.id}
                      type="button"
                      onClick={async () => {
                        setCollectionMenuOpen(false);
                        await onAddToCollection(col.id, asset.id);
                        setCollectedNotice(`Added to ${col.name}`);
                        setTimeout(() => setCollectedNotice(null), 1800);
                      }}
                      className="w-full px-3 py-1.5 text-left text-xs hover:bg-[var(--mm-bg)] truncate"
                    >
                      {col.name}
                    </button>
                  ))}
                </div>
              )}
            </div>
          )}

          <button
            type="button"
            onClick={onToggleInspector}
            aria-label="Toggle Inspector"
            title="Toggle Inspector (i)"
            className={`flex items-center gap-1.5 px-2.5 py-1 text-xs border mm-radius transition-colors ${
              inspectorOpen
                ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
            }`}
          >
            <Info className="w-3.5 h-3.5" />
            <span>Inspector</span>
          </button>
        </div>
      </header>

      {/* Main Loupe Stage + Collapsible Right Inspector */}
      <div className="flex-1 flex min-h-0">
        {/* Media Stage + Optional Burst Filmstrip */}
        <div className="flex-1 flex flex-col min-w-0 bg-[#0d0e14]">
          <div className="flex-1 relative flex items-center justify-center overflow-hidden select-none">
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

            {/* Media Renderer */}
            <div className="w-full h-full flex items-center justify-center p-4">
              {isVideo ? (
                <video
                  ref={videoRef}
                  key={videoSrc}
                  src={videoSrc}
                  controls
                  playsInline
                  className="max-w-full max-h-full object-contain mm-radius shadow-2xl"
                />
              ) : playingLive && liveVideoUrl ? (
                <video
                  ref={videoRef}
                  key={liveVideoUrl}
                  src={liveVideoUrl}
                  autoPlay
                  loop
                  playsInline
                  controls
                  className="max-w-full max-h-full object-contain mm-radius shadow-2xl"
                />
              ) : imageUrl ? (
                <div
                  className="relative inline-flex max-w-full max-h-full items-center justify-center"
                  onClick={() => setActiveFaceId(null)}
                >
                  <img
                    src={imageUrl}
                    alt={asset.filename}
                    className="max-w-full max-h-[calc(100vh-110px)] object-contain select-none block"
                  />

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
                              setActiveFaceId(face.id);
                              setAssignNameDraft(
                                face.person_name ?? face.suggested_person_name ?? '',
                              );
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
                          onClick={() => setActiveFaceId(null)}
                          className="text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                        >
                          <X className="w-3.5 h-3.5" />
                        </button>
                      </div>

                      {/* Quick Confirm / Not This Person */}
                      <div className="flex flex-wrap gap-1.5">
                        {activeFace.assignment_state === 'auto_suggested' && (
                          <button
                            type="button"
                            disabled={faceActionBusy}
                            onClick={() => void handleConfirmFace(activeFace)}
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
                            onClick={() => void handleRejectFaceBox(activeFace)}
                            className="inline-flex items-center gap-1 px-2 py-1 text-[11px] border border-[var(--mm-danger)]/50 text-[var(--mm-danger)] hover:bg-[var(--mm-danger)]/12 rounded"
                          >
                            <X className="w-3 h-3" />
                            <span>Not This Person</span>
                          </button>
                        )}
                        {activeFace.person_id && onViewPerson && (
                          <button
                            type="button"
                            onClick={() => {
                              const pid = activeFace.person_id;
                              if (pid) onViewPerson(pid);
                            }}
                            className="inline-flex items-center gap-1 px-2 py-1 text-[11px] border border-[var(--mm-accent)]/50 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/12 rounded"
                          >
                            <UserCheck className="w-3 h-3" />
                            <span>View Person</span>
                          </button>
                        )}
                      </div>

                      {/* Assign / Name Person with autocomplete */}
                      <form
                        onSubmit={(e) => void handleAssignFaceSubmit(activeFace, e)}
                        className="flex gap-1.5"
                      >
                        <input
                          type="text"
                          list="loupe-people-datalist"
                          value={assignNameDraft}
                          onChange={(e) => setAssignNameDraft(e.target.value)}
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
                          onClick={() => void handleIgnoreFaceBox(activeFace)}
                          className="inline-flex items-center gap-1 text-[11px] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                        >
                          <EyeOff className="w-3 h-3" />
                          <span>Ignore Non-Face</span>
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

          {/* Bottom Burst Filmstrip */}
          {activeBurst && activeBurst.frames.length > 0 && (
            <div
              data-testid="burst-filmstrip"
              className="shrink-0 border-t border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/95 px-3 py-2 flex items-center justify-between gap-3"
            >
              <div className="flex items-center gap-2 overflow-x-auto py-0.5">
                <div className="flex items-center gap-1 pr-2 border-r border-[var(--mm-border)] text-[11px] font-mono-tabular text-[var(--mm-fg-muted)] shrink-0">
                  <Layers className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                  <span>Burst ({activeBurst.frames.length})</span>
                </div>

                {activeBurst.frames.map((frame) => {
                  const isCurrent = frame.id === (activeBurstFrameId ?? asset.id);
                  const isBest = frame.is_best || frame.id === activeBurst.group.best_asset_id;
                  return (
                    <button
                      key={frame.id}
                      type="button"
                      data-testid={`burst-frame-${frame.id}`}
                      onClick={() => setActiveBurstFrameId(frame.id)}
                      className={`relative w-16 h-12 shrink-0 overflow-hidden mm-radius border transition-all ${
                        isCurrent
                          ? 'border-[var(--mm-accent)] ring-2 ring-[var(--mm-accent)]'
                          : 'border-[var(--mm-border)] opacity-75 hover:opacity-100'
                      }`}
                    >
                      {frame.micro_url || frame.grid_url ? (
                        <img
                          src={frame.micro_url || frame.grid_url || ''}
                          alt={frame.filename}
                          className="w-full h-full object-cover"
                        />
                      ) : (
                        <span className="text-[9px] font-mono-tabular text-[var(--mm-fg-muted)]">
                          #{frame.id}
                        </span>
                      )}

                      {isBest && (
                        <span
                          title="Current Burst Winner"
                          data-testid={`burst-best-crown-${frame.id}`}
                          className="absolute top-0.5 right-0.5 w-4 h-4 rounded-full bg-[var(--mm-warning)] text-[#11121a] flex items-center justify-center shadow"
                        >
                          <Crown className="w-2.5 h-2.5" />
                        </span>
                      )}

                      {frame.sharpness_score !== undefined && frame.sharpness_score !== null && (
                        <span className="absolute bottom-0 inset-x-0 bg-black/75 text-[9px] font-mono-tabular text-white text-center leading-tight py-0.5">
                          {frame.sharpness_score.toFixed(2)}
                        </span>
                      )}
                    </button>
                  );
                })}
              </div>

              <button
                type="button"
                disabled={pickingWinner}
                onClick={() => void handlePickBurstWinner()}
                className="shrink-0 inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium bg-[var(--mm-warning)] text-[#11121a] hover:opacity-90 disabled:opacity-50 mm-radius"
                title="Pick active burst frame as winner (b)"
              >
                <Crown className="w-3.5 h-3.5" />
                <span>{pickingWinner ? 'Picking…' : 'Pick Burst Winner'}</span>
              </button>
            </div>
          )}
        </div>

        {/* Collapsible Right Inspector Sidebar */}
        {inspectorOpen && (
          <aside
            aria-label="Asset Inspector"
            data-testid="loupe-inspector"
            className="w-80 xl:w-96 shrink-0 border-l border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] overflow-y-auto p-4 space-y-5 text-xs"
          >
            {/* File Section */}
            <section className="space-y-1.5">
              <div className="flex items-start justify-between gap-2">
                <h2 className="text-sm font-semibold text-[var(--mm-fg)] break-all leading-snug">
                  {asset.filename}
                </h2>
                <span className="px-1.5 py-0.5 text-[10px] font-mono-tabular uppercase border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] rounded shrink-0">
                  {asset.media_type}
                </span>
              </div>
              <p className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)] break-all">
                {asset.rel_path}
              </p>
              <div className="flex flex-wrap items-center gap-x-3 gap-y-1 pt-1 font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]">
                {asset.width && asset.height && (
                  <span>
                    {asset.width} × {asset.height}
                  </span>
                )}
                {detail && <span>{formatBytes(detail.byte_size)}</span>}
                {asset.captured_at && <span>{asset.captured_at.replace('T', ' ').slice(0, 19)}</span>}
              </div>
            </section>

            {/* Caption Editor */}
            <section className="space-y-1.5 pt-3 border-t border-[var(--mm-border)]">
              <label
                htmlFor="loupe-caption"
                className="text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)] block"
              >
                Caption
              </label>
              <textarea
                id="loupe-caption"
                rows={2}
                value={captionDraft}
                onChange={(e) => setCaptionDraft(e.target.value)}
                placeholder="Add a personal note or caption…"
                className="w-full px-2.5 py-1.5 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none text-[var(--mm-fg)] placeholder:text-[var(--mm-fg-muted)] mm-radius resize-none"
              />
              <div className="flex items-center justify-between">
                <span className="text-[11px] text-[var(--mm-success)]">
                  {captionSaved ? 'Saved' : ''}
                </span>
                <button
                  type="button"
                  disabled={savingCaption}
                  onClick={() => void handleSaveCaption()}
                  className="px-2.5 py-1 text-[11px] font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50"
                >
                  {savingCaption ? 'Saving…' : 'Save Caption'}
                </button>
              </div>
            </section>

            {loadingDetail && !detail ? (
              <div className="py-4 text-center text-[var(--mm-fg-muted)] font-mono-tabular">
                Loading full metadata…
              </div>
            ) : (
              <>
                {/* EXIF Camera / Lens / Exposure Block */}
                <section className="space-y-2 pt-3 border-t border-[var(--mm-border)]">
                  <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                    <Camera className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                    <span>EXIF & Exposure</span>
                  </div>
                  {detail?.metadata ? (
                    <div className="space-y-2 bg-[var(--mm-bg)]/70 border border-[var(--mm-border)]/70 p-2.5 mm-radius">
                      <div className="text-xs font-medium text-[var(--mm-fg)]">
                        {[detail.metadata.camera_make, detail.metadata.camera_model]
                          .filter(Boolean)
                          .join(' ') || 'Unknown Camera'}
                      </div>
                      {detail.metadata.lens_model && (
                        <div className="text-[11px] text-[var(--mm-fg-muted)]">
                          {detail.metadata.lens_model}
                        </div>
                      )}
                      <div className="grid grid-cols-4 gap-1.5 pt-1 font-mono-tabular text-[11px]">
                        <div className="px-1.5 py-1 bg-[var(--mm-bg-elevated)] rounded text-center">
                          <div className="text-[9px] text-[var(--mm-fg-muted)]">FOCAL</div>
                          <div>
                            {detail.metadata.focal_length_mm
                              ? `${detail.metadata.focal_length_mm}mm`
                              : '—'}
                          </div>
                        </div>
                        <div className="px-1.5 py-1 bg-[var(--mm-bg-elevated)] rounded text-center">
                          <div className="text-[9px] text-[var(--mm-fg-muted)]">APERTURE</div>
                          <div>
                            {detail.metadata.aperture ? `f/${detail.metadata.aperture}` : '—'}
                          </div>
                        </div>
                        <div className="px-1.5 py-1 bg-[var(--mm-bg-elevated)] rounded text-center">
                          <div className="text-[9px] text-[var(--mm-fg-muted)]">SHUTTER</div>
                          <div>{detail.metadata.shutter_speed ?? '—'}</div>
                        </div>
                        <div className="px-1.5 py-1 bg-[var(--mm-bg-elevated)] rounded text-center">
                          <div className="text-[9px] text-[var(--mm-fg-muted)]">ISO</div>
                          <div>{detail.metadata.iso ?? '—'}</div>
                        </div>
                      </div>
                      {detail.metadata.gps_lat !== null && detail.metadata.gps_lon !== null && (
                        <div className="font-mono-tabular text-[10px] text-[var(--mm-fg-muted)] pt-0.5">
                          GPS {detail.metadata.gps_lat.toFixed(5)}, {detail.metadata.gps_lon.toFixed(5)}
                        </div>
                      )}
                    </div>
                  ) : (
                    <p className="text-[11px] text-[var(--mm-fg-muted)]">No EXIF data available.</p>
                  )}
                </section>

                {/* GeoNames Location Hierarchy */}
                <section className="space-y-2 pt-3 border-t border-[var(--mm-border)]">
                  <div className="flex items-center justify-between">
                    <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                      <MapPin className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                      <span>Location</span>
                    </div>
                    {detail?.location?.source && (
                      <span
                        className={`px-1.5 py-0.5 text-[10px] font-mono-tabular font-semibold border rounded ${
                          formatLocationBadge(detail.location.source).tone
                        }`}
                      >
                        {formatLocationBadge(detail.location.source).label}
                      </span>
                    )}
                  </div>

                  {locationParts.length > 0 ? (
                    <div className="bg-[var(--mm-bg)]/70 border border-[var(--mm-border)]/70 p-2.5 mm-radius text-xs text-[var(--mm-fg)]">
                      {locationParts.join(' › ')}
                    </div>
                  ) : (
                    <p className="text-[11px] text-[var(--mm-fg-muted)]">No location resolved.</p>
                  )}
                </section>

                {/* Local VLM Structured Annotation */}
                <section className="space-y-2.5 pt-3 border-t border-[var(--mm-border)]">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                      <Sparkles className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                      <span>Local VLM</span>
                    </div>
                    <button
                      type="button"
                      disabled={retagging}
                      onClick={() => void handleRetag()}
                      className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50"
                    >
                      <RefreshCw className={`w-3 h-3 ${retagging ? 'animate-spin' : ''}`} />
                      <span>{retagQueued ? 'Queued' : 'Re-tag with Local VLM'}</span>
                    </button>
                  </div>

                  {detail?.vlm ? (
                    <div className="space-y-3 bg-[var(--mm-bg)]/70 border border-[var(--mm-border)]/70 p-3 mm-radius">
                      {detail.vlm.model_id && (
                        <div className="flex items-center justify-between text-[10px] font-mono-tabular text-[var(--mm-fg-muted)]">
                          <span>{detail.vlm.model_id}</span>
                          {detail.vlm.aesthetic_tier !== null && (
                            <span className="px-1.5 py-0.5 rounded bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] font-semibold">
                              Tier {detail.vlm.aesthetic_tier}/5
                            </span>
                          )}
                        </div>
                      )}

                      {detail.vlm.scene_summary && (
                        <p className="text-xs leading-relaxed text-[var(--mm-fg)]">
                          {detail.vlm.scene_summary}
                        </p>
                      )}

                      {/* Quality Badges */}
                      <div className="flex flex-wrap gap-1.5">
                        {detail.vlm.quality_sharpness && (
                          <span
                            className={`px-1.5 py-0.5 text-[10px] font-mono-tabular border rounded ${qualityTone(
                              detail.vlm.quality_sharpness,
                            )}`}
                          >
                            sharpness: {detail.vlm.quality_sharpness}
                          </span>
                        )}
                        {detail.vlm.quality_exposure && (
                          <span
                            className={`px-1.5 py-0.5 text-[10px] font-mono-tabular border rounded ${qualityTone(
                              detail.vlm.quality_exposure,
                            )}`}
                          >
                            exposure: {detail.vlm.quality_exposure}
                          </span>
                        )}
                        {detail.vlm.quality_framing && (
                          <span
                            className={`px-1.5 py-0.5 text-[10px] font-mono-tabular border rounded ${qualityTone(
                              detail.vlm.quality_framing,
                            )}`}
                          >
                            framing: {detail.vlm.quality_framing}
                          </span>
                        )}
                      </div>

                      {/* Setting / Lighting / Mood */}
                      {(detail.vlm.setting || detail.vlm.lighting || detail.vlm.mood.length > 0) && (
                        <div className="space-y-1 text-[11px] text-[var(--mm-fg-muted)]">
                          {detail.vlm.setting && (
                            <div>
                              <span className="text-[var(--mm-fg)]/70">Setting: </span>
                              {detail.vlm.setting}
                            </div>
                          )}
                          {detail.vlm.lighting && (
                            <div>
                              <span className="text-[var(--mm-fg)]/70">Lighting: </span>
                              {detail.vlm.lighting}
                            </div>
                          )}
                          {detail.vlm.mood.length > 0 && (
                            <div>
                              <span className="text-[var(--mm-fg)]/70">Mood: </span>
                              {detail.vlm.mood.join(', ')}
                            </div>
                          )}
                        </div>
                      )}

                      {/* Tag Chips */}
                      {detail.vlm.tags.length > 0 && (
                        <div className="flex flex-wrap gap-1">
                          {detail.vlm.tags.map((tag) => (
                            <span
                              key={tag}
                              className="px-1.5 py-0.5 text-[10px] bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] text-[var(--mm-fg)] rounded"
                            >
                              #{tag}
                            </span>
                          ))}
                        </div>
                      )}

                      {detail.vlm.is_screenshot_or_doc && (
                        <div className="text-[10px] font-mono-tabular px-1.5 py-0.5 inline-block rounded border border-[var(--mm-warning)]/40 bg-[var(--mm-warning)]/15 text-[var(--mm-warning)]">
                          Screenshot / Document
                        </div>
                      )}

                      {detail.vlm.ocr_text && (
                        <div className="pt-1 border-t border-[var(--mm-border)]/60">
                          <div className="text-[10px] uppercase text-[var(--mm-fg-muted)] mb-1">
                            OCR Text
                          </div>
                          <p className="font-mono-tabular text-[11px] text-[var(--mm-fg)]/85 whitespace-pre-wrap">
                            {detail.vlm.ocr_text}
                          </p>
                        </div>
                      )}
                    </div>
                  ) : (
                    <p className="text-[11px] text-[var(--mm-fg-muted)]">
                      Not yet tagged by local VLM.
                    </p>
                  )}
                </section>
              </>
            )}
          </aside>
        )}
      </div>
    </div>
  );
}
