import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowLeft,
  Calendar,
  Camera,
  Check,
  ChevronLeft,
  ChevronRight,
  Cloud,
  Columns2,
  Copy,
  Crop,
  Crown,
  Download,
  Eye,
  EyeOff,
  FileCode2,
  FileText,
  Film,
  FlipHorizontal2,
  FlipVertical2,
  FolderOpen,
  FolderPlus,
  ImageDown,
  Images,
  Info,
  Layers,
  Loader2,
  Lock,
  MapPin,
  Mic,
  Palette,
  Pause,
  Play,
  RefreshCw,
  RotateCcw,
  RotateCw,
  Save,
  ScanFace,
  Share2,
  SlidersHorizontal,
  Sparkles,
  Star,
  Trash2,
  Unlock,
  Upload,
  UserCheck,
  Users,
  Wand2,
  X,
  ZoomIn,
} from 'lucide-react';
import { apiClient } from '../api/client';
import {
  type ActiveCloudJobOut,
  type AssetDetail,
  type AssetEditsResponse,
  type AssetFlag,
  type AssetMaskOut,
  type AssetOcrResponse,
  type AssetSummary,
  type AssetVariantOut,
  type BurstFrameItem,
  type BurstGroupDetail,
  type CloudBurstScoreResult,
  type CloudProvider,
  type CollectionOut,
  DEFAULT_PARAMETRIC_RECIPE,
  type DeleteAssetResponse,
  type EditProposalOut,
  type EditStackOut,
  type FaceDetectionOut,
  type LocalMaskAdjustment,
  type LocationSource,
  type LutInfoOut,
  type MaskType,
  type ParametricRecipe,
  type PersonSummaryOut,
  type RenderVersionResponse,
  type TasteProfileResponse,
  type VideoTranscriptSegmentOut,
} from '../api/types';
import { BeforeAfterSlider } from '../components/BeforeAfterSlider';
import { BestShotReviewModal } from '../components/BestShotReviewModal';
import type {
  CloudApprovalLaunch,
  CloudApprovalResult,
} from '../components/CloudApprovalModal';
import { FacesZoomStrip } from '../components/FacesZoomStrip';
import { LeafletMapCanvas } from '../components/LeafletMapCanvas';
import { LuminanceHistogram } from '../components/LuminanceHistogram';
import { SaveVersionModal } from '../components/SaveVersionModal';
import { SimilarPhotosModal } from '../components/SimilarPhotosModal';
import { XmpExportModal } from '../components/XmpExportModal';
import { isEditableElement } from '../keyboard/useVimRouter';
import {
  formatCloudModelName,
  formatCloudProvider,
  formatMaskType,
  formatMediaType,
  formatProposalStatus,
  formatProposalTrack,
  formatQualityExposure,
  formatQualityFraming,
  formatQualitySharpness,
  formatTimestampMmSs,
  formatVariantType,
} from '../utils/labels';

export interface LoupeViewProps {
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
  initialVariantId?: number | null;
  managedNanoPolling?: boolean;
  allowInPlaceXmp?: boolean;
  cloudProvider?: CloudProvider;
  lastCloudApproval?: CloudApprovalResult | null;
  onOpenCloudApproval?: (launch: CloudApprovalLaunch) => void;
  facesZoomToggleSeq?: number;
  onFindSimilar?: (asset: AssetSummary) => void;
  onOpenLoupeWithAssets?: (assets: AssetSummary[], index: number) => void;
  onFilterTimeline?: (patch: {
    tag?: string;
    camera?: string;
    lens?: string;
    country?: string;
    city?: string;
    year?: number;
  }) => void;
  onOpenInFolders?: (libraryId: number, folderPath: string) => void;
  onOpenOnMap?: (lat: number, lon: number, assetId: number) => void;
  onOpenPerson?: (personId: number) => void;
  onShareAssets?: (assetIds: number[], title?: string) => void;
  onAssetDeleted?: (result: DeleteAssetResponse, deletedFilename: string) => void;
  offlineMode?: boolean;
  mapOnlineTiles?: boolean;
  onSetLocation?: (
    assets: AssetSummary[],
    init?: { lat?: number | null; lon?: number | null; placeName?: string | null },
  ) => void;
  onEditDate?: (assets: AssetSummary[]) => void;
}

const GUIDED_LOOK_CHIPS = [
  'Auto Enhance',
  'Fix Indoor Lighting',
  'Warm Portrait',
  'Moody Cinematic',
  'Bright & Airy',
  'Crisp B&W',
] as const;

const CLEANUP_QUICK_CHIPS = [
  'Remove distractions',
  'Clean background',
  'Soften harsh glare',
  'Subtle relighting',
] as const;

const ASPECT_PRESETS: Array<{ label: string; ratio: number | null }> = [
  { label: 'Free', ratio: null },
  { label: '3:2', ratio: 3 / 2 },
  { label: '4:3', ratio: 4 / 3 },
  { label: '16:9', ratio: 16 / 9 },
  { label: '1:1', ratio: 1 },
  { label: '4:5', ratio: 4 / 5 },
];

const MASK_TYPE_OPTIONS: Array<{ id: MaskType; label: string }> = [
  { id: 'subject', label: 'Subject' },
  { id: 'background', label: 'Background' },
  { id: 'sky', label: 'Sky' },
  { id: 'depth_foreground', label: 'Foreground' },
  { id: 'depth_background', label: 'Depth Background' },
];

const LOCKABLE_SLIDER_KEYS = new Set<string>([
  'exposure_ev',
  'contrast',
  'temp_shift',
  'vibrance',
  'highlights',
  'shadows',
]);

function buildParametricPreviewStyle(
  recipe: ParametricRecipe,
  selectedLut?: LutInfoOut | null,
): React.CSSProperties {
  let brightness = Math.max(
    0.2,
    Math.pow(2, recipe.exposure_ev * 0.45) +
      recipe.highlights * 0.0015 +
      recipe.shadows * 0.002 +
      recipe.whites * 0.0015 +
      recipe.blacks * 0.0015,
  );
  let contrast = Math.max(0.2, 1 + recipe.contrast / 100);
  let saturate = Math.max(0, 1 + (recipe.saturation + recipe.vibrance * 0.6) / 100);
  let hueDeg = recipe.tint * 0.25 + recipe.temp_shift * 0.12;
  let sepia = recipe.temp_shift > 0 ? Math.min(0.35, recipe.temp_shift / 250) : 0;
  let grayscale = 0;

  if (recipe.lut_id) {
    const strength = Math.max(0, Math.min(1, recipe.lut_strength ?? 1));
    const lutKey = `${recipe.lut_id} ${selectedLut?.name ?? ''} ${selectedLut?.category ?? ''}`.toLowerCase();
    if (lutKey.includes('tri') || lutKey.includes('bw') || lutKey.includes('b&w') || lutKey.includes('mono')) {
      grayscale = strength;
      contrast *= 1 + 0.18 * strength;
    } else if (lutKey.includes('gold')) {
      sepia = Math.min(0.45, sepia + 0.22 * strength);
      saturate *= 1 + 0.10 * strength;
      brightness *= 1 + 0.05 * strength;
    } else if (lutKey.includes('portra') || lutKey.includes('warm')) {
      sepia = Math.min(0.45, sepia + 0.16 * strength);
      saturate *= 1 + 0.08 * strength;
      brightness *= 1 + 0.04 * strength;
    } else if (lutKey.includes('nord')) {
      hueDeg -= 6 * strength;
      saturate *= Math.max(0.4, 1 - 0.12 * strength);
      contrast *= 1 + 0.08 * strength;
    } else if (lutKey.includes('fade')) {
      contrast *= Math.max(0.65, 1 - 0.14 * strength);
      saturate *= Math.max(0.4, 1 - 0.18 * strength);
      brightness *= 1 + 0.06 * strength;
    } else if (lutKey.includes('studio')) {
      contrast *= 1 + 0.06 * strength;
      brightness *= 1 + 0.02 * strength;
    } else if (lutKey.includes('chrome') || lutKey.includes('classic')) {
      saturate *= Math.max(0.2, 1 - 0.10 * strength);
      contrast *= 1 + 0.16 * strength;
    } else if (lutKey.includes('tungsten') || lutKey.includes('night') || lutKey.includes('cine')) {
      hueDeg -= 12 * strength;
      contrast *= 1 + 0.12 * strength;
      saturate *= 1 + 0.06 * strength;
    } else {
      contrast *= 1 + 0.08 * strength;
      saturate *= 1 + 0.08 * strength;
    }
  }

  const transforms: string[] = [];
  if (recipe.rotation_90 !== 0 || recipe.straighten_deg !== 0) {
    transforms.push(`rotate(${recipe.rotation_90 + recipe.straighten_deg}deg)`);
  }
  if (recipe.flip_h || recipe.flip_v) {
    transforms.push(`scale(${recipe.flip_h ? -1 : 1}, ${recipe.flip_v ? -1 : 1})`);
  }

  const filterParts = [
    `brightness(${brightness.toFixed(3)})`,
    `contrast(${contrast.toFixed(3)})`,
    `saturate(${saturate.toFixed(3)})`,
    `sepia(${sepia.toFixed(3)})`,
    `hue-rotate(${hueDeg.toFixed(1)}deg)`,
  ];
  if (grayscale > 0) {
    filterParts.push(`grayscale(${grayscale.toFixed(3)})`);
  }

  return {
    filter: filterParts.join(' '),
    transform: transforms.length > 0 ? transforms.join(' ') : undefined,
    transition: 'filter 80ms linear, transform 120ms ease-out',
  };
}

function formatErrorMessage(err: unknown): string {
  if (err instanceof Error && err.message.trim()) {
    return err.message.trim();
  }
  return String(err);
}

