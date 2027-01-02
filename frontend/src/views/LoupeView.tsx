import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowLeft,
  Check,
  Cloud,
  Columns2,
  Crop,
  Crown,
  FolderPlus,
  Images,
  Info,
  Layers,
  Loader2,
  Pause,
  Play,
  ScanFace,
  Share2,
  SlidersHorizontal,
  Sparkles,
  Star,
  Trash2,
  Wand2,
  X,
  ZoomIn,
} from 'lucide-react';
import { apiClient } from '../api/client';
import { studioApi } from '../api/studio';
import {
  type ActiveCloudJobOut,
  type AssetDetail,
  type AssetEditsResponse,
  type AssetFlag,
  type AssetLensOpticsOut,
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
  type EditPresetOut,
  type EditProposalOut,
  type EditStackOut,
  type FaceDetectionOut,
  type LocalMaskAdjustment,
  type LutInfoOut,
  type MaskType,
  type ParametricRecipe,
  type PersonSummaryOut,
  type PointClickIn,
  type RenderVersionResponse,
  type SpotHealStroke,
  type TasteProfileResponse,
  type VideoTranscriptSegmentOut,
} from '../api/types';
import { BestShotReviewModal } from '../components/BestShotReviewModal';
import type {
  CloudApprovalLaunch,
  CloudApprovalResult,
} from '../components/CloudApprovalModal';
import { FacesZoomStrip } from '../components/FacesZoomStrip';
import { SaveVersionModal } from '../components/SaveVersionModal';
import { SimilarPhotosModal } from '../components/SimilarPhotosModal';
import { XmpExportModal } from '../components/XmpExportModal';
import {
  DevelopPanel,
  type SpotHealToolConfig,
} from '../darkroom/DevelopPanel';
import {
  type AutoSaveState,
  HistoryPanel,
  useEditHistory,
} from '../darkroom/HistoryPanel';
import {
  type InspectorTabId,
  LoupeInspectorTabs,
} from '../darkroom/LoupeInspectorTabs';
import {
  buildParametricPreviewStyle,
  normalizeRecipe,
} from '../darkroom/recipeUtils';
import type { SampledPreviewPixels } from '../darkroom/WebGLDarkroomCanvas';
import {
  ZoomPanViewport,
  appendWebmFormatQuery,
  getSessionPreferWebmVideo,
} from '../darkroom/ZoomPanViewport';
import { isEditableElement, isTextInputElement } from '../keyboard/useVimRouter';
import { formatCloudProvider, formatMaskType } from '../utils/labels';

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
  cropToggleSeq?: number;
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

const DEFAULT_SPOT_HEAL_TOOL: SpotHealToolConfig = {
  active: false,
  mode: 'heal',
  radius: 0.024,
  feather: 0.5,
  opacity: 1,
  cloneSource: null,
};

function formatErrorMessage(err: unknown): string {
  if (err instanceof Error && err.message.trim()) return err.message.trim();
  return String(err);
}

