import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowLeft,
  Camera,
  Check,
  ChevronLeft,
  ChevronRight,
  Cloud,
  Columns2,
  Copy,
  Crop,
  Crown,
  EyeOff,
  FileCode2,
  FileText,
  FlipHorizontal2,
  FlipVertical2,
  FolderPlus,
  Images,
  Info,
  Layers,
  MapPin,
  Pause,
  Play,
  RefreshCw,
  RotateCcw,
  RotateCw,
  Save,
  ScanFace,
  SlidersHorizontal,
  Sparkles,
  Star,
  UserCheck,
  Wand2,
  X,
  ZoomIn,
} from 'lucide-react';
import { apiClient } from '../api/client';
import {
  type AssetDetail,
  type AssetEditsResponse,
  type AssetFlag,
  type AssetOcrResponse,
  type AssetSummary,
  type AssetVariantOut,
  type BurstFrameItem,
  type BurstGroupDetail,
  type CollectionOut,
  DEFAULT_PARAMETRIC_RECIPE,
  type EditProposalOut,
  type EditStackOut,
  type FaceDetectionOut,
  type LocationSource,
  type ParametricRecipe,
  type PersonSummaryOut,
} from '../api/types';
import { BeforeAfterSlider } from '../components/BeforeAfterSlider';
import type { CloudApprovalLaunch } from '../components/CloudApprovalModal';
import { FacesZoomStrip } from '../components/FacesZoomStrip';
import { SimilarPhotosModal } from '../components/SimilarPhotosModal';
import { XmpExportModal } from '../components/XmpExportModal';
import { isEditableElement } from '../keyboard/useVimRouter';
import {
  formatCloudModelName,
  formatMediaType,
  formatProposalStatus,
  formatProposalTrack,
  formatQualityExposure,
  formatQualityFraming,
  formatQualitySharpness,
} from '../utils/labels';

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
  editModeOpen?: boolean;
  onToggleEditMode?: () => void;
  compareMode?: 'original' | 'variant' | 'split';
  onSetCompareMode?: (mode: 'original' | 'variant' | 'split') => void;
  allowInPlaceXmp?: boolean;
  onOpenCloudApproval?: (launch: CloudApprovalLaunch) => void;
  facesZoomToggleSeq?: number;
  onFindSimilar?: (asset: AssetSummary) => void;
  onOpenLoupeWithAssets?: (assets: AssetSummary[], index: number) => void;
}

const ASPECT_PRESETS: Array<{ label: string; ratio: number | null }> = [
  { label: 'Free', ratio: null },
  { label: '3:2', ratio: 3 / 2 },
  { label: '4:3', ratio: 4 / 3 },
  { label: '16:9', ratio: 16 / 9 },
  { label: '1:1', ratio: 1 },
  { label: '4:5', ratio: 4 / 5 },
];