function formatBytes(bytes: number | null): string {
  if (bytes === null || !Number.isFinite(bytes)) return '—';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

function getParentFolderPath(relPath: string): string {
  const normalized = relPath.replace(/\\/g, '/').replace(/^\/+/, '');
  const idx = normalized.lastIndexOf('/');
  return idx > 0 ? normalized.slice(0, idx) : '';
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
  initialVariantId = null,
  managedNanoPolling = false,
  allowInPlaceXmp = false,
  cloudProvider = 'gemini',
  lastCloudApproval = null,
  onOpenCloudApproval,
  facesZoomToggleSeq,
  onFindSimilar,
  onOpenLoupeWithAssets,
  onFilterTimeline,
  onOpenInFolders,
  onOpenOnMap,
  onOpenPerson,
  onShareAssets,
  onAssetDeleted,
  offlineMode = false,
  mapOnlineTiles = false,
  onSetLocation,
  onEditDate,
}: LoupeViewProps) {
  const handleOpenPerson = onOpenPerson ?? onViewPerson;
  const matchingDetail = detail && detail.id === summary.id ? detail : null;
  const baseAsset = matchingDetail ?? summary;
  const burstGroupId = baseAsset.burst_group_id ?? null;

  const [fetchedBurst, setFetchedBurst] = useState<BurstGroupDetail | null>(null);
  const [activeBurstFrameId, setActiveBurstFrameId] = useState<number | null>(null);
  const [pickingWinner, setPickingWinner] = useState(false);
  const [scoringBurstApprovalId, setScoringBurstApprovalId] = useState<number | null>(null);
  const [bestShotModalState, setBestShotModalState] = useState<{
    open: boolean;
    approvalId: number | null;
    initialResult: CloudBurstScoreResult | null;
  }>({ open: false, approvalId: null, initialResult: null });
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
  const [editError, setEditError] = useState<string | null>(null);
  const [xmpModalOpen, setXmpModalOpen] = useState(false);
  const [saveVersionModalOpen, setSaveVersionModalOpen] = useState(false);
  const [saveVersionDefaultLabel, setSaveVersionDefaultLabel] = useState('Edited Version');
  const [lastAppliedProposalTitle, setLastAppliedProposalTitle] = useState<string | null>(null);
  const [selectedLookChip, setSelectedLookChip] = useState<string | null>(null);
  const [guidedLookPrompt, setGuidedLookPrompt] = useState('');
  const [cleanupPrompt, setCleanupPrompt] = useState('');
  const [activeCloudJobs, setActiveCloudJobs] = useState<ActiveCloudJobOut[]>([]);
  const [selectedVariantId, setSelectedVariantId] = useState<number | null>(
    () => initialVariantId ?? detail?.variants?.[0]?.id ?? null,
  );
  const [cleanupPollState, setCleanupPollState] = useState<{
    assetId: number;
    baselineVariantIds: number[];
    baselineCount: number;
    startedAt: number;
  } | null>(null);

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
  const [copiedPath, setCopiedPath] = useState(false);

  // Zoom & Pan State (Fit = 1, 100% = 2, 200% = 4)
  const [zoomLevel, setZoomLevel] = useState<number>(1);
  const [panOffset, setPanOffset] = useState<{ x: number; y: number }>({ x: 0, y: 0 });
  const [isPanning, setIsPanning] = useState(false);
  const panStartRef = useRef<{ x: number; y: number; originX: number; originY: number } | null>(
    null,
  );
  const panMovedRef = useRef(false);

  // Stage container measurement for true viewport Fit sizing (scales up small previews & down huge photos)
  const stageRef = useRef<HTMLDivElement | null>(null);
  const [stageSize, setStageSize] = useState<{ width: number; height: number }>({
    width: 0,
    height: 0,
  });
  const [naturalRatio, setNaturalRatio] = useState<{ assetId: number; ratio: number } | null>(
    null,
  );

  // Dirty-Edit Auto-Save Toast & Refs
  const [autoSaveNotice, setAutoSaveNotice] = useState<string | null>(null);
  const autoSaveTimerRef = useRef<number | null>(null);
  const mountedRef = useRef(true);
  const lastFlushedKeyRef = useRef<string | null>(null);
  const compareKeyDownAtRef = useRef<number | null>(null);

  // Sprint 2B: Film Looks (LUTs), Local AI Selective Masks & Video Intelligence
  const [luts, setLuts] = useState<LutInfoOut[]>([]);
  const [uploadingLut, setUploadingLut] = useState(false);
  const [lutError, setLutError] = useState<string | null>(null);
  const lutFileInputRef = useRef<HTMLInputElement | null>(null);

  const [generatedMasks, setGeneratedMasks] = useState<Record<string, AssetMaskOut>>({});
  const [generatingMaskType, setGeneratingMaskType] = useState<MaskType | null>(null);
  const [maskError, setMaskError] = useState<string | null>(null);
  const [overlayMaskType, setOverlayMaskType] = useState<string | null>(null);

  const [transcriptOverride, setTranscriptOverride] = useState<VideoTranscriptSegmentOut[] | null>(
    null,
  );
  const [transcribingVideo, setTranscribingVideo] = useState(false);
  const [analyzingVideo, setAnalyzingVideo] = useState(false);
  const [videoNotice, setVideoNotice] = useState<string | null>(null);
  const [videoError, setVideoError] = useState<string | null>(null);
  const [activeTranscriptSec, setActiveTranscriptSec] = useState<number | null>(null);

  // Sprint 2C: Personal Taste ("Apply My Style") + Local Auto-Develop + Hold-to-Compare
  const [tasteProfile, setTasteProfile] = useState<TasteProfileResponse | null>(null);
  const [lockedSliders, setLockedSliders] = useState<string[]>([]);
  const [applyingStyle, setApplyingStyle] = useState(false);
  const [tasteExplanation, setTasteExplanation] = useState<string | null>(null);
  const [tasteConfidence, setTasteConfidence] = useState<number | null>(null);
  const [autoDeveloping, setAutoDeveloping] = useState(false);
  const [autoDevelopReason, setAutoDevelopReason] = useState<string | null>(null);
  const [recommendedLutIds, setRecommendedLutIds] = useState<string[]>([]);
  const [holdCompareOriginal, setHoldCompareOriginal] = useState(false);
  const holdTimerRef = useRef<number | null>(null);
  const holdOriginRef = useRef<{ x: number; y: number } | null>(null);
  const [tasteError, setTasteError] = useState<string | null>(null);
  const touchStartRef = useRef<{ x: number; y: number } | null>(null);

  const activeBurst = fetchedBurst ?? externalBurstDetail;
  const burstAiRationale =
    activeBurst?.group.gemini_rationale ?? detail?.burst_group?.gemini_rationale ?? null;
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
  const lastSavedCaptionRef = useRef<string>(detail?.user_caption ?? '');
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

  // Sync draft caption, OCR state, video transcript & masks on asset change
  useEffect(() => {
    setPlayingLive(false);
    setRetagQueued(false);
    setCaptionSaved(false);
    const nextCaption = detail?.user_caption ?? '';
    setCaptionDraft(nextCaption);
    lastSavedCaptionRef.current = nextCaption;
    setOcrOverride(null);
    setOcrError(null);
    setCopiedOcr(false);
    setCopiedPath(false);
    setTranscriptOverride(null);
    setVideoNotice(null);
    setVideoError(null);
    setActiveTranscriptSec(null);
    setMaskError(null);
    setOverlayMaskType(null);
    const initialMasks: Record<string, AssetMaskOut> = {};
    for (const m of detail?.available_masks ?? []) {
      initialMasks[m.mask_type] = m;
    }
    setGeneratedMasks(initialMasks);
  }, [summary.id, detail?.user_caption, detail?.available_masks]);

  // Reset zoom & pan on asset or burst frame change
  useEffect(() => {
    setZoomLevel(1);
    setPanOffset({ x: 0, y: 0 });
    setIsPanning(false);
    panStartRef.current = null;
    setInternalCompareMode('original');
  }, [summary.id, activeBurstFrameId]);

  // Measure Loupe stage dimensions via ResizeObserver so Fit truly fills the available viewport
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
      const { width, height } = entry.contentRect;
      updateSize(width, height);
    });
    observer.observe(el);
    return () => {
      observer.disconnect();
    };
  }, []);

  // Standalone & hold-to-peek '\' compare shortcut (works with or without external onSetCompareMode)
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== '\\' || e.ctrlKey || e.metaKey || e.altKey || e.repeat) return;
      if (isEditableElement(e.target) || isEditableElement(document.activeElement)) return;
      compareKeyDownAtRef.current = Date.now();
      if (!onSetCompareMode) {
        e.preventDefault();
        setInternalCompareMode((m) => (m === 'split' ? 'original' : 'split'));
      }
    };
    const onKeyUp = (e: KeyboardEvent) => {
      if (e.key !== '\\') return;
      const startedAt = compareKeyDownAtRef.current;
      compareKeyDownAtRef.current = null;
      if (startedAt !== null && Date.now() - startedAt >= 250) {
        if (onSetCompareMode) {
          onSetCompareMode('original');
        } else {
          setInternalCompareMode('original');
        }
      }
    };
    window.addEventListener('keydown', onKeyDown);
    window.addEventListener('keyup', onKeyUp);
    return () => {
      window.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('keyup', onKeyUp);
    };
  }, [onSetCompareMode]);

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

  // Delete-from-disk confirmation modal state
  const [deleteModalOpen, setDeleteModalOpen] = useState(false);
  const [deletePermanent, setDeletePermanent] = useState(false);
  const [deletingAsset, setDeletingAsset] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);

  // Reset delete dialog if active asset changes
  useEffect(() => {
    setDeleteModalOpen(false);
    setDeletePermanent(false);
    setDeleteError(null);
  }, [asset.id]);

  // 'Delete' key opens confirmation dialog; 'Escape' inside dialog closes only the dialog
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (deleteModalOpen) {
        if (e.key === 'Escape') {
          e.preventDefault();
          e.stopImmediatePropagation();
          if (!deletingAsset) {
            setDeleteModalOpen(false);
            setDeleteError(null);
          }
        }
        return;
      }
      if (e.ctrlKey || e.metaKey || e.altKey || e.shiftKey) return;
      if (isEditableElement(e.target) || isEditableElement(document.activeElement)) return;
      if (e.key === 'Delete') {
        e.preventDefault();
        setDeletePermanent(false);
        setDeleteError(null);
        setDeleteModalOpen(true);
      }
    };
    window.addEventListener('keydown', onKeyDown, true);
    return () => window.removeEventListener('keydown', onKeyDown, true);
  }, [deleteModalOpen, deletingAsset]);

  const handleConfirmDeleteAsset = async () => {
    if (deletingAsset) return;
    setDeletingAsset(true);
    setDeleteError(null);
    const targetId = asset.id;
    const targetFilename = asset.filename;
    const mode = deletePermanent ? 'permanent' : 'trash';
    try {
      const result = await apiClient.deleteAsset(targetId, {
        confirm: true,
        mode,
        include_paired_files: true,
      });
      if (!mountedRef.current) return;
      setDeleteModalOpen(false);
      setDeletePermanent(false);
      if (activeBurst && activeBurstFrame && activeBurstFrame.id === targetId) {
        const remainingFrames = activeBurst.frames.filter(
          (f) => !result.deleted_asset_ids.includes(f.id),
        );
        const firstRemaining = remainingFrames[0];
        if (firstRemaining && targetId !== summary.id) {
          setFetchedBurst({
            ...activeBurst,
            frames: remainingFrames,
            group: { ...activeBurst.group, frame_count: remainingFrames.length },
          });
          setActiveBurstFrameId(firstRemaining.id);
        }
      }
      onAssetDeleted?.(result, targetFilename);
    } catch (err) {
      if (mountedRef.current) {
        setDeleteError(formatErrorMessage(err));
      }
    } finally {
      if (mountedRef.current) {
        setDeletingAsset(false);
      }
    }
  };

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
    if (!showFacesOverlay && !facesZoomOpen && !(inspectorOpen && !showEditPanel && !isVideo)) {
      return;
    }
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
  }, [
    showFacesOverlay,
    facesZoomOpen,
    inspectorOpen,
    showEditPanel,
    isVideo,
    asset.id,
    summary.id,
    detail?.faces,
  ]);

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
  const inspectorPeople = useMemo(() => {
    const seen = new Map<number, { id: number; name: string; faceCropUrl: string | null }>();
    for (const face of visibleFaces) {
      if (face.person_id != null && face.person_name && !seen.has(face.person_id)) {
        seen.set(face.person_id, {
          id: face.person_id,
          name: face.person_name,
          faceCropUrl: face.crop_url ?? null,
        });
      }
    }
    return Array.from(seen.values());
  }, [visibleFaces]);

  // Sync edit stack / variants / proposals from AssetDetail or fetch when Edit Panel opens
  useEffect(() => {
    setEditNotice(null);
    setEditError(null);
    setSelectedLookChip(null);
    setGuidedLookPrompt('');
    setCleanupPrompt('');
    setActiveCloudJobs([]);
    setCleanupPollState(null);
    setLastAppliedProposalTitle(null);
    setSaveVersionModalOpen(false);
    setEditsData(null);
    setTasteExplanation(null);
    setTasteConfidence(null);
    setTasteError(null);
    setRecipeDraft(detail?.active_edit_stack?.recipe ?? DEFAULT_PARAMETRIC_RECIPE);
    const firstVariant = detail?.variants?.[0];
    setSelectedVariantId(initialVariantId ?? (firstVariant ? firstVariant.id : null));
  }, [summary.id, detail?.active_edit_stack, detail?.variants, initialVariantId]);

  // When a specific newly generated variant is requested (e.g. auto-open Before/After Split),
  // select it immediately and fetch fresh edits if detail.variants doesn't include it yet.
  useEffect(() => {
    if (initialVariantId == null) return;
    setSelectedVariantId(initialVariantId);
    const knownVariants = editsData?.variants ?? detail?.variants ?? [];
    if (knownVariants.some((v) => v.id === initialVariantId)) return;
    let cancelled = false;
    apiClient
      .getAssetEdits(summary.id)
      .then((res) => {
        if (cancelled) return;
        setEditsData(res);
        setActiveCloudJobs(res.active_cloud_jobs ?? []);
        if (res.variants.some((v) => v.id === initialVariantId)) {
          setSelectedVariantId(initialVariantId);
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [initialVariantId, summary.id, detail?.variants]);

  useEffect(() => {
    if (!showEditPanel) return;
    let cancelled = false;
    apiClient
      .getAssetEdits(summary.id)
      .then((res) => {
        if (cancelled) return;
        setEditsData(res);
        setActiveCloudJobs(res.active_cloud_jobs ?? []);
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
    apiClient
      .getLuts()
      .then((res) => {
        if (!cancelled) setLuts(res.items ?? []);
      })
      .catch(() => {
        // ignore if LUTs endpoint unavailable in isolated tests
      });
    apiClient
      .getTasteProfile()
      .then((res) => {
        if (!cancelled) setTasteProfile(res);
      })
      .catch(() => {
        // ignore if taste endpoint unavailable in isolated tests
      });
    return () => {
      cancelled = true;
    };
  }, [showEditPanel, summary.id]);

  const recordApprovedCloudJob = (approval: CloudApprovalResult) => {
    if (!approval.asset_ids.includes(summary.id)) return;
    if (
      approval.operation_type !== 'cloud_edit_propose' &&
      approval.operation_type !== 'cloud_cleanup_nano'
    ) {
      return;
    }
    const statusLower = (approval.status || '').toLowerCase();
    const isCleanupOp = approval.operation_type === 'cloud_cleanup_nano';
    if (statusLower === 'succeeded' || statusLower === 'failed') {
      void apiClient
        .getAssetEdits(summary.id)
        .then((res) => {
          setEditsData(res);
          setActiveCloudJobs(res.active_cloud_jobs ?? []);
          if (res.variants.length > 0) {
            if (isCleanupOp && statusLower === 'succeeded') {
              const targetId = approval.variant_id ?? res.variants[0]!.id;
              setSelectedVariantId(targetId);
              setCompareMode('split');
              showAutoSaveToast('AI cleanup ready');
            } else {
              setSelectedVariantId((prev) => prev ?? res.variants[0]!.id);
            }
          }
        })
        .catch(() => {});
      return;
    }
    if (isCleanupOp && !managedNanoPolling) {
      const currentVariants = editsData?.variants ?? detail?.variants ?? [];
      setCleanupPollState({
        assetId: summary.id,
        baselineVariantIds: currentVariants.map((v) => v.id),
        baselineCount: currentVariants.length,
        startedAt: Date.now(),
      });
    }
    const optimistic: ActiveCloudJobOut = {
      job_id: approval.job_id ?? -Date.now(),
      job_type: approval.operation_type,
      status: approval.status || 'queued',
      provider: approval.provider ?? cloudProvider,
      model_id: approval.model_id || null,
      instruction_prompt: approval.instruction_prompt ?? null,
      created_at: new Date().toISOString(),
      started_at: null,
    };
    setActiveCloudJobs((prev) => {
      const filtered = prev.filter(
        (j) =>
          (optimistic.job_id > 0 ? j.job_id !== optimistic.job_id : true) &&
          j.job_type !== optimistic.job_type,
      );
      return [optimistic, ...filtered];
    });
  };

  useEffect(() => {
    if (!lastCloudApproval) return;
    recordApprovedCloudJob(lastCloudApproval);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [lastCloudApproval]);

  const hasActiveCloudJobs = activeCloudJobs.length > 0;

  // Live-poll getAssetEdits for async cloud_cleanup_nano until the new variant arrives (up to ~60s)
  useEffect(() => {
    if (!cleanupPollState || cleanupPollState.assetId !== summary.id) return;
    let cancelled = false;
    let inFlight = false;
    const { assetId, baselineVariantIds, baselineCount, startedAt } = cleanupPollState;

    const pollCleanup = async () => {
      if (cancelled || inFlight) return;
      if (Date.now() - startedAt >= 60_000) {
        if (!cancelled) setCleanupPollState(null);
        return;
      }
      inFlight = true;
      try {
        const refreshed = await apiClient.getAssetEdits(assetId);
        if (cancelled) return;
        const newVariant =
          refreshed.variants.find((v) => !baselineVariantIds.includes(v.id)) ??
          (refreshed.variants.length > baselineCount ? refreshed.variants[0] : null);
        if (newVariant) {
          setEditsData(refreshed);
          setActiveCloudJobs(refreshed.active_cloud_jobs ?? []);
          setSelectedVariantId(newVariant.id);
          setCompareMode('split');
          setCleanupPollState(null);
          setEditNotice('AI cleanup ready');
          showAutoSaveToast('AI cleanup ready');
        } else if (Date.now() - startedAt >= 60_000) {
          setCleanupPollState(null);
        }
      } catch {
        // ignore transient polling errors
      } finally {
        inFlight = false;
      }
    };

    const timer = window.setInterval(() => {
      void pollCleanup();
    }, 2500);

    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cleanupPollState, summary.id]);

  useEffect(() => {
    if (!showEditPanel || !hasActiveCloudJobs) return;
    let cancelled = false;
    let inFlight = false;
    const assetId = summary.id;

    const poll = async () => {
      if (cancelled || inFlight) return;
      inFlight = true;
      try {
        const jobs = await apiClient.getAssetCloudJobs(assetId);
        if (cancelled) return;
        setActiveCloudJobs(jobs);
        if (jobs.length === 0) {
          const refreshed = await apiClient.getAssetEdits(assetId);
          if (cancelled) return;
          setEditsData(refreshed);
          setActiveCloudJobs(refreshed.active_cloud_jobs ?? []);
          if (refreshed.variants.length > 0) {
            if (cleanupPollState && cleanupPollState.assetId === assetId) {
              const newVariant =
                refreshed.variants.find(
                  (v) => !cleanupPollState.baselineVariantIds.includes(v.id),
                ) ??
                (refreshed.variants.length > cleanupPollState.baselineCount
                  ? refreshed.variants[0]
                  : null);
              if (newVariant) {
                setSelectedVariantId(newVariant.id);
                setCompareMode('split');
                setCleanupPollState(null);
                setEditNotice('AI cleanup ready');
                showAutoSaveToast('AI cleanup ready');
                return;
              }
            }
            setSelectedVariantId((prev) => prev ?? refreshed.variants[0]!.id);
          }
          setEditNotice('Cloud AI finished — suggestions and versions updated');
        }
      } catch {
        // ignore transient polling errors
      } finally {
        inFlight = false;
      }
    };

    const timer = setInterval(() => {
      void poll();
    }, 2500);

    return () => {
      cancelled = true;
      clearInterval(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [showEditPanel, summary.id, hasActiveCloudJobs]);

  const activeStack: EditStackOut | null =
    editsData?.active_stack ?? detail?.active_edit_stack ?? null;
  const variants: AssetVariantOut[] = editsData?.variants ?? detail?.variants ?? [];
  const proposals: EditProposalOut[] = editsData?.proposals ?? detail?.edit_proposals ?? [];
  const activeVariant: AssetVariantOut | null =
    variants.find((v) => v.id === selectedVariantId) ?? variants[0] ?? null;

  const providerDisplayName = formatCloudProvider(cloudProvider);
  const activeProposeJob =
    activeCloudJobs.find((j) => j.job_type === 'cloud_edit_propose') ?? null;
  const activeCleanupJob =
    activeCloudJobs.find((j) => j.job_type === 'cloud_cleanup_nano') ?? null;

  const savedRecipeBaseline = useMemo(
    () => ({
      ...DEFAULT_PARAMETRIC_RECIPE,
      ...(activeStack?.recipe ?? {}),
    }),
    [activeStack?.recipe],
  );
  const isRecipeDirty = useMemo(
    () => JSON.stringify(recipeDraft) !== JSON.stringify(savedRecipeBaseline),
    [recipeDraft, savedRecipeBaseline],
  );
  const hasParametricChanges = useMemo(
    () => JSON.stringify(recipeDraft) !== JSON.stringify(DEFAULT_PARAMETRIC_RECIPE),
    [recipeDraft],
  );
  const isParametricCompareOriginal = Boolean(
    !isVideo && !activeVariant && activeCompareMode === 'split',
  );

  const dirtyEditRef = useRef<{
    assetId: number;
    isDirty: boolean;
    recipe: ParametricRecipe;
  }>({ assetId: summary.id, isDirty: false, recipe: recipeDraft });

  useEffect(() => {
    dirtyEditRef.current = {
      assetId: summary.id,
      isDirty: isRecipeDirty,
      recipe: recipeDraft,
    };
  }, [summary.id, isRecipeDirty, recipeDraft]);

  const showAutoSaveToast = (msg: string) => {
    if (!mountedRef.current) return;
    setAutoSaveNotice(msg);
    if (autoSaveTimerRef.current !== null) {
      window.clearTimeout(autoSaveTimerRef.current);
    }
    autoSaveTimerRef.current = window.setTimeout(() => {
      if (mountedRef.current) setAutoSaveNotice(null);
    }, 2200);
  };

  const flushDirtyEditsIfNeeded = (showToast = true) => {
    const snap = dirtyEditRef.current;
    if (!snap.isDirty) return;
    const flushKey = `${snap.assetId}:${JSON.stringify(snap.recipe)}`;
    if (lastFlushedKeyRef.current === flushKey) return;
    lastFlushedKeyRef.current = flushKey;
    void apiClient
      .saveAssetEdits(snap.assetId, { recipe: snap.recipe })
      .then(() => {
        if (showToast) showAutoSaveToast('Edits saved');
      })
      .catch(() => {
        if (lastFlushedKeyRef.current === flushKey) {
          lastFlushedKeyRef.current = null;
        }
      });
  };

  // Auto-save dirty parametric edits when stepping assets via keyboard or unmounting Loupe
  useEffect(() => {
    const currentAssetId = summary.id;
    return () => {
      if (dirtyEditRef.current.assetId === currentAssetId && dirtyEditRef.current.isDirty) {
        flushDirtyEditsIfNeeded(true);
      }
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [summary.id]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (autoSaveTimerRef.current !== null) {
        window.clearTimeout(autoSaveTimerRef.current);
      }
    };
  }, []);

  const handleGuardedPrev = () => {
    flushDirtyEditsIfNeeded(true);
    onPrev();
  };

  const handleGuardedNext = () => {
    flushDirtyEditsIfNeeded(true);
    onNext();
  };

  const handleGuardedClose = () => {
    flushDirtyEditsIfNeeded(false);
    onClose();
  };

  const applyZoomLevel = (next: number) => {
    const clamped = Math.max(1, Math.min(4, Number(next.toFixed(2))));
    setZoomLevel(clamped);
    if (clamped <= 1) {
      setPanOffset({ x: 0, y: 0 });
    }
  };

  const handleStageWheel = (e: React.WheelEvent<HTMLDivElement>) => {
    if (isVideo || playingLive || (activeVariant && activeCompareMode === 'split')) return;
    if (e.deltaY === 0) return;
    e.preventDefault();
    const factor = e.deltaY < 0 ? 1.25 : 0.8;
    setZoomLevel((prev) => {
      const raw = prev * factor;
      const next = raw <= 1.03 ? 1 : Math.min(4, Number(raw.toFixed(2)));
      if (next <= 1) {
        setPanOffset({ x: 0, y: 0 });
      }
      return next;
    });
  };

  // Signal worker to throttle heavy background CPU analysis while Loupe is open
  useEffect(() => {
    if (typeof apiClient.reportViewerActivity !== 'function') return;
    apiClient.reportViewerActivity(true, 30).catch(() => {});
    const id = window.setInterval(() => {
      apiClient.reportViewerActivity(true, 30).catch(() => {});
    }, 20_000);
    return () => {
      window.clearInterval(id);
      apiClient.reportViewerActivity(false, 5).catch(() => {});
    };
  }, []);

  // Reset local advisor hints when stepping to another asset
  useEffect(() => {
    setAutoDevelopReason(null);
    setRecommendedLutIds([]);
    setHoldCompareOriginal(false);
  }, [summary.id]);

  const handleMediaPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    const target = e.target as HTMLElement | null;
    if (target && target.closest('button, input, textarea, form')) return;
    if (zoomLevel <= 1) {
      if (showEditPanel && !isViewingRenderedExport) {
        holdOriginRef.current = { x: e.clientX, y: e.clientY };
        if (holdTimerRef.current !== null) window.clearTimeout(holdTimerRef.current);
        holdTimerRef.current = window.setTimeout(() => {
          setHoldCompareOriginal(true);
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
        setHoldCompareOriginal(false);
      }
    }
    const start = panStartRef.current;
    if (!start) return;
    const dx = e.clientX - start.x;
    const dy = e.clientY - start.y;
    if (Math.abs(dx) > 3 || Math.abs(dy) > 3) {
      panMovedRef.current = true;
    }
    setPanOffset({ x: start.originX + dx, y: start.originY + dy });
  };

  const handleMediaPointerEnd = () => {
    holdOriginRef.current = null;
    if (holdTimerRef.current !== null) {
      window.clearTimeout(holdTimerRef.current);
      holdTimerRef.current = null;
    }
    setHoldCompareOriginal(false);
    panStartRef.current = null;
    setIsPanning(false);
  };

  const effectiveGuidedPrompt = useMemo(() => {
    const trimmed = guidedLookPrompt.trim();
    if (selectedLookChip && trimmed) {
      return trimmed.toLowerCase().includes(selectedLookChip.toLowerCase())
        ? trimmed
        : `${selectedLookChip}: ${trimmed}`;
    }
    return selectedLookChip || trimmed || undefined;
  }, [selectedLookChip, guidedLookPrompt]);

  const openSaveVersionModal = (preferredLabel?: string) => {
    const acceptedTitle =
      preferredLabel?.trim() ||
      lastAppliedProposalTitle?.trim() ||
      proposals.find((p) => p.status === 'accepted' && p.title)?.title?.trim() ||
      'Edited Version';
    setSaveVersionDefaultLabel(acceptedTitle);
    setSaveVersionModalOpen(true);
  };

  const handleVersionSaved = (res: RenderVersionResponse) => {
    setSelectedVariantId(res.variant.id);
    setEditsData((prev) =>
      prev
        ? {
            ...prev,
            variants: [res.variant, ...prev.variants.filter((v) => v.id !== res.variant.id)],
          }
        : {
            asset_id: summary.id,
            active_stack: activeStack,
            stack_history: activeStack ? [activeStack] : [],
            proposals,
            variants: [res.variant, ...variants.filter((v) => v.id !== res.variant.id)],
            shadow_xmp_exists: true,
            active_cloud_jobs: activeCloudJobs,
          },
    );
    setEditError(null);
    setEditNotice(`Saved new version: ${res.filename}`);
    void apiClient
      .getAssetEdits(summary.id)
      .then((refreshed) => {
        setEditsData(refreshed);
        setActiveCloudJobs(refreshed.active_cloud_jobs ?? []);
      })
      .catch(() => {});
  };

  const selectedLut = useMemo(
    () => luts.find((l) => l.id === recipeDraft.lut_id) ?? null,
    [luts, recipeDraft.lut_id],
  );
  const previewStyle = useMemo(
    () => buildParametricPreviewStyle(recipeDraft, selectedLut),
    [recipeDraft, selectedLut],
  );

  const activeMasks: LocalMaskAdjustment[] = recipeDraft.masks ?? [];

  const handleUploadLutFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file) return;
    setUploadingLut(true);
    setLutError(null);
    try {
      const uploaded = await apiClient.uploadLut(file);
      setLuts((prev) => {
        const exists = prev.some((l) => l.id === uploaded.id);
        return exists ? prev.map((l) => (l.id === uploaded.id ? uploaded : l)) : [...prev, uploaded];
      });
      setRecipeDraft((r) => ({
        ...r,
        lut_id: uploaded.id,
        lut_strength: r.lut_strength ?? 1,
      }));
      setEditNotice(`Imported look "${uploaded.name}"`);
    } catch (err) {
      setLutError(`Could not import .cube look: ${String(err)}`);
    } finally {
      setUploadingLut(false);
    }
  };

  const handleGenerateMask = async (maskType: MaskType) => {
    setGeneratingMaskType(maskType);
    setMaskError(null);
    try {
      const maskOut = await apiClient.generateAssetMask(summary.id, maskType);
      setGeneratedMasks((prev) => ({ ...prev, [maskType]: maskOut }));
      setRecipeDraft((r) => {
        const existing = r.masks ?? [];
        const hasMask = existing.some((m) => m.mask_type === maskType);
        if (hasMask) {
          return {
            ...r,
            masks: existing.map((m) =>
              m.mask_type === maskType ? { ...m, mask_url: maskOut.mask_url } : m,
            ),
          };
        }
        return {
          ...r,
          masks: [
            ...existing,
            {
              mask_type: maskType,
              mask_url: maskOut.mask_url,
              feather: 4,
              invert: false,
              exposure_ev: 0,
              contrast: 0,
              temp_shift: 0,
              vibrance: 0,
            },
          ],
        };
      });
      setOverlayMaskType(maskType);
    } catch (err) {
      setMaskError(`Could not create ${formatMaskType(maskType)} mask: ${String(err)}`);
    } finally {
      setGeneratingMaskType(null);
    }
  };

  const updateMaskAdjustment = (
    maskType: string,
    patch: Partial<LocalMaskAdjustment>,
  ) => {
    setRecipeDraft((r) => ({
      ...r,
      masks: (r.masks ?? []).map((m) => (m.mask_type === maskType ? { ...m, ...patch } : m)),
    }));
  };

  const removeMaskAdjustment = (maskType: string) => {
    setRecipeDraft((r) => ({
      ...r,
      masks: (r.masks ?? []).filter((m) => m.mask_type !== maskType),
    }));
    if (overlayMaskType === maskType) {
      setOverlayMaskType(null);
    }
  };

  const activeRubyMaskUrl = useMemo(() => {
    if (!showEditPanel || !overlayMaskType) return null;
    const fromGen = generatedMasks[overlayMaskType]?.mask_url;
    if (fromGen) return fromGen;
    const fromRecipe = activeMasks.find((m) => m.mask_type === overlayMaskType)?.mask_url;
    return fromRecipe ?? `/media/mask/${summary.id}/${overlayMaskType}`;
  }, [showEditPanel, overlayMaskType, generatedMasks, activeMasks, summary.id]);

  const toggleSliderLock = (sliderKey: string) => {
    setLockedSliders((prev) =>
      prev.includes(sliderKey) ? prev.filter((k) => k !== sliderKey) : [...prev, sliderKey],
    );
  };

  const handleApplyMyStyle = async () => {
    setApplyingStyle(true);
    setTasteError(null);
    try {
      const res = await apiClient.predictTasteEdit(summary.id, {
        locked_sliders: lockedSliders,
        current_recipe: recipeDraft,
      });
      setRecipeDraft((prev) => {
        const merged: ParametricRecipe = {
          ...DEFAULT_PARAMETRIC_RECIPE,
          ...prev,
          ...res.recipe,
        };
        for (const key of lockedSliders) {
          if (key in prev) {
            (merged as unknown as Record<string, unknown>)[key] = (
              prev as unknown as Record<string, unknown>
            )[key];
          }
        }
        return merged;
      });
      setTasteExplanation(res.explanation);
      setTasteConfidence(res.confidence);
    } catch (err) {
      setTasteError(`Could not apply your style: ${String(err)}`);
    } finally {
      setApplyingStyle(false);
    }
  };

  const handleAutoDevelopLocal = async () => {
    if (autoDeveloping) return;
    setAutoDeveloping(true);
    setTasteError(null);
    try {
      const res = await apiClient.autoDevelopAsset(summary.id, {
        locked_sliders: lockedSliders,
        current_recipe: recipeDraft,
        include_film_look: true,
      });
      setRecipeDraft((prev) => {
        const merged: ParametricRecipe = {
          ...DEFAULT_PARAMETRIC_RECIPE,
          ...prev,
          ...res.recipe,
        };
        for (const key of lockedSliders) {
          if (key in prev) {
            (merged as unknown as Record<string, unknown>)[key] = (
              prev as unknown as Record<string, unknown>
            )[key];
          }
        }
        return merged;
      });
      setAutoDevelopReason(res.reason || 'Balanced natural');
      setRecommendedLutIds(res.ranked_lut_ids ?? []);
    } catch (err) {
      setTasteError(`Could not auto-enhance locally: ${String(err)}`);
    } finally {
      setAutoDeveloping(false);
    }
  };

  const handleStageTouchStart = (e: React.TouchEvent<HTMLDivElement>) => {
    const target = e.target as HTMLElement | null;
    if (target && (target.tagName === 'INPUT' || target.tagName === 'VIDEO')) {
      touchStartRef.current = null;
      return;
    }
    const touch = e.touches[0];
    if (touch) {
      touchStartRef.current = { x: touch.clientX, y: touch.clientY };
    }
  };

  const handleStageTouchEnd = (e: React.TouchEvent<HTMLDivElement>) => {
    const start = touchStartRef.current;
    touchStartRef.current = null;
    if (!start) return;
    const touch = e.changedTouches[0];
    if (!touch) return;
    const dx = touch.clientX - start.x;
    const dy = touch.clientY - start.y;
    if (Math.abs(dx) >= 50 && Math.abs(dx) > Math.abs(dy) * 1.2) {
      if (dx < 0 && hasNext) {
        handleGuardedNext();
      } else if (dx > 0 && hasPrev) {
        handleGuardedPrev();
      }
    } else if (zoomLevel <= 1 && dy >= 80 && Math.abs(dy) > Math.abs(dx) * 1.3) {
      // Swipe down to return to thumbnail grid (mobile friendly)
      handleGuardedClose();
    }
  };

  const saveCurrentEdits = async (): Promise<void> => {
    setSavingEdit(true);
    setEditNotice(null);
    setEditError(null);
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
    } catch (err) {
      setEditError(`Could not save edits: ${formatErrorMessage(err)}`);
      throw err;
    } finally {
      setSavingEdit(false);
    }
  };

  const handleSaveEdit = async () => {
    try {
      await saveCurrentEdits();
    } catch {
      // editError banner displays the failure in the Edit panel
    }
  };

  const handleRevertEdit = async () => {
    setSavingEdit(true);
    setEditNotice(null);
    setEditError(null);
    try {
      const res = await apiClient.revertAssetEdits(summary.id, null);
      setRecipeDraft(res.active_stack?.recipe ?? DEFAULT_PARAMETRIC_RECIPE);
      setEditsData((prev) => (prev ? { ...prev, active_stack: res.active_stack } : prev));
      setEditNotice('Reverted to original');
    } catch (err) {
      setEditError(`Could not revert edits: ${formatErrorMessage(err)}`);
    } finally {
      setSavingEdit(false);
    }
  };

  const handleProposalAction = async (proposal: EditProposalOut, action: 'accept' | 'reject') => {
    setSavingEdit(true);
    setEditNotice(null);
    setEditError(null);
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
        if (proposal.title) {
          setLastAppliedProposalTitle(proposal.title);
        }
        setEditNotice(
          proposal.title ? `Applied "${proposal.title}"` : 'Applied proposed edit',
        );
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
    } catch (err) {
      setEditError(
        action === 'accept'
          ? `Could not apply edit suggestion: ${formatErrorMessage(err)}`
          : `Could not dismiss edit suggestion: ${formatErrorMessage(err)}`,
      );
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
      lastSavedCaptionRef.current = captionDraft;
      setCaptionSaved(true);
      setTimeout(() => setCaptionSaved(false), 1800);
    } finally {
      setSavingCaption(false);
    }
  };

  const handleCopyRelPath = async () => {
    if (!asset.rel_path) return;
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        await navigator.clipboard.writeText(asset.rel_path);
      } else {
        const ta = document.createElement('textarea');
        ta.value = asset.rel_path;
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.select();
        document.execCommand('copy');
        document.body.removeChild(ta);
      }
      setCopiedPath(true);
      setTimeout(() => {
        if (mountedRef.current) setCopiedPath(false);
      }, 1800);
    } catch {
      // ignore clipboard errors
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

  const imageCandidates = useMemo(() => {
    const raw = activeBurstFrame
      ? [
          `/media/proxy/${activeBurstFrame.id}/loupe_2560`,
          activeBurstFrame.grid_url,
          activeBurstFrame.micro_url,
        ]
      : [
          matchingDetail?.loupe_url,
          summary.grid_url,
          summary.micro_url,
          matchingDetail?.original_url,
        ];
    const seen = new Set<string>();
    const list: string[] = [];
    for (const url of raw) {
      if (url && !seen.has(url)) {
        seen.add(url);
        list.push(url);
      }
    }
    return list;
  }, [
    activeBurstFrame,
    matchingDetail?.loupe_url,
    matchingDetail?.original_url,
    summary.grid_url,
    summary.micro_url,
  ]);

  const variantSelected = Boolean(activeVariant && activeCompareMode === 'variant');
  const isViewingRenderedExport = Boolean(
    variantSelected && activeVariant?.variant_type === 'rendered_export',
  );
  const effectiveCompareOriginal = isParametricCompareOriginal || holdCompareOriginal;
  const stageImageStyle =
    isViewingRenderedExport || effectiveCompareOriginal ? undefined : previewStyle;
  const displayCandidates = useMemo(() => {
    if (!variantSelected || !activeVariant?.variant_url) {
      return imageCandidates;
    }
    return [
      activeVariant.variant_url,
      ...imageCandidates.filter((url) => url !== activeVariant.variant_url),
    ];
  }, [variantSelected, activeVariant?.variant_url, imageCandidates]);

  // Progressive image loading & graceful fallback state keyed by asset.id so stepping h/l resets immediately
  const [imgLoadState, setImgLoadState] = useState<{
    assetId: number;
    failedUrls: string[];
    loadedUrl: string | null;
  }>({ assetId: asset.id, failedUrls: [], loadedUrl: null });

  const failedImageUrls = imgLoadState.assetId === asset.id ? imgLoadState.failedUrls : [];
  const loadedImageUrl = imgLoadState.assetId === asset.id ? imgLoadState.loadedUrl : null;

  const markImageLoaded = (url: string) => {
    setImgLoadState((prev) =>
      prev.assetId === asset.id
        ? { ...prev, loadedUrl: url }
        : { assetId: asset.id, failedUrls: [], loadedUrl: url },
    );
  };

  const markImageFailed = (url: string) => {
    setImgLoadState((prev) => {
      if (prev.assetId !== asset.id) {
        return { assetId: asset.id, failedUrls: [url], loadedUrl: null };
      }
      if (prev.failedUrls.includes(url)) return prev;
      return { ...prev, failedUrls: [...prev.failedUrls, url] };
    });
  };

  const imageUrl = imageCandidates.find((url) => !failedImageUrls.includes(url)) ?? null;
  const displayImageUrl = displayCandidates.find((url) => !failedImageUrls.includes(url)) ?? null;

  // Keep cached lower-res preview (grid_640 / micro_320) visible while high-res loupe_2560 loads
  const progressiveUnderlayUrl = useMemo(() => {
    if (variantSelected || !displayImageUrl || loadedImageUrl === displayImageUrl) {
      return null;
    }
    const previewCandidates = activeBurstFrame
      ? [activeBurstFrame.grid_url, activeBurstFrame.micro_url]
      : [summary.grid_url, summary.micro_url];
    for (const url of previewCandidates) {
      if (url && url !== displayImageUrl && !failedImageUrls.includes(url)) {
        return url;
      }
    }
    return null;
  }, [
    variantSelected,
    displayImageUrl,
    loadedImageUrl,
    activeBurstFrame,
    summary.grid_url,
    summary.micro_url,
    failedImageUrls,
  ]);

  const effectiveAspectRatio = useMemo(() => {
    if (naturalRatio && naturalRatio.assetId === asset.id && naturalRatio.ratio > 0) {
      return naturalRatio.ratio;
    }
    if (
      asset.aspect_ratio &&
      Number.isFinite(asset.aspect_ratio) &&
      asset.aspect_ratio > 0
    ) {
      return asset.aspect_ratio;
    }
    if (asset.width && asset.height && asset.width > 0 && asset.height > 0) {
      return asset.width / asset.height;
    }
    return null;
  }, [naturalRatio, asset.id, asset.aspect_ratio, asset.width, asset.height]);

  const fittedBox = useMemo<{ width: number; height: number } | null>(() => {
    const availW = stageSize.width;
    const availH = stageSize.height;
    if (availW <= 0 || availH <= 0 || !effectiveAspectRatio || effectiveAspectRatio <= 0) {
      return null;
    }
    const stageRatio = availW / availH;
    if (stageRatio > effectiveAspectRatio) {
      const height = Math.max(1, Math.round(availH));
      const width = Math.max(1, Math.round(availH * effectiveAspectRatio));
      return { width, height };
    }
    const width = Math.max(1, Math.round(availW));
    const height = Math.max(1, Math.round(availW / effectiveAspectRatio));
    return { width, height };
  }, [stageSize.width, stageSize.height, effectiveAspectRatio]);

  const videoSrc = matchingDetail?.original_url || matchingDetail?.loupe_url || '';

  const matchedTimestampSec =
    summary.matched_timestamp_sec ?? detail?.matched_timestamp_sec ?? null;
  const videoKeyframes = detail?.video_intelligence?.keyframes ?? [];
  const videoTranscriptSegments =
    transcriptOverride ?? detail?.video_intelligence?.transcript_segments ?? [];

  const seekVideoTo = (sec: number) => {
    const target = Math.max(0, sec);
    setActiveTranscriptSec(target);
    if (videoRef.current) {
      videoRef.current.currentTime = target;
    }
  };

  // Auto-seek video when opened with matched_timestamp_sec (e.g. from search or Ask Mirrormere)
  useEffect(() => {
    if (!isVideo || matchedTimestampSec === null || matchedTimestampSec < 0) return;
    setActiveTranscriptSec(matchedTimestampSec);
    if (videoRef.current) {
      videoRef.current.currentTime = matchedTimestampSec;
    }
  }, [isVideo, summary.id, videoSrc, matchedTimestampSec]);

  const handleTranscribeVideo = async () => {
    setTranscribingVideo(true);
    setVideoError(null);
    setVideoNotice(null);
    try {
      const res = await apiClient.transcribeVideo(asset.id);
      setTranscriptOverride(res.transcript_segments ?? []);
      setVideoNotice(
        res.segments_count > 0
          ? `Transcribed ${res.segments_count} spoken segment${res.segments_count === 1 ? '' : 's'}`
          : 'No speech detected in this video',
      );
    } catch (err) {
      setVideoError(`Could not transcribe audio: ${String(err)}`);
    } finally {
      setTranscribingVideo(false);
    }
  };

  const handleAnalyzeVideo = async () => {
    setAnalyzingVideo(true);
    setVideoError(null);
    setVideoNotice(null);
    try {
      const res = await apiClient.analyzeVideo(asset.id);
      setVideoNotice(`Indexed ${res.keyframes_count} key moment${res.keyframes_count === 1 ? '' : 's'}`);
    } catch (err) {
      setVideoError(`Could not index video scenes: ${String(err)}`);
    } finally {
      setAnalyzingVideo(false);
    }
  };

  const locationParts = detail?.location
    ? [
        detail.location.country,
        detail.location.region,
        detail.location.city,
        detail.location.locality,
      ].filter((p): p is string => Boolean(p && p.trim()))
    : [];

  // Allow mobile browser Back button / edge-swipe to close Loupe instead of leaving the site
  const onCloseLatestRef = useRef(handleGuardedClose);
  onCloseLatestRef.current = handleGuardedClose;
  useEffect(() => {
    let pushed = false;
    try {
      window.history.pushState({ mirrormereLoupe: true }, '');
      pushed = true;
    } catch {
      // ignore restricted history environments
    }
    const handlePopState = () => {
      pushed = false;
      onCloseLatestRef.current();
    };
    window.addEventListener('popstate', handlePopState);
    return () => {
      window.removeEventListener('popstate', handlePopState);
      if (pushed && (window.history.state as { mirrormereLoupe?: boolean } | null)?.mirrormereLoupe) {
        try {
          window.history.back();
        } catch {
          // ignore
        }
      }
    };
  }, []);

  return (
    <div
      className="fixed inset-0 z-30 flex flex-col bg-[var(--mm-bg)] text-[var(--mm-fg)] overflow-hidden"
      data-testid="loupe-view"
    >
      {/* Top Loupe Toolbar — Back button pinned left; actions scroll horizontally on mobile */}
      <header className="shrink-0 h-12 md:h-11 px-2 md:px-3 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/90 flex items-center gap-2 xl:gap-3 select-none overflow-hidden">
        {/* Pinned Back Button (never clipped on narrow mobile viewports) */}
        <button
          type="button"
          onClick={handleGuardedClose}
          aria-label="Back to Grid"
          className="flex items-center gap-1.5 px-2.5 py-1.5 md:px-2 md:py-1 text-xs font-medium border border-[var(--mm-accent)]/60 md:border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius shrink-0"
          title="Back to Grid (Esc)"
        >
          <ArrowLeft className="w-4 h-4 md:w-3.5 md:h-3.5" />
          <span className="hidden sm:inline">Grid</span>
        </button>

        <div className="hidden lg:flex items-center gap-2 min-w-0 flex-1">
          <span className="text-xs font-medium min-w-0 truncate" title={asset.rel_path}>
            {asset.filename}
          </span>
          <span className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)] shrink-0">
            {index + 1} / {Math.max(totalCount, index + 1).toLocaleString()}
          </span>
        </div>

        {/* Scrollable Curation & Action Strip (swipeable on mobile, centered/right-aligned on desktop) */}
        <div className="flex-1 lg:flex-none min-w-0 flex items-center justify-start lg:justify-end gap-1.5 xl:gap-2 overflow-x-auto py-0.5">
        {/* Center Curation Controls */}
        <div className="flex items-center gap-1.5 xl:gap-2 shrink-0">
          {/* Star Rating */}
          <div className="flex items-center gap-0.5 px-1.5 xl:px-2 py-1 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius">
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
              className={`px-1.5 xl:px-2 py-1 text-xs border mm-radius flex items-center gap-1 transition-colors ${
                asset.flag === 'pick'
                  ? 'border-[var(--mm-success)] bg-[var(--mm-success)]/20 text-[var(--mm-success)]'
                  : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
              }`}
            >
              <Check className="w-3.5 h-3.5" />
              <span className="hidden xl:inline">Pick</span>
            </button>
            <button
              type="button"
              onClick={() => onFlag(asset.flag === 'reject' ? 'none' : 'reject')}
              aria-label="Flag as Reject"
              title="Reject (x)"
              className={`px-1.5 xl:px-2 py-1 text-xs border mm-radius flex items-center gap-1 transition-colors ${
                asset.flag === 'reject'
                  ? 'border-[var(--mm-danger)] bg-[var(--mm-danger)]/20 text-[var(--mm-danger)]'
                  : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
              }`}
            >
              <X className="w-3.5 h-3.5" />
              <span className="hidden xl:inline">Reject</span>
            </button>
            <button
              type="button"
              data-testid="loupe-delete-btn"
              onClick={() => {
                setDeletePermanent(false);
                setDeleteError(null);
                setDeleteModalOpen(true);
              }}
              aria-label="Delete from disk"
              title="Delete from disk (Del)"
              className="px-1.5 xl:px-2 py-1 text-xs border border-[var(--mm-border)] hover:border-[var(--mm-danger)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-danger)] mm-radius flex items-center gap-1 transition-colors"
            >
              <Trash2 className="w-3.5 h-3.5" />
              <span className="hidden 2xl:inline">Delete</span>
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
        <div className="flex items-center gap-1 xl:gap-1.5 shrink-0">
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
                        : activeVariant.variant_type === 'rendered_export'
                          ? 'Edited'
                          : 'Cleaned',
                  },
                  { id: 'split', label: 'Compare (\\)' },
                ] as const
              ).map((m) => (
                <button
                  key={m.id}
                  type="button"
                  onClick={() => setCompareMode(m.id)}
                  className={`px-1.5 xl:px-2 py-0.5 text-[11px] rounded transition-colors ${
                    activeCompareMode === m.id
                      ? 'bg-[var(--mm-accent)] text-[#11121a] font-medium'
                      : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                  }`}
                >
                  {m.id === 'split' ? (
                    <span className="inline-flex items-center gap-1">
                      <Columns2 className="w-3 h-3" />
                      <span className="hidden xl:inline">{m.label}</span>
                    </span>
                  ) : (
                    m.label
                  )}
                </button>
              ))}
            </div>
          )}

          {!isVideo && !activeVariant && hasParametricChanges && (
            <button
              type="button"
              onClick={() => setCompareMode(isParametricCompareOriginal ? 'original' : 'split')}
              aria-label="Compare Original and Edited"
              aria-pressed={isParametricCompareOriginal}
              title="Toggle Original / Edited (\\)"
              className={`flex items-center gap-1 px-1.5 xl:px-2 py-1 text-xs border mm-radius transition-colors ${
                isParametricCompareOriginal
                  ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                  : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
              }`}
            >
              <Columns2 className="w-3.5 h-3.5" />
              <span className="hidden xl:inline">Compare (\)</span>
            </button>
          )}

          {!isVideo && (
            <button
              type="button"
              onClick={handleToggleEdit}
              aria-label="Toggle Edit Panel"
              aria-pressed={showEditPanel}
              title="Toggle Photo Edit Panel (e)"
              className={`flex items-center gap-1 px-1.5 xl:px-2 py-1 text-xs border mm-radius transition-colors ${
                showEditPanel
                  ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                  : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
              }`}
            >
              <SlidersHorizontal className="w-3.5 h-3.5" />
              <span className="hidden xl:inline">Edit</span>
            </button>
          )}

          {!isVideo && (
            <button
              type="button"
              onClick={handleToggleFaces}
              aria-label="Toggle Face Boxes"
              aria-pressed={showFacesOverlay}
              title="Show / Hide Face Boxes (f)"
              className={`flex items-center gap-1 px-1.5 xl:px-2 py-1 text-xs border mm-radius transition-colors ${
                showFacesOverlay
                  ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                  : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
              }`}
            >
              <ScanFace className="w-3.5 h-3.5" />
              <span className="hidden xl:inline">Faces</span>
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
              className={`flex items-center gap-1 px-1.5 xl:px-2 py-1 text-xs border mm-radius transition-colors ${
                facesZoomOpen
                  ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                  : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
              }`}
            >
              <ZoomIn className="w-3.5 h-3.5" />
              <span className="hidden xl:inline">Faces Close-Up</span>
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
              className="flex items-center gap-1 px-1.5 xl:px-2 py-1 text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius transition-colors"
            >
              <Images className="w-3.5 h-3.5" />
              <span className="hidden xl:inline">Find Similar</span>
            </button>
          )}

          {onAddToCollection && manualCollections.length > 0 && (
            <div className="relative">
              <button
                type="button"
                aria-label="Add to Collection"
                title="Add to Collection"
                onClick={() => setCollectionMenuOpen((o) => !o)}
                className="flex items-center gap-1 px-1.5 xl:px-2 py-1 text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
              >
                <FolderPlus className="w-3.5 h-3.5" />
                <span className={collectedNotice ? '' : 'hidden xl:inline'}>
                  {collectedNotice ?? 'Add to Collection'}
                </span>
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

          {onShareAssets && (
            <button
              type="button"
              data-testid="loupe-share-btn"
              aria-label="Share Photo"
              title="Share Photo"
              onClick={() =>
                onShareAssets(
                  [asset.id],
                  asset.filename || asset.captured_at?.slice(0, 10) || 'Shared Photo',
                )
              }
              className="flex items-center gap-1 px-1.5 xl:px-2 py-1 text-xs border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/22 mm-radius transition-colors"
            >
              <Share2 className="w-3.5 h-3.5" />
              <span className="hidden xl:inline">Share</span>
            </button>
          )}

          <button
            type="button"
            onClick={onToggleInspector}
            aria-label="Toggle Inspector"
            title="Toggle Inspector (i)"
            className={`flex items-center gap-1.5 px-1.5 xl:px-2.5 py-1 text-xs border mm-radius transition-colors ${
              inspectorOpen
                ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
            }`}
          >
            <Info className="w-3.5 h-3.5" />
            <span className="hidden xl:inline">Inspector</span>
          </button>
        </div>
        </div>
      </header>

      {/* Main Loupe Stage + Collapsible Right Inspector */}
      <div className="flex-1 flex min-h-0">
        {/* Media Stage + Optional Burst Filmstrip */}
        <div className="flex-1 flex flex-col min-w-0 bg-[#0d0e14]">
          <div
            data-testid="loupe-stage"
            onTouchStart={handleStageTouchStart}
            onTouchEnd={handleStageTouchEnd}
            onWheel={handleStageWheel}
            className="flex-1 relative flex items-center justify-center overflow-hidden select-none"
          >
            {/* Prev Button */}
            <button
              type="button"
              onClick={handleGuardedPrev}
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
            {!autoSaveNotice &&
              cleanupPollState &&
              cleanupPollState.assetId === summary.id && (
                <div
                  role="status"
                  data-testid="loupe-cleanup-pending-pill"
                  className="absolute top-3 left-1/2 -translate-x-1/2 z-20 inline-flex items-center gap-2 px-3 py-1 text-[11px] font-medium bg-[var(--mm-bg-elevated)]/95 border border-[var(--mm-accent)]/50 text-[var(--mm-accent)] shadow-lg rounded-full"
                >
                  <span className="w-2 h-2 rounded-full bg-[var(--mm-accent)] animate-pulse" />
                  <span>Generating AI cleanup…</span>
                </div>
              )}

            {/* Live Parametric Original / Edited Pill Badge */}
            {!isVideo &&
              !playingLive &&
              !activeVariant &&
              (isParametricCompareOriginal || hasParametricChanges) && (
                <button
                  type="button"
                  data-testid="parametric-compare-badge"
                  onClick={() =>
                    setCompareMode(isParametricCompareOriginal ? 'original' : 'split')
                  }
                  title="Toggle Original / Edited (\\)"
                  className={`absolute top-3 left-3 z-20 inline-flex items-center gap-1.5 px-2.5 py-1 text-[11px] font-semibold uppercase tracking-wider rounded-full shadow-lg border transition-colors ${
                    isParametricCompareOriginal
                      ? 'bg-black/80 text-white border-white/25 hover:border-white/50'
                      : 'bg-[var(--mm-accent)] text-[#11121a] border-[var(--mm-accent)] hover:opacity-90'
                  }`}
                >
                  <Columns2 className="w-3 h-3" />
                  <span>{isParametricCompareOriginal ? 'Original' : 'Edited'}</span>
                </button>
              )}

            {/* Media Renderer */}
            <div className="w-full h-full p-4">
              <div
                ref={stageRef}
                data-testid="loupe-stage-area"
                className="w-full h-full flex items-center justify-center"
              >
              {isVideo ? (
                <video
                  ref={videoRef}
                  key={videoSrc}
                  src={videoSrc}
                  controls
                  playsInline
                  data-testid="loupe-video-player"
                  onLoadedMetadata={(e) => {
                    if (matchedTimestampSec !== null && matchedTimestampSec >= 0) {
                      e.currentTarget.currentTime = matchedTimestampSec;
                    }
                  }}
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
              ) : displayImageUrl ? (
                <div
                  data-testid="loupe-zoom-container"
                  data-zoom-scale={zoomLevel}
                  onPointerDown={handleMediaPointerDown}
                  onPointerMove={handleMediaPointerMove}
                  onPointerUp={handleMediaPointerEnd}
                  onPointerCancel={handleMediaPointerEnd}
                  onDoubleClick={() => applyZoomLevel(zoomLevel > 1 ? 1 : 2)}
                  onClick={() => {
                    if (!panMovedRef.current) setActiveFaceId(null);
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
                  } items-center justify-center ${
                    zoomLevel > 1
                      ? isPanning
                        ? 'cursor-grabbing'
                        : 'cursor-grab'
                      : 'cursor-zoom-in'
                  }`}
                >
                  {progressiveUnderlayUrl && (
                    <img
                      key={`underlay-${asset.id}-${progressiveUnderlayUrl}`}
                      src={progressiveUnderlayUrl}
                      alt=""
                      aria-hidden="true"
                      draggable={false}
                      data-testid="loupe-preview-underlay"
                      style={stageImageStyle}
                      onError={() => markImageFailed(progressiveUnderlayUrl)}
                      className={
                        fittedBox
                          ? 'w-full h-full object-contain select-none block'
                          : 'max-w-full max-h-[calc(100vh-110px)] object-contain select-none block'
                      }
                    />
                  )}
                  <img
                    key={`primary-${asset.id}`}
                    src={displayImageUrl}
                    alt={asset.filename}
                    draggable={false}
                    style={stageImageStyle}
                    onLoad={(e) => {
                      const natW = e.currentTarget.naturalWidth;
                      const natH = e.currentTarget.naturalHeight;
                      if (natW > 0 && natH > 0) {
                        setNaturalRatio({ assetId: asset.id, ratio: natW / natH });
                      }
                      markImageLoaded(displayImageUrl);
                    }}
                    onError={() => markImageFailed(displayImageUrl)}
                    className={
                      progressiveUnderlayUrl
                        ? 'absolute inset-0 w-full h-full object-contain select-none opacity-0 pointer-events-none'
                        : fittedBox
                          ? 'w-full h-full object-contain select-none block'
                          : 'max-w-full max-h-[calc(100vh-110px)] object-contain select-none block'
                    }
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

                  {/* Visual Crop Frame Indicator when cropped in Edit mode */}
                  {!isViewingRenderedExport &&
                    !isParametricCompareOriginal &&
                    showEditPanel &&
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
                        {activeFace.person_id && handleOpenPerson && (
                          <button
                            type="button"
                            onClick={() => {
                              const pid = activeFace.person_id;
                              if (pid) handleOpenPerson(pid);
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
                        onClick={() => applyZoomLevel(preset.scale)}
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
              onClick={handleGuardedNext}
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

              <div className="flex items-center gap-1.5 shrink-0 flex-wrap justify-end">
                {burstAiRationale && (
                  <button
                    type="button"
                    data-testid="burst-ai-rationale-pill"
                    onClick={() => {
                      const bestId =
                        activeBurst.group.best_asset_id ??
                        activeBurst.frames.find((f) => f.is_best)?.id ??
                        activeBurst.frames[0]!.id;
                      setBestShotModalState({
                        open: true,
                        approvalId: null,
                        initialResult: {
                          best_asset_id: bestId,
                          rationale: burstAiRationale,
                          ranking: [],
                          asset_ids: activeBurst.frames.map((f) => f.id),
                          model_id: '',
                          provider: cloudProvider,
                          burst_group_id: activeBurst.group.id,
                        },
                      });
                    }}
                    title={burstAiRationale}
                    className="inline-flex items-center gap-1.5 px-2.5 py-1.5 text-xs font-medium border border-emerald-400/55 bg-emerald-500/15 text-emerald-300 hover:bg-emerald-500/25 mm-radius"
                  >
                    <Sparkles className="w-3.5 h-3.5" />
                    <span>AI Pick · Why?</span>
                  </button>
                )}

                {onOpenCloudApproval && (
                  <button
                    type="button"
                    data-testid="burst-pick-best-cloud-btn"
                    disabled={scoringBurstApprovalId !== null}
                    onClick={() =>
                      onOpenCloudApproval({
                        operationType: 'cloud_burst_score',
                        assets: activeBurst.frames,
                        burstGroupId: activeBurst.group.id,
                        bestShotContext: {
                          source: 'loupe',
                          handlesBestShotReview: true,
                        },
                        onCompleted: (approval) => {
                          setScoringBurstApprovalId(approval.approval_id);
                          setBestShotModalState({
                            open: true,
                            approvalId: approval.approval_id,
                            initialResult: null,
                          });
                        },
                      })
                    }
                    className="inline-flex items-center gap-1.5 px-2.5 py-1.5 text-xs border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/20 disabled:opacity-60 mm-radius"
                  >
                    {scoringBurstApprovalId !== null ? (
                      <>
                        <Loader2 className="w-3.5 h-3.5 animate-spin" />
                        <span>Scoring burst with AI…</span>
                      </>
                    ) : (
                      <>
                        <Cloud className="w-3.5 h-3.5" />
                        <span>Pick Best Shot with {providerDisplayName}</span>
                      </>
                    )}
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

            {editError && (
              <div
                role="alert"
                data-testid="loupe-edit-error"
                className="px-2.5 py-1.5 text-[11px] border border-[var(--mm-danger)]/50 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)] mm-radius"
              >
                {editError}
              </div>
            )}

            {/* Live 64-bin Luminance Histogram */}
            <LuminanceHistogram imageUrl={displayImageUrl} recipe={recipeDraft} />

            {/* Primary Save New Version + Stack Save / Revert Actions */}
            <div className="space-y-2">
              <button
                type="button"
                data-testid="save-new-version-btn"
                disabled={savingEdit}
                onClick={() => openSaveVersionModal()}
                className="w-full inline-flex items-center justify-center gap-1.5 py-2 px-3 font-semibold bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-50 mm-radius shadow-xs"
              >
                <ImageDown className="w-4 h-4" />
                <span>Save New Version…</span>
              </button>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  disabled={savingEdit}
                  onClick={() => void handleSaveEdit()}
                  className="flex-1 inline-flex items-center justify-center gap-1.5 py-1.5 font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/20 disabled:opacity-50 mm-radius"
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
                  <span
                    className="text-[var(--mm-fg-muted)] cursor-pointer select-none"
                    title="Double-click to reset Straighten to 0°"
                    onDoubleClick={() =>
                      setRecipeDraft((r) => ({ ...r, straighten_deg: 0 }))
                    }
                  >
                    Straighten
                  </span>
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
                  onDoubleClick={() =>
                    setRecipeDraft((r) => ({ ...r, straighten_deg: 0 }))
                  }
                  title="Double-click to reset to 0°"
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

            {/* Film Looks (LUTs) */}
            <section
              data-testid="loupe-film-looks"
              className="space-y-2.5 pt-3 border-t border-[var(--mm-border)]"
            >
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                  <Palette className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                  <span>Film Looks</span>
                </div>
                <button
                  type="button"
                  disabled={uploadingLut}
                  onClick={() => lutFileInputRef.current?.click()}
                  className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50"
                >
                  <Upload className="w-3 h-3 text-[var(--mm-accent)]" />
                  <span>{uploadingLut ? 'Importing…' : 'Import .cube Look'}</span>
                </button>
                <input
                  ref={lutFileInputRef}
                  type="file"
                  accept=".cube"
                  aria-label="Import .cube Look file"
                  onChange={(e) => void handleUploadLutFile(e)}
                  className="hidden"
                />
              </div>

              {lutError && (
                <div className="text-[11px] text-[var(--mm-danger)]">{lutError}</div>
              )}

              <div className="grid grid-cols-2 gap-1.5">
                <button
                  type="button"
                  data-testid="lut-card-none"
                  aria-pressed={!recipeDraft.lut_id}
                  onClick={() => setRecipeDraft((r) => ({ ...r, lut_id: null }))}
                  className={`p-2 text-left border mm-radius transition-colors space-y-1.5 ${
                    !recipeDraft.lut_id
                      ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                      : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                  }`}
                >
                  <div className="h-2.5 w-full rounded-sm border border-[var(--mm-border)] bg-gradient-to-r from-[#24283b] via-[#565f89] to-[#c0caf5]" />
                  <div className="text-[11px] font-medium truncate">None</div>
                </button>

                {(recommendedLutIds.length > 0
                  ? [...luts].sort((a, b) => {
                      const ia = recommendedLutIds.indexOf(a.id);
                      const ib = recommendedLutIds.indexOf(b.id);
                      if (ia === -1 && ib === -1) return 0;
                      if (ia === -1) return 1;
                      if (ib === -1) return -1;
                      return ia - ib;
                    })
                  : luts
                ).map((lut) => {
                  const active = recipeDraft.lut_id === lut.id;
                  const isTopRecommended = recommendedLutIds[0] === lut.id;
                  const swatches =
                    lut.preview_swatches && lut.preview_swatches.length > 0
                      ? lut.preview_swatches
                      : ['#3b4261', '#7aa2f7', '#e0af68'];
                  return (
                    <button
                      key={lut.id}
                      type="button"
                      data-testid={`lut-card-${lut.id}`}
                      aria-pressed={active}
                      title={lut.description || lut.name}
                      onClick={() =>
                        setRecipeDraft((r) => ({
                          ...r,
                          lut_id: lut.id,
                          lut_strength: r.lut_strength ?? 1,
                        }))
                      }
                      className={`p-2 text-left border mm-radius transition-colors space-y-1.5 ${
                        active
                          ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-fg)] ring-1 ring-[var(--mm-accent)]/50'
                          : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:border-[var(--mm-fg-muted)]'
                      }`}
                    >
                      <div className="flex h-2.5 w-full overflow-hidden rounded-sm border border-white/10">
                        {swatches.map((hex, i) => (
                          <span
                            key={`${lut.id}-${hex}-${i}`}
                            className="flex-1 h-full"
                            style={{ backgroundColor: hex }}
                          />
                        ))}
                      </div>
                      <div className="flex items-center justify-between gap-1">
                        <span className="text-[11px] font-medium truncate text-[var(--mm-fg)]">
                          {lut.name}
                        </span>
                        {isTopRecommended && (
                          <span className="px-1 py-0.2 text-[9px] font-semibold uppercase rounded bg-[var(--mm-accent)]/20 text-[var(--mm-accent)] shrink-0">
                            Fit
                          </span>
                        )}
                      </div>
                    </button>
                  );
                })}
              </div>

              {recipeDraft.lut_id && (
                <label className="block space-y-0.5 pt-1">
                  <div className="flex justify-between text-[11px]">
                    <span
                      className="text-[var(--mm-fg-muted)] cursor-pointer select-none"
                      title="Double-click to reset Look Strength to 100%"
                      onDoubleClick={() =>
                        setRecipeDraft((r) => ({ ...r, lut_strength: 1 }))
                      }
                    >
                      Look Strength
                    </span>
                    <span className="font-mono-tabular">
                      {Math.round((recipeDraft.lut_strength ?? 1) * 100)}%
                    </span>
                  </div>
                  <input
                    type="range"
                    min={0}
                    max={100}
                    step={1}
                    value={Math.round((recipeDraft.lut_strength ?? 1) * 100)}
                    onChange={(e) =>
                      setRecipeDraft((r) => ({
                        ...r,
                        lut_strength: Number(e.target.value) / 100,
                      }))
                    }
                    onDoubleClick={() =>
                      setRecipeDraft((r) => ({ ...r, lut_strength: 1 }))
                    }
                    title="Double-click to reset to 100%"
                    aria-label="Look Strength"
                    className="w-full accent-[var(--mm-accent)]"
                  />
                </label>
              )}
            </section>

            {/* Selective Masks (Local AI) */}
            <section
              data-testid="loupe-selective-masks"
              className="space-y-2.5 pt-3 border-t border-[var(--mm-border)]"
            >
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                  <Sparkles className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                  <span>Selective Masks (Local AI)</span>
                </div>
                {generatingMaskType && (
                  <span className="text-[10px] font-mono-tabular text-[var(--mm-accent)]">
                    Masking…
                  </span>
                )}
              </div>

              <div className="flex flex-wrap gap-1">
                {MASK_TYPE_OPTIONS.map((opt) => {
                  const hasActive = activeMasks.some((m) => m.mask_type === opt.id);
                  const isBusy = generatingMaskType === opt.id;
                  return (
                    <button
                      key={opt.id}
                      type="button"
                      disabled={generatingMaskType !== null}
                      data-testid={`mask-create-${opt.id}`}
                      onClick={() => void handleGenerateMask(opt.id)}
                      className={`px-2 py-1 text-[11px] border mm-radius transition-colors disabled:opacity-50 ${
                        hasActive
                          ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/18 text-[var(--mm-accent)] font-medium'
                          : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg)] hover:border-[var(--mm-accent)]'
                      }`}
                    >
                      {isBusy ? `${opt.label}…` : opt.label}
                    </button>
                  );
                })}
              </div>

              {maskError && (
                <div className="text-[11px] text-[var(--mm-danger)]">{maskError}</div>
              )}

              {activeMasks.length > 0 && (
                <div className="space-y-2.5">
                  {activeMasks.map((mask) => {
                    const label = formatMaskType(mask.mask_type);
                    const overlayOn = overlayMaskType === mask.mask_type;
                    return (
                      <div
                        key={mask.mask_type}
                        data-testid={`active-mask-${mask.mask_type}`}
                        className="p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/70 mm-radius space-y-2"
                      >
                        <div className="flex items-center justify-between gap-1.5">
                          <span className="text-[11px] font-semibold text-[var(--mm-fg)]">
                            {label} Mask
                          </span>
                          <div className="flex items-center gap-1">
                            <button
                              type="button"
                              aria-pressed={overlayOn}
                              onClick={() =>
                                setOverlayMaskType(overlayOn ? null : mask.mask_type)
                              }
                              title="Toggle translucent ruby mask overlay"
                              className={`inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] border rounded transition-colors ${
                                overlayOn
                                  ? 'border-rose-500/70 bg-rose-500/20 text-rose-300'
                                  : 'border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                              }`}
                            >
                              <Eye className="w-3 h-3" />
                              <span>Overlay</span>
                            </button>
                            <button
                              type="button"
                              aria-pressed={mask.invert}
                              aria-label={`Invert ${label} mask`}
                              onClick={() =>
                                updateMaskAdjustment(mask.mask_type, { invert: !mask.invert })
                              }
                              className={`px-1.5 py-0.5 text-[10px] border rounded transition-colors ${
                                mask.invert
                                  ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/20 text-[var(--mm-accent)]'
                                  : 'border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                              }`}
                            >
                              Invert
                            </button>
                            <button
                              type="button"
                              aria-label={`Remove ${label} mask`}
                              onClick={() => removeMaskAdjustment(mask.mask_type)}
                              className="p-0.5 text-[var(--mm-fg-muted)] hover:text-[var(--mm-danger)]"
                            >
                              <Trash2 className="w-3 h-3" />
                            </button>
                          </div>
                        </div>

                        <div className="space-y-1.5">
                          <label className="block space-y-0.5">
                            <div className="flex justify-between text-[10px]">
                              <span
                                className="text-[var(--mm-fg-muted)] cursor-pointer select-none"
                                title="Double-click to reset to 0"
                                onDoubleClick={() =>
                                  updateMaskAdjustment(mask.mask_type, { exposure_ev: 0 })
                                }
                              >
                                Exposure
                              </span>
                              <span className="font-mono-tabular">
                                {mask.exposure_ev.toFixed(1)} EV
                              </span>
                            </div>
                            <input
                              type="range"
                              min={-2}
                              max={2}
                              step={0.1}
                              value={mask.exposure_ev}
                              onChange={(e) =>
                                updateMaskAdjustment(mask.mask_type, {
                                  exposure_ev: Number(e.target.value),
                                })
                              }
                              onDoubleClick={() =>
                                updateMaskAdjustment(mask.mask_type, { exposure_ev: 0 })
                              }
                              title="Double-click to reset to 0"
                              aria-label={`${label} Exposure`}
                              className="w-full accent-[var(--mm-accent)]"
                            />
                          </label>

                          <label className="block space-y-0.5">
                            <div className="flex justify-between text-[10px]">
                              <span
                                className="text-[var(--mm-fg-muted)] cursor-pointer select-none"
                                title="Double-click to reset to 0"
                                onDoubleClick={() =>
                                  updateMaskAdjustment(mask.mask_type, { contrast: 0 })
                                }
                              >
                                Contrast
                              </span>
                              <span className="font-mono-tabular">{mask.contrast}</span>
                            </div>
                            <input
                              type="range"
                              min={-100}
                              max={100}
                              step={1}
                              value={mask.contrast}
                              onChange={(e) =>
                                updateMaskAdjustment(mask.mask_type, {
                                  contrast: Number(e.target.value),
                                })
                              }
                              onDoubleClick={() =>
                                updateMaskAdjustment(mask.mask_type, { contrast: 0 })
                              }
                              title="Double-click to reset to 0"
                              aria-label={`${label} Contrast`}
                              className="w-full accent-[var(--mm-accent)]"
                            />
                          </label>

                          <label className="block space-y-0.5">
                            <div className="flex justify-between text-[10px]">
                              <span
                                className="text-[var(--mm-fg-muted)] cursor-pointer select-none"
                                title="Double-click to reset to 0"
                                onDoubleClick={() =>
                                  updateMaskAdjustment(mask.mask_type, { temp_shift: 0 })
                                }
                              >
                                Warmth
                              </span>
                              <span className="font-mono-tabular">{mask.temp_shift}</span>
                            </div>
                            <input
                              type="range"
                              min={-100}
                              max={100}
                              step={1}
                              value={mask.temp_shift}
                              onChange={(e) =>
                                updateMaskAdjustment(mask.mask_type, {
                                  temp_shift: Number(e.target.value),
                                })
                              }
                              onDoubleClick={() =>
                                updateMaskAdjustment(mask.mask_type, { temp_shift: 0 })
                              }
                              title="Double-click to reset to 0"
                              aria-label={`${label} Warmth`}
                              className="w-full accent-[var(--mm-accent)]"
                            />
                          </label>

                          <label className="block space-y-0.5">
                            <div className="flex justify-between text-[10px]">
                              <span
                                className="text-[var(--mm-fg-muted)] cursor-pointer select-none"
                                title="Double-click to reset to 0"
                                onDoubleClick={() =>
                                  updateMaskAdjustment(mask.mask_type, { vibrance: 0 })
                                }
                              >
                                Vibrance
                              </span>
                              <span className="font-mono-tabular">{mask.vibrance}</span>
                            </div>
                            <input
                              type="range"
                              min={-100}
                              max={100}
                              step={1}
                              value={mask.vibrance}
                              onChange={(e) =>
                                updateMaskAdjustment(mask.mask_type, {
                                  vibrance: Number(e.target.value),
                                })
                              }
                              onDoubleClick={() =>
                                updateMaskAdjustment(mask.mask_type, { vibrance: 0 })
                              }
                              title="Double-click to reset to 0"
                              aria-label={`${label} Vibrance`}
                              className="w-full accent-[var(--mm-accent)]"
                            />
                          </label>
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </section>

            {/* Personal Taste — Apply My Style (Local) */}
            <section
              data-testid="loupe-apply-my-style"
              className="p-2.5 border border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/8 mm-radius space-y-2"
            >
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-accent)]">
                  <Sparkles className="w-3.5 h-3.5" />
                  <span>My Darkroom Style</span>
                </div>
                {tasteProfile && (
                  <span className="font-mono-tabular text-[10px] px-1.5 py-0.5 rounded border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)]">
                    {tasteProfile.ready
                      ? `${tasteProfile.edit_count} edits`
                      : `${tasteProfile.edit_count}/${tasteProfile.min_edits_recommended} edits`}
                  </span>
                )}
              </div>

              <p
                data-testid="taste-profile-summary"
                className="text-[11px] text-[var(--mm-fg-muted)] leading-snug"
              >
                {tasteProfile?.style_summary ||
                  'Learns your personal editing style locally from your saved edits.'}
              </p>

              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  data-testid="auto-develop-local-btn"
                  disabled={autoDeveloping || applyingStyle}
                  onClick={() => void handleAutoDevelopLocal()}
                  title="Zero-LLM closed-loop local exposure, white balance & film look advisor (hold photo to peek Original)"
                  className="flex-1 inline-flex items-center justify-center gap-1.5 py-1.5 px-2 font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-bg)] text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/15 disabled:opacity-50 mm-radius"
                >
                  <Sparkles className="w-3.5 h-3.5" />
                  <span>{autoDeveloping ? 'Analyzing…' : 'Auto Enhance'}</span>
                </button>
                <button
                  type="button"
                  data-testid="apply-my-style-btn"
                  disabled={applyingStyle || autoDeveloping}
                  onClick={() => void handleApplyMyStyle()}
                  className="flex-1 inline-flex items-center justify-center gap-1.5 py-1.5 px-2 font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-50 mm-radius"
                >
                  <Wand2 className="w-3.5 h-3.5" />
                  <span>{applyingStyle ? 'Applying…' : 'Apply My Style'}</span>
                </button>
                {lockedSliders.length > 0 && (
                  <span
                    data-testid="locked-sliders-count"
                    className="inline-flex items-center gap-1 px-2 py-1 text-[10px] font-mono-tabular border border-[var(--mm-warning)]/50 bg-[var(--mm-warning)]/12 text-[var(--mm-warning)] rounded shrink-0"
                  >
                    <Lock className="w-2.5 h-2.5" />
                    <span>{lockedSliders.length} locked</span>
                  </span>
                )}
              </div>

              {autoDevelopReason && (
                <div
                  data-testid="auto-develop-reason"
                  className="px-2 py-1.5 border border-[var(--mm-accent)]/40 bg-[var(--mm-bg)]/80 text-[11px] text-[var(--mm-fg)] rounded flex items-center justify-between gap-2"
                >
                  <span className="text-[var(--mm-accent)] font-medium">
                    Auto Enhance: {autoDevelopReason}
                  </span>
                  <span className="text-[10px] text-[var(--mm-fg-muted)]">Hold photo for Original</span>
                </div>
              )}

              {tasteExplanation && (
                <div
                  data-testid="taste-explanation"
                  className="p-2 border border-[var(--mm-success)]/40 bg-[var(--mm-bg)]/80 text-[11px] text-[var(--mm-fg)] rounded space-y-0.5"
                >
                  <div className="flex items-center justify-between gap-1 text-[10px] text-[var(--mm-success)] font-medium">
                    <span>Applied Your Style</span>
                    {tasteConfidence !== null && (
                      <span className="font-mono-tabular">
                        {Math.round(tasteConfidence * 100)}% match
                      </span>
                    )}
                  </div>
                  <p className="leading-snug text-[var(--mm-fg)]">{tasteExplanation}</p>
                </div>
              )}

              {tasteError && (
                <div className="text-[11px] text-[var(--mm-danger)]">{tasteError}</div>
              )}
            </section>

            {/* Light & Color Sliders */}
            <section className="space-y-2 pt-3 border-t border-[var(--mm-border)]">
              <div className="flex items-center justify-between gap-2">
                <div className="text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                  Light &amp; Color
                </div>
                <span className="text-[10px] text-[var(--mm-fg-muted)]">
                  Lock sliders to keep values
                </span>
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
              ).map((s) => {
                const lockable = LOCKABLE_SLIDER_KEYS.has(s.key);
                const isLocked = lockedSliders.includes(s.key);
                const inputId = `loupe-slider-${s.key}`;
                return (
                  <div key={s.key} className="space-y-0.5">
                    <div className="flex items-center justify-between text-[11px]">
                      <div className="flex items-center gap-1.5">
                        <label
                          htmlFor={inputId}
                          title={`Double-click to reset ${s.label} to 0`}
                          onDoubleClick={() =>
                            setRecipeDraft((r) => ({ ...r, [s.key]: 0 }))
                          }
                          className="text-[var(--mm-fg-muted)] cursor-pointer select-none hover:text-[var(--mm-fg)]"
                        >
                          {s.label}
                        </label>
                        {lockable && (
                          <button
                            type="button"
                            data-testid={`lock-slider-${s.key}`}
                            aria-label={`Lock ${s.label}`}
                            aria-pressed={isLocked}
                            onClick={() => toggleSliderLock(s.key)}
                            title={
                              isLocked
                                ? `Unlock ${s.label} (Apply My Style will adjust it)`
                                : `Lock ${s.label} (keep this value when applying your style)`
                            }
                            className={`p-0.5 rounded transition-colors ${
                              isLocked
                                ? 'text-[var(--mm-warning)] bg-[var(--mm-warning)]/15'
                                : 'text-[var(--mm-fg-muted)]/60 hover:text-[var(--mm-fg)]'
                            }`}
                          >
                            {isLocked ? (
                              <Lock className="w-3 h-3" />
                            ) : (
                              <Unlock className="w-3 h-3" />
                            )}
                          </button>
                        )}
                      </div>
                      <span className="font-mono-tabular">
                        {s.step < 1
                          ? Number(recipeDraft[s.key]).toFixed(1)
                          : recipeDraft[s.key]}
                        {s.unit}
                      </span>
                    </div>
                    <input
                      id={inputId}
                      type="range"
                      min={s.min}
                      max={s.max}
                      step={s.step}
                      value={recipeDraft[s.key]}
                      onChange={(e) =>
                        setRecipeDraft((r) => ({ ...r, [s.key]: Number(e.target.value) }))
                      }
                      onDoubleClick={() =>
                        setRecipeDraft((r) => ({ ...r, [s.key]: 0 }))
                      }
                      title={`Double-click to reset ${s.label} to 0`}
                      aria-label={s.label}
                      className="w-full accent-[var(--mm-accent)]"
                    />
                  </div>
                );
              })}
            </section>

            {/* Opt-In Cloud AI Edit & Nano Banana 3 Cleanup */}
            {onOpenCloudApproval && (
              <section className="space-y-3 pt-3 border-t border-[var(--mm-border)]">
                <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                  <Cloud className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                  <span>Cloud AI Tools (Opt-In)</span>
                </div>

                {/* Live Per-Photo Status Banner for Edit Proposals */}
                {activeProposeJob && (
                  <div
                    data-testid="cloud-propose-active-banner"
                    role="status"
                    className="p-2.5 border border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/12 text-[var(--mm-fg)] mm-radius space-y-1"
                  >
                    <div className="flex items-start gap-2">
                      <span className="mt-1 w-2 h-2 rounded-full bg-[var(--mm-accent)] animate-pulse shrink-0" />
                      <span className="text-[11px] leading-snug">
                        {formatCloudProvider(activeProposeJob.provider || cloudProvider)} is
                        analyzing this photo and will return with edit suggestions shortly…
                      </span>
                    </div>
                    {activeProposeJob.instruction_prompt && (
                      <div className="pl-4 text-[10px] text-[var(--mm-fg-muted)] truncate">
                        Direction: &ldquo;{activeProposeJob.instruction_prompt}&rdquo;
                      </div>
                    )}
                  </div>
                )}

                {/* Guided Look (Optional) Quick Chips + Freeform Prompt */}
                <div
                  data-testid="guided-look-section"
                  className="p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-2"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-[10px] uppercase tracking-wider font-semibold text-[var(--mm-fg-muted)]">
                      Guided Look (Optional)
                    </span>
                    {(selectedLookChip || guidedLookPrompt.trim()) && !activeProposeJob && (
                      <button
                        type="button"
                        onClick={() => {
                          setSelectedLookChip(null);
                          setGuidedLookPrompt('');
                        }}
                        className="text-[10px] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                      >
                        Clear
                      </button>
                    )}
                  </div>

                  <div className="flex flex-wrap gap-1">
                    {GUIDED_LOOK_CHIPS.map((chip) => {
                      const active = selectedLookChip === chip;
                      const chipSlug = chip.toLowerCase().replace(/[^a-z0-9]+/g, '-');
                      return (
                        <button
                          key={chip}
                          type="button"
                          disabled={Boolean(activeProposeJob)}
                          aria-pressed={active}
                          data-testid={`guided-look-chip-${chipSlug}`}
                          onClick={() => setSelectedLookChip((prev) => (prev === chip ? null : chip))}
                          className={`px-2 py-0.5 text-[10px] border rounded transition-colors disabled:opacity-45 ${
                            active
                              ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/20 text-[var(--mm-accent)] font-medium'
                              : 'border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:border-[var(--mm-accent)]/60'
                          }`}
                        >
                          {chip}
                        </button>
                      );
                    })}
                  </div>

                  <input
                    type="text"
                    value={guidedLookPrompt}
                    disabled={Boolean(activeProposeJob)}
                    onChange={(e) => setGuidedLookPrompt(e.target.value)}
                    placeholder="Optional: ask for a look (e.g. warmer skin tones, lift shadows, tighter crop)"
                    aria-label="Guided look prompt"
                    data-testid="guided-look-input"
                    className="w-full h-7 px-2 text-[11px] bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none disabled:opacity-50 mm-radius"
                  />

                  <button
                    type="button"
                    data-testid="suggest-edits-btn"
                    disabled={Boolean(activeProposeJob)}
                    onClick={() =>
                      onOpenCloudApproval({
                        operationType: 'cloud_edit_propose',
                        assets: [summary],
                        provider: cloudProvider,
                        instructionPrompt: effectiveGuidedPrompt,
                        instruction: effectiveGuidedPrompt,
                        onCompleted: (res) => recordApprovedCloudJob(res),
                      })
                    }
                    className="w-full inline-flex items-center justify-center gap-1.5 py-1.5 border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/20 disabled:opacity-50 disabled:cursor-not-allowed font-medium mm-radius"
                  >
                    <Sparkles className="w-3.5 h-3.5" />
                    <span>
                      {activeProposeJob
                        ? 'Analyzing photo…'
                        : `Suggest Edits with ${providerDisplayName}`}
                    </span>
                  </button>
                </div>

                {/* Live Per-Photo Status Banner for Nano Banana 3 Generative Edit */}
                {activeCleanupJob && (
                  <div
                    data-testid="cloud-cleanup-active-banner"
                    role="status"
                    className="p-2.5 border border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/12 text-[var(--mm-fg)] mm-radius space-y-1"
                  >
                    <div className="flex items-start gap-2">
                      <span className="mt-1 w-2 h-2 rounded-full bg-[var(--mm-accent)] animate-pulse shrink-0" />
                      <span className="text-[11px] leading-snug">
                        Nano Banana 3 is creating your edited version…
                      </span>
                    </div>
                    {activeCleanupJob.instruction_prompt && (
                      <div className="pl-4 text-[10px] text-[var(--mm-fg-muted)] truncate">
                        Prompt: &ldquo;{activeCleanupJob.instruction_prompt}&rdquo;
                      </div>
                    )}
                  </div>
                )}

                {/* Generative Edit / Cleanup (Nano Banana 3) */}
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    if (!cleanupPrompt.trim() || activeCleanupJob) return;
                    const prompt = cleanupPrompt.trim();
                    onOpenCloudApproval({
                      operationType: 'cloud_cleanup_nano',
                      assets: [summary],
                      instructionPrompt: prompt,
                      instruction: prompt,
                      onCompleted: (res) => recordApprovedCloudJob(res),
                    });
                  }}
                  className="p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-2"
                >
                  <label className="text-[11px] font-medium text-[var(--mm-fg)] block">
                    Generative Edit / Cleanup (Nano Banana 3)
                  </label>
                  <div className="flex flex-wrap gap-1">
                    {CLEANUP_QUICK_CHIPS.map((chip) => {
                      const active = cleanupPrompt.trim().toLowerCase() === chip.toLowerCase();
                      const chipSlug = chip.toLowerCase().replace(/[^a-z0-9]+/g, '-');
                      return (
                        <button
                          key={chip}
                          type="button"
                          disabled={Boolean(activeCleanupJob)}
                          aria-pressed={active}
                          data-testid={`cleanup-chip-${chipSlug}`}
                          onClick={() =>
                            setCleanupPrompt((prev) =>
                              prev.trim().toLowerCase() === chip.toLowerCase() ? '' : chip,
                            )
                          }
                          className={`px-2 py-0.5 text-[10px] border rounded transition-colors disabled:opacity-45 ${
                            active
                              ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/20 text-[var(--mm-accent)] font-medium'
                              : 'border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:border-[var(--mm-accent)]/60'
                          }`}
                        >
                          {chip}
                        </button>
                      );
                    })}
                  </div>
                  <div className="flex gap-1.5">
                    <input
                      type="text"
                      value={cleanupPrompt}
                      disabled={Boolean(activeCleanupJob)}
                      onChange={(e) => setCleanupPrompt(e.target.value)}
                      placeholder="Describe an edit or distraction to remove…"
                      aria-label="Generative edit or distraction cleanup instruction"
                      data-testid="cleanup-prompt-input"
                      className="flex-1 h-7 px-2 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none disabled:opacity-50 mm-radius"
                    />
                    <button
                      type="submit"
                      data-testid="cleanup-submit-btn"
                      disabled={!cleanupPrompt.trim() || Boolean(activeCleanupJob)}
                      className="inline-flex items-center gap-1 px-2.5 h-7 bg-[var(--mm-accent)] text-[#11121a] font-medium disabled:opacity-40 mm-radius shrink-0"
                    >
                      <Wand2 className="w-3 h-3" />
                      <span>{activeCleanupJob ? 'Creating…' : 'Edit'}</span>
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
                                disabled={Boolean(activeCleanupJob)}
                                onClick={() => {
                                  const inst = prop.cleanup_instruction ?? prop.rationale ?? '';
                                  onOpenCloudApproval({
                                    operationType: 'cloud_cleanup_nano',
                                    assets: [summary],
                                    instructionPrompt: inst,
                                    instruction: inst,
                                    proposalId: prop.id,
                                    onCompleted: (res) => recordApprovedCloudJob(res),
                                  });
                                }}
                                className="flex-1 py-1 bg-[var(--mm-accent)] text-[#11121a] font-medium disabled:opacity-45 rounded"
                              >
                                {activeCleanupJob
                                  ? 'Creating edited version…'
                                  : 'Run AI Distraction Cleanup'}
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
                        {prop.status === 'accepted' && prop.track === 'parametric' && (
                          <div className="pt-1 flex items-center justify-end">
                            <button
                              type="button"
                              data-testid={`proposal-save-version-${prop.id}`}
                              onClick={() => openSaveVersionModal(prop.title ?? undefined)}
                              className="inline-flex items-center gap-1 px-2 py-1 text-[11px] font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/22 rounded"
                            >
                              <ImageDown className="w-3 h-3" />
                              <span>Save New Version…</span>
                            </button>
                          </div>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </section>
            )}

            {/* Saved Versions Strip (Edited Versions & AI Cleanups) */}
            {variants.length > 0 && (
              <section
                data-testid="saved-versions-list"
                className="space-y-2 pt-3 border-t border-[var(--mm-border)]"
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                    <Layers className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                    <span>Saved Versions ({variants.length})</span>
                  </div>
                </div>

                <div className="space-y-1.5">
                  {variants.map((v) => {
                    const isSelected = activeVariant?.id === v.id;
                    const isViewing = isSelected && activeCompareMode === 'variant';
                    const isComparing = isSelected && activeCompareMode === 'split';
                    const isRendered = v.variant_type === 'rendered_export';
                    const badgeLabel = formatVariantType(v.variant_type);
                    const versionTitle =
                      v.prompt_text || v.instruction_prompt || badgeLabel;

                    return (
                      <div
                        key={v.id}
                        data-testid={`saved-version-${v.id}`}
                        className={`p-2 border mm-radius space-y-1.5 transition-colors ${
                          isSelected && activeCompareMode !== 'original'
                            ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/10'
                            : 'border-[var(--mm-border)] bg-[var(--mm-bg)]/65'
                        }`}
                      >
                        <div className="flex items-start justify-between gap-2">
                          <div className="min-w-0 flex-1 space-y-0.5">
                            <div className="flex items-center gap-1.5 flex-wrap">
                              <span
                                className={`px-1.5 py-0.5 text-[9px] font-semibold uppercase tracking-wider rounded border ${
                                  isRendered
                                    ? 'border-[var(--mm-success)]/50 bg-[var(--mm-success)]/15 text-[var(--mm-success)]'
                                    : 'border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                                }`}
                              >
                                {badgeLabel}
                              </span>
                              <span
                                className="text-[11px] font-medium text-[var(--mm-fg)] truncate"
                                title={versionTitle}
                              >
                                {versionTitle}
                              </span>
                            </div>
                            <div className="text-[10px] font-mono-tabular text-[var(--mm-fg-muted)]">
                              {v.width && v.height ? `${v.width} × ${v.height}` : 'Full resolution'}
                              {v.byte_size ? ` · ${formatBytes(v.byte_size)}` : ''}
                            </div>
                          </div>
                        </div>

                        <div className="flex items-center gap-1.5">
                          <button
                            type="button"
                            onClick={() => {
                              setSelectedVariantId(v.id);
                              setCompareMode(isViewing ? 'original' : 'variant');
                            }}
                            className={`px-2 py-0.5 text-[10px] border rounded transition-colors ${
                              isViewing
                                ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)] text-[#11121a] font-medium'
                                : 'border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] hover:border-[var(--mm-accent)]'
                            }`}
                          >
                            {isViewing ? 'Viewing' : 'View'}
                          </button>
                          <button
                            type="button"
                            onClick={() => {
                              setSelectedVariantId(v.id);
                              setCompareMode(isComparing ? 'original' : 'split');
                            }}
                            className={`inline-flex items-center gap-1 px-2 py-0.5 text-[10px] border rounded transition-colors ${
                              isComparing
                                ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)] text-[#11121a] font-medium'
                                : 'border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] hover:border-[var(--mm-accent)]'
                            }`}
                          >
                            <Columns2 className="w-2.5 h-2.5" />
                            <span>Compare (\)</span>
                          </button>
                          <a
                            href={apiClient.getVariantDownloadUrl(v.id)}
                            download
                            data-testid={`download-variant-${v.id}`}
                            className="ml-auto inline-flex items-center gap-1 px-2 py-0.5 text-[10px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] rounded"
                          >
                            <Download className="w-2.5 h-2.5 text-[var(--mm-accent)]" />
                            <span>Download</span>
                          </a>
                        </div>
                      </div>
                    );
                  })}
                </div>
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
              <div className="space-y-1">
                <p className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)] break-all">
                  {asset.rel_path}
                </p>
                <div className="flex flex-wrap items-center gap-1.5">
                  {onOpenInFolders && (
                    <button
                      type="button"
                      data-testid="inspector-show-in-folders-btn"
                      onClick={() =>
                        onOpenInFolders(asset.library_id, getParentFolderPath(asset.rel_path))
                      }
                      title="Open containing folder in Folders view"
                      className="inline-flex items-center gap-1 px-2 py-0.5 text-[10px] font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] hover:text-[var(--mm-accent)] mm-radius transition-colors"
                    >
                      <FolderOpen className="w-3 h-3 text-[var(--mm-accent)]" />
                      <span>Show in Folders</span>
                    </button>
                  )}
                  <button
                    type="button"
                    data-testid="inspector-copy-path-btn"
                    aria-label="Copy path"
                    onClick={() => void handleCopyRelPath()}
                    title="Copy relative file path"
                    className="inline-flex items-center gap-1 px-2 py-0.5 text-[10px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius transition-colors"
                  >
                    {copiedPath ? (
                      <>
                        <Check className="w-3 h-3 text-[var(--mm-success)]" />
                        <span className="text-[var(--mm-success)]">Copied</span>
                      </>
                    ) : (
                      <>
                        <Copy className="w-3 h-3" />
                        <span>Copy path</span>
                      </>
                    )}
                  </button>
                  <button
                    type="button"
                    data-testid="inspector-delete-btn"
                    aria-label="Delete file from disk"
                    onClick={() => {
                      setDeletePermanent(false);
                      setDeleteError(null);
                      setDeleteModalOpen(true);
                    }}
                    title="Move photo to Trash or delete permanently (Del)"
                    className="inline-flex items-center gap-1 px-2 py-0.5 text-[10px] border border-[var(--mm-border)] hover:border-[var(--mm-danger)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-danger)] mm-radius transition-colors"
                  >
                    <Trash2 className="w-3 h-3" />
                    <span>Delete</span>
                  </button>
                </div>
              </div>
              <div className="flex flex-wrap items-center gap-x-3 gap-y-1 pt-1 font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]">
                {asset.width && asset.height && (
                  <span>
                    {asset.width} × {asset.height}
                  </span>
                )}
                {detail && <span>{formatBytes(detail.byte_size)}</span>}
                {asset.captured_at &&
                  (() => {
                    const formattedDate = asset.captured_at.replace('T', ' ').slice(0, 19);
                    const captureYear = Number(asset.captured_at.slice(0, 4));
                    if (onFilterTimeline && Number.isFinite(captureYear) && captureYear > 1900) {
                      return (
                        <button
                          type="button"
                          data-testid="inspector-date-filter-btn"
                          onClick={() => onFilterTimeline({ year: captureYear })}
                          title={`Filter Timeline by ${captureYear}`}
                          className="hover:underline hover:text-[var(--mm-accent)] transition-colors cursor-pointer"
                        >
                          {formattedDate}
                        </button>
                      );
                    }
                    return <span>{formattedDate}</span>;
                  })()}
                {onEditDate && (
                  <button
                    type="button"
                    data-testid="inspector-edit-date-btn"
                    onClick={() => onEditDate([asset])}
                    title="Edit capture date & EXIF DateTimeOriginal"
                    className="inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] font-sans border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-accent)] mm-radius transition-colors"
                  >
                    <Calendar className="w-2.5 h-2.5" />
                    <span>Edit Date</span>
                  </button>
                )}
              </div>
            </section>

            {/* People in this photo */}
            {!isVideo && inspectorPeople.length > 0 && (
              <section
                data-testid="inspector-people-section"
                className="space-y-2 pt-3 border-t border-[var(--mm-border)]"
              >
                <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                  <Users className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                  <span>People in this photo</span>
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {inspectorPeople.map((person) => (
                    <button
                      key={person.id}
                      type="button"
                      data-testid={`inspector-person-pill-${person.id}`}
                      onClick={() => handleOpenPerson?.(person.id)}
                      disabled={!handleOpenPerson}
                      title={`View ${person.name} in People`}
                      className="inline-flex items-center gap-1.5 pl-1 pr-2.5 py-0.5 text-[11px] font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] hover:text-[var(--mm-accent)] rounded-full transition-colors disabled:cursor-default"
                    >
                      {person.faceCropUrl ? (
                        <img
                          src={person.faceCropUrl}
                          alt=""
                          className="w-4 h-4 rounded-full object-cover border border-[var(--mm-border)]"
                        />
                      ) : (
                        <span className="w-4 h-4 rounded-full bg-[var(--mm-accent)]/20 text-[var(--mm-accent)] flex items-center justify-center">
                          <UserCheck className="w-2.5 h-2.5" />
                        </span>
                      )}
                      <span>{person.name}</span>
                    </button>
                  ))}
                </div>
              </section>
            )}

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
                onKeyDown={(e) => {
                  if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
                    e.preventDefault();
                    if (!savingCaption) void handleSaveCaption();
                  }
                }}
                onBlur={() => {
                  if (!savingCaption && captionDraft !== lastSavedCaptionRef.current) {
                    void handleSaveCaption();
                  }
                }}
                placeholder="Add a personal note or caption…"
                className="w-full px-2.5 py-1.5 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none text-[var(--mm-fg)] placeholder:text-[var(--mm-fg-muted)] mm-radius resize-none"
              />
              <div className="flex items-center justify-between">
                <span className="text-[11px] text-[var(--mm-success)]">
                  {captionSaved ? (
                    'Saved'
                  ) : (
                    <span className="text-[10px] text-[var(--mm-fg-muted)]">
                      Ctrl+Enter to save
                    </span>
                  )}
                </span>
                <button
                  type="button"
                  disabled={savingCaption}
                  title="Save Caption (Ctrl+Enter)"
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
                      {(() => {
                        const cameraLabel =
                          [detail.metadata.camera_make, detail.metadata.camera_model]
                            .filter(Boolean)
                            .join(' ') || 'Unknown Camera';
                        const cameraFilterValue =
                          detail.metadata.camera_model || detail.metadata.camera_make || '';
                        if (onFilterTimeline && cameraFilterValue) {
                          return (
                            <button
                              type="button"
                              data-testid="inspector-camera-filter-btn"
                              onClick={() => onFilterTimeline({ camera: cameraFilterValue })}
                              title={`Filter Timeline by ${cameraLabel}`}
                              className="text-left text-xs font-medium text-[var(--mm-fg)] hover:text-[var(--mm-accent)] hover:underline transition-colors cursor-pointer block"
                            >
                              {cameraLabel}
                            </button>
                          );
                        }
                        return (
                          <div className="text-xs font-medium text-[var(--mm-fg)]">
                            {cameraLabel}
                          </div>
                        );
                      })()}
                      {detail.metadata.lens_model &&
                        (onFilterTimeline ? (
                          <button
                            type="button"
                            data-testid="inspector-lens-filter-btn"
                            onClick={() =>
                              onFilterTimeline({ lens: detail.metadata!.lens_model! })
                            }
                            title={`Filter Timeline by ${detail.metadata.lens_model}`}
                            className="text-left text-[11px] text-[var(--mm-fg-muted)] hover:text-[var(--mm-accent)] hover:underline transition-colors cursor-pointer block"
                          >
                            {detail.metadata.lens_model}
                          </button>
                        ) : (
                          <div className="text-[11px] text-[var(--mm-fg-muted)]">
                            {detail.metadata.lens_model}
                          </div>
                        ))}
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
                        onOpenOnMap ? (
                          <button
                            type="button"
                            data-testid="inspector-gps-btn"
                            onClick={() =>
                              onOpenOnMap(
                                detail.metadata!.gps_lat!,
                                detail.metadata!.gps_lon!,
                                asset.id,
                              )
                            }
                            title="Show photo location on Map"
                            className="inline-flex items-center gap-1 font-mono-tabular text-[10px] text-[var(--mm-fg-muted)] hover:text-[var(--mm-accent)] hover:underline pt-0.5 transition-colors cursor-pointer"
                          >
                            <MapPin className="w-3 h-3 text-[var(--mm-accent)] shrink-0" />
                            <span>
                              GPS {detail.metadata.gps_lat.toFixed(5)},{' '}
                              {detail.metadata.gps_lon.toFixed(5)}
                            </span>
                          </button>
                        ) : (
                          <div className="font-mono-tabular text-[10px] text-[var(--mm-fg-muted)] pt-0.5">
                            GPS {detail.metadata.gps_lat.toFixed(5)},{' '}
                            {detail.metadata.gps_lon.toFixed(5)}
                          </div>
                        )
                      )}
                    </div>
                  ) : (
                    <p className="text-[11px] text-[var(--mm-fg-muted)]">
                      No camera details available.
                    </p>
                  )}
                </section>

                {/* GeoNames Location Hierarchy + Live Mini-Map */}
                <section className="space-y-2 pt-3 border-t border-[var(--mm-border)]">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                      <MapPin className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                      <span>Location</span>
                    </div>
                    <div className="flex items-center gap-1.5">
                      {detail?.location?.source && (
                        <span
                          className={`px-1.5 py-0.5 text-[10px] font-mono-tabular font-semibold border rounded ${
                            formatLocationBadge(detail.location.source).tone
                          }`}
                        >
                          {formatLocationBadge(detail.location.source).label}
                        </span>
                      )}
                      {onSetLocation && (
                        <button
                          type="button"
                          data-testid="inspector-set-location-btn"
                          onClick={() =>
                            onSetLocation([asset], {
                              lat: detail?.metadata?.gps_lat ?? null,
                              lon: detail?.metadata?.gps_lon ?? null,
                              placeName:
                                detail?.location?.locality ??
                                detail?.location?.city ??
                                null,
                            })
                          }
                          className="inline-flex items-center gap-1 px-2 py-0.5 text-[10px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius transition-colors"
                        >
                          <MapPin className="w-2.5 h-2.5 text-[var(--mm-accent)]" />
                          <span>
                            {detail?.metadata?.gps_lat != null ? 'Edit GPS' : 'Add GPS'}
                          </span>
                        </button>
                      )}
                    </div>
                  </div>

                  {locationParts.length > 0 ? (
                    <div className="bg-[var(--mm-bg)]/70 border border-[var(--mm-border)]/70 p-2.5 mm-radius text-xs text-[var(--mm-fg)]">
                      {onFilterTimeline && detail?.location ? (
                        (() => {
                          const locEntries: Array<{
                            key: string;
                            value: string;
                            filter?: { country?: string; city?: string };
                          }> = [];
                          if (detail.location.country?.trim()) {
                            locEntries.push({
                              key: 'country',
                              value: detail.location.country.trim(),
                              filter: { country: detail.location.country.trim() },
                            });
                          }
                          if (detail.location.region?.trim()) {
                            locEntries.push({
                              key: 'region',
                              value: detail.location.region.trim(),
                            });
                          }
                          if (detail.location.city?.trim()) {
                            locEntries.push({
                              key: 'city',
                              value: detail.location.city.trim(),
                              filter: { city: detail.location.city.trim() },
                            });
                          }
                          if (detail.location.locality?.trim()) {
                            locEntries.push({
                              key: 'locality',
                              value: detail.location.locality.trim(),
                            });
                          }
                          return locEntries.map((entry, idx) => (
                            <React.Fragment key={entry.key}>
                              {idx > 0 && ' › '}
                              {entry.filter ? (
                                <button
                                  type="button"
                                  data-testid={`inspector-location-${entry.key}-btn`}
                                  onClick={() => onFilterTimeline(entry.filter!)}
                                  title={`Filter Timeline by ${entry.value}`}
                                  className="hover:underline hover:text-[var(--mm-accent)] transition-colors cursor-pointer"
                                >
                                  {entry.value}
                                </button>
                              ) : (
                                <span>{entry.value}</span>
                              )}
                            </React.Fragment>
                          ));
                        })()
                      ) : (
                        locationParts.join(' › ')
                      )}
                    </div>
                  ) : (
                    <div className="flex items-center justify-between gap-2 bg-[var(--mm-bg)]/50 border border-[var(--mm-border)]/60 p-2.5 mm-radius">
                      <span className="text-[11px] text-[var(--mm-fg-muted)]">
                        No GPS location yet.
                      </span>
                      {onSetLocation && (
                        <button
                          type="button"
                          onClick={() => onSetLocation([asset])}
                          className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/22 mm-radius"
                        >
                          <Sparkles className="w-3 h-3" />
                          <span>Set or Suggest GPS</span>
                        </button>
                      )}
                    </div>
                  )}

                  {/* Compact Local Mini-Map Preview */}
                  {detail?.metadata?.gps_lat != null && detail?.metadata?.gps_lon != null && (
                    <div
                      data-testid="inspector-mini-map"
                      className="relative h-36 w-full overflow-hidden border border-[var(--mm-border)] mm-radius bg-[#0e1320]"
                    >
                      <LeafletMapCanvas
                        centerLat={detail.metadata.gps_lat}
                        centerLon={detail.metadata.gps_lon}
                        zoom={14}
                        layerStyle="dark"
                        allowOnlineTiles={mapOnlineTiles && !offlineMode}
                        interactive={false}
                        compact={true}
                        selectedPin={{
                          lat: detail.metadata.gps_lat,
                          lon: detail.metadata.gps_lon,
                        }}
                        testId="inspector-mini-map-leaflet"
                      />
                      <div className="absolute bottom-1.5 left-1.5 right-1.5 z-[400] flex items-center justify-between gap-1 pointer-events-none">
                        <span className="px-1.5 py-0.5 text-[10px] font-mono-tabular bg-[#0f111a]/88 border border-[var(--mm-border)] text-[var(--mm-fg-muted)] rounded">
                          {detail.metadata.gps_lat.toFixed(4)}, {detail.metadata.gps_lon.toFixed(4)}
                        </span>
                        {onOpenOnMap && (
                          <button
                            type="button"
                            data-testid="inspector-mini-map-open-btn"
                            onClick={() =>
                              onOpenOnMap(
                                detail.metadata!.gps_lat!,
                                detail.metadata!.gps_lon!,
                                asset.id,
                              )
                            }
                            className="pointer-events-auto px-2 py-0.5 text-[10px] font-medium bg-[#0f111a]/92 hover:bg-[var(--mm-accent)] text-[var(--mm-accent)] hover:text-[#0f111a] border border-[var(--mm-accent)]/50 rounded transition-colors"
                          >
                            Open Full Map
                          </button>
                        )}
                      </div>
                    </div>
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
                          {detail.vlm.tags.map((tag) =>
                            onFilterTimeline ? (
                              <button
                                key={tag}
                                type="button"
                                data-testid={`inspector-tag-${tag}`}
                                onClick={() => onFilterTimeline({ tag })}
                                title={`Filter Timeline by #${tag}`}
                                className="px-1.5 py-0.5 text-[10px] bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] text-[var(--mm-fg)] hover:text-[var(--mm-accent)] hover:underline rounded transition-colors cursor-pointer"
                              >
                                #{tag}
                              </button>
                            ) : (
                              <span
                                key={tag}
                                className="px-1.5 py-0.5 text-[10px] bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] text-[var(--mm-fg)] rounded"
                              >
                                #{tag}
                              </span>
                            ),
                          )}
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

                {/* Spoken Transcript & Key Moments (Video Intelligence) */}
                {isVideo && (
                  <section
                    data-testid="loupe-video-intelligence"
                    className="space-y-2.5 pt-3 border-t border-[var(--mm-border)]"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                        <Mic className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                        <span>Spoken Transcript &amp; Key Moments</span>
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center gap-1.5">
                      <button
                        type="button"
                        disabled={transcribingVideo}
                        onClick={() => void handleTranscribeVideo()}
                        className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/20 mm-radius disabled:opacity-50"
                      >
                        <Mic className="w-3 h-3" />
                        <span>
                          {transcribingVideo ? 'Transcribing…' : 'Transcribe Audio (Local)'}
                        </span>
                      </button>
                      <button
                        type="button"
                        disabled={analyzingVideo}
                        onClick={() => void handleAnalyzeVideo()}
                        className="inline-flex items-center gap-1 px-2 py-1 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50"
                      >
                        <Film className="w-3 h-3 text-[var(--mm-accent)]" />
                        <span>{analyzingVideo ? 'Indexing…' : 'Index Scenes'}</span>
                      </button>
                    </div>

                    {videoNotice && (
                      <div className="text-[11px] text-[var(--mm-success)]">{videoNotice}</div>
                    )}
                    {videoError && (
                      <div className="text-[11px] text-[var(--mm-danger)]">{videoError}</div>
                    )}

                    {/* Key Moments Strip */}
                    {videoKeyframes.length > 0 && (
                      <div className="space-y-1.5" data-testid="loupe-video-keyframes">
                        <div className="text-[10px] uppercase tracking-wider text-[var(--mm-fg-muted)]">
                          Key Moments ({videoKeyframes.length})
                        </div>
                        <div className="flex items-center gap-1.5 overflow-x-auto pb-1">
                          {videoKeyframes.map((kf) => (
                            <button
                              key={kf.id}
                              type="button"
                              data-testid={`video-keyframe-${kf.id}`}
                              onClick={() => seekVideoTo(kf.timestamp_sec)}
                              className="relative w-16 h-11 shrink-0 overflow-hidden mm-radius border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)]"
                            >
                              <img
                                src={kf.thumb_url}
                                alt={`Moment at ${formatTimestampMmSs(kf.timestamp_sec)}`}
                                className="w-full h-full object-cover"
                              />
                              <span className="absolute bottom-0 inset-x-0 bg-black/75 text-[9px] font-mono-tabular text-white text-center leading-tight py-0.5">
                                {formatTimestampMmSs(kf.timestamp_sec)}
                              </span>
                            </button>
                          ))}
                        </div>
                      </div>
                    )}

                    {/* Clickable Timestamped Transcript */}
                    {videoTranscriptSegments.length > 0 ? (
                      <div
                        data-testid="loupe-video-transcript"
                        className="space-y-1 max-h-60 overflow-y-auto pr-0.5"
                      >
                        {videoTranscriptSegments.map((seg) => {
                          const isCurrent =
                            activeTranscriptSec !== null &&
                            Math.abs(activeTranscriptSec - seg.start_sec) < 0.5;
                          return (
                            <button
                              key={seg.id}
                              type="button"
                              data-testid={`transcript-segment-${seg.id}`}
                              onClick={() => seekVideoTo(seg.start_sec)}
                              className={`w-full text-left px-2.5 py-1.5 border mm-radius transition-colors flex items-start gap-2 ${
                                isCurrent
                                  ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-fg)]'
                                  : 'border-[var(--mm-border)]/70 bg-[var(--mm-bg)]/70 hover:border-[var(--mm-accent)] text-[var(--mm-fg)]/90'
                              }`}
                            >
                              <span className="font-mono-tabular text-[10px] font-semibold text-[var(--mm-accent)] shrink-0 mt-0.5">
                                {formatTimestampMmSs(seg.start_sec)}
                              </span>
                              <span className="text-[11px] leading-snug">
                                &ldquo;{seg.text}&rdquo;
                              </span>
                            </button>
                          );
                        })}
                      </div>
                    ) : (
                      <p className="text-[11px] text-[var(--mm-fg-muted)]">
                        No spoken transcript yet. Click &ldquo;Transcribe Audio (Local)&rdquo; to
                        transcribe speech privately on this computer.
                      </p>
                    )}
                  </section>
                )}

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
      <SaveVersionModal
        open={saveVersionModalOpen}
        assetId={summary.id}
        assetFilename={asset.filename}
        defaultLabel={saveVersionDefaultLabel}
        hasUnsavedEdits={isRecipeDirty}
        onEnsureEditsSaved={saveCurrentEdits}
        onSaved={handleVersionSaved}
        onClose={() => setSaveVersionModalOpen(false)}
      />
      {activeBurst && (
        <BestShotReviewModal
          open={bestShotModalState.open}
          approvalId={bestShotModalState.approvalId}
          assets={activeBurst.frames}
          burstGroupId={activeBurst.group.id}
          initialResult={bestShotModalState.initialResult}
          sourceContext="loupe"
          onClose={() => {
            setBestShotModalState((prev) => ({ ...prev, open: false }));
            setScoringBurstApprovalId(null);
          }}
          onResultReady={(res) => {
            setScoringBurstApprovalId(null);
            const targetBgId = res.burst_group_id ?? activeBurst.group.id;
            void apiClient
              .getBurstGroup(targetBgId)
              .then((updated) => {
                setFetchedBurst(updated);
                onBurstUpdated?.(updated);
              })
              .catch(() => {
                setFetchedBurst({
                  group: {
                    ...activeBurst.group,
                    best_asset_id: res.best_asset_id,
                    selection_source: 'gemini_burst_score',
                    gemini_rationale: res.rationale,
                  },
                  frames: activeBurst.frames.map((f) => ({
                    ...f,
                    is_best: f.id === res.best_asset_id,
                  })),
                });
              });
          }}
          onOpenWinnerInLoupe={(winner) => {
            setActiveBurstFrameId(winner.id);
          }}
          onAssetsPatched={(ids, patch) => {
            if (!patch.flag) return;
            const idSet = new Set(ids);
            setFetchedBurst((prev) => {
              const base = prev ?? activeBurst;
              if (!base) return prev;
              return {
                ...base,
                frames: base.frames.map((f) =>
                  idSet.has(f.id) ? { ...f, flag: patch.flag! } : f,
                ),
              };
            });
            if (idSet.has(asset.id)) {
              onFlag(patch.flag);
            }
          }}
          onSynthesizeBest={
            onOpenCloudApproval
              ? (winner, allShots, bgId) => {
                  const ordered = [
                    winner,
                    ...allShots.filter((s) => s.id !== winner.id),
                  ].slice(0, 6);
                  onOpenCloudApproval({
                    operationType: 'cloud_synthesize_best',
                    assets: ordered,
                    baseAssetId: winner.id,
                    burstGroupId: bgId ?? activeBurst.group.id,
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
                }
              : undefined
          }
        />
      )}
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

      {/* Delete From Disk Confirmation Modal */}
      {deleteModalOpen && (
        <div
          role="dialog"
          aria-modal="true"
          aria-labelledby="loupe-delete-modal-title"
          data-testid="loupe-delete-modal"
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-xs p-4"
          onClick={() => {
            if (!deletingAsset) {
              setDeleteModalOpen(false);
              setDeleteError(null);
            }
          }}
        >
          <div
            className="w-full max-w-md border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] mm-radius shadow-2xl overflow-hidden"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="px-4 py-3 border-b border-[var(--mm-border)] flex items-center justify-between">
              <div className="flex items-center gap-2">
                <Trash2 className="w-4 h-4 text-[var(--mm-danger)]" />
                <h2
                  id="loupe-delete-modal-title"
                  className="text-sm font-semibold text-[var(--mm-fg)]"
                >
                  {deletePermanent ? 'Delete Permanently from Disk?' : 'Move Photo to System Trash?'}
                </h2>
              </div>
              <button
                type="button"
                aria-label="Cancel delete"
                disabled={deletingAsset}
                onClick={() => {
                  setDeleteModalOpen(false);
                  setDeleteError(null);
                }}
                className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] disabled:opacity-40"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <div className="p-4 space-y-3 text-xs">
              <div className="flex items-center gap-3 p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius">
                {asset.micro_url ? (
                  <img
                    src={asset.micro_url}
                    alt={asset.filename}
                    className="w-14 h-14 object-cover rounded shrink-0 border border-[var(--mm-border)] bg-black/40"
                  />
                ) : (
                  <div className="w-14 h-14 rounded shrink-0 border border-[var(--mm-border)] bg-black/40 flex items-center justify-center">
                    <Trash2 className="w-5 h-5 text-[var(--mm-fg-muted)]" />
                  </div>
                )}
                <div className="min-w-0 flex-1 space-y-0.5">
                  <div className="font-semibold text-[var(--mm-fg)] truncate">
                    {asset.filename}
                  </div>
                  <div
                    className="text-[11px] font-mono-tabular text-[var(--mm-fg-muted)] break-all"
                    title={asset.rel_path}
                  >
                    {asset.rel_path}
                  </div>
                  <div className="text-[11px] font-mono-tabular text-[var(--mm-fg-muted)]">
                    {asset.width && asset.height ? `${asset.width} × ${asset.height}` : ''}
                    {detail?.byte_size != null
                      ? `${asset.width && asset.height ? ' · ' : ''}${formatBytes(detail.byte_size)}`
                      : ''}
                  </div>
                </div>
              </div>

              {asset.has_live_photo && (
                <div className="px-2.5 py-2 border border-[var(--mm-warning)]/40 bg-[var(--mm-warning)]/10 text-[var(--mm-warning)] mm-radius">
                  This Live Photo&apos;s paired motion video clip will also be removed.
                </div>
              )}

              <p className="text-[var(--mm-fg-muted)] leading-relaxed">
                {deletePermanent ? (
                  <span className="text-[var(--mm-danger)] font-medium">
                    This permanently deletes the original file from disk and removes it from
                    Mirrormere. It cannot be undone.
                  </span>
                ) : (
                  <>
                    Removes the original file from your photo folder into your system{' '}
                    <span className="text-[var(--mm-fg)] font-medium">Trash</span> and removes it
                    from Mirrormere. You can still restore it from Trash later.
                  </>
                )}
              </p>

              <label className="flex items-start gap-2 pt-1 cursor-pointer select-none">
                <input
                  type="checkbox"
                  data-testid="loupe-delete-permanent-checkbox"
                  checked={deletePermanent}
                  disabled={deletingAsset}
                  onChange={(e) => setDeletePermanent(e.target.checked)}
                  className="mt-0.5 accent-[var(--mm-danger)]"
                />
                <span className="text-[11px] text-[var(--mm-fg-muted)]">
                  Permanently delete from disk (skip Trash — cannot be undone)
                </span>
              </label>

              {deleteError && (
                <div
                  role="alert"
                  data-testid="loupe-delete-error"
                  className="px-2.5 py-2 border border-[var(--mm-danger)]/50 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)] mm-radius"
                >
                  {deleteError}
                </div>
              )}
            </div>

            <div className="px-4 py-3 border-t border-[var(--mm-border)] bg-[var(--mm-bg)]/50 flex items-center justify-end gap-2">
              <button
                type="button"
                data-testid="loupe-delete-cancel-btn"
                disabled={deletingAsset}
                onClick={() => {
                  setDeleteModalOpen(false);
                  setDeleteError(null);
                }}
                className="px-3 py-1.5 text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50"
              >
                Cancel
              </button>
              <button
                type="button"
                data-testid="loupe-delete-confirm-btn"
                disabled={deletingAsset}
                onClick={() => void handleConfirmDeleteAsset()}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold border border-[var(--mm-danger)] bg-[var(--mm-danger)] text-[#11121a] hover:opacity-90 mm-radius disabled:opacity-50"
              >
                {deletingAsset ? (
                  <>
                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                    <span>{deletePermanent ? 'Deleting…' : 'Moving to Trash…'}</span>
                  </>
                ) : (
                  <>
                    <Trash2 className="w-3.5 h-3.5" />
                    <span>{deletePermanent ? 'Delete Permanently' : 'Move to Trash'}</span>
                  </>
                )}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