function formatBytes(bytes: number | null): string {
  if (bytes === null || !Number.isFinite(bytes)) return '—';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

function withMediaRev(url: string, rev: number): string {
  if (!url || rev <= 0) return url;
  if (/[?&]v=\d+/.test(url)) {
    return url.replace(/([?&]v=)\d+/, `$1${rev}`);
  }
  return `${url}${url.includes('?') ? '&' : '?'}v=${rev}`;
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
  cropToggleSeq,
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

  // Burst Filmstrip & Collection Menu State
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

  // Unified Right-Hand Docked Inspector Tabs (Develop | Info & EXIF | History | AI)
  const [internalEditOpen, setInternalEditOpen] = useState(false);
  const showEditPanel = onToggleEditMode ? editModeOpen : internalEditOpen;
  const [inspectorTab, setInspectorTab] = useState<InspectorTabId>(() =>
    showEditPanel ? 'develop' : 'info',
  );
  const prevEditOpenRef = useRef(showEditPanel);
  useEffect(() => {
    if (prevEditOpenRef.current !== showEditPanel) {
      prevEditOpenRef.current = showEditPanel;
      if (showEditPanel) {
        setInspectorTab('develop');
      } else if (inspectorTab === 'develop') {
        setInspectorTab('info');
      }
    }
  }, [showEditPanel, inspectorTab]);

  const handleToggleEdit = useCallback(() => {
    if (onToggleEditMode) {
      onToggleEditMode();
    } else {
      setInternalEditOpen((v) => !v);
    }
  }, [onToggleEditMode]);

  const dockOpen = inspectorOpen || showEditPanel;
  const effectiveInspectorTab: InspectorTabId =
    showEditPanel && inspectorTab === 'develop' ? 'develop' : inspectorTab;

  const handleSelectInspectorTab = (tab: InspectorTabId) => {
    setInspectorTab(tab);
    if (tab === 'develop' && !showEditPanel) {
      handleToggleEdit();
    } else if (tab !== 'develop' && showEditPanel) {
      if (inspectorOpen) {
        handleToggleEdit();
      }
    }
  };

  // Compare Mode State
  const [internalCompareMode, setInternalCompareMode] = useState<'original' | 'variant' | 'split'>('original');
  const activeCompareMode = externalCompareMode ?? internalCompareMode;
  const setCompareMode = (next: 'original' | 'variant' | 'split') => {
    if (onSetCompareMode) {
      onSetCompareMode(next);
    } else {
      setInternalCompareMode(next);
    }
  };

  // Parametric Edit, History Stack, Auto-Commit & Darkroom Tool States
  const [editsData, setEditsData] = useState<AssetEditsResponse | null>(null);
  const [recipeDraft, setRecipeDraft] = useState<ParametricRecipe>(() =>
    normalizeRecipe(detail?.active_edit_stack?.recipe),
  );
  const history = useEditHistory(recipeDraft);
  const [autoSaveState, setAutoSaveState] = useState<AutoSaveState>('idle');
  const [savingEdit, setSavingEdit] = useState(false);
  const [committingToFile, setCommittingToFile] = useState(false);
  const [restoringOriginal, setRestoringOriginal] = useState(false);
  const [mediaRevOverride, setMediaRevOverride] = useState<{ assetId: number; rev: number } | null>(
    null,
  );
  const [editNotice, setEditNotice] = useState<string | null>(null);
  const [editError, setEditError] = useState<string | null>(null);
  const [xmpModalOpen, setXmpModalOpen] = useState(false);
  const [saveVersionModalOpen, setSaveVersionModalOpen] = useState(false);
  const [saveVersionDefaultLabel, setSaveVersionDefaultLabel] = useState('Edited Version');
  const [lastAppliedProposalTitle, setLastAppliedProposalTitle] = useState<string | null>(null);

  // WebGL2 / Darkroom Interactive Modes
  const [sampledPixels, setSampledPixels] = useState<SampledPreviewPixels | null>(null);
  const [showClipping, setShowClipping] = useState(false);
  const [showSharpenMask, setShowSharpenMask] = useState(false);
  const [cropModeActive, setCropModeActive] = useState(false);
  const [pointSelectActive, setPointSelectActive] = useState(false);
  const [pointSelectPoints, setPointSelectPoints] = useState<PointClickIn[]>([]);
  const [pointSelectBusy, setPointSelectBusy] = useState(false);
  const [spotHealTool, setSpotHealTool] = useState<SpotHealToolConfig>(DEFAULT_SPOT_HEAL_TOOL);

  // Cloud Guided Look & Cleanup State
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
    if (onToggleFacesOverlay) onToggleFacesOverlay();
    else setInternalFacesOpen((v) => !v);
  };
  const [faces, setFaces] = useState<FaceDetectionOut[]>(detail?.faces ?? []);
  const [loadingFaces, setLoadingFaces] = useState(false);
  const [activeFaceId, setActiveFaceId] = useState<number | null>(null);
  const [assignNameDraft, setAssignNameDraft] = useState('');
  const [faceActionBusy, setFaceActionBusy] = useState(false);

  // Faces Close-Up Strip, Similar Modal, OCR & Clipboard
  const [facesZoomOpen, setFacesZoomOpen] = useState<boolean>(
    Boolean(burstGroupId || externalBurstDetail),
  );
  const [localSimilarOpen, setLocalSimilarOpen] = useState(false);
  const [ocrOverride, setOcrOverride] = useState<AssetOcrResponse | null>(null);
  const [scanningOcr, setScanningOcr] = useState(false);
  const [ocrError, setOcrError] = useState<string | null>(null);
  const [copiedOcr, setCopiedOcr] = useState(false);
  const [copiedPath, setCopiedPath] = useState(false);

  // Zoom & Pan State
  const [zoomLevel, setZoomLevel] = useState<number>(1);
  const [panOffset, setPanOffset] = useState<{ x: number; y: number }>({ x: 0, y: 0 });
  const [naturalRatio, setNaturalRatio] = useState<{ assetId: number; ratio: number } | null>(null);

  // Auto-save Toast & Debounced Auto-Commit Refs
  const [autoSaveNotice, setAutoSaveNotice] = useState<string | null>(null);
  const autoSaveTimerRef = useRef<number | null>(null);
  const autoCommitDebounceRef = useRef<number | null>(null);
  const mountedRef = useRef(true);
  const lastFlushedKeyRef = useRef<string | null>(null);
  const compareKeyDownAtRef = useRef<number | null>(null);
  const autoCommitBlockedByErrorRef = useRef(false);

  // Film LUTs, Selective Masks, Video Intelligence & Taste Profile
  const [luts, setLuts] = useState<LutInfoOut[]>([]);
  const [uploadingLut, setUploadingLut] = useState(false);
  const [lutError, setLutError] = useState<string | null>(null);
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

  const [tasteProfile, setTasteProfile] = useState<TasteProfileResponse | null>(null);
  const [lensOptics, setLensOptics] = useState<AssetLensOpticsOut | null>(null);
  const [lockedSliders, setLockedSliders] = useState<string[]>([]);
  const [applyingStyle, setApplyingStyle] = useState(false);
  const [tasteExplanation, setTasteExplanation] = useState<string | null>(null);
  const [tasteConfidence, setTasteConfidence] = useState<number | null>(null);
  const [autoDeveloping, setAutoDeveloping] = useState(false);
  const [autoDevelopReason, setAutoDevelopReason] = useState<string | null>(null);
  const [recommendedLutIds, setRecommendedLutIds] = useState<string[]>([]);
  const [holdCompareOriginal, setHoldCompareOriginal] = useState(false);
  const [tasteError, setTasteError] = useState<string | null>(null);

  const activeBurst = fetchedBurst ?? externalBurstDetail;
  const burstAiRationale =
    activeBurst?.group.gemini_rationale ?? detail?.burst_group?.gemini_rationale ?? null;
  const activeBurstFrame: BurstFrameItem | null =
    activeBurst && activeBurstFrameId !== null
      ? (activeBurst.frames.find((f) => f.id === activeBurstFrameId) ?? null)
      : null;

  const asset = useMemo(() => {
    if (!activeBurstFrame) return baseAsset;
    if (activeBurstFrame.id === baseAsset.id) {
      // Live rating/flag from baseAsset (updated via hotkeys, toolbar clicks, and SSE)
      // must always win over the burst-group fetch snapshot.
      return {
        ...activeBurstFrame,
        rating: baseAsset.rating,
        flag: baseAsset.flag,
      };
    }
    return activeBurstFrame;
  }, [activeBurstFrame, baseAsset]);
  const isVideo = asset.media_type === 'video';

  // Keep fetchedBurst.frames synced whenever baseAsset rating/flag changes (e.g. via X/P/U/0-5)
  useEffect(() => {
    setFetchedBurst((prev) => {
      if (!prev) return prev;
      let changed = false;
      const frames = prev.frames.map((f) => {
        if (f.id !== baseAsset.id) return f;
        if (f.flag === baseAsset.flag && f.rating === baseAsset.rating) return f;
        changed = true;
        return { ...f, flag: baseAsset.flag, rating: baseAsset.rating };
      });
      return changed ? { ...prev, frames } : prev;
    });
  }, [baseAsset.id, baseAsset.flag, baseAsset.rating]);

  const handleLoupeRate = useCallback(
    (rating: number) => {
      const targetId = asset.id;
      setFetchedBurst((prev) =>
        prev
          ? {
              ...prev,
              frames: prev.frames.map((f) => (f.id === targetId ? { ...f, rating } : f)),
            }
          : prev,
      );
      if (targetId === summary.id) {
        onRate(rating);
      } else {
        void apiClient.patchAsset(targetId, { rating }).catch(() => {});
      }
    },
    [asset.id, summary.id, onRate],
  );

  const handleLoupeFlag = useCallback(
    (flag: AssetFlag) => {
      const targetId = asset.id;
      setFetchedBurst((prev) =>
        prev
          ? {
              ...prev,
              frames: prev.frames.map((f) => (f.id === targetId ? { ...f, flag } : f)),
            }
          : prev,
      );
      if (targetId === summary.id) {
        onFlag(flag);
      } else {
        void apiClient.patchAsset(targetId, { flag }).catch(() => {});
      }
    },
    [asset.id, summary.id, onFlag],
  );

  // Live / Motion Photo URL resolution (Android Motion Photo + Apple Live Photo)
  const liveMotionUrl = useMemo(() => {
    if (asset.has_motion_photo) {
      return matchingDetail?.motion_video_url ?? asset.motion_video_url ?? `/media/motion-video/${asset.id}`;
    }
    if (asset.has_live_photo && matchingDetail?.live_video_url) {
      // Route Apple HEVC Live Photo .MOV companions through on-demand video-proxy for universal browser playback
      const origMatch = /^\/media\/original\/(\d+)$/.exec(matchingDetail.live_video_url);
      if (origMatch) {
        const base = `/media/video-proxy/${origMatch[1]}`;
        return getSessionPreferWebmVideo() ? appendWebmFormatQuery(base) : base;
      }
      return matchingDetail.live_video_url;
    }
    return null;
  }, [
    asset.id,
    asset.has_motion_photo,
    asset.motion_video_url,
    asset.has_live_photo,
    matchingDetail?.motion_video_url,
    matchingDetail?.live_video_url,
  ]);
  const liveMotionKind: 'live' | 'motion' | null = asset.has_motion_photo
    ? 'motion'
    : asset.has_live_photo && liveMotionUrl
      ? 'live'
      : null;
  const hasLivePlayback = Boolean(liveMotionUrl);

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
  const lastCropToggleSeqRef = useRef<number>(cropToggleSeq ?? 0);

  const hasCropOrStraighten = Boolean(
    Math.abs(recipeDraft.straighten_deg) > 1e-3 ||
      recipeDraft.rotation_90 !== 0 ||
      recipeDraft.flip_h ||
      recipeDraft.flip_v ||
      recipeDraft.crop_x > 0.001 ||
      recipeDraft.crop_y > 0.001 ||
      recipeDraft.crop_w < 0.999 ||
      recipeDraft.crop_h < 0.999,
  );

  const handleToggleCropMode = useCallback(() => {
    if (isVideo) return;
    setCropModeActive((prev) => {
      if (prev) return false;
      setZoomLevel(1);
      setPanOffset({ x: 0, y: 0 });
      setPointSelectActive(false);
      setSpotHealTool((t) => (t.active ? { ...t, active: false } : t));
      if (!showEditPanel) {
        if (onToggleEditMode) onToggleEditMode();
        else setInternalEditOpen(true);
      }
      setInspectorTab('develop');
      return true;
    });
  }, [isVideo, showEditPanel, onToggleEditMode]);

  // Unified recipe update helper that pushes to Undo/Redo history stack
  const updateRecipeWithHistory = useCallback(
    (updater: (prev: ParametricRecipe) => ParametricRecipe, historyLabel?: string) => {
      autoCommitBlockedByErrorRef.current = false;
      setRecipeDraft((prev) => {
        const next = updater(prev);
        history.pushSnapshot(next, historyLabel);
        return next;
      });
    },
    [history],
  );

  const handleUndoEdit = useCallback(() => {
    const snap = history.undo();
    if (snap) {
      autoCommitBlockedByErrorRef.current = false;
      setRecipeDraft(snap);
    }
  }, [history]);

  const handleRedoEdit = useCallback(() => {
    const snap = history.redo();
    if (snap) {
      autoCommitBlockedByErrorRef.current = false;
      setRecipeDraft(snap);
    }
  }, [history]);

  const handleJumpHistory = useCallback(
    (idx: number) => {
      const snap = history.jumpTo(idx);
      if (snap) {
        autoCommitBlockedByErrorRef.current = false;
        setRecipeDraft(snap);
      }
    },
    [history],
  );

  // Load burst filmstrip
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
    if (nextFrame) setActiveBurstFrameId(nextFrame.id);
  }, [burstStepSignal, activeBurst, activeBurstFrameId, summary.id]);

  useEffect(() => {
    if (burstPickSignal === lastBurstPickSeqRef.current) return;
    lastBurstPickSeqRef.current = burstPickSignal;
    if (activeBurst) void handlePickBurstWinner();
  }, [burstPickSignal]);

  // Reset per-asset transient state on photo change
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
    setSampledPixels(null);
    setShowSharpenMask(false);
    setCropModeActive(false);
    setPointSelectActive(false);
    setPointSelectPoints([]);
    setSpotHealTool(DEFAULT_SPOT_HEAL_TOOL);
    const initialMasks: Record<string, AssetMaskOut> = {};
    for (const m of detail?.available_masks ?? []) {
      initialMasks[m.mask_type] = m;
    }
    setGeneratedMasks(initialMasks);
  }, [summary.id, detail?.user_caption, detail?.available_masks]);

  useEffect(() => {
    setZoomLevel(1);
    setPanOffset({ x: 0, y: 0 });
    setInternalCompareMode('original');
  }, [summary.id, activeBurstFrameId]);

  const historyInitializedAssetRef = useRef<number | null>(null);
  const editsHydratedAssetRef = useRef<number | null>(null);

  // Keyboard shortcuts: '\' Compare, 'J' Clipping Zebras, Ctrl+Z / Cmd+Z / Ctrl+Shift+Z Undo/Redo
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      // Ctrl+Z / Cmd+Z (Undo) & Ctrl+Shift+Z / Cmd+Shift+Z / Ctrl+Y (Redo)
      // Must work even when a range slider or checkbox in DevelopPanel has focus;
      // only yield inside genuine text-entry inputs / textareas / selects.
      if ((e.ctrlKey || e.metaKey) && !e.altKey) {
        if (isTextInputElement(e.target) || isTextInputElement(document.activeElement)) return;
        const lower = e.key.toLowerCase();
        if (lower === 'z' && !e.shiftKey) {
          if (history.canUndo) {
            e.preventDefault();
            e.stopPropagation();
            handleUndoEdit();
          }
          return;
        }
        if ((lower === 'z' && e.shiftKey) || lower === 'y') {
          if (history.canRedo) {
            e.preventDefault();
            e.stopPropagation();
            handleRedoEdit();
          }
          return;
        }
      }

      if (isEditableElement(e.target) || isEditableElement(document.activeElement)) return;

      if (e.ctrlKey || e.metaKey || e.altKey || e.repeat) return;

      if (e.key === '\\') {
        compareKeyDownAtRef.current = Date.now();
        if (!onSetCompareMode) {
          e.preventDefault();
          setInternalCompareMode((m) => (m === 'split' ? 'original' : 'split'));
        }
        return;
      }

      // 'J' / 'j' toggles Highlight/Shadow Clipping Zebras
      if (e.key === 'j' || e.key === 'J') {
        e.preventDefault();
        setShowClipping((v) => !v);
        return;
      }

      // Shift+Z always toggles 1:1 native zoom
      if (e.key === 'Z' && !isVideo) {
        e.preventDefault();
        setZoomLevel((z) => {
          const next = z > 1 ? 1 : 2;
          if (next === 1) setPanOffset({ x: 0, y: 0 });
          return next;
        });
      }
    };

    const onKeyUp = (e: KeyboardEvent) => {
      if (e.key !== '\\') return;
      const startedAt = compareKeyDownAtRef.current;
      compareKeyDownAtRef.current = null;
      if (startedAt !== null && Date.now() - startedAt >= 250) {
        if (onSetCompareMode) onSetCompareMode('original');
        else setInternalCompareMode('original');
      }
    };

    window.addEventListener('keydown', onKeyDown);
    window.addEventListener('keyup', onKeyUp);
    return () => {
      window.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('keyup', onKeyUp);
    };
  }, [onSetCompareMode, history.canUndo, history.canRedo, handleUndoEdit, handleRedoEdit, isVideo]);

  // Auto-open Faces Close-Up strip on bursts
  useEffect(() => {
    if (burstGroupId || externalBurstDetail) {
      setFacesZoomOpen(true);
    }
  }, [summary.id, burstGroupId, externalBurstDetail]);

  const visibleFaces = faces.filter((f) => f.assignment_state !== 'ignored_non_face');

  // Handle 'z' toggle from App-level vim router
  useEffect(() => {
    if (facesZoomToggleSeq === undefined || facesZoomToggleSeq === lastFacesZoomSeqRef.current) {
      return;
    }
    lastFacesZoomSeqRef.current = facesZoomToggleSeq;
    if (visibleFaces.length > 0) {
      setFacesZoomOpen((v) => !v);
    } else if (!isVideo) {
      setZoomLevel((z) => {
        const next = z > 1 ? 1 : 2;
        if (next === 1) setPanOffset({ x: 0, y: 0 });
        return next;
      });
    }
  }, [facesZoomToggleSeq, visibleFaces.length, isVideo]);

  // Handle 'r' Crop & Straighten toggle from App-level vim router
  useEffect(() => {
    if (cropToggleSeq === undefined || cropToggleSeq === lastCropToggleSeqRef.current) {
      return;
    }
    lastCropToggleSeqRef.current = cropToggleSeq;
    handleToggleCropMode();
  }, [cropToggleSeq, handleToggleCropMode]);

  // Standalone 'r' shortcut fallback when mounted without App-level vim router + Enter/Esc exit while cropping
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (cropModeActive) {
        if (e.key === 'Escape' || e.key === 'Enter') {
          if (isEditableElement(e.target) && e.key === 'Enter') return;
          e.preventDefault();
          e.stopImmediatePropagation();
          setCropModeActive(false);
          return;
        }
      }
      if (cropToggleSeq !== undefined) return;
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      if (isEditableElement(e.target) || isEditableElement(document.activeElement)) return;
      if (e.key === 'r' || e.key === 'R') {
        e.preventDefault();
        handleToggleCropMode();
      }
    };
    window.addEventListener('keydown', onKeyDown, true);
    return () => window.removeEventListener('keydown', onKeyDown, true);
  }, [cropModeActive, cropToggleSeq, handleToggleCropMode]);

  // Standalone 'z' shortcut fallback when mounted without App-level vim router
  useEffect(() => {
    if (facesZoomToggleSeq !== undefined) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey || e.shiftKey) return;
      if (isEditableElement(e.target) || isEditableElement(document.activeElement)) return;
      if (e.key === 'z') {
        e.preventDefault();
        if (visibleFaces.length > 0) {
          setFacesZoomOpen((v) => !v);
        } else if (!isVideo) {
          setZoomLevel((z) => {
            const next = z > 1 ? 1 : 2;
            if (next === 1) setPanOffset({ x: 0, y: 0 });
            return next;
          });
        }
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [facesZoomToggleSeq, visibleFaces.length, isVideo]);

  // Delete-from-disk confirmation modal state
  const [deleteModalOpen, setDeleteModalOpen] = useState(false);
  const [deletePermanent, setDeletePermanent] = useState(false);
  const [deletingAsset, setDeletingAsset] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);

  useEffect(() => {
    setDeleteModalOpen(false);
    setDeletePermanent(false);
    setDeleteError(null);
  }, [asset.id]);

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
      if (mountedRef.current) setDeleteError(formatErrorMessage(err));
    } finally {
      if (mountedRef.current) setDeletingAsset(false);
    }
  };

  // Sync faces from AssetDetail or fetch on demand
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
    if (!showFacesOverlay && !facesZoomOpen && !(dockOpen && effectiveInspectorTab === 'info' && !isVideo)) {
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
      .catch(() => {})
      .finally(() => {
        if (!cancelled) setLoadingFaces(false);
      });
    return () => {
      cancelled = true;
    };
  }, [showFacesOverlay, facesZoomOpen, dockOpen, effectiveInspectorTab, isVideo, asset.id, summary.id, detail?.faces]);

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

  // Sync edit stack / variants / proposals on asset change
  useEffect(() => {
    setEditNotice(null);
    setEditError(null);
    setAutoSaveState('idle');
    autoCommitBlockedByErrorRef.current = false;
    setSelectedLookChip(null);
    setGuidedLookPrompt('');
    setCleanupPrompt('');
    setActiveCloudJobs([]);
    setCleanupPollState(null);
    setLastAppliedProposalTitle(null);
    setSaveVersionModalOpen(false);
    const isNewAsset = historyInitializedAssetRef.current !== summary.id;
    const initialRecipe = normalizeRecipe(detail?.active_edit_stack?.recipe);
    if (isNewAsset) {
      historyInitializedAssetRef.current = summary.id;
      editsHydratedAssetRef.current = null;
      setEditsData(null);
      setTasteExplanation(null);
      setTasteConfidence(null);
      setTasteError(null);
      setRecipeDraft(initialRecipe);
      history.reset(initialRecipe, 'Initial State');
    } else if (history.entries.length <= 1 && detail?.active_edit_stack?.recipe) {
      // Initial detail arrived before the user made any edits -> sync baseline cleanly
      setRecipeDraft(initialRecipe);
      history.reset(initialRecipe, `Loaded v${detail.active_edit_stack.version}`);
    }
    const firstVariant = detail?.variants?.[0];
    setSelectedVariantId(initialVariantId ?? (firstVariant ? firstVariant.id : null));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [summary.id, detail?.active_edit_stack, detail?.variants, initialVariantId]);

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
    if (!showEditPanel && effectiveInspectorTab !== 'develop' && effectiveInspectorTab !== 'history') {
      return;
    }
    let cancelled = false;
    apiClient
      .getAssetEdits(summary.id)
      .then((res) => {
        if (cancelled) return;
        setEditsData(res);
        setActiveCloudJobs(res.active_cloud_jobs ?? []);
        const shouldHydrateBaseline =
          editsHydratedAssetRef.current !== summary.id && history.entries.length <= 1;
        editsHydratedAssetRef.current = summary.id;
        if (shouldHydrateBaseline && res.active_stack?.recipe) {
          const loaded = normalizeRecipe(res.active_stack.recipe);
          setRecipeDraft(loaded);
          history.reset(loaded, `Loaded v${res.active_stack.version}`);
        }
        if (res.variants.length > 0 && selectedVariantId === null) {
          setSelectedVariantId(res.variants[0]!.id);
        }
      })
      .catch(() => {});
    apiClient
      .getLuts()
      .then((res) => {
        if (!cancelled) setLuts(res.items ?? []);
      })
      .catch(() => {});
    apiClient
      .getTasteProfile()
      .then((res) => {
        if (!cancelled) setTasteProfile(res);
      })
      .catch(() => {});
    if (typeof apiClient.getAssetLensOptics === 'function') {
      apiClient
        .getAssetLensOptics(summary.id)
        .then((res) => {
          if (!cancelled) setLensOptics(res);
        })
        .catch(() => {
          if (!cancelled) setLensOptics(null);
        });
    }
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [showEditPanel, effectiveInspectorTab, summary.id]);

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
        // ignore transient errors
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
        // ignore transient errors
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
  const stackHistory: EditStackOut[] = editsData?.stack_history ?? (activeStack ? [activeStack] : []);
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
    () => normalizeRecipe(activeStack?.recipe),
    [activeStack?.recipe],
  );
  const isRecipeDirty = useMemo(
    () => JSON.stringify(normalizeRecipe(recipeDraft)) !== JSON.stringify(savedRecipeBaseline),
    [recipeDraft, savedRecipeBaseline],
  );
  const hasParametricChanges = useMemo(
    () =>
      JSON.stringify(normalizeRecipe(recipeDraft)) !==
      JSON.stringify(normalizeRecipe(DEFAULT_PARAMETRIC_RECIPE)),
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

  const cancelAutoCommitDebounce = () => {
    if (autoCommitDebounceRef.current !== null) {
      window.clearTimeout(autoCommitDebounceRef.current);
      autoCommitDebounceRef.current = null;
    }
  };

  // Debounced (750ms) Auto-Commit Non-Destructive Edits
  useEffect(() => {
    cancelAutoCommitDebounce();
    if (!isRecipeDirty || savingEdit || autoCommitBlockedByErrorRef.current) {
      return;
    }
    const targetAssetId = summary.id;
    const snapshot = recipeDraft;
    autoCommitDebounceRef.current = window.setTimeout(() => {
      autoCommitDebounceRef.current = null;
      if (!mountedRef.current || dirtyEditRef.current.assetId !== targetAssetId) return;
      const flushKey = `${targetAssetId}:${JSON.stringify(snapshot)}`;
      if (lastFlushedKeyRef.current === flushKey) return;
      lastFlushedKeyRef.current = flushKey;
      setAutoSaveState('saving');
      void apiClient
        .saveAssetEdits(targetAssetId, { recipe: snapshot })
        .then((saved) => {
          if (!mountedRef.current || dirtyEditRef.current.assetId !== targetAssetId) return;
          setAutoSaveState('saved');
          setEditsData((prev) =>
            prev
              ? {
                  ...prev,
                  active_stack: saved,
                  stack_history: [saved, ...prev.stack_history.filter((s) => s.id !== saved.id)],
                }
              : {
                  asset_id: targetAssetId,
                  active_stack: saved,
                  stack_history: [saved],
                  proposals,
                  variants,
                  shadow_xmp_exists: true,
                },
          );
        })
        .catch(() => {
          if (lastFlushedKeyRef.current === flushKey) {
            lastFlushedKeyRef.current = null;
          }
          if (mountedRef.current) setAutoSaveState('error');
        });
    }, 750);

    return () => cancelAutoCommitDebounce();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isRecipeDirty, recipeDraft, summary.id, savingEdit]);

  const flushDirtyEditsIfNeeded = (showToast = true) => {
    cancelAutoCommitDebounce();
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

  useEffect(() => {
    const currentAssetId = summary.id;
    return () => {
      cancelAutoCommitDebounce();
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
      cancelAutoCommitDebounce();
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

  // Report viewer activity to throttle heavy CPU background jobs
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

  useEffect(() => {
    setAutoDevelopReason(null);
    setRecommendedLutIds([]);
    setHoldCompareOriginal(false);
    setLensOptics(null);
  }, [summary.id]);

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
    if (res.destination === 'replace_original') {
      cancelAutoCommitDebounce();
      const neutral = normalizeRecipe(DEFAULT_PARAMETRIC_RECIPE);
      autoCommitBlockedByErrorRef.current = false;
      lastFlushedKeyRef.current = `${summary.id}:${JSON.stringify(neutral)}`;
      setRecipeDraft(neutral);
      history.reset(neutral, 'Committed to File');
      setSelectedVariantId(null);
      setCompareMode('original');
      const nextRev = res.edit_proxy_rev && res.edit_proxy_rev > 0 ? res.edit_proxy_rev : Date.now();
      setMediaRevOverride({ assetId: summary.id, rev: nextRev });
      setImgLoadState({ assetId: summary.id, failedUrls: [], loadedUrl: null });
      setEditsData((prev) =>
        prev
          ? {
              ...prev,
              active_stack: null,
              has_original_backup: Boolean(res.backup_path || prev.has_original_backup),
              variants: [res.variant, ...prev.variants.filter((v) => v.id !== res.variant.id)],
            }
          : prev,
      );
      setEditError(null);
      setEditNotice(`Committed edits to ${res.filename} (sliders reset to 0)`);
      showAutoSaveToast(`Committed edits to ${res.filename}`);
      void apiClient
        .getAssetEdits(summary.id)
        .then((refreshed) => {
          setEditsData(refreshed);
          setActiveCloudJobs(refreshed.active_cloud_jobs ?? []);
        })
        .catch(() => {});
      return;
    }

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

  const canCommitToFile = Boolean(
    !isVideo && /\.(jpe?g|png|webp)$/i.test(asset.filename || ''),
  );
  const hasOriginalBackup = Boolean(editsData?.has_original_backup);

  const handleCommitToFile = async (keepBackup: boolean) => {
    if (committingToFile || restoringOriginal || !canCommitToFile) return;
    cancelAutoCommitDebounce();
    setCommittingToFile(true);
    setEditNotice(null);
    setEditError(null);
    try {
      if (isRecipeDirty) {
        await saveCurrentEdits();
      }
      const res = await apiClient.commitAssetEdits(summary.id, {
        confirm: true,
        keep_backup: keepBackup,
        append_mirrormere_exif: true,
        quality: 95,
      });
      const neutral = normalizeRecipe(DEFAULT_PARAMETRIC_RECIPE);
      autoCommitBlockedByErrorRef.current = false;
      lastFlushedKeyRef.current = `${summary.id}:${JSON.stringify(neutral)}`;
      setRecipeDraft(neutral);
      history.reset(neutral, 'Committed to File');
      setSelectedVariantId(null);
      setCompareMode('original');
      setAutoSaveState('saved');
      const nextRev = res.edit_proxy_rev > 0 ? res.edit_proxy_rev : Date.now();
      setMediaRevOverride({ assetId: summary.id, rev: nextRev });
      setImgLoadState({ assetId: summary.id, failedUrls: [], loadedUrl: null });
      setEditsData((prev) =>
        prev
          ? {
              ...prev,
              active_stack: null,
              has_original_backup: res.has_original_backup,
            }
          : {
              asset_id: summary.id,
              active_stack: null,
              stack_history: [],
              proposals,
              variants,
              shadow_xmp_exists: false,
              has_original_backup: res.has_original_backup,
            },
      );
      const msg = res.has_original_backup
        ? `Committed edits to ${res.filename} (original safety backup saved)`
        : `Committed edits to ${res.filename}`;
      setEditNotice(msg);
      showAutoSaveToast(`Committed to ${res.filename}`);
      void apiClient
        .getAssetEdits(summary.id)
        .then((refreshed) => {
          setEditsData(refreshed);
          setActiveCloudJobs(refreshed.active_cloud_jobs ?? []);
        })
        .catch(() => {});
    } catch (err) {
      setEditError(`Could not commit edits to file: ${formatErrorMessage(err)}`);
    } finally {
      setCommittingToFile(false);
    }
  };

  const handleRestoreOriginal = async () => {
    if (restoringOriginal || committingToFile) return;
    cancelAutoCommitDebounce();
    setRestoringOriginal(true);
    setEditNotice(null);
    setEditError(null);
    try {
      const res = await apiClient.restoreAssetOriginal(summary.id);
      const neutral = normalizeRecipe(DEFAULT_PARAMETRIC_RECIPE);
      autoCommitBlockedByErrorRef.current = false;
      lastFlushedKeyRef.current = `${summary.id}:${JSON.stringify(neutral)}`;
      setRecipeDraft(neutral);
      history.reset(neutral, 'Restored Original');
      setSelectedVariantId(null);
      setCompareMode('original');
      setAutoSaveState('saved');
      const nextRev = res.edit_proxy_rev > 0 ? res.edit_proxy_rev : Date.now();
      setMediaRevOverride({ assetId: summary.id, rev: nextRev });
      setImgLoadState({ assetId: summary.id, failedUrls: [], loadedUrl: null });
      setEditsData((prev) =>
        prev
          ? {
              ...prev,
              active_stack: null,
              has_original_backup: false,
              original_backup_bytes: null,
              original_backup_created_at: null,
            }
          : prev,
      );
      setEditNotice(`Restored original ${res.filename}`);
      showAutoSaveToast(`Restored original ${res.filename}`);
      void apiClient
        .getAssetEdits(summary.id)
        .then((refreshed) => {
          setEditsData(refreshed);
          setActiveCloudJobs(refreshed.active_cloud_jobs ?? []);
        })
        .catch(() => {});
    } catch (err) {
      setEditError(`Could not restore original: ${formatErrorMessage(err)}`);
    } finally {
      setRestoringOriginal(false);
    }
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
      updateRecipeWithHistory(
        (r) => ({ ...r, lut_id: uploaded.id, lut_strength: r.lut_strength ?? 1 }),
        `Imported Look: ${uploaded.name}`,
      );
      setEditNotice(`Imported look "${uploaded.name}"`);
    } catch (err) {
      setLutError(`Could not import .cube look: ${String(err)}`);
    } finally {
      setUploadingLut(false);
    }
  };

  const attachMaskToRecipe = (maskOut: AssetMaskOut, label?: string) => {
    setGeneratedMasks((prev) => ({ ...prev, [maskOut.mask_type]: maskOut }));
    updateRecipeWithHistory((r) => {
      const existing = r.masks ?? [];
      const hasMask = existing.some((m) => m.mask_type === maskOut.mask_type);
      if (hasMask) {
        return {
          ...r,
          masks: existing.map((m) =>
            m.mask_type === maskOut.mask_type ? { ...m, mask_url: maskOut.mask_url } : m,
          ),
        };
      }
      return {
        ...r,
        masks: [
          ...existing,
          {
            mask_type: maskOut.mask_type,
            mask_url: maskOut.mask_url,
            feather: 4,
            invert: false,
            exposure_ev: 0,
            contrast: 0,
            temp_shift: 0,
            vibrance: 0,
            saturation: 0,
          },
        ],
      };
    }, label);
    setOverlayMaskType(maskOut.mask_type);
  };

  const handleGenerateMask = async (maskType: MaskType) => {
    setGeneratingMaskType(maskType);
    setMaskError(null);
    try {
      const maskOut = await apiClient.generateAssetMask(summary.id, maskType);
      attachMaskToRecipe(maskOut, `Added ${formatMaskType(maskType)} Mask`);
    } catch (err) {
      setMaskError(`Could not create ${formatMaskType(maskType)} mask: ${String(err)}`);
    } finally {
      setGeneratingMaskType(null);
    }
  };

  // Interactive Click-to-Mask Point Select handler
  const handlePointSelectClick = async (pt: PointClickIn) => {
    const nextPoints = [...pointSelectPoints, pt];
    setPointSelectPoints(nextPoints);
    setPointSelectBusy(true);
    setMaskError(null);
    try {
      const maskOut = await studioApi.pointSelectMask(summary.id, {
        points: nextPoints,
        mask_type: 'subject',
      });
      attachMaskToRecipe(maskOut, 'Click-to-Mask Selection');
    } catch (err) {
      setMaskError(`Point-select mask failed: ${formatErrorMessage(err)}`);
    } finally {
      setPointSelectBusy(false);
    }
  };

  // Interactive Spot Heal / Clone Stamp brush handler
  const handleSpotHealClick = (normX: number, normY: number, altKey: boolean) => {
    if (spotHealTool.mode === 'clone' && altKey) {
      setSpotHealTool((prev) => ({ ...prev, cloneSource: { x: normX, y: normY } }));
      showAutoSaveToast('Clone source set');
      return;
    }
    const stroke: SpotHealStroke = {
      x: normX,
      y: normY,
      radius: spotHealTool.radius,
      mode: spotHealTool.mode,
      source_x: spotHealTool.mode === 'clone' ? (spotHealTool.cloneSource?.x ?? null) : null,
      source_y: spotHealTool.mode === 'clone' ? (spotHealTool.cloneSource?.y ?? null) : null,
      feather: spotHealTool.feather,
      opacity: spotHealTool.opacity,
    };
    updateRecipeWithHistory(
      (r) => ({ ...r, spot_heals: [...(r.spot_heals ?? []), stroke] }),
      spotHealTool.mode === 'clone' ? 'Clone Stamp Stroke' : 'Spot Heal Stroke',
    );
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

  const handleApplyMyStyle = async (explicitHouseStyle?: EditPresetOut | null) => {
    setApplyingStyle(true);
    setTasteError(null);
    try {
      let pinnedHouseStyle: EditPresetOut | null =
        explicitHouseStyle !== undefined ? explicitHouseStyle : null;
      if (explicitHouseStyle === undefined) {
        const listed = await studioApi.listEditPresets().catch(() => null);
        pinnedHouseStyle = listed?.find((p) => p.is_house_style) ?? null;
      }

      if (pinnedHouseStyle) {
        const presetNorm = normalizeRecipe(pinnedHouseStyle.recipe);
        const presetHasGeometry =
          presetNorm.crop_x > 0.0001 ||
          presetNorm.crop_y > 0.0001 ||
          presetNorm.crop_w < 0.9999 ||
          presetNorm.crop_h < 0.9999 ||
          Math.abs(presetNorm.straighten_deg) > 0.01 ||
          presetNorm.rotation_90 !== 0 ||
          presetNorm.flip_h ||
          presetNorm.flip_v;
        updateRecipeWithHistory((prev) => {
          const merged: ParametricRecipe = {
            ...presetNorm,
            ...(presetHasGeometry
              ? {}
              : {
                  crop_x: prev.crop_x,
                  crop_y: prev.crop_y,
                  crop_w: prev.crop_w,
                  crop_h: prev.crop_h,
                  aspect_ratio: prev.aspect_ratio,
                  straighten_deg: prev.straighten_deg,
                  rotation_90: prev.rotation_90,
                  flip_h: prev.flip_h,
                  flip_v: prev.flip_v,
                }),
          };
          for (const key of lockedSliders) {
            if (key in prev) {
              (merged as unknown as Record<string, unknown>)[key] = (
                prev as unknown as Record<string, unknown>
              )[key];
            }
          }
          return merged;
        }, `Applied House Style: ${pinnedHouseStyle.name}`);
        setTasteExplanation(`Applied pinned House Style "${pinnedHouseStyle.name}".`);
        setTasteConfidence(1.0);
        return;
      }

      const res = await apiClient.predictTasteEdit(summary.id, {
        locked_sliders: lockedSliders,
        current_recipe: recipeDraft,
      });
      updateRecipeWithHistory((prev) => {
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
      }, 'Applied My Style');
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
        include_film_look: false,
        auto_optics: false,
      });
      updateRecipeWithHistory((prev) => {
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
      }, 'Auto Enhance');
      setAutoDevelopReason(res.reason || 'Balanced natural');
      setRecommendedLutIds(res.ranked_lut_ids ?? []);
    } catch (err) {
      setTasteError(`Could not auto-enhance locally: ${String(err)}`);
    } finally {
      setAutoDeveloping(false);
    }
  };

  const saveCurrentEdits = async (): Promise<void> => {
    cancelAutoCommitDebounce();
    setSavingEdit(true);
    setEditNotice(null);
    setEditError(null);
    setAutoSaveState('saving');
    try {
      const saved = await apiClient.saveAssetEdits(summary.id, { recipe: recipeDraft });
      autoCommitBlockedByErrorRef.current = false;
      lastFlushedKeyRef.current = `${summary.id}:${JSON.stringify(recipeDraft)}`;
      setAutoSaveState('saved');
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
      autoCommitBlockedByErrorRef.current = true;
      setAutoSaveState('error');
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
    cancelAutoCommitDebounce();
    setSavingEdit(true);
    setEditNotice(null);
    setEditError(null);
    try {
      const res = await apiClient.revertAssetEdits(summary.id, null);
      const nextRecipe = normalizeRecipe(res.active_stack?.recipe);
      autoCommitBlockedByErrorRef.current = false;
      setRecipeDraft(nextRecipe);
      history.pushSnapshot(nextRecipe, 'Reverted to Original');
      setEditsData((prev) => (prev ? { ...prev, active_stack: res.active_stack } : prev));
      setAutoSaveState('saved');
      setAutoDevelopReason(null);
      setTasteExplanation(null);
      setTasteConfidence(null);
      setEditNotice('Reverted to original');
    } catch (err) {
      autoCommitBlockedByErrorRef.current = true;
      setEditError(`Could not revert edits: ${formatErrorMessage(err)}`);
    } finally {
      setSavingEdit(false);
    }
  };

  const handleProposalAction = async (proposal: EditProposalOut, action: 'accept' | 'reject') => {
    cancelAutoCommitDebounce();
    setSavingEdit(true);
    setEditNotice(null);
    setEditError(null);
    try {
      if (action === 'accept') {
        const res = await apiClient.acceptEditProposal(proposal.id);
        if (res.active_stack?.recipe) {
          const acceptedRecipe = normalizeRecipe(res.active_stack.recipe);
          setRecipeDraft(acceptedRecipe);
          history.pushSnapshot(acceptedRecipe, proposal.title || 'Applied AI Proposal');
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
        if (proposal.title) setLastAppliedProposalTitle(proposal.title);
        setEditNotice(proposal.title ? `Applied "${proposal.title}"` : 'Applied proposed edit');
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

  // Space shortcut toggle for video or Live/Motion Photo companion
  useEffect(() => {
    if (playToggleSeq === lastPlaySeqRef.current) return;
    lastPlaySeqRef.current = playToggleSeq;
    if (isVideo) {
      const vid = videoRef.current;
      if (vid) {
        if (vid.paused) void vid.play().catch(() => {});
        else vid.pause();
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

  // Image candidates & progressive underlay
  const activeRevOverride =
    mediaRevOverride && mediaRevOverride.assetId === asset.id ? mediaRevOverride.rev : 0;

  // WebGL2 Darkroom + Interactive Crop ALWAYS render `recipeDraft` live on top of the source image,
  // so request `?base=1` on `/media/proxy/*` to guarantee the strictly unedited, uncropped base
  // proxy (preventing double-crop & double-applied tone edits after `edit_proxy_gen` bakes grids).
  const withBaseProxyParam = (url: string): string => {
    if (!url.includes('/media/proxy/')) return url;
    if (url.includes('base=1')) return url;
    return url.includes('?') ? `${url}&base=1` : `${url}?base=1`;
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
      if (url) {
        const baseUrl = withBaseProxyParam(url);
        const versioned = activeRevOverride > 0 ? withMediaRev(baseUrl, activeRevOverride) : baseUrl;
        if (!seen.has(versioned)) {
          seen.add(versioned);
          list.push(versioned);
        }
      }
    }
    return list;
  }, [
    activeBurstFrame,
    activeRevOverride,
    matchingDetail?.loupe_url,
    matchingDetail?.original_url,
    summary.grid_url,
    summary.micro_url,
  ]);

  const variantSelected = Boolean(activeVariant && activeCompareMode === 'variant');
  const isViewingRenderedExport = Boolean(
    variantSelected && activeVariant?.variant_type === 'rendered_export',
  );
  const displayCandidates = useMemo(() => {
    if (!variantSelected || !activeVariant?.variant_url) return imageCandidates;
    return [
      activeVariant.variant_url,
      ...imageCandidates.filter((url) => url !== activeVariant.variant_url),
    ];
  }, [variantSelected, activeVariant?.variant_url, imageCandidates]);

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

  const progressiveUnderlayUrl = useMemo(() => {
    if (variantSelected || !displayImageUrl || loadedImageUrl === displayImageUrl) return null;
    // Skip baked grid underlay when crop/edits are active so an already-cropped grid tile
    // never briefly flashes double-cropped while the clean `?base=1` loupe proxy loads.
    if (hasCropOrStraighten || hasParametricChanges) return null;
    const previewCandidates = activeBurstFrame
      ? [activeBurstFrame.grid_url, activeBurstFrame.micro_url]
      : [summary.grid_url, summary.micro_url];
    for (const url of previewCandidates) {
      if (url && url !== displayImageUrl && !failedImageUrls.includes(url)) return url;
    }
    return null;
  }, [
    variantSelected,
    displayImageUrl,
    loadedImageUrl,
    hasCropOrStraighten,
    hasParametricChanges,
    activeBurstFrame,
    summary.grid_url,
    summary.micro_url,
    failedImageUrls,
  ]);

  const effectiveAspectRatio = useMemo(() => {
    if (naturalRatio && naturalRatio.assetId === asset.id && naturalRatio.ratio > 0) {
      return naturalRatio.ratio;
    }
    if (asset.aspect_ratio && Number.isFinite(asset.aspect_ratio) && asset.aspect_ratio > 0) {
      return asset.aspect_ratio;
    }
    if (asset.width && asset.height && asset.width > 0 && asset.height > 0) {
      return asset.width / asset.height;
    }
    return null;
  }, [naturalRatio, asset.id, asset.aspect_ratio, asset.width, asset.height]);

  // Browser-ready Video Proxy candidate chain:
  // /media/video-proxy/{id} (H.264/AAC MP4) <-> /media/video-proxy/{id}?format=webm (royalty-free VP9/Opus WebM) -> original_url
  const videoCandidates = useMemo(() => {
    const mp4Proxy =
      matchingDetail?.video_proxy_url ?? summary.video_proxy_url ?? `/media/video-proxy/${asset.id}`;
    const webmProxy = mp4Proxy.includes('/media/video-proxy/')
      ? appendWebmFormatQuery(mp4Proxy)
      : null;
    const preferWebm = getSessionPreferWebmVideo();
    const raw = preferWebm
      ? [webmProxy, mp4Proxy, matchingDetail?.original_url, matchingDetail?.loupe_url]
      : [mp4Proxy, webmProxy, matchingDetail?.original_url, matchingDetail?.loupe_url];
    const seen = new Set<string>();
    const list: string[] = [];
    for (const u of raw) {
      if (u && !seen.has(u)) {
        seen.add(u);
        list.push(u);
      }
    }
    return list;
  }, [
    asset.id,
    matchingDetail?.video_proxy_url,
    summary.video_proxy_url,
    matchingDetail?.original_url,
    matchingDetail?.loupe_url,
  ]);

  const matchedTimestampSec =
    summary.matched_timestamp_sec ?? detail?.matched_timestamp_sec ?? null;
  const videoKeyframes = detail?.video_intelligence?.keyframes ?? [];
  const videoTranscriptSegments =
    transcriptOverride ?? detail?.video_intelligence?.transcript_segments ?? [];

  const seekVideoTo = (sec: number) => {
    const target = Math.max(0, sec);
    setActiveTranscriptSec(target);
    if (videoRef.current) videoRef.current.currentTime = target;
  };

  useEffect(() => {
    if (!isVideo || matchedTimestampSec === null || matchedTimestampSec < 0) return;
    setActiveTranscriptSec(matchedTimestampSec);
    if (videoRef.current) videoRef.current.currentTime = matchedTimestampSec;
  }, [isVideo, summary.id, videoCandidates[0], matchedTimestampSec]);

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
      setVideoNotice(
        `Indexed ${res.keyframes_count} key moment${res.keyframes_count === 1 ? '' : 's'}`,
      );
    } catch (err) {
      setVideoError(`Could not index video scenes: ${String(err)}`);
    } finally {
      setAnalyzingVideo(false);
    }
  };

  // Mobile browser Back button closes Loupe
  const onCloseLatestRef = useRef(handleGuardedClose);
  onCloseLatestRef.current = handleGuardedClose;
  useEffect(() => {
    let pushed = false;
    try {
      window.history.pushState({ mirrormereLoupe: true }, '');
      pushed = true;
    } catch {
      // ignore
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
      {/* Top Loupe Toolbar */}
      <header className="shrink-0 h-12 md:h-11 px-2 md:px-3 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/90 flex items-center gap-2 xl:gap-3 select-none overflow-hidden">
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

        <div className="flex-1 lg:flex-none min-w-0 flex items-center justify-start lg:justify-end gap-1.5 xl:gap-2 overflow-x-auto py-0.5">
          {/* Center Curation Controls */}
          <div className="flex items-center gap-1.5 xl:gap-2 shrink-0">
            <div className="flex items-center gap-0.5 px-1.5 xl:px-2 py-1 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius">
              {[1, 2, 3, 4, 5].map((star) => (
                <button
                  key={star}
                  type="button"
                  onClick={() => handleLoupeRate(asset.rating === star ? 0 : star)}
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

            <div className="flex items-center gap-1">
              <button
                type="button"
                data-testid="loupe-pick-btn"
                onClick={() => handleLoupeFlag(asset.flag === 'pick' ? 'none' : 'pick')}
                aria-label="Flag as Pick"
                aria-pressed={asset.flag === 'pick'}
                title="Pick (p)"
                className={`px-1.5 xl:px-2 py-1 text-xs border mm-radius flex items-center gap-1 transition-colors ${
                  asset.flag === 'pick'
                    ? 'border-[var(--mm-success)] bg-[var(--mm-success)]/25 text-[var(--mm-success)] font-semibold'
                    : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                }`}
              >
                <Check className="w-3.5 h-3.5" />
                <span className="hidden xl:inline">Pick</span>
              </button>
              <button
                type="button"
                data-testid="loupe-reject-btn"
                onClick={() => handleLoupeFlag(asset.flag === 'reject' ? 'none' : 'reject')}
                aria-label="Flag as Reject"
                aria-pressed={asset.flag === 'reject'}
                title="Reject (x)"
                className={`px-1.5 xl:px-2 py-1 text-xs border mm-radius flex items-center gap-1 transition-colors ${
                  asset.flag === 'reject'
                    ? 'border-[var(--mm-danger)] bg-[var(--mm-danger)]/28 text-[var(--mm-danger)] font-semibold'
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

            {hasLivePlayback && (
              <button
                type="button"
                onClick={() => setPlayingLive((p) => !p)}
                title="Play/Pause Live or Motion Photo (Space)"
                className={`px-2 py-1 text-xs font-mono-tabular border mm-radius flex items-center gap-1 ${
                  playingLive
                    ? 'border-[var(--mm-warning)] bg-[var(--mm-warning)]/20 text-[var(--mm-warning)]'
                    : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg)]'
                }`}
              >
                {playingLive ? <Pause className="w-3 h-3" /> : <Play className="w-3 h-3" />}
                <span>{liveMotionKind === 'motion' ? 'MOTION' : 'LIVE'}</span>
              </button>
            )}
          </div>

          {/* Right Action Controls */}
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
                data-testid="loupe-crop-btn"
                onClick={handleToggleCropMode}
                aria-label="Crop and Straighten"
                aria-pressed={cropModeActive}
                title="Crop & Straighten (r)"
                className={`flex items-center gap-1 px-1.5 xl:px-2 py-1 text-xs border mm-radius transition-colors ${
                  cropModeActive
                    ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/20 text-[var(--mm-accent)] font-medium'
                    : hasCropOrStraighten
                      ? 'border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/10 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/18'
                      : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                }`}
              >
                <Crop className="w-3.5 h-3.5" />
                <span className="hidden xl:inline">Crop</span>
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
                  if (onFindSimilar) onFindSimilar(asset);
                  else setLocalSimilarOpen(true);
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
              onClick={() => {
                if (showEditPanel && effectiveInspectorTab === 'develop') {
                  handleSelectInspectorTab('info');
                } else {
                  onToggleInspector();
                }
              }}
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

      {/* Main Darkroom Stage + Unified Right-Hand Docked Inspector */}
      <div className="flex-1 flex min-h-0">
        <div className="flex-1 flex flex-col min-w-0 bg-[#0d0e14]">
          <ZoomPanViewport
            asset={asset}
            isVideo={isVideo}
            videoCandidates={videoCandidates}
            matchedTimestampSec={matchedTimestampSec}
            videoRef={videoRef}
            liveMotionUrl={liveMotionUrl}
            liveMotionKind={liveMotionKind}
            playingLive={playingLive}
            onSetPlayingLive={setPlayingLive}
            imageUrl={imageUrl}
            displayImageUrl={displayImageUrl}
            originalUrl={matchingDetail?.original_url ?? null}
            progressiveUnderlayUrl={progressiveUnderlayUrl}
            activeVariant={activeVariant}
            activeCompareMode={activeCompareMode}
            isViewingRenderedExport={isViewingRenderedExport}
            isParametricCompareOriginal={isParametricCompareOriginal}
            hasParametricChanges={hasParametricChanges}
            showEditPanel={showEditPanel}
            recipeDraft={recipeDraft}
            selectedLut={selectedLut}
            previewStyle={previewStyle}
            showSharpenMask={showSharpenMask}
            showClipping={showClipping}
            cropModeActive={cropModeActive}
            pointSelectActive={pointSelectActive}
            pointSelectPoints={pointSelectPoints}
            spotHealTool={spotHealTool}
            activeRubyMaskUrl={activeRubyMaskUrl}
            overlayMaskType={overlayMaskType}
            showFacesOverlay={showFacesOverlay}
            visibleFaces={visibleFaces}
            activeFace={activeFace}
            assignNameDraft={assignNameDraft}
            faceActionBusy={faceActionBusy}
            peopleList={peopleList}
            hasPrev={hasPrev}
            hasNext={hasNext}
            autoSaveNotice={autoSaveNotice}
            cleanupPending={Boolean(cleanupPollState && cleanupPollState.assetId === summary.id)}
            zoomLevel={zoomLevel}
            panOffset={panOffset}
            onZoomChange={(z, pan) => {
              setZoomLevel(z);
              if (pan) setPanOffset(pan);
              else if (z <= 1) setPanOffset({ x: 0, y: 0 });
            }}
            onPanChange={setPanOffset}
            onPrev={handleGuardedPrev}
            onNext={handleGuardedNext}
            onClose={handleGuardedClose}
            onSetCompareMode={setCompareMode}
            onImageLoad={(e) => {
              const natW = e.currentTarget.naturalWidth;
              const natH = e.currentTarget.naturalHeight;
              if (natW > 0 && natH > 0) {
                setNaturalRatio({ assetId: asset.id, ratio: natW / natH });
              }
              if (displayImageUrl) markImageLoaded(displayImageUrl);
            }}
            onImageError={markImageFailed}
            onUnderlayError={markImageFailed}
            onSampledPixels={setSampledPixels}
            onChangeRecipe={(patch, label) =>
              updateRecipeWithHistory((r) => ({ ...r, ...patch }), label)
            }
            onCropDone={() => setCropModeActive(false)}
            onPointSelectClick={(pt) => void handlePointSelectClick(pt)}
            onSpotHealClick={handleSpotHealClick}
            onSelectFace={(face) => {
              if (!face) {
                setActiveFaceId(null);
              } else {
                setActiveFaceId(face.id);
                setAssignNameDraft(face.person_name ?? face.suggested_person_name ?? '');
              }
            }}
            onAssignNameDraftChange={setAssignNameDraft}
            onConfirmFace={(face) => void handleConfirmFace(face)}
            onRejectFace={(face) => void handleRejectFaceBox(face)}
            onIgnoreFace={(face) => void handleIgnoreFaceBox(face)}
            onAssignFaceSubmit={(face, e) => void handleAssignFaceSubmit(face, e)}
            onOpenPerson={handleOpenPerson}
            onHoldCompareChange={setHoldCompareOriginal}
            holdCompareOriginal={holdCompareOriginal}
            effectiveAspectRatio={effectiveAspectRatio}
          />

          {/* Collapsible Faces Close-Up Culling Strip */}
          {!isVideo && facesZoomOpen && (
            <FacesZoomStrip
              faces={visibleFaces}
              activeFaceId={activeFaceId}
              loading={loadingFaces}
              onSelectFace={(face) => {
                setActiveFaceId(face.id);
                setAssignNameDraft(face.person_name ?? face.suggested_person_name ?? '');
                if (!showFacesOverlay) handleToggleFaces();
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

        {/* Unified Right-Hand Docked Inspector (Develop | Info & EXIF | History | AI) */}
        <LoupeInspectorTabs
          open={dockOpen}
          activeTab={effectiveInspectorTab}
          onSelectTab={handleSelectInspectorTab}
          isVideo={isVideo}
          hasParametricChanges={hasParametricChanges}
          historyCount={history.entries.length}
          activeAiBadgeCount={
            proposals.filter((p) => p.status === 'proposed').length + activeCloudJobs.length
          }
          asset={asset}
          detail={detail}
          loadingDetail={loadingDetail}
          inspectorPeople={inspectorPeople}
          captionDraft={captionDraft}
          savingCaption={savingCaption}
          captionSaved={captionSaved}
          lastSavedCaption={lastSavedCaptionRef.current}
          copiedPath={copiedPath}
          retagging={retagging}
          retagQueued={retagQueued}
          detectedOcrText={detectedOcrText}
          scanningOcr={scanningOcr}
          ocrError={ocrError}
          copiedOcr={copiedOcr}
          videoKeyframes={videoKeyframes}
          videoTranscriptSegments={videoTranscriptSegments}
          activeTranscriptSec={activeTranscriptSec}
          transcribingVideo={transcribingVideo}
          analyzingVideo={analyzingVideo}
          videoNotice={videoNotice}
          videoError={videoError}
          offlineMode={offlineMode}
          mapOnlineTiles={mapOnlineTiles}
          onCaptionChange={setCaptionDraft}
          onSaveCaption={() => void handleSaveCaption()}
          onCopyRelPath={() => void handleCopyRelPath()}
          onRequestDelete={() => {
            setDeletePermanent(false);
            setDeleteError(null);
            setDeleteModalOpen(true);
          }}
          onRetag={() => void handleRetag()}
          onScanOcr={() => void handleScanOcr()}
          onCopyOcrText={() => void handleCopyOcrText()}
          onSeekVideoTo={seekVideoTo}
          onTranscribeVideo={() => void handleTranscribeVideo()}
          onAnalyzeVideo={() => void handleAnalyzeVideo()}
          onAutoDevelopLocal={() => void handleAutoDevelopLocal()}
          onApplyMyStyle={() => void handleApplyMyStyle()}
          onFilterTimeline={onFilterTimeline}
          onOpenInFolders={onOpenInFolders}
          onOpenOnMap={onOpenOnMap}
          onOpenPerson={handleOpenPerson}
          onSetLocation={onSetLocation}
          onEditDate={onEditDate}
          developContent={
            <DevelopPanel
              summary={summary}
              assetAspectRatio={effectiveAspectRatio ?? 1.5}
              displayImageUrl={displayImageUrl}
              sampledPixels={sampledPixels}
              recipeDraft={recipeDraft}
              activeStack={activeStack}
              autoSaveState={autoSaveState}
              canUndo={history.canUndo}
              canRedo={history.canRedo}
              savingEdit={savingEdit}
              editNotice={editNotice}
              editError={editError}
              showClipping={showClipping}
              cropModeActive={cropModeActive}
              pointSelectActive={pointSelectActive}
              pointSelectPoints={pointSelectPoints}
              pointSelectBusy={pointSelectBusy}
              spotHealTool={spotHealTool}
              luts={luts}
              uploadingLut={uploadingLut}
              lutError={lutError}
              recommendedLutIds={recommendedLutIds}
              generatingMaskType={generatingMaskType}
              maskError={maskError}
              overlayMaskType={overlayMaskType}
              tasteProfile={tasteProfile}
              lensOptics={lensOptics}
              historyEntries={history.entries}
              historyCursor={history.cursor}
              onJumpHistory={handleJumpHistory}
              onOpenHistoryTab={() => handleSelectInspectorTab('history')}
              lockedSliders={lockedSliders}
              applyingStyle={applyingStyle}
              tasteExplanation={tasteExplanation}
              tasteConfidence={tasteConfidence}
              autoDeveloping={autoDeveloping}
              autoDevelopReason={autoDevelopReason}
              tasteError={tasteError}
              cloudProvider={cloudProvider}
              activeProposeJob={activeProposeJob}
              activeCleanupJob={activeCleanupJob}
              selectedLookChip={selectedLookChip}
              guidedLookPrompt={guidedLookPrompt}
              effectiveGuidedPrompt={effectiveGuidedPrompt}
              cleanupPrompt={cleanupPrompt}
              proposals={proposals}
              variants={variants}
              activeVariant={activeVariant}
              activeCompareMode={activeCompareMode}
              onUpdateRecipe={updateRecipeWithHistory}
              onUndo={handleUndoEdit}
              onRedo={handleRedoEdit}
              onSaveEdit={() => void handleSaveEdit()}
              onRevertEdit={() => void handleRevertEdit()}
              onOpenSaveVersion={openSaveVersionModal}
              canCommitToFile={canCommitToFile}
              hasParametricChanges={hasParametricChanges}
              hasOriginalBackup={hasOriginalBackup}
              originalBackupBytes={editsData?.original_backup_bytes ?? null}
              committingToFile={committingToFile}
              restoringOriginal={restoringOriginal}
              onCommitToFile={(keepBackup) => void handleCommitToFile(keepBackup)}
              onRestoreOriginal={() => void handleRestoreOriginal()}
              onOpenXmpExport={() => setXmpModalOpen(true)}
              onToggleClipping={() => setShowClipping((v) => !v)}
              onToggleCropMode={() => {
                setCropModeActive((v) => !v);
                setPointSelectActive(false);
                setSpotHealTool((prev) => ({ ...prev, active: false }));
              }}
              onSharpenMaskPreviewChange={setShowSharpenMask}
              onTogglePointSelect={() => {
                setPointSelectActive((v) => !v);
                setCropModeActive(false);
                setSpotHealTool((prev) => ({ ...prev, active: false }));
              }}
              onClearPointSelect={() => setPointSelectPoints([])}
              onUpdateSpotHealTool={(patch) => {
                setSpotHealTool((prev) => {
                  const next = { ...prev, ...patch };
                  if (next.active) {
                    setCropModeActive(false);
                    setPointSelectActive(false);
                  }
                  return next;
                });
              }}
              onUploadLutFile={(e) => void handleUploadLutFile(e)}
              onGenerateMask={(mt) => void handleGenerateMask(mt)}
              onToggleOverlayMask={setOverlayMaskType}
              onToggleSliderLock={toggleSliderLock}
              onApplyMyStyle={(houseStylePreset) => void handleApplyMyStyle(houseStylePreset)}
              onAutoDevelopLocal={() => void handleAutoDevelopLocal()}
              onSelectLookChip={setSelectedLookChip}
              onGuidedLookPromptChange={setGuidedLookPrompt}
              onCleanupPromptChange={setCleanupPrompt}
              onOpenCloudApproval={onOpenCloudApproval}
              onRecordApprovedCloudJob={recordApprovedCloudJob}
              onProposalAction={(prop, action) => void handleProposalAction(prop, action)}
              onSelectVariantMode={(vid, mode) => {
                setSelectedVariantId(vid);
                setCompareMode(mode);
              }}
              onNotify={showAutoSaveToast}
            />
          }
          historyContent={
            <HistoryPanel
              entries={history.entries}
              cursor={history.cursor}
              canUndo={history.canUndo}
              canRedo={history.canRedo}
              autoSaveState={autoSaveState}
              savingEdit={savingEdit}
              stackHistory={stackHistory}
              onUndo={handleUndoEdit}
              onRedo={handleRedoEdit}
              onJumpTo={handleJumpHistory}
              onApplyStackVersion={(st) => {
                const loaded = normalizeRecipe(st.recipe);
                updateRecipeWithHistory(() => loaded, `Restored v${st.version}`);
              }}
              onSaveEdit={() => void handleSaveEdit()}
              onRevertEdit={() => void handleRevertEdit()}
              onOpenSaveVersion={() => openSaveVersionModal()}
              filename={asset.filename}
              canCommitToFile={canCommitToFile}
              hasParametricChanges={hasParametricChanges}
              hasOriginalBackup={hasOriginalBackup}
              committingToFile={committingToFile}
              restoringOriginal={restoringOriginal}
              onCommitToFile={(keepBackup) => void handleCommitToFile(keepBackup)}
              onRestoreOriginal={() => void handleRestoreOriginal()}
              onOpenXmpExport={() => setXmpModalOpen(true)}
            />
          }
        />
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
          onOpenWinnerInLoupe={(winner) => setActiveBurstFrameId(winner.id)}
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
            if (idSet.has(asset.id)) onFlag(patch.flag);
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
          onOpenAsset={(list, idx) => onOpenLoupeWithAssets?.(list, idx)}
        />
      )}

      {/* Delete From Disk Confirmation Modal */}
      {deleteModalOpen && (
        <div
          role="dialog"
          aria-modal="true"
          aria-labelledby="loupe-delete-modal-title"
          data-testid="loupe-delete-modal"
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4"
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