function buildParametricPreviewStyle(recipe: ParametricRecipe): React.CSSProperties {
  const brightness = Math.max(
    0.2,
    Math.pow(2, recipe.exposure_ev * 0.45) +
      recipe.highlights * 0.0015 +
      recipe.shadows * 0.002 +
      recipe.whites * 0.0015 +
      recipe.blacks * 0.0015,
  );
  const contrast = Math.max(0.2, 1 + recipe.contrast / 100);
  const saturate = Math.max(0, 1 + (recipe.saturation + recipe.vibrance * 0.6) / 100);
  const hueDeg = recipe.tint * 0.25 + recipe.temp_shift * 0.12;
  const sepia = recipe.temp_shift > 0 ? Math.min(0.35, recipe.temp_shift / 250) : 0;

  const transforms: string[] = [];
  if (recipe.rotation_90 !== 0 || recipe.straighten_deg !== 0) {
    transforms.push(`rotate(${recipe.rotation_90 + recipe.straighten_deg}deg)`);
  }
  if (recipe.flip_h || recipe.flip_v) {
    transforms.push(`scale(${recipe.flip_h ? -1 : 1}, ${recipe.flip_v ? -1 : 1})`);
  }

  return {
    filter: `brightness(${brightness.toFixed(3)}) contrast(${contrast.toFixed(3)}) saturate(${saturate.toFixed(3)}) sepia(${sepia.toFixed(3)}) hue-rotate(${hueDeg.toFixed(1)}deg)`,
    transform: transforms.length > 0 ? transforms.join(' ') : undefined,
    transition: 'filter 80ms linear, transform 120ms ease-out',
  };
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
      label: 'AI Estimated',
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
  editModeOpen = false,
  onToggleEditMode,
  compareMode: externalCompareMode,
  onSetCompareMode,
  allowInPlaceXmp = false,
  onOpenCloudApproval,
  facesZoomToggleSeq,
  onFindSimilar,
  onOpenLoupeWithAssets,
}: LoupeViewProps) {
  const baseAsset = detail ?? summary;
  const burstGroupId = baseAsset.burst_group_id ?? null;

  const [fetchedBurst, setFetchedBurst] = useState<BurstGroupDetail | null>(null);
  const [activeBurstFrameId, setActiveBurstFrameId] = useState<number | null>(null);
  const [pickingWinner, setPickingWinner] = useState(false);
  const [collectionMenuOpen, setCollectionMenuOpen] = useState(false);
  const [collectedNotice, setCollectedNotice] = useState<string | null>(null);

  // Parametric Edit & Variants State
  const [internalEditOpen, setInternalEditOpen] = useState(false);
  const showEditPanel = onToggleEditMode ? editModeOpen : internalEditOpen;
  const handleToggleEdit = () => {
    if (onToggleEditMode) {
      onToggleEditMode();
    } else {
      setInternalEditOpen((v) => !v);
    }
  };
  const [internalCompareMode, setInternalCompareMode] = useState<'original' | 'variant' | 'split'>('original');
  const activeCompareMode = externalCompareMode ?? internalCompareMode;
  const setCompareMode = (next: 'original' | 'variant' | 'split') => {
    if (onSetCompareMode) {
      onSetCompareMode(next);
    } else {
      setInternalCompareMode(next);
    }
  };

  const [editsData, setEditsData] = useState<AssetEditsResponse | null>(null);
  const [recipeDraft, setRecipeDraft] = useState<ParametricRecipe>(
    detail?.active_edit_stack?.recipe ?? DEFAULT_PARAMETRIC_RECIPE,
  );
  const [savingEdit, setSavingEdit] = useState(false);
  const [editNotice, setEditNotice] = useState<string | null>(null);
  const [xmpModalOpen, setXmpModalOpen] = useState(false);
  const [cleanupPrompt, setCleanupPrompt] = useState('');
  const [selectedVariantId, setSelectedVariantId] = useState<number | null>(null);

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
  const [loadingFaces, setLoadingFaces] = useState(false);
  const [activeFaceId, setActiveFaceId] = useState<number | null>(null);
  const [assignNameDraft, setAssignNameDraft] = useState('');
  const [faceActionBusy, setFaceActionBusy] = useState(false);

  // Sprint 2A: Faces Close-Up Strip (z), Find Similar modal fallback, On-Demand OCR
  const [facesZoomOpen, setFacesZoomOpen] = useState<boolean>(
    Boolean(burstGroupId || externalBurstDetail),
  );
  const [localSimilarOpen, setLocalSimilarOpen] = useState(false);
  const [ocrOverride, setOcrOverride] = useState<AssetOcrResponse | null>(null);
  const [scanningOcr, setScanningOcr] = useState(false);
  const [ocrError, setOcrError] = useState<string | null>(null);
  const [copiedOcr, setCopiedOcr] = useState(false);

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
  const lastFacesZoomSeqRef = useRef<number>(facesZoomToggleSeq ?? 0);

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

  // Sync draft caption, OCR state & reset live state on asset change
  useEffect(() => {
    setPlayingLive(false);
    setRetagQueued(false);
    setCaptionSaved(false);
    setCaptionDraft(detail?.user_caption ?? '');
    setOcrOverride(null);
    setOcrError(null);
    setCopiedOcr(false);
  }, [summary.id, detail?.user_caption]);

  // Auto-open Faces Close-Up strip when viewing a Burst
  useEffect(() => {
    if (burstGroupId || externalBurstDetail) {
      setFacesZoomOpen(true);
    }
  }, [summary.id, burstGroupId, externalBurstDetail]);

  // Handle 'z' toggle from App-level vim router
  useEffect(() => {
    if (facesZoomToggleSeq === undefined || facesZoomToggleSeq === lastFacesZoomSeqRef.current) {
      return;
    }
    lastFacesZoomSeqRef.current = facesZoomToggleSeq;
    setFacesZoomOpen((v) => !v);
  }, [facesZoomToggleSeq]);

  // Standalone 'z' shortcut fallback when LoupeView is mounted without App-level vim router
  useEffect(() => {
    if (facesZoomToggleSeq !== undefined) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      if (isEditableElement(e.target) || isEditableElement(document.activeElement)) return;
      if (e.key === 'z') {
        e.preventDefault();
        setFacesZoomOpen((v) => !v);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [facesZoomToggleSeq]);

  // Sync faces from AssetDetail or fetch on demand when overlay or Faces Close-Up strip is open
  useEffect(() => {
    setActiveFaceId(null);
    setAssignNameDraft('');
    if (asset.id === summary.id && detail?.faces) {
      setFaces(detail.faces);
    } else {
      setFaces([]);
    }
  }, [asset.id, summary.id, detail?.faces]);

  useEffect(() => {
    if (!showFacesOverlay && !facesZoomOpen) return;
    if (asset.id === summary.id && detail?.faces) return;
    let cancelled = false;
    setLoadingFaces(true);
    apiClient
      .getAssetFaces(asset.id)
      .then((res) => {
        if (!cancelled) setFaces(res.faces ?? []);
      })
      .catch(() => {
        // ignore if faces endpoint unavailable
      })
      .finally(() => {
        if (!cancelled) setLoadingFaces(false);
      });
    return () => {
      cancelled = true;
    };
  }, [showFacesOverlay, facesZoomOpen, asset.id, summary.id, detail?.faces]);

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

  // Sync edit stack / variants / proposals from AssetDetail or fetch when Edit Panel opens
  useEffect(() => {
    setEditNotice(null);
    setCleanupPrompt('');
    setEditsData(null);
    setRecipeDraft(detail?.active_edit_stack?.recipe ?? DEFAULT_PARAMETRIC_RECIPE);
    const firstVariant = detail?.variants?.[0];
    setSelectedVariantId(firstVariant ? firstVariant.id : null);
  }, [summary.id, detail?.active_edit_stack, detail?.variants]);

  useEffect(() => {
    if (!showEditPanel) return;
    let cancelled = false;
    apiClient
      .getAssetEdits(summary.id)
      .then((res) => {
        if (cancelled) return;
        setEditsData(res);
        if (res.active_stack?.recipe) {
          setRecipeDraft({ ...DEFAULT_PARAMETRIC_RECIPE, ...res.active_stack.recipe });
        }
        if (res.variants.length > 0 && selectedVariantId === null) {
          setSelectedVariantId(res.variants[0]!.id);
        }
      })
      .catch(() => {
        // ignore if edits endpoint unavailable in isolated tests
      });
    return () => {
      cancelled = true;
    };
  }, [showEditPanel, summary.id]);

  const activeStack: EditStackOut | null =
    editsData?.active_stack ?? detail?.active_edit_stack ?? null;
  const variants: AssetVariantOut[] = editsData?.variants ?? detail?.variants ?? [];
  const proposals: EditProposalOut[] = editsData?.proposals ?? detail?.edit_proposals ?? [];
  const activeVariant: AssetVariantOut | null =
    variants.find((v) => v.id === selectedVariantId) ?? variants[0] ?? null;

  const previewStyle = useMemo(() => buildParametricPreviewStyle(recipeDraft), [recipeDraft]);

  const handleSaveEdit = async () => {
    setSavingEdit(true);
    setEditNotice(null);
    try {
      const saved = await apiClient.saveAssetEdits(summary.id, { recipe: recipeDraft });
      setEditsData((prev) =>
        prev
          ? {
              ...prev,
              active_stack: saved,
              stack_history: [saved, ...prev.stack_history.filter((s) => s.id !== saved.id)],
            }
          : {
              asset_id: summary.id,
              active_stack: saved,
              stack_history: [saved],
              proposals,
              variants,
              shadow_xmp_exists: true,
            },
      );
      setEditNotice(`Saved edit v${saved.version}`);
    } finally {
      setSavingEdit(false);
    }
  };

  const handleRevertEdit = async () => {
    setSavingEdit(true);
    setEditNotice(null);
    try {
      const res = await apiClient.revertAssetEdits(summary.id, null);
      setRecipeDraft(res.active_stack?.recipe ?? DEFAULT_PARAMETRIC_RECIPE);
      setEditsData((prev) => (prev ? { ...prev, active_stack: res.active_stack } : prev));
      setEditNotice('Reverted to original');
    } finally {
      setSavingEdit(false);
    }
  };

  const handleProposalAction = async (proposal: EditProposalOut, action: 'accept' | 'reject') => {
    setSavingEdit(true);
    try {
      if (action === 'accept') {
        const res = await apiClient.acceptEditProposal(proposal.id);
        if (res.active_stack?.recipe) {
          setRecipeDraft({ ...DEFAULT_PARAMETRIC_RECIPE, ...res.active_stack.recipe });
        }
        setEditsData((prev) =>
          prev
            ? {
                ...prev,
                active_stack: res.active_stack ?? prev.active_stack,
                proposals: prev.proposals.map((p) => (p.id === proposal.id ? res.proposal : p)),
              }
            : prev,
        );
        setEditNotice('Applied proposed edit');
      } else {
        const res = await apiClient.rejectEditProposal(proposal.id);
        setEditsData((prev) =>
          prev
            ? {
                ...prev,
                proposals: prev.proposals.map((p) => (p.id === proposal.id ? res.proposal : p)),
              }
            : prev,
        );
      }
    } finally {
      setSavingEdit(false);
    }
  };

  const applyAspectPreset = (ratio: number | null) => {
    if (ratio === null) {
      setRecipeDraft((r) => ({ ...r, crop_x: 0, crop_y: 0, crop_w: 1, crop_h: 1 }));
      return;
    }
    const imgRatio = asset.aspect_ratio || (asset.width && asset.height ? asset.width / asset.height : 1.5);
    let w = 1;
    let h = 1;
    if (ratio > imgRatio) {
      h = Math.min(1, imgRatio / ratio);
    } else {
      w = Math.min(1, ratio / imgRatio);
    }
    setRecipeDraft((r) => ({
      ...r,
      crop_w: Number(w.toFixed(3)),
      crop_h: Number(h.toFixed(3)),
      crop_x: Number(((1 - w) / 2).toFixed(3)),
      crop_y: Number(((1 - h) / 2).toFixed(3)),
    }));
  };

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

  const detectedOcrText =
    ocrOverride?.full_text ?? detail?.ocr_full_text ?? detail?.vlm?.ocr_text ?? '';

  const handleScanOcr = async () => {
    setScanningOcr(true);
    setOcrError(null);
    try {
      const res = await apiClient.scanAssetOcr(asset.id);
      setOcrOverride(res);
    } catch (err) {
      setOcrError(`Could not scan text: ${String(err)}`);
    } finally {
      setScanningOcr(false);
    }
  };

  const handleCopyOcrText = async () => {
    if (!detectedOcrText) return;
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        await navigator.clipboard.writeText(detectedOcrText);
      } else {
        const ta = document.createElement('textarea');
        ta.value = detectedOcrText;
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.select();
        document.execCommand('copy');
        document.body.removeChild(ta);
      }
      setCopiedOcr(true);
      setTimeout(() => setCopiedOcr(false), 1800);
    } catch {
      setOcrError('Could not copy to clipboard');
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

        {/* Right: Variant Compare + Edit + Faces Overlay Toggle + Add to Collection + Inspector Toggle */}
        <div className="flex items-center gap-1.5 shrink-0">
          {!isVideo && activeVariant && (
            <div
              data-testid="variant-mode-switcher"
              className="flex items-center p-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
            >
              {(
                [
                  { id: 'original', label: 'Original' },
                  {
                    id: 'variant',
                    label:
                      activeVariant.variant_type === 'best_take_synthesis'
                        ? 'Best Take'
                        : 'Cleaned',
                  },
                  { id: 'split', label: 'Compare (\\)' },
                ] as const
              ).map((m) => (
                <button
                  key={m.id}
                  type="button"
                  onClick={() => setCompareMode(m.id)}
                  className={`px-2 py-0.5 text-[11px] rounded transition-colors ${
                    activeCompareMode === m.id
                      ? 'bg-[var(--mm-accent)] text-[#11121a] font-medium'
                      : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                  }`}
                >
                  {m.id === 'split' ? (
                    <span className="inline-flex items-center gap-1">
                      <Columns2 className="w-3 h-3" />
                      <span>{m.label}</span>
                    </span>
                  ) : (
                    m.label
                  )}
                </button>
              ))}
            </div>
          )}

          {!isVideo && (
            <button
              type="button"
              onClick={handleToggleEdit}
              aria-label="Toggle Edit Panel"
              aria-pressed={showEditPanel}
              title="Toggle Photo Edit Panel (e)"
              className={`flex items-center gap-1 px-2 py-1 text-xs border mm-radius transition-colors ${
                showEditPanel
                  ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                  : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
              }`}
            >
              <SlidersHorizontal className="w-3.5 h-3.5" />
              <span>Edit</span>
            </button>
          )}

          {!isVideo && (
            <button
              type="button"
              onClick={handleToggleFaces}
              aria-label="Toggle Face Boxes"
              aria-pressed={showFacesOverlay}
              title="Show / Hide Face Boxes (f)"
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

          {!isVideo && (
            <button
              type="button"
              onClick={() => setFacesZoomOpen((v) => !v)}
              aria-label="Faces Close-Up"
              aria-pressed={facesZoomOpen}
              title="Toggle Faces Close-Up strip (z)"
              className={`flex items-center gap-1 px-2 py-1 text-xs border mm-radius transition-colors ${
                facesZoomOpen
                  ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                  : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
              }`}
            >
              <ZoomIn className="w-3.5 h-3.5" />
              <span>Faces Close-Up</span>
            </button>
          )}

          {!isVideo && (
            <button
              type="button"
              onClick={() => {
                if (onFindSimilar) {
                  onFindSimilar(asset);
                } else {
                  setLocalSimilarOpen(true);
                }
              }}
              aria-label="Find Similar"
              title="Find Visually Similar Photos"
              className="flex items-center gap-1 px-2 py-1 text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius transition-colors"
            >
              <Images className="w-3.5 h-3.5" />
              <span>Find Similar</span>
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
              ) : imageUrl && activeVariant && activeCompareMode === 'split' ? (
                <BeforeAfterSlider
                  originalSrc={imageUrl}
                  variantSrc={activeVariant.variant_url}
                  alt={asset.filename}
                  originalLabel="Original"
                  variantLabel={
                    activeVariant.variant_type === 'best_take_synthesis'
                      ? 'Synthesized Best Photo'
                      : activeVariant.model_id
                        ? formatCloudModelName(activeVariant.model_id)
                        : 'Cleaned'
                  }
                  imageStyle={previewStyle}
                />
              ) : imageUrl ? (
                <div
                  className="relative inline-flex max-w-full max-h-full items-center justify-center"
                  onClick={() => setActiveFaceId(null)}
                >
                  <img
                    src={
                      activeVariant && activeCompareMode === 'variant'
                        ? activeVariant.variant_url
                        : imageUrl
                    }
                    alt={asset.filename}
                    style={previewStyle}
                    className="max-w-full max-h-[calc(100vh-110px)] object-contain select-none block"
                  />

                  {/* Visual Crop Frame Indicator when cropped in Edit mode */}
                  {showEditPanel &&
                    (recipeDraft.crop_w < 0.999 || recipeDraft.crop_h < 0.999) && (
                      <div
                        data-testid="loupe-crop-overlay"
                        style={{
                          left: `${recipeDraft.crop_x * 100}%`,
                          top: `${recipeDraft.crop_y * 100}%`,
                          width: `${recipeDraft.crop_w * 100}%`,
                          height: `${recipeDraft.crop_h * 100}%`,
                        }}
                        className="absolute border-2 border-[var(--mm-accent)] shadow-[0_0_0_9999px_rgba(0,0,0,0.45)] pointer-events-none"
                      />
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

          {/* Collapsible Faces Close-Up Culling Strip (z / auto-visible on Bursts) */}
          {!isVideo && facesZoomOpen && (
            <FacesZoomStrip
              faces={visibleFaces}
              activeFaceId={activeFaceId}
              loading={loadingFaces}
              onSelectFace={(face) => {
                setActiveFaceId(face.id);
                setAssignNameDraft(face.person_name ?? face.suggested_person_name ?? '');
                if (!showFacesOverlay) {
                  handleToggleFaces();
                }
              }}
              onClose={() => setFacesZoomOpen(false)}
            />
          )}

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

              <div className="flex items-center gap-1.5 shrink-0">
                {onOpenCloudApproval && (
                  <button
                    type="button"
                    onClick={() =>
                      onOpenCloudApproval({
                        operationType: 'cloud_burst_score',
                        assets: activeBurst.frames,
                        burstGroupId: activeBurst.group.id,
                      })
                    }
                    className="inline-flex items-center gap-1.5 px-2.5 py-1.5 text-xs border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/20 mm-radius"
                  >
                    <Cloud className="w-3.5 h-3.5" />
                    <span>Pick Best Shot with Gemini</span>
                  </button>
                )}

                {onOpenCloudApproval && activeBurst.frames.length >= 2 && (
                  <button
                    type="button"
                    data-testid="burst-synthesize-best-btn"
                    onClick={() => {
                      const currentId = activeBurstFrameId ?? asset.id;
                      const currentFrame = activeBurst.frames.find((f) => f.id === currentId);
                      const others = activeBurst.frames.filter((f) => f.id !== currentId);
                      const selectedFrames = currentFrame
                        ? [currentFrame, ...others].slice(0, 6)
                        : activeBurst.frames.slice(0, 6);
                      const baseId = selectedFrames[0]!.id;
                      onOpenCloudApproval({
                        operationType: 'cloud_synthesize_best',
                        assets: selectedFrames,
                        baseAssetId: baseId,
                        burstGroupId: activeBurst.group.id,
                        syncExecute: true,
                        onCompleted: (approval) => {
                          if (approval.variant_id && approval.variant_url) {
                            setSelectedVariantId(approval.variant_id);
                            setCompareMode('split');
                            void apiClient
                              .getAssetEdits(summary.id)
                              .then(setEditsData)
                              .catch(() => {});
                          }
                        },
                      });
                    }}
                    className="inline-flex items-center gap-1.5 px-2.5 py-1.5 text-xs border border-[var(--mm-accent)] bg-[var(--mm-accent)]/20 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/30 font-medium mm-radius"
                    title="Combine best expressions and sharpest details across up to 6 burst frames"
                  >
                    <Wand2 className="w-3.5 h-3.5" />
                    <span>Synthesize Best (Best Take)</span>
                  </button>
                )}

                <button
                  type="button"
                  disabled={pickingWinner}
                  onClick={() => void handlePickBurstWinner()}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium bg-[var(--mm-warning)] text-[#11121a] hover:opacity-90 disabled:opacity-50 mm-radius"
                  title="Set current burst frame as best shot (b)"
                >
                  <Crown className="w-3.5 h-3.5" />
                  <span>{pickingWinner ? 'Saving…' : 'Set as Best Shot'}</span>
                </button>
              </div>
            </div>
          )}
        </div>

        {/* Interactive Right Parametric Edit Panel (e) */}
        {showEditPanel && !isVideo && (
          <aside
            aria-label="Photo Editor"
            data-testid="loupe-edit-panel"
            className="w-80 xl:w-96 shrink-0 border-l border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] overflow-y-auto p-4 space-y-4 text-xs"
          >
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-1.5">
                <SlidersHorizontal className="w-4 h-4 text-[var(--mm-accent)]" />
                <h2 className="text-sm font-semibold">Edit Photo</h2>
                {activeStack && (
                  <span className="px-1.5 py-0.5 text-[10px] font-mono-tabular rounded border border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]">
                    v{activeStack.version}
                  </span>
                )}
              </div>
              <button
                type="button"
                onClick={() => setXmpModalOpen(true)}
                className="inline-flex items-center gap-1 px-2 py-1 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] mm-radius"
              >
                <FileCode2 className="w-3 h-3 text-[var(--mm-accent)]" />
                <span>Export .xmp…</span>
              </button>
            </div>

            {editNotice && (
              <div className="px-2.5 py-1.5 text-[11px] border border-[var(--mm-success)]/40 bg-[var(--mm-success)]/12 text-[var(--mm-success)] mm-radius">
                {editNotice}
              </div>
            )}

            {/* Stack Save / Revert Actions */}
            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={savingEdit}
                onClick={() => void handleSaveEdit()}
                className="flex-1 inline-flex items-center justify-center gap-1.5 py-1.5 font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-50 mm-radius"
              >
                <Save className="w-3.5 h-3.5" />
                <span>Save Edit</span>
              </button>
              <button
                type="button"
                disabled={savingEdit}
                onClick={() => void handleRevertEdit()}
                className="inline-flex items-center gap-1 px-2.5 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-warning)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50"
              >
                <RotateCcw className="w-3.5 h-3.5" />
                <span>Revert</span>
              </button>
            </div>

            {/* Crop & Rotate */}
            <section className="space-y-2.5 pt-3 border-t border-[var(--mm-border)]">
              <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                <Crop className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                <span>Crop &amp; Rotate</span>
              </div>

              <div className="flex flex-wrap gap-1">
                {ASPECT_PRESETS.map((preset) => (
                  <button
                    key={preset.label}
                    type="button"
                    onClick={() => applyAspectPreset(preset.ratio)}
                    className="px-2 py-0.5 text-[11px] font-mono-tabular border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] rounded"
                  >
                    {preset.label}
                  </button>
                ))}
              </div>

              <label className="block space-y-1">
                <div className="flex justify-between text-[11px]">
                  <span className="text-[var(--mm-fg-muted)]">Straighten</span>
                  <span className="font-mono-tabular">{recipeDraft.straighten_deg.toFixed(1)}°</span>
                </div>
                <input
                  type="range"
                  min={-45}
                  max={45}
                  step={0.5}
                  value={recipeDraft.straighten_deg}
                  onChange={(e) =>
                    setRecipeDraft((r) => ({ ...r, straighten_deg: Number(e.target.value) }))
                  }
                  aria-label="Straighten"
                  className="w-full accent-[var(--mm-accent)]"
                />
              </label>

              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  onClick={() =>
                    setRecipeDraft((r) => ({
                      ...r,
                      rotation_90: (((r.rotation_90 + 90) % 360) as 0 | 90 | 180 | 270),
                    }))
                  }
                  className="flex-1 inline-flex items-center justify-center gap-1 py-1 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] mm-radius"
                >
                  <RotateCw className="w-3.5 h-3.5" />
                  <span>Rotate 90°</span>
                </button>
                <button
                  type="button"
                  onClick={() => setRecipeDraft((r) => ({ ...r, flip_h: !r.flip_h }))}
                  className={`px-2.5 py-1 border mm-radius inline-flex items-center gap-1 ${
                    recipeDraft.flip_h
                      ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                      : 'border-[var(--mm-border)] bg-[var(--mm-bg)]'
                  }`}
                >
                  <FlipHorizontal2 className="w-3.5 h-3.5" />
                  <span>H</span>
                </button>
                <button
                  type="button"
                  onClick={() => setRecipeDraft((r) => ({ ...r, flip_v: !r.flip_v }))}
                  className={`px-2.5 py-1 border mm-radius inline-flex items-center gap-1 ${
                    recipeDraft.flip_v
                      ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                      : 'border-[var(--mm-border)] bg-[var(--mm-bg)]'
                  }`}
                >
                  <FlipVertical2 className="w-3.5 h-3.5" />
                  <span>V</span>
                </button>
              </div>
            </section>

            {/* Light & Color Sliders */}
            <section className="space-y-2 pt-3 border-t border-[var(--mm-border)]">
              <div className="text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                Light &amp; Color
              </div>

              {(
                [
                  { key: 'exposure_ev', label: 'Exposure', min: -4, max: 4, step: 0.1, unit: ' EV' },
                  { key: 'contrast', label: 'Contrast', min: -100, max: 100, step: 1, unit: '' },
                  { key: 'highlights', label: 'Highlights', min: -100, max: 100, step: 1, unit: '' },
                  { key: 'shadows', label: 'Shadows', min: -100, max: 100, step: 1, unit: '' },
                  { key: 'whites', label: 'Whites', min: -100, max: 100, step: 1, unit: '' },
                  { key: 'blacks', label: 'Blacks', min: -100, max: 100, step: 1, unit: '' },
                  { key: 'temp_shift', label: 'Temperature', min: -100, max: 100, step: 1, unit: '' },
                  { key: 'tint', label: 'Tint', min: -100, max: 100, step: 1, unit: '' },
                  { key: 'vibrance', label: 'Vibrance', min: -100, max: 100, step: 1, unit: '' },
                  { key: 'saturation', label: 'Saturation', min: -100, max: 100, step: 1, unit: '' },
                ] as const
              ).map((s) => (
                <label key={s.key} className="block space-y-0.5">
                  <div className="flex justify-between text-[11px]">
                    <span className="text-[var(--mm-fg-muted)]">{s.label}</span>
                    <span className="font-mono-tabular">
                      {s.step < 1
                        ? Number(recipeDraft[s.key]).toFixed(1)
                        : recipeDraft[s.key]}
                      {s.unit}
                    </span>
                  </div>
                  <input
                    type="range"
                    min={s.min}
                    max={s.max}
                    step={s.step}
                    value={recipeDraft[s.key]}
                    onChange={(e) =>
                      setRecipeDraft((r) => ({ ...r, [s.key]: Number(e.target.value) }))
                    }
                    aria-label={s.label}
                    className="w-full accent-[var(--mm-accent)]"
                  />
                </label>
              ))}
            </section>

            {/* Opt-In Cloud AI Edit & Nano Banana 3 Cleanup */}
            {onOpenCloudApproval && (
              <section className="space-y-3 pt-3 border-t border-[var(--mm-border)]">
                <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                  <Cloud className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                  <span>Cloud AI Tools (Opt-In)</span>
                </div>

                <button
                  type="button"
                  onClick={() =>
                    onOpenCloudApproval({
                      operationType: 'cloud_edit_propose',
                      assets: [summary],
                    })
                  }
                  className="w-full inline-flex items-center justify-center gap-1.5 py-1.5 border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/20 font-medium mm-radius"
                >
                  <Sparkles className="w-3.5 h-3.5" />
                  <span>Suggest Edits with Gemini</span>
                </button>

                {/* Custom Nano Banana 3 Cleanup */}
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    if (!cleanupPrompt.trim()) return;
                    onOpenCloudApproval({
                      operationType: 'cloud_cleanup_nano',
                      assets: [summary],
                      instruction: cleanupPrompt.trim(),
                    });
                  }}
                  className="space-y-1.5"
                >
                  <label className="text-[11px] text-[var(--mm-fg-muted)] block">
                    Remove Distraction (Nano Banana 3)
                  </label>
                  <div className="flex gap-1.5">
                    <input
                      type="text"
                      value={cleanupPrompt}
                      onChange={(e) => setCleanupPrompt(e.target.value)}
                      placeholder="e.g. remove power lines on top left"
                      aria-label="Distraction cleanup instruction"
                      className="flex-1 h-7 px-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                    />
                    <button
                      type="submit"
                      disabled={!cleanupPrompt.trim()}
                      className="inline-flex items-center gap-1 px-2.5 h-7 bg-[var(--mm-accent)] text-[#11121a] font-medium disabled:opacity-40 mm-radius"
                    >
                      <Wand2 className="w-3 h-3" />
                      <span>Clean</span>
                    </button>
                  </div>
                </form>

                {/* Returned Edit Proposals */}
                {proposals.length > 0 && (
                  <div className="space-y-2">
                    <div className="text-[10px] uppercase text-[var(--mm-fg-muted)]">
                      Suggestions ({proposals.length})
                    </div>
                    {proposals.map((prop) => (
                      <div
                        key={prop.id}
                        className="p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/70 mm-radius space-y-2"
                      >
                        <div className="flex items-center justify-between text-[10px]">
                          <span className="text-[var(--mm-accent)] font-medium">
                            {prop.title || formatProposalTrack(prop.track)}
                          </span>
                          <span className="text-[var(--mm-fg-muted)]">
                            {formatProposalStatus(prop.status)}
                          </span>
                        </div>
                        {prop.rationale && (
                          <p className="text-[11px] leading-snug text-[var(--mm-fg)]">
                            {prop.rationale}
                          </p>
                        )}
                        {prop.cleanup_instruction && (
                          <p className="text-[11px] text-[var(--mm-fg-muted)]">
                            Target: {prop.cleanup_instruction}
                          </p>
                        )}
                        {prop.status === 'proposed' && (
                          <div className="flex items-center gap-1.5">
                            {prop.track === 'generative_cleanup' ? (
                              <button
                                type="button"
                                onClick={() =>
                                  onOpenCloudApproval({
                                    operationType: 'cloud_cleanup_nano',
                                    assets: [summary],
                                    instruction: prop.cleanup_instruction ?? prop.rationale ?? '',
                                    proposalId: prop.id,
                                  })
                                }
                                className="flex-1 py-1 bg-[var(--mm-accent)] text-[#11121a] font-medium rounded"
                              >
                                Run AI Distraction Cleanup
                              </button>
                            ) : (
                              <button
                                type="button"
                                onClick={() => void handleProposalAction(prop, 'accept')}
                                className="flex-1 py-1 bg-[var(--mm-success)] text-[#11121a] font-medium rounded"
                              >
                                Apply Edit
                              </button>
                            )}
                            <button
                              type="button"
                              onClick={() => void handleProposalAction(prop, 'reject')}
                              className="px-2 py-1 border border-[var(--mm-border)] text-[var(--mm-fg-muted)] rounded"
                            >
                              Dismiss
                            </button>
                          </div>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </section>
            )}
          </aside>
        )}

        {/* Collapsible Right Inspector Sidebar */}
        {inspectorOpen && !showEditPanel && (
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
                <span className="px-1.5 py-0.5 text-[10px] font-medium border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] rounded shrink-0">
                  {formatMediaType(asset.media_type)}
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
                {/* Camera & Exposure Block */}
                <section className="space-y-2 pt-3 border-t border-[var(--mm-border)]">
                  <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                    <Camera className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                    <span>Camera &amp; Exposure</span>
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
                    <p className="text-[11px] text-[var(--mm-fg-muted)]">
                      No camera details available.
                    </p>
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

                {/* Local AI Tags */}
                <section className="space-y-2.5 pt-3 border-t border-[var(--mm-border)]">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                      <Sparkles className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                      <span>Local AI Tags</span>
                    </div>
                    <button
                      type="button"
                      disabled={retagging}
                      onClick={() => void handleRetag()}
                      className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50"
                    >
                      <RefreshCw className={`w-3 h-3 ${retagging ? 'animate-spin' : ''}`} />
                      <span>{retagQueued ? 'Queued' : 'Re-tag with Local AI'}</span>
                    </button>
                  </div>

                  {detail?.vlm ? (
                    <div className="space-y-3 bg-[var(--mm-bg)]/70 border border-[var(--mm-border)]/70 p-3 mm-radius">
                      {detail.vlm.model_id && (
                        <div className="flex items-center justify-between text-[10px] font-mono-tabular text-[var(--mm-fg-muted)]">
                          <span>{detail.vlm.model_id}</span>
                          {detail.vlm.aesthetic_tier !== null && (
                            <span className="px-1.5 py-0.5 rounded bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] font-semibold">
                              Quality {detail.vlm.aesthetic_tier}/5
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
                            className={`px-1.5 py-0.5 text-[10px] border rounded ${qualityTone(
                              detail.vlm.quality_sharpness,
                            )}`}
                          >
                            Sharpness: {formatQualitySharpness(detail.vlm.quality_sharpness)}
                          </span>
                        )}
                        {detail.vlm.quality_exposure && (
                          <span
                            className={`px-1.5 py-0.5 text-[10px] border rounded ${qualityTone(
                              detail.vlm.quality_exposure,
                            )}`}
                          >
                            Exposure: {formatQualityExposure(detail.vlm.quality_exposure)}
                          </span>
                        )}
                        {detail.vlm.quality_framing && (
                          <span
                            className={`px-1.5 py-0.5 text-[10px] border rounded ${qualityTone(
                              detail.vlm.quality_framing,
                            )}`}
                          >
                            Framing: {formatQualityFraming(detail.vlm.quality_framing)}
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
                    </div>
                  ) : (
                    <p className="text-[11px] text-[var(--mm-fg-muted)]">
                      Not yet tagged by local AI.
                    </p>
                  )}
                </section>

                {/* Detected Text (OCR) Section */}
                {!isVideo && (
                  <section
                    data-testid="loupe-ocr-section"
                    className="space-y-2 pt-3 border-t border-[var(--mm-border)]"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                        <FileText className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                        <span>Detected Text</span>
                      </div>
                      <div className="flex items-center gap-1.5">
                        {detectedOcrText && (
                          <button
                            type="button"
                            onClick={() => void handleCopyOcrText()}
                            className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius"
                          >
                            {copiedOcr ? (
                              <>
                                <Check className="w-3 h-3 text-[var(--mm-success)]" />
                                <span className="text-[var(--mm-success)]">Copied</span>
                              </>
                            ) : (
                              <>
                                <Copy className="w-3 h-3" />
                                <span>Copy Text</span>
                              </>
                            )}
                          </button>
                        )}
                        <button
                          type="button"
                          disabled={scanningOcr}
                          onClick={() => void handleScanOcr()}
                          className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50"
                        >
                          <RefreshCw className={`w-3 h-3 ${scanningOcr ? 'animate-spin' : ''}`} />
                          <span>{scanningOcr ? 'Scanning…' : 'Scan Text Now'}</span>
                        </button>
                      </div>
                    </div>

                    {ocrError && (
                      <div className="text-[11px] text-[var(--mm-danger)]">{ocrError}</div>
                    )}

                    {detectedOcrText ? (
                      <div className="bg-[var(--mm-bg)]/70 border border-[var(--mm-border)]/70 p-2.5 mm-radius">
                        <p
                          data-testid="loupe-ocr-text"
                          className="font-mono-tabular text-[11px] text-[var(--mm-fg)]/90 whitespace-pre-wrap select-text"
                        >
                          {detectedOcrText}
                        </p>
                      </div>
                    ) : (
                      <p className="text-[11px] text-[var(--mm-fg-muted)]">
                        No text detected yet. Click &ldquo;Scan Text Now&rdquo; to read signs,
                        menus, or screenshots.
                      </p>
                    )}
                  </section>
                )}
              </>
            )}
          </aside>
        )}
      </div>
      <XmpExportModal
        open={xmpModalOpen}
        assetIds={[summary.id]}
        allowInPlaceXmp={allowInPlaceXmp}
        onClose={() => setXmpModalOpen(false)}
      />
      {!onFindSimilar && (
        <SimilarPhotosModal
          open={localSimilarOpen}
          sourceAsset={asset}
          onClose={() => setLocalSimilarOpen(false)}
          onOpenAsset={(list, idx) => {
            onOpenLoupeWithAssets?.(list, idx);
          }}
        />
      )}
    </div>
  );
}
