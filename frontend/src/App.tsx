import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AlertTriangle, CheckCircle2, Columns2, Loader2, Lock, Sparkles, X } from 'lucide-react';
import { type AuthStatusResponse, getAuthStatus, logoutSession } from './api/auth';
import { apiClient, CSRF_HEADER, getCsrfToken } from './api/client';
import { MirrormereEventBus } from './api/events';
import type {
  AssetDetail,
  AssetFlag,
  AssetQueryParams,
  AssetSummary,
  CloudImageGenerationResult,
  CloudProvider,
  CollectionOut,
  DeleteAssetResponse,
  Library,
  PersonSummaryOut,
  PipelineStatusResponse,
  SearchMode,
  SearchResponse,
  ThemeResponse,
  TimelineBucket,
} from './api/types';
import { AskDrawer } from './components/AskDrawer';
import { AuthGate } from './components/AuthGate';
import { BestShotReviewModal } from './components/BestShotReviewModal';
import {
  type CloudApprovalLaunch,
  CloudApprovalModal,
  type CloudApprovalResult,
} from './components/CloudApprovalModal';
import { CompareSelectedModal } from './components/CompareSelectedModal';
import { DarkroomBriefingPanel } from './components/DarkroomBriefingPanel';
import { EditDateModal } from './components/EditDateModal';
import { GeoTagModal } from './components/GeoTagModal';
import { LeftNavRail } from './components/LeftNavRail';
import {
  type ActiveHybridSearch,
  EMPTY_HYBRID_SEARCH,
  hasActiveHybridCriteria,
  SearchCommandBar,
} from './components/SearchCommandBar';
import { ShareModal } from './components/ShareModal';
import { SimilarPhotosModal } from './components/SimilarPhotosModal';
import { XmpExportModal } from './components/XmpExportModal';
import { ShortcutOverlay } from './keyboard/ShortcutOverlay';
import { type NavView, type RouterMode, useVimRouter } from './keyboard/useVimRouter';
import { ThemeProvider, useTheme } from './theme/ThemeProvider';
import { CollectionsView } from './views/CollectionsView';
import { DuplicatesView } from './views/DuplicatesView';
import { FoldersView } from './views/FoldersView';
import { InboxView } from './views/InboxView';
import { LoupeView } from './views/LoupeView';
import { type MapFocusTarget, MapView } from './views/MapView';
import { OnThisDayView } from './views/OnThisDayView';
import { PeopleView } from './views/PeopleView';
import { PhotoBookView } from './views/PhotoBookView';
import { PipelineDrawer } from './views/PipelineDrawer';
import { SettingsView } from './views/SettingsView';
import { SharedLinksView } from './views/SharedLinksView';
import { type TimelineFilterState, TimelineView } from './views/TimelineView';
import { TripsView } from './views/TripsView';

function buildAssetQuery(
  filters: TimelineFilterState,
  collapseBursts: boolean,
  cursor?: string | null,
): AssetQueryParams {
  const params: AssetQueryParams = {
    limit: 120,
    cursor: cursor ?? undefined,
    library_id: filters.libraryId,
    q: filters.q.trim() || undefined,
    year: filters.year,
    month: filters.month,
    collapse_bursts: collapseBursts,
  };

  switch (filters.quickFilter) {
    case 'picks':
      params.flag = 'pick';
      break;
    case 'four_plus':
      params.min_rating = 4;
      break;
    case 'videos':
      params.media_type = 'video';
      break;
    case 'unreviewed':
      params.flag = 'none';
      break;
    default:
      break;
  }

  return params;
}

interface PendingNanoJob {
  approvalId: number;
  operationType: 'cloud_synthesize_best' | 'cloud_cleanup_nano';
  primaryAssetId: number | null;
  label: string;
  startedAt: number;
}

interface NanoToastState {
  id: number;
  tone: 'success' | 'error';
  title: string;
  detail?: string;
  assetId?: number | null;
  variantId?: number | null;
}

const NANO_POLL_INTERVAL_MS = 2000;
const NANO_POLL_TIMEOUT_MS = 120_000;

function isCloudImageResult(
  res: unknown,
): res is CloudImageGenerationResult {
  return (
    typeof res === 'object' &&
    res !== null &&
    'asset_id' in res &&
    'variant_id' in res
  );
}

function MirrormereShell() {
  const { setServerTheme } = useTheme();

  // Active primary view
  const [activeView, setActiveView] = useState<NavView>('timeline');

  // Core catalog state
  const [libraries, setLibraries] = useState<Library[]>([]);
  const [manualCollections, setManualCollections] = useState<CollectionOut[]>([]);
  const [peopleList, setPeopleList] = useState<PersonSummaryOut[]>([]);
  const [focusedPersonId, setFocusedPersonId] = useState<number | null>(null);
  const [initialFolderTarget, setInitialFolderTarget] = useState<{
    libraryId: number;
    folderPath: string;
  } | null>(null);
  const [initialMapFocus, setInitialMapFocus] = useState<MapFocusTarget | null>(null);
  const [initialBookId, setInitialBookId] = useState<number | null>(null);
  const [askGridOverride, setAskGridOverride] = useState<{
    title: string;
    assets: AssetSummary[];
  } | null>(null);
  const [bulkXmpAssetIds, setBulkXmpAssetIds] = useState<number[] | null>(null);
  const [shareModalState, setShareModalState] = useState<{
    open: boolean;
    assetIds: number[];
    defaultTitle?: string;
  }>({ open: false, assetIds: [] });
  const [peopleUndoSignal, setPeopleUndoSignal] = useState(0);
  const [peopleRefreshSeq, setPeopleRefreshSeq] = useState(0);
  const [collectionsRefreshSeq, setCollectionsRefreshSeq] = useState(0);
  const [inboxRefreshSeq, setInboxRefreshSeq] = useState(0);
  const [foldersRefreshSeq, setFoldersRefreshSeq] = useState(0);
  const [geoTagTarget, setGeoTagTarget] = useState<{
    assets: AssetSummary[];
    initialLat?: number | null;
    initialLon?: number | null;
    initialPlaceName?: string | null;
  } | null>(null);
  const [editDateTarget, setEditDateTarget] = useState<AssetSummary[] | null>(null);
  const [exifQueuePill, setExifQueuePill] = useState<{
    active: boolean;
    total: number;
    done: number;
    failed: number;
    label: string;
    last_error: string | null;
  } | null>(null);
  const [offlineMode, setOfflineMode] = useState(false);
  const [mapOnlineTiles, setMapOnlineTiles] = useState(false);
  const [likenessRefsDefault, setLikenessRefsDefault] = useState(true);
  const [cloudProvider, setCloudProvider] = useState<CloudProvider>('gemini');
  const [cloudProviderTagging, setCloudProviderTagging] = useState<CloudProvider | ''>('');
  const [cloudProviderReasoning, setCloudProviderReasoning] = useState<CloudProvider | ''>('');
  const [geminiConfigured, setGeminiConfigured] = useState(false);
  const [openAiCompatConfigured, setOpenAiCompatConfigured] = useState(false);
  const [cloudReasoningModel, setCloudReasoningModel] = useState('gemini-4-neon');
  const [cloudTagModel, setCloudTagModel] = useState('gemini-3.8-flash');
  const [openAiCompatModel, setOpenAiCompatModel] = useState('');
  const [openAiCompatReasoningModel, setOpenAiCompatReasoningModel] = useState('');
  const [assets, setAssets] = useState<AssetSummary[]>([]);
  const [totalCount, setTotalCount] = useState(0);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [buckets, setBuckets] = useState<TimelineBucket[]>([]);
  const [pipelineStatus, setPipelineStatus] = useState<PipelineStatusResponse | null>(null);

  // Loading & error state
  const [bootstrapping, setBootstrapping] = useState(true);
  const [loadingAssets, setLoadingAssets] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [bootstrapError, setBootstrapError] = useState<string | null>(null);

  // Timeline Filters & M2 Hybrid Search + Burst Stack state
  const [filters, setFilters] = useState<TimelineFilterState>({
    quickFilter: 'all',
    q: '',
    libraryId: null,
    year: null,
    month: null,
  });
  const [debouncedQ, setDebouncedQ] = useState('');
  const [collapseBursts, setCollapseBursts] = useState(false);
  const [hybridSearch, setHybridSearch] = useState<ActiveHybridSearch>(EMPTY_HYBRID_SEARCH);
  const [searchMeta, setSearchMeta] = useState<{ mode: SearchMode; queryMs: number } | null>(null);

  // Grid & Loupe selection state
  const [columns, setColumns] = useState(5);
  const [selectedIndex, setSelectedIndex] = useState(0);
  const [loupeSourceAssets, setLoupeSourceAssets] = useState<AssetSummary[] | null>(null);
  const [loupeIndex, setLoupeIndex] = useState<number | null>(null);
  const [loupeDetail, setLoupeDetail] = useState<AssetDetail | null>(null);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [inspectorOpen, setInspectorOpen] = useState(
    () => (typeof window !== 'undefined' ? window.innerWidth >= 900 : true),
  );
  const [authStatus, setAuthStatus] = useState<AuthStatusResponse | null>(null);
  const [authGateActive, setAuthGateActive] = useState(false);
  const [authRefreshSeq, setAuthRefreshSeq] = useState(0);
  const [isRemoteMode, setIsRemoteMode] = useState(false);
  const [readOnlyMode, setReadOnlyMode] = useState(false);
  const mobileUploadInputRef = useRef<HTMLInputElement | null>(null);
  const [facesOverlayOpen, setFacesOverlayOpen] = useState(false);
  const [facesZoomToggleSeq, setFacesZoomToggleSeq] = useState(0);
  const [similarTargetAsset, setSimilarTargetAsset] = useState<AssetSummary | null>(null);
  const [editModeOpen, setEditModeOpen] = useState(false);
  const [compareMode, setCompareMode] = useState<'original' | 'variant' | 'split'>('original');
  const [loupeInitialVariantId, setLoupeInitialVariantId] = useState<number | null>(null);
  const [pendingNanoJobs, setPendingNanoJobs] = useState<PendingNanoJob[]>([]);
  const [nanoToast, setNanoToast] = useState<NanoToastState | null>(null);
  const [cloudApprovalLaunch, setCloudApprovalLaunch] = useState<CloudApprovalLaunch | null>(null);
  const [lastCloudApproval, setLastCloudApproval] = useState<CloudApprovalResult | null>(null);
  const [bestShotReview, setBestShotReview] = useState<{
    approvalId: number;
    assets: AssetSummary[];
    burstGroupId?: number | null;
    sourceContext?: 'loupe' | 'inbox' | 'timeline' | 'folders' | 'duplicates';
    onStageOthersForTrash?: (otherAssetIds: number[], winnerAssetId: number) => void;
    onAssetsPatched?: (assetIds: number[], patch: { flag?: AssetFlag }) => void;
  } | null>(null);
  const [compareAssets, setCompareAssets] = useState<AssetSummary[] | null>(null);
  const [playToggleSeq, setPlayToggleSeq] = useState(0);
  const [burstStepSignal, setBurstStepSignal] = useState<{ dir: -1 | 1; seq: number } | null>(null);
  const [burstPickSignal, setBurstPickSignal] = useState(0);
  const [jumpSignal, setJumpSignal] = useState<{ type: 'top' | 'bottom'; seq: number } | null>(null);

  // Modals / Overlays
  const [commandSearchOpen, setCommandSearchOpen] = useState(false);
  const [askOpen, setAskOpen] = useState(false);
  const [askInitialPrompt, setAskInitialPrompt] = useState<string | null>(null);
  const [briefingOpen, setBriefingOpen] = useState(false);
  const [pipelineOpen, setPipelineOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [settingsInitialTab, setSettingsInitialTab] = useState(0);
  const [helpOpen, setHelpOpen] = useState(false);

  const searchInputRef = useRef<HTMLInputElement | null>(null);
  const assetReqIdRef = useRef(0);
  const timelineScrollTopRef = useRef(0);
  const pendingNanoJobsRef = useRef<PendingNanoJob[]>(pendingNanoJobs);
  pendingNanoJobsRef.current = pendingNanoJobs;
  const nanoInFlightRef = useRef<Set<number>>(new Set());

  // Debounce inline search text
  useEffect(() => {
    const timer = setTimeout(() => setDebouncedQ(filters.q), 180);
    return () => clearTimeout(timer);
  }, [filters.q]);

  const effectiveFilters = useMemo<TimelineFilterState>(
    () => ({ ...filters, q: debouncedQ }),
    [filters, debouncedQ],
  );

  const hybridActive = hasActiveHybridCriteria(hybridSearch);

  // Refresh helpers
  const refreshPipeline = useCallback(async () => {
    try {
      const status = await apiClient.getPipelineStatus();
      setPipelineStatus(status);
      setOfflineMode(status.offline_mode);
    } catch {
      // ignore transient poll errors
    }
  }, []);

  const refreshBuckets = useCallback(async (libraryId: number | null) => {
    try {
      const res = await apiClient.getTimelineBuckets({ library_id: libraryId });
      setBuckets(res.buckets ?? []);
    } catch {
      // ignore
    }
  }, []);

  const refreshLibraries = useCallback(async () => {
    try {
      const libs = await apiClient.getLibraries();
      setLibraries(libs);
    } catch {
      // ignore
    }
  }, []);

  const refreshManualCollections = useCallback(async () => {
    try {
      const res = await apiClient.getCollections('manual');
      setManualCollections(res.items ?? []);
    } catch {
      // ignore
    }
  }, []);

  const refreshPeopleList = useCallback(async () => {
    try {
      const res = await apiClient.getPeople();
      setPeopleList(res.people ?? []);
    } catch {
      // ignore
    }
  }, []);

  const fetchFirstPage = useCallback(
    async (
      activeFilters: TimelineFilterState,
      activeHybrid: ActiveHybridSearch,
      shouldCollapseBursts: boolean,
    ) => {
      const reqId = ++assetReqIdRef.current;
      setLoadingAssets(true);
      try {
        if (hasActiveHybridCriteria(activeHybrid)) {
          const res = await apiClient.search({
            q: activeHybrid.q.trim() || undefined,
            mode: activeHybrid.mode,
            year_min: activeHybrid.year_min,
            year_max: activeHybrid.year_max,
            camera: activeHybrid.camera,
            lens: activeHybrid.lens,
            country: activeHybrid.country,
            city: activeHybrid.city,
            min_rating: activeHybrid.min_rating,
            media_type: activeHybrid.media_type,
            quality_sharpness: activeHybrid.quality_sharpness,
            quality_exposure: activeHybrid.quality_exposure,
            tag: activeHybrid.tag,
            library_id: activeFilters.libraryId,
            person_ids: activeHybrid.person_ids.length > 0 ? activeHybrid.person_ids : undefined,
            min_aesthetic: activeHybrid.min_aesthetic,
            exclude_blinks: activeHybrid.exclude_blinks || undefined,
            exclude_clutter: activeHybrid.exclude_clutter || undefined,
            bbox: activeHybrid.bbox,
            limit: 120,
          });
          if (reqId !== assetReqIdRef.current) return;
          setAssets(res.items);
          setNextCursor(res.next_cursor);
          setTotalCount(res.total_count);
          setSearchMeta({ mode: res.mode, queryMs: res.query_ms });
          setSelectedIndex((prev) =>
            res.items.length === 0 ? 0 : Math.min(prev, res.items.length - 1),
          );
        } else {
          const res = await apiClient.getAssets(
            buildAssetQuery(activeFilters, shouldCollapseBursts, null),
          );
          if (reqId !== assetReqIdRef.current) return;
          setAssets(res.items);
          setNextCursor(res.next_cursor);
          setTotalCount(res.total_count);
          setSearchMeta(null);
          setSelectedIndex((prev) =>
            res.items.length === 0 ? 0 : Math.min(prev, res.items.length - 1),
          );
        }
      } catch {
        if (reqId === assetReqIdRef.current) {
          setAssets([]);
          setNextCursor(null);
          setTotalCount(0);
        }
      } finally {
        if (reqId === assetReqIdRef.current) {
          setLoadingAssets(false);
        }
      }
    },
    [],
  );

  const handleLoadMore = useCallback(async () => {
    if (!nextCursor || loadingMore || loadingAssets) return;
    const reqId = assetReqIdRef.current;
    setLoadingMore(true);
    try {
      const res = hybridActive
        ? await apiClient.search({
            q: hybridSearch.q.trim() || undefined,
            mode: hybridSearch.mode,
            year_min: hybridSearch.year_min,
            year_max: hybridSearch.year_max,
            camera: hybridSearch.camera,
            lens: hybridSearch.lens,
            country: hybridSearch.country,
            city: hybridSearch.city,
            min_rating: hybridSearch.min_rating,
            media_type: hybridSearch.media_type,
            quality_sharpness: hybridSearch.quality_sharpness,
            quality_exposure: hybridSearch.quality_exposure,
            tag: hybridSearch.tag,
            library_id: effectiveFilters.libraryId,
            person_ids: hybridSearch.person_ids.length > 0 ? hybridSearch.person_ids : undefined,
            min_aesthetic: hybridSearch.min_aesthetic,
            exclude_blinks: hybridSearch.exclude_blinks || undefined,
            exclude_clutter: hybridSearch.exclude_clutter || undefined,
            bbox: hybridSearch.bbox,
            limit: 120,
            cursor: nextCursor,
          })
        : await apiClient.getAssets(buildAssetQuery(effectiveFilters, collapseBursts, nextCursor));
      if (reqId !== assetReqIdRef.current) return;
      setAssets((prev) => {
        const seen = new Set(prev.map((a) => a.id));
        const merged = [...prev];
        for (const item of res.items) {
          if (!seen.has(item.id)) merged.push(item);
        }
        return merged;
      });
      setNextCursor(res.next_cursor);
      setTotalCount(res.total_count);
    } finally {
      if (reqId === assetReqIdRef.current) {
        setLoadingMore(false);
      }
    }
  }, [
    nextCursor,
    loadingMore,
    loadingAssets,
    hybridActive,
    hybridSearch,
    effectiveFilters,
    collapseBursts,
  ]);

  // Initial Auth Check + Bootstrap
  useEffect(() => {
    let cancelled = false;
    setBootstrapping(true);

    (async () => {
      try {
        const st = await getAuthStatus();
        if (cancelled) return;
        setAuthStatus(st);
        setIsRemoteMode(Boolean(st.is_remote));
        setReadOnlyMode(Boolean(st.read_only));
        if (st.is_remote && !st.authenticated) {
          setAuthGateActive(true);
          setBootstrapping(false);
          return;
        }
        setAuthGateActive(false);
      } catch {
        // Older mocked test environments may not stub /api/auth/status; proceed to bootstrap
        if (!cancelled) setAuthGateActive(false);
      }

      try {
        const boot = await apiClient.getBootstrap();
        if (cancelled) return;
        if (boot.theme) setServerTheme(boot.theme);
        setLibraries(boot.libraries ?? []);
        setOfflineMode(Boolean(boot.offline_mode));
        if (typeof boot.is_remote === 'boolean') setIsRemoteMode(boot.is_remote);
        if (typeof boot.read_only === 'boolean') setReadOnlyMode(boot.read_only);
        setBootstrapError(null);
      } catch (err) {
        if (!cancelled) {
          setBootstrapError(String(err));
        }
      } finally {
        if (!cancelled) {
          setBootstrapping(false);
          void refreshPipeline();
          void refreshManualCollections();
          void refreshPeopleList();
          void apiClient
            .getSettings()
            .then((s) => {
              if (!cancelled) {
                const raw = s.settings?.map_online_tiles;
                setMapOnlineTiles(raw === 'true' || raw === '1');
                const rawLikeness = s.settings?.likeness_refs_default;
                if (rawLikeness !== undefined) {
                  setLikenessRefsDefault(rawLikeness === 'true' || rawLikeness === '1');
                }
                const rawProvider = s.settings?.cloud_provider;
                setCloudProvider(rawProvider === 'openai_compat' ? 'openai_compat' : 'gemini');
                const rawTagProv = (s.settings?.cloud_provider_tagging ?? '').trim();
                setCloudProviderTagging(
                  rawTagProv === 'openai_compat' || rawTagProv === 'gemini' ? rawTagProv : '',
                );
                const rawReasonProv = (s.settings?.cloud_provider_reasoning ?? '').trim();
                setCloudProviderReasoning(
                  rawReasonProv === 'openai_compat' || rawReasonProv === 'gemini'
                    ? rawReasonProv
                    : '',
                );
                if (s.settings?.cloud_model_reasoning) {
                  setCloudReasoningModel(s.settings.cloud_model_reasoning);
                }
                if (s.settings?.cloud_tag_model) {
                  setCloudTagModel(s.settings.cloud_tag_model);
                }
                if (s.settings?.openai_compat_model !== undefined) {
                  setOpenAiCompatModel(s.settings.openai_compat_model);
                }
                if (s.settings?.openai_compat_reasoning_model !== undefined) {
                  setOpenAiCompatReasoningModel(s.settings.openai_compat_reasoning_model);
                }
                setGeminiConfigured(Boolean(s.secrets?.gemini_api_key?.configured));
                setOpenAiCompatConfigured(Boolean(s.secrets?.openai_compat_api_key?.configured));
              }
            })
            .catch(() => {});
        }
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [authRefreshSeq, setServerTheme, refreshPipeline, refreshManualCollections, refreshPeopleList]);

  const handleLogout = useCallback(async () => {
    try {
      await logoutSession();
    } finally {
      setAuthRefreshSeq((s) => s + 1);
    }
  }, []);

  const handleMobileUploadFiles = useCallback(
    async (fileList: FileList | null) => {
      if (!fileList || fileList.length === 0) return;
      const files = Array.from(fileList);
      let uploaded = 0;
      let duplicates = 0;
      let failed = 0;
      setNanoToast({
        id: Date.now(),
        tone: 'success',
        title: `Uploading ${files.length} ${files.length === 1 ? 'file' : 'files'} to Inbox…`,
      });
      const csrf = getCsrfToken();
      for (const file of files) {
        try {
          const headers: Record<string, string> = {
            'X-Mirrormere-Filename': file.name,
            'Content-Type': file.type || 'application/octet-stream',
          };
          if (file.lastModified) {
            headers['X-Mirrormere-Captured-At'] = new Date(file.lastModified).toISOString();
          }
          if (csrf) {
            headers[CSRF_HEADER] = csrf;
          }
          const resp = await fetch('/api/mobile/upload', {
            method: 'POST',
            headers,
            body: file,
            credentials: 'same-origin',
          });
          if (!resp.ok) {
            failed += 1;
            continue;
          }
          const data = (await resp.json()) as { status?: string };
          if (data.status === 'duplicate') {
            duplicates += 1;
          } else {
            uploaded += 1;
          }
        } catch {
          failed += 1;
        }
      }
      setInboxRefreshSeq((s) => s + 1);
      void refreshLibraries();
      setNanoToast({
        id: Date.now(),
        tone: failed > 0 && uploaded === 0 ? 'error' : 'success',
        title: `Uploaded ${uploaded}${duplicates > 0 ? ` (${duplicates} already backed up)` : ''}${failed > 0 ? `, ${failed} failed` : ''}`,
      });
    },
    [refreshLibraries],
  );

  // Fetch assets & buckets when filters, hybridSearch, or collapseBursts change
  useEffect(() => {
    if (bootstrapping) return;
    void fetchFirstPage(effectiveFilters, hybridSearch, collapseBursts);
  }, [bootstrapping, effectiveFilters, hybridSearch, collapseBursts, fetchFirstPage]);

  useEffect(() => {
    if (bootstrapping) return;
    void refreshBuckets(effectiveFilters.libraryId);
  }, [bootstrapping, effectiveFilters.libraryId, refreshBuckets]);

  // Loupe active list (either timeline assets or a view-specific list from Collections/Trips/Memories)
  const displayedTimelineAssets = askGridOverride ? askGridOverride.assets : assets;
  const displayedTimelineTotal = askGridOverride ? askGridOverride.assets.length : totalCount;
  const activeLoupeList = loupeSourceAssets ?? displayedTimelineAssets;
  const activeLoupeSummary = loupeIndex !== null ? (activeLoupeList[loupeIndex] ?? null) : null;

  // Auto-paginate Timeline assets while stepping near the end in Loupe
  useEffect(() => {
    if (
      loupeIndex !== null &&
      loupeSourceAssets === null &&
      askGridOverride === null &&
      Boolean(nextCursor) &&
      !loadingMore &&
      !loadingAssets &&
      assets.length > 0 &&
      loupeIndex >= assets.length - 5
    ) {
      void handleLoadMore();
    }
  }, [
    loupeIndex,
    loupeSourceAssets,
    askGridOverride,
    nextCursor,
    loadingMore,
    loadingAssets,
    assets.length,
    handleLoadMore,
  ]);

  useEffect(() => {
    if (!activeLoupeSummary) {
      setLoupeDetail(null);
      return;
    }
    let cancelled = false;
    setLoadingDetail(true);
    apiClient
      .getAsset(activeLoupeSummary.id)
      .then((detail) => {
        if (!cancelled) setLoupeDetail(detail);
      })
      .catch(() => {
        if (!cancelled) setLoupeDetail(null);
      })
      .finally(() => {
        if (!cancelled) setLoadingDetail(false);
      });

    return () => {
      cancelled = true;
    };
  }, [activeLoupeSummary?.id]);

  // SSE Live Event Bus
  useEffect(() => {
    const bus = new MirrormereEventBus('/api/events');
    bus.connect();

    const unsubTheme = bus.on<ThemeResponse>('theme_updated', (payload) => {
      if (payload && payload.tokens) {
        setServerTheme(payload);
      } else {
        void apiClient.getTheme().then(setServerTheme).catch(() => {});
      }
    });

    const unsubPipeline = bus.on<Partial<PipelineStatusResponse>>('pipeline_progress', (payload) => {
      if (payload && Array.isArray(payload.lanes) && payload.counts) {
        const lanes = payload.lanes;
        const counts = payload.counts;
        setPipelineStatus((prev) => ({
          lanes,
          counts,
          llama_status: payload.llama_status ?? prev?.llama_status ?? {
            reachable: false,
            base_url: 'http://127.0.0.1:1234',
            loaded_models: [],
            active_model: null,
          },
          offline_mode:
            typeof payload.offline_mode === 'boolean'
              ? payload.offline_mode
              : (prev?.offline_mode ?? false),
          system_health:
            payload.system_health !== undefined ? payload.system_health : prev?.system_health,
          thermal_status:
            payload.thermal_status !== undefined ? payload.thermal_status : prev?.thermal_status,
        }));
        if (typeof payload.offline_mode === 'boolean') {
          setOfflineMode(payload.offline_mode);
        }
      } else {
        void refreshPipeline();
      }
    });

    const unsubAsset = bus.on<Partial<AssetSummary> & { id?: number; asset_id?: number }>(
      'asset_updated',
      (payload) => {
        const updatedId = payload?.id ?? payload?.asset_id;
        if (!updatedId) return;
        setAssets((prev) => {
          let changed = false;
          const next = prev.map((a) => {
            if (a.id !== updatedId) return a;
            changed = true;
            return { ...a, ...payload, id: a.id };
          });
          return changed ? next : prev;
        });
        setLoupeDetail((prev) => {
          if (prev && prev.id === updatedId) {
            void apiClient.getAsset(updatedId).then(setLoupeDetail).catch(() => {});
          }
          return prev;
        });
      },
    );

    const unsubAssetDeleted = bus.on<{
      id?: number;
      asset_id?: number;
      deleted_asset_ids?: number[];
    }>('asset_deleted', (payload) => {
      const ids =
        Array.isArray(payload?.deleted_asset_ids) && payload.deleted_asset_ids.length > 0
          ? payload.deleted_asset_ids
          : payload?.id || payload?.asset_id
            ? [Number(payload.id ?? payload.asset_id)]
            : [];
      if (ids.length === 0) return;
      const deletedSet = new Set(ids);
      setAssets((prev) => {
        const next = prev.filter((a) => !deletedSet.has(a.id));
        if (next.length !== prev.length) {
          setTotalCount((c) => Math.max(0, c - (prev.length - next.length)));
        }
        return next.length !== prev.length ? next : prev;
      });
      setLoupeSourceAssets((prev) => {
        if (!prev) return prev;
        const next = prev.filter((a) => !deletedSet.has(a.id));
        return next.length !== prev.length ? next : prev;
      });
      setAskGridOverride((prev) => {
        if (!prev) return prev;
        const next = prev.assets.filter((a) => !deletedSet.has(a.id));
        return next.length !== prev.assets.length ? { ...prev, assets: next } : prev;
      });
    });

    const unsubExifQueue = bus.on<{
      active: boolean;
      total: number;
      done: number;
      failed: number;
      label: string;
      last_error: string | null;
    }>('exif_write_progress', (payload) => {
      if (!payload || payload.total <= 0) return;
      setExifQueuePill(payload);
    });

    const unsubScan = bus.on('scan_progress', () => {
      void refreshBuckets(effectiveFilters.libraryId);
      void refreshLibraries();
    });

    const unsubPeople = bus.on<{ action?: string }>('people_updated', (payload) => {
      void refreshPeopleList();
      if (!payload || payload.action === 'face_cluster' || payload.action === 'recluster') {
        setPeopleRefreshSeq((s) => s + 1);
      }
    });

    const unsubSettings = bus.on<{ offline_mode?: boolean; map_online_tiles?: boolean }>(
      'settings_updated',
      (payload) => {
        if (payload && typeof payload.offline_mode === 'boolean') {
          setOfflineMode(payload.offline_mode);
        }
        if (payload && typeof payload.map_online_tiles === 'boolean') {
          setMapOnlineTiles(payload.map_online_tiles);
        }
        void refreshPipeline();
      },
    );

    return () => {
      unsubTheme();
      unsubPipeline();
      unsubAsset();
      unsubAssetDeleted();
      unsubExifQueue();
      unsubScan();
      unsubPeople();
      unsubSettings();
      bus.disconnect();
    };
  }, [
    setServerTheme,
    refreshPipeline,
    refreshBuckets,
    refreshLibraries,
    refreshPeopleList,
    effectiveFilters.libraryId,
  ]);

  // Auto-dismiss completed background EXIF pill when there are no errors
  useEffect(() => {
    if (!exifQueuePill || exifQueuePill.active || exifQueuePill.failed > 0) return;
    const timer = setTimeout(() => {
      setExifQueuePill((prev) => (prev && !prev.active && prev.failed === 0 ? null : prev));
    }, 4500);
    return () => clearTimeout(timer);
  }, [exifQueuePill]);

  // Optimistic Rating / Flag Mutation
  const activeAsset =
    loupeIndex !== null
      ? (activeLoupeList[loupeIndex] ?? null)
      : (displayedTimelineAssets[selectedIndex] ?? null);

  const applyAssetsPatchLocal = useCallback(
    (assetIds: number[], patch: { rating?: number; flag?: AssetFlag }) => {
      const idSet = new Set(assetIds);
      const applyList = (list: AssetSummary[]) =>
        list.map((item) =>
          idSet.has(item.id)
            ? {
                ...item,
                rating: patch.rating !== undefined ? patch.rating : item.rating,
                flag: patch.flag !== undefined ? patch.flag : item.flag,
              }
            : item,
        );
      setAssets(applyList);
      setLoupeSourceAssets((prev) => (prev ? applyList(prev) : prev));
      setAskGridOverride((prev) => (prev ? { ...prev, assets: applyList(prev.assets) } : prev));
      setLoupeDetail((prev) =>
        prev && idSet.has(prev.id)
          ? {
              ...prev,
              rating: patch.rating !== undefined ? patch.rating : prev.rating,
              flag: patch.flag !== undefined ? patch.flag : prev.flag,
            }
          : prev,
      );
    },
    [],
  );

  const handleBulkPatchAssets = useCallback(
    async (assetIds: number[], patch: { rating?: number; flag?: AssetFlag }) => {
      if (assetIds.length === 0) return;
      const prevById = new Map<number, AssetSummary>();
      for (const item of assets) {
        if (assetIds.includes(item.id)) prevById.set(item.id, item);
      }
      applyAssetsPatchLocal(assetIds, patch);
      try {
        await Promise.all(assetIds.map((id) => apiClient.patchAsset(id, patch)));
      } catch (err) {
        if (prevById.size > 0) {
          setAssets((prev) => prev.map((item) => prevById.get(item.id) ?? item));
        }
        throw err;
      }
    },
    [assets, applyAssetsPatchLocal],
  );

  const mutateActiveAsset = useCallback(
    async (patch: { rating?: number; flag?: AssetFlag; user_caption?: string }) => {
      if (!activeAsset) return;
      const targetId = activeAsset.id;
      const prevSummary = activeAsset;

      const applyPatch = (list: AssetSummary[]) =>
        list.map((item) =>
          item.id === targetId
            ? {
                ...item,
                rating: patch.rating !== undefined ? patch.rating : item.rating,
                flag: patch.flag !== undefined ? patch.flag : item.flag,
              }
            : item,
        );

      setAssets(applyPatch);
      setLoupeSourceAssets((prev) => (prev ? applyPatch(prev) : prev));
      setAskGridOverride((prev) => (prev ? { ...prev, assets: applyPatch(prev.assets) } : prev));
      setLoupeDetail((prev) =>
        prev && prev.id === targetId
          ? {
              ...prev,
              rating: patch.rating !== undefined ? patch.rating : prev.rating,
              flag: patch.flag !== undefined ? patch.flag : prev.flag,
              user_caption:
                patch.user_caption !== undefined ? patch.user_caption : prev.user_caption,
            }
          : prev,
      );

      try {
        const updated = await apiClient.patchAsset(targetId, patch);
        setLoupeDetail((prev) => (prev && prev.id === targetId ? updated : prev));
      } catch {
        setAssets((prev) => prev.map((item) => (item.id === targetId ? prevSummary : item)));
      }
    },
    [activeAsset],
  );

  const openShareModal = useCallback((assetIds: number[], defaultTitle?: string) => {
    if (assetIds.length === 0) return;
    setShareModalState({ open: true, assetIds, defaultTitle });
  }, []);

  // Router Mode Resolution
  const routerMode: RouterMode = helpOpen
    ? 'help'
    : settingsOpen ||
        shareModalState.open ||
        cloudApprovalLaunch !== null ||
        bestShotReview !== null ||
        compareAssets !== null ||
        briefingOpen ||
        bulkXmpAssetIds !== null
      ? 'settings'
      : askOpen
        ? 'ask'
        : commandSearchOpen || similarTargetAsset !== null
          ? 'search'
          : loupeIndex !== null
            ? 'loupe'
            : 'grid';

  const canMutateWithHotkeys = activeView === 'timeline' || loupeIndex !== null;

  useVimRouter({
    mode: routerMode,
    pipelineOpen,
    onMoveLeft:
      loupeIndex !== null || activeView === 'timeline'
        ? () => {
            if (loupeIndex !== null) {
              setLoupeIndex((idx) => (idx !== null && idx > 0 ? idx - 1 : idx));
              if (!loupeSourceAssets) setSelectedIndex((idx) => Math.max(0, idx - 1));
            } else if (activeView === 'timeline') {
              setSelectedIndex((idx) => Math.max(0, idx - 1));
            }
          }
        : undefined,
    onMoveRight:
      loupeIndex !== null || activeView === 'timeline'
        ? () => {
            if (loupeIndex !== null) {
              setLoupeIndex((idx) =>
                idx !== null && idx < activeLoupeList.length - 1 ? idx + 1 : idx,
              );
              if (!loupeSourceAssets && displayedTimelineAssets.length > 0) {
                setSelectedIndex((idx) =>
                  Math.min(displayedTimelineAssets.length - 1, idx + 1),
                );
              }
            } else if (activeView === 'timeline' && displayedTimelineAssets.length > 0) {
              setSelectedIndex((idx) => Math.min(displayedTimelineAssets.length - 1, idx + 1));
            }
          }
        : undefined,
    onMoveUp:
      activeView === 'timeline'
        ? () => {
            setSelectedIndex((idx) => Math.max(0, idx - columns));
          }
        : undefined,
    onMoveDown:
      activeView === 'timeline'
        ? () => {
            if (displayedTimelineAssets.length > 0) {
              setSelectedIndex((idx) =>
                Math.min(displayedTimelineAssets.length - 1, idx + columns),
              );
            }
          }
        : undefined,
    onJumpTop:
      activeView === 'timeline'
        ? () => {
            setSelectedIndex(0);
            setJumpSignal((prev) => ({ type: 'top', seq: (prev?.seq ?? 0) + 1 }));
          }
        : undefined,
    onJumpBottom:
      activeView === 'timeline'
        ? () => {
            if (displayedTimelineAssets.length > 0) {
              setSelectedIndex(displayedTimelineAssets.length - 1);
              setJumpSignal((prev) => ({ type: 'bottom', seq: (prev?.seq ?? 0) + 1 }));
            }
          }
        : undefined,
    onOpenLoupe:
      activeView === 'timeline'
        ? () => {
            if (
              displayedTimelineAssets.length > 0 &&
              selectedIndex >= 0 &&
              selectedIndex < displayedTimelineAssets.length
            ) {
              setLoupeSourceAssets(askGridOverride ? askGridOverride.assets : null);
              setLoupeIndex(selectedIndex);
            }
          }
        : undefined,
    onRate: canMutateWithHotkeys
      ? (rating) => {
          void mutateActiveAsset({ rating });
        }
      : undefined,
    onFlag: canMutateWithHotkeys
      ? (flag) => {
          void mutateActiveAsset({ flag });
        }
      : undefined,
    onFocusSearch: () => {
      if (activeView === 'timeline' && searchInputRef.current) {
        searchInputRef.current.focus();
        searchInputRef.current.select();
      } else {
        setCommandSearchOpen(true);
      }
    },
    onToggleCommandSearch: () => {
      setCommandSearchOpen((prev) => !prev);
    },
    onToggleAsk: () => {
      setAskOpen((prev) => !prev);
    },
    onToggleBriefing: () => {
      setBriefingOpen((prev) => !prev);
    },
    onNavigateView: (view) => {
      setLoupeIndex(null);
      setLoupeSourceAssets(null);
      setActiveView(view);
    },
    onTogglePipeline: () => {
      setPipelineOpen((prev) => {
        const next = !prev;
        if (next) void refreshPipeline();
        return next;
      });
    },
    onToggleSettings: () => {
      setSettingsOpen((prev) => !prev);
    },
    onToggleHelp: () => {
      setHelpOpen((prev) => !prev);
    },
    onToggleInspector: () => {
      setInspectorOpen((prev) => !prev);
    },
    onToggleFaces: () => {
      setFacesOverlayOpen((prev) => !prev);
    },
    onToggleFacesZoom: () => {
      setFacesZoomToggleSeq((s) => s + 1);
    },
    onToggleEdit: () => {
      setEditModeOpen((prev) => !prev);
    },
    onToggleCompare: () => {
      setCompareMode((prev) => (prev === 'split' ? 'original' : 'split'));
    },
    onUndo: () => {
      if (activeView === 'people') {
        setPeopleUndoSignal((s) => s + 1);
      }
    },
    onTogglePlay: () => {
      setPlayToggleSeq((s) => s + 1);
    },
    onBurstPrev: () => {
      setBurstStepSignal((prev) => ({ dir: -1, seq: (prev?.seq ?? 0) + 1 }));
    },
    onBurstNext: () => {
      setBurstStepSignal((prev) => ({ dir: 1, seq: (prev?.seq ?? 0) + 1 }));
    },
    onBurstPickWinner: () => {
      setBurstPickSignal((s) => s + 1);
    },
    onEscape: () => {
      if (helpOpen) {
        setHelpOpen(false);
      } else if (shareModalState.open) {
        setShareModalState((prev) => ({ ...prev, open: false }));
      } else if (bulkXmpAssetIds !== null) {
        setBulkXmpAssetIds(null);
      } else if (similarTargetAsset !== null) {
        setSimilarTargetAsset(null);
      } else if (cloudApprovalLaunch !== null) {
        setCloudApprovalLaunch(null);
      } else if (bestShotReview !== null) {
        setBestShotReview(null);
      } else if (compareAssets !== null) {
        setCompareAssets(null);
      } else if (briefingOpen) {
        setBriefingOpen(false);
      } else if (askOpen) {
        setAskOpen(false);
      } else if (commandSearchOpen) {
        setCommandSearchOpen(false);
      } else if (settingsOpen) {
        setSettingsOpen(false);
      } else if (pipelineOpen) {
        setPipelineOpen(false);
      } else if (loupeIndex !== null) {
        setLoupeIndex(null);
        setLoupeSourceAssets(null);
        setLoupeInitialVariantId(null);
        setCompareMode('original');
      }
    },
  });

  const handleOpenSettings = (tab = 0) => {
    setSettingsInitialTab(tab);
    setSettingsOpen(true);
  };

  const handleApplyHybridSearch = (
    next: ActiveHybridSearch,
    preview?: SearchResponse | null,
  ) => {
    setAskGridOverride(null);
    setActiveView('timeline');
    setHybridSearch(next);
    if (preview && hasActiveHybridCriteria(next)) {
      setAssets(preview.items);
      setNextCursor(preview.next_cursor);
      setTotalCount(preview.total_count);
      setSearchMeta({ mode: preview.mode, queryMs: preview.query_ms });
    }
  };

  const handleLoupeAssetDeleted = useCallback(
    (result: DeleteAssetResponse, deletedFilename: string) => {
      const deletedSet = new Set(
        result.deleted_asset_ids.length > 0 ? result.deleted_asset_ids : [result.asset_id],
      );
      const currentList = loupeSourceAssets ?? displayedTimelineAssets;
      const nextLoupeList = currentList.filter((a) => !deletedSet.has(a.id));

      setAssets((prev) => {
        const next = prev.filter((a) => !deletedSet.has(a.id));
        if (next.length !== prev.length) {
          setTotalCount((c) => Math.max(0, c - (prev.length - next.length)));
        }
        return next;
      });
      setLoupeSourceAssets((prev) => (prev ? prev.filter((a) => !deletedSet.has(a.id)) : prev));
      setAskGridOverride((prev) =>
        prev
          ? { ...prev, assets: prev.assets.filter((a) => !deletedSet.has(a.id)) }
          : prev,
      );
      setLoupeInitialVariantId(null);
      setCompareMode('original');

      if (nextLoupeList.length === 0) {
        setLoupeIndex(null);
        setLoupeSourceAssets(null);
        setLoupeDetail(null);
      } else if (loupeIndex !== null) {
        const nextIdx = Math.min(loupeIndex, nextLoupeList.length - 1);
        setLoupeIndex(nextIdx);
        if (!loupeSourceAssets) {
          setSelectedIndex(nextIdx);
        }
      }

      setInboxRefreshSeq((s) => s + 1);
      setFoldersRefreshSeq((s) => s + 1);
      setPeopleRefreshSeq((s) => s + 1);
      setCollectionsRefreshSeq((s) => s + 1);
      void refreshBuckets(effectiveFilters.libraryId);
      void refreshLibraries();

      setNanoToast({
        id: Date.now(),
        tone: 'success',
        title:
          result.mode === 'permanent'
            ? `Permanently deleted ${deletedFilename}`
            : `Moved ${deletedFilename} to Trash`,
      });
    },
    [
      loupeSourceAssets,
      displayedTimelineAssets,
      loupeIndex,
      effectiveFilters.libraryId,
      refreshBuckets,
      refreshLibraries,
    ],
  );

  const openGeoTagModal = useCallback(
    (
      targetAssets: AssetSummary[],
      init?: { lat?: number | null; lon?: number | null; placeName?: string | null },
    ) => {
      if (targetAssets.length === 0) return;
      setGeoTagTarget({
        assets: targetAssets,
        initialLat: init?.lat ?? null,
        initialLon: init?.lon ?? null,
        initialPlaceName: init?.placeName ?? null,
      });
    },
    [],
  );

  const handleEnableOnlineMapTiles = useCallback(() => {
    setMapOnlineTiles(true);
    void apiClient.patchSettings({ map_online_tiles: 'true' }).catch(() => {});
  }, []);

  const handleAssetsGeoTagged = useCallback(
    (result: {
      tagged_count: number;
      exif_written_count: number;
      exif_queued_count?: number;
      display_path: string;
      results: Array<{ asset_id: number; status: string }>;
    }) => {
      const taggedIds = new Set(
        result.results.filter((r) => r.status === 'tagged').map((r) => r.asset_id),
      );
      if (taggedIds.size > 0) {
        const updateList = (list: AssetSummary[]) =>
          list.map((a) =>
            taggedIds.has(a.id) ? { ...a, location_short: result.display_path } : a,
          );
        setAssets(updateList);
        setLoupeSourceAssets((prev) => (prev ? updateList(prev) : prev));
        if (loupeDetail && taggedIds.has(loupeDetail.id)) {
          void apiClient.getAsset(loupeDetail.id).then(setLoupeDetail).catch(() => {});
        }
        setInboxRefreshSeq((s) => s + 1);
        setFoldersRefreshSeq((s) => s + 1);
      }
      const exifSuffix =
        (result.exif_queued_count ?? 0) > 0
          ? ' (saving EXIF in background…)'
          : result.exif_written_count > 0
            ? ' (EXIF written)'
            : '';
      setNanoToast({
        id: Date.now(),
        tone: 'success',
        title:
          `GPS tagged ${result.tagged_count} ${result.tagged_count === 1 ? 'photo' : 'photos'} → ${result.display_path}` +
          exifSuffix,
      });
    },
    [loupeDetail],
  );

  const openEditDateModal = useCallback((targetAssets: AssetSummary[]) => {
    if (targetAssets.length === 0) return;
    setEditDateTarget(targetAssets);
  }, []);

  const handleAssetsDateUpdated = useCallback(
    (result: {
      updated_count: number;
      exif_written_count: number;
      exif_queued_count?: number;
      captured_at: string;
      results: Array<{ asset_id: number; status: string }>;
    }) => {
      const updatedIds = new Set(
        result.results.filter((r) => r.status === 'updated').map((r) => r.asset_id),
      );
      if (updatedIds.size > 0) {
        const updateList = (list: AssetSummary[]) =>
          list.map((a) =>
            updatedIds.has(a.id) ? { ...a, captured_at: result.captured_at } : a,
          );
        setAssets(updateList);
        setLoupeSourceAssets((prev) => (prev ? updateList(prev) : prev));
        if (loupeDetail && updatedIds.has(loupeDetail.id)) {
          void apiClient.getAsset(loupeDetail.id).then(setLoupeDetail).catch(() => {});
        }
        setFoldersRefreshSeq((s) => s + 1);
        setInboxRefreshSeq((s) => s + 1);
        void refreshBuckets(effectiveFilters.libraryId);
      }
      const exifSuffix =
        (result.exif_queued_count ?? 0) > 0
          ? ' (saving EXIF in background…)'
          : result.exif_written_count > 0
            ? ' (EXIF written)'
            : '';
      setNanoToast({
        id: Date.now(),
        tone: 'success',
        title:
          `Updated date on ${result.updated_count} ${result.updated_count === 1 ? 'photo' : 'photos'} → ${result.captured_at.slice(0, 10)}` +
          exifSuffix,
      });
    },
    [loupeDetail, effectiveFilters.libraryId, refreshBuckets],
  );

  const handleOpenLoupeWithAssets = (list: AssetSummary[], index: number) => {
    setLoupeSourceAssets(list);
    setLoupeIndex(index);
  };

  const handleAddToCollection = async (collectionId: number, assetId: number) => {
    await apiClient.addCollectionItems(collectionId, [assetId]);
    await refreshManualCollections();
    setCollectionsRefreshSeq((s) => s + 1);
  };

  const handleBulkAddToCollection = async (collectionId: number, assetIds: number[]) => {
    if (assetIds.length === 0) return;
    await apiClient.addCollectionItems(collectionId, assetIds);
    await refreshManualCollections();
    setCollectionsRefreshSeq((s) => s + 1);
  };

  const handleBulkRetag = async (assetIds: number[]) => {
    if (assetIds.length === 0) return;
    await Promise.all(assetIds.map((id) => apiClient.retagAssetVlm(id)));
    await refreshPipeline();
  };

  const handleOpenAssetById = async (assetId: number) => {
    setPipelineOpen(false);
    const existingIdx = assets.findIndex((a) => a.id === assetId);
    if (existingIdx >= 0 && askGridOverride === null) {
      setLoupeSourceAssets(null);
      setSelectedIndex(existingIdx);
      setLoupeIndex(existingIdx);
      return;
    }
    try {
      const detail = await apiClient.getAsset(assetId);
      handleOpenLoupeWithAssets([detail], 0);
    } catch {
      // ignore missing/deleted asset
    }
  };

  const openAssetInBeforeAfterSplit = useCallback(
    async (assetId: number, variantId?: number | null) => {
      setPipelineOpen(false);
      setBestShotReview(null);
      setCompareAssets(null);
      setCloudApprovalLaunch(null);
      setLoupeInitialVariantId(variantId ?? null);
      setCompareMode('split');

      try {
        const freshDetail = await apiClient.getAsset(assetId);
        const existingIdx = assets.findIndex((a) => a.id === assetId);
        if (existingIdx >= 0 && askGridOverride === null) {
          setLoupeSourceAssets(null);
          setSelectedIndex(existingIdx);
          setLoupeIndex(existingIdx);
        } else {
          setLoupeSourceAssets([freshDetail]);
          setLoupeIndex(0);
        }
        setLoupeDetail(freshDetail);
      } catch {
        const existingIdx = assets.findIndex((a) => a.id === assetId);
        if (existingIdx >= 0 && askGridOverride === null) {
          setLoupeSourceAssets(null);
          setSelectedIndex(existingIdx);
          setLoupeIndex(existingIdx);
        }
      }
    },
    [assets, askGridOverride],
  );

  const handleNanoJobSucceeded = useCallback(
    (opts: {
      operationType: 'cloud_synthesize_best' | 'cloud_cleanup_nano';
      assetId: number | null;
      variantId: number | null;
      width?: number | null;
      height?: number | null;
    }) => {
      const baseTitle =
        opts.operationType === 'cloud_synthesize_best' ? 'Best Take Ready' : 'AI Cleanup Ready';
      const dims =
        opts.width && opts.height ? ` (${opts.width}×${opts.height})` : '';
      setNanoToast({
        id: Date.now(),
        tone: 'success',
        title: `${baseTitle}${dims}`,
        assetId: opts.assetId,
        variantId: opts.variantId,
      });
      setInboxRefreshSeq((s) => s + 1);
      void refreshPipeline();
      if (activeView === 'timeline') {
        void fetchFirstPage(effectiveFilters, hybridSearch, collapseBursts);
      }
      if (opts.assetId !== null) {
        void openAssetInBeforeAfterSplit(opts.assetId, opts.variantId);
      }
    },
    [
      activeView,
      collapseBursts,
      effectiveFilters,
      fetchFirstPage,
      hybridSearch,
      openAssetInBeforeAfterSplit,
      refreshPipeline,
    ],
  );

  const handleNanoJobSucceededRef = useRef(handleNanoJobSucceeded);
  handleNanoJobSucceededRef.current = handleNanoJobSucceeded;

  const hasPendingNanoJobs = pendingNanoJobs.length > 0;
  useEffect(() => {
    if (!hasPendingNanoJobs) return;
    let cancelled = false;
    const inFlight = nanoInFlightRef.current;

    const pollPendingNanoJobs = async () => {
      if (cancelled) return;
      const snapshot = [...pendingNanoJobsRef.current];
      const now = Date.now();

      for (const job of snapshot) {
        if (cancelled) return;
        if (now - job.startedAt >= NANO_POLL_TIMEOUT_MS) {
          setPendingNanoJobs((prev) => prev.filter((p) => p.approvalId !== job.approvalId));
          setNanoToast({
            id: Date.now(),
            tone: 'error',
            title: `${job.operationType === 'cloud_synthesize_best' ? 'Best Take' : 'AI Cleanup'} timed out`,
            detail: 'Still running in the background — check Activity Queue for status.',
          });
          continue;
        }
        if (inFlight.has(job.approvalId)) continue;
        inFlight.add(job.approvalId);
        try {
          const res = await apiClient.getCloudApprovalResult(job.approvalId);
          if (cancelled) return;
          if (res.status === 'succeeded') {
            setPendingNanoJobs((prev) => prev.filter((p) => p.approvalId !== job.approvalId));
            const imgResult = isCloudImageResult(res.result) ? res.result : null;
            const targetAssetId = imgResult?.asset_id ?? job.primaryAssetId;
            handleNanoJobSucceededRef.current({
              operationType: job.operationType,
              assetId: targetAssetId,
              variantId: imgResult?.variant_id ?? null,
              width: imgResult?.width ?? null,
              height: imgResult?.height ?? null,
            });
          } else if (res.status === 'failed') {
            setPendingNanoJobs((prev) => prev.filter((p) => p.approvalId !== job.approvalId));
            setNanoToast({
              id: Date.now(),
              tone: 'error',
              title: `${job.operationType === 'cloud_synthesize_best' ? 'Best Take' : 'AI Cleanup'} failed`,
              detail: res.error || 'Nano Banana 3 generation failed.',
            });
          }
        } catch {
          // ignore transient poll errors until timeout
        } finally {
          inFlight.delete(job.approvalId);
        }
      }
    };

    const timer = window.setInterval(() => {
      void pollPendingNanoJobs();
    }, NANO_POLL_INTERVAL_MS);

    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [hasPendingNanoJobs]);

  const handleViewAskAssetsInGrid = async (assetIds: number[], title: string) => {
    setAskOpen(false);
    setLoupeIndex(null);
    setLoupeSourceAssets(null);
    if (assetIds.length === 0) return;

    const byId = new Map<number, AssetSummary>();
    for (const item of assets) {
      byId.set(item.id, item);
    }
    const missing = assetIds.filter((id) => !byId.has(id));
    if (missing.length > 0) {
      const results = await Promise.allSettled(missing.map((id) => apiClient.getAsset(id)));
      for (const r of results) {
        if (r.status === 'fulfilled') {
          byId.set(r.value.id, r.value);
        }
      }
    }
    const ordered = assetIds
      .map((id) => byId.get(id))
      .filter((item): item is AssetSummary => item !== undefined);
    if (ordered.length > 0) {
      setAskGridOverride({ title, assets: ordered });
      setSelectedIndex(0);
      setActiveView('timeline');
    }
  };

  const effectiveReasoningProvider: CloudProvider = cloudProviderReasoning || cloudProvider;

  const bulkXmpAllowInPlace = useMemo(() => {
    if (!bulkXmpAssetIds || bulkXmpAssetIds.length === 0) return false;
    const libAllow = new Map(libraries.map((l) => [l.id, Boolean(l.allow_in_place_xmp)]));
    const assetById = new Map(assets.map((a) => [a.id, a]));
    let matchedAny = false;
    for (const id of bulkXmpAssetIds) {
      const a = assetById.get(id);
      if (a) {
        matchedAny = true;
        if (!libAllow.get(a.library_id)) return false;
      }
    }
    return matchedAny
      ? true
      : libraries.length > 0 && libraries.every((l) => Boolean(l.allow_in_place_xmp));
  }, [bulkXmpAssetIds, libraries, assets]);

  const pipelineActiveCount =
    (pipelineStatus?.counts.running ?? 0) + (pipelineStatus?.counts.queued ?? 0);

  const inboxCount = useMemo(
    () =>
      libraries
        .filter((lib) => lib.role === 'inbox' || Boolean(lib.is_inbox))
        .reduce((sum, lib) => sum + (lib.asset_count ?? 0), 0),
    [libraries],
  );

  const availableYears = useMemo(() => {
    const years = new Set<number>();
    for (const b of buckets) {
      if (Number.isFinite(b.year)) years.add(b.year);
    }
    return Array.from(years).sort((a, b) => b - a);
  }, [buckets]);

  if (authGateActive && authStatus) {
    return (
      <AuthGate
        status={authStatus}
        onAuthenticated={() => {
          setAuthGateActive(false);
          setAuthRefreshSeq((s) => s + 1);
        }}
      />
    );
  }

  return (
    <div className="h-full w-full flex relative overflow-hidden">
      <input
        ref={mobileUploadInputRef}
        type="file"
        accept="image/*,video/*"
        multiple
        className="hidden"
        onChange={(e) => {
          void handleMobileUploadFiles(e.target.files);
          e.target.value = '';
        }}
      />
      {bootstrapError && (
        <div className="fixed bottom-3 left-16 z-50 px-3 py-2 text-xs border border-[var(--mm-danger)]/50 bg-[var(--mm-bg-elevated)] text-[var(--mm-danger)] mm-radius shadow-lg">
          Cannot reach Mirrormere server ({bootstrapError})
        </div>
      )}

      {/* Compact Left Navigation Rail */}
      <LeftNavRail
        activeView={activeView}
        onSelectView={(v) => {
          setLoupeIndex(null);
          setLoupeSourceAssets(null);
          setActiveView(v);
        }}
        onOpenCommandSearch={() => setCommandSearchOpen(true)}
        onOpenAsk={() => setAskOpen(true)}
        onOpenPipeline={() => {
          setPipelineOpen(true);
          void refreshPipeline();
        }}
        onOpenHelp={() => setHelpOpen(true)}
        onOpenSettings={() => handleOpenSettings(0)}
        pipelineActiveCount={pipelineActiveCount}
        inboxCount={inboxCount}
        isRemote={isRemoteMode}
        readOnly={readOnlyMode}
        onLogout={() => void handleLogout()}
        onTriggerMobileUpload={() => mobileUploadInputRef.current?.click()}
      />

      {/* Primary Content Area */}
      <main className="flex-1 min-w-0 h-full overflow-hidden pb-14 md:pb-0 flex flex-col">
        {readOnlyMode && (
          <div
            data-testid="read-only-standby-banner"
            className="shrink-0 px-3 py-1.5 border-b border-amber-400/35 bg-amber-500/12 flex items-center justify-between gap-2 text-xs text-amber-200"
          >
            <div className="flex items-center gap-2 min-w-0">
              <Lock className="w-3.5 h-3.5 text-amber-300 shrink-0" />
              <span className="truncate">
                Home PC offline — browsing cached OCI standby library (read-only)
              </span>
            </div>
          </div>
        )}
        {activeView === 'timeline' && askGridOverride && (
          <div
            data-testid="ask-cited-grid-banner"
            className="shrink-0 px-3 py-1.5 border-b border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/12 flex items-center justify-between gap-2 text-xs"
          >
            <div className="flex items-center gap-2 min-w-0">
              <Sparkles className="w-3.5 h-3.5 text-[var(--mm-accent)] shrink-0" />
              <span className="truncate">
                Showing <strong>{askGridOverride.assets.length}</strong> cited photo
                {askGridOverride.assets.length === 1 ? '' : 's'} from Ask Mirrormere:{' '}
                <span className="text-[var(--mm-fg-muted)]">&ldquo;{askGridOverride.title}&rdquo;</span>
              </span>
            </div>
            <button
              type="button"
              data-testid="ask-cited-grid-clear"
              onClick={() => setAskGridOverride(null)}
              className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] font-medium border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] hover:border-[var(--mm-accent)] mm-radius shrink-0"
            >
              <X className="w-3 h-3" />
              <span>Return to Timeline</span>
            </button>
          </div>
        )}

        {activeView === 'timeline' && (
          <div className="flex-1 min-h-0">
            <TimelineView
              assets={displayedTimelineAssets}
              totalCount={displayedTimelineTotal}
              loading={askGridOverride ? false : bootstrapping || loadingAssets}
              loadingMore={askGridOverride ? false : loadingMore}
              hasMore={askGridOverride ? false : Boolean(nextCursor)}
              selectedIndex={selectedIndex}
              columns={columns}
              onColumnsChange={setColumns}
              onSelectIndex={setSelectedIndex}
              onOpenAsset={(idx) => {
                setSelectedIndex(idx);
                setLoupeSourceAssets(askGridOverride ? askGridOverride.assets : null);
                setLoupeIndex(idx);
              }}
              onLoadMore={handleLoadMore}
              filters={filters}
              onFiltersChange={(next) => {
                setAskGridOverride(null);
                setFilters(next);
              }}
              buckets={buckets}
              libraries={libraries}
              offlineMode={offlineMode}
              pipelineStatus={pipelineStatus}
              searchInputRef={searchInputRef}
              onOpenSettings={handleOpenSettings}
              onOpenPipeline={() => {
                setPipelineOpen(true);
                void refreshPipeline();
              }}
              onOpenHelp={() => setHelpOpen(true)}
              jumpSignal={jumpSignal}
              collapseBursts={collapseBursts}
              onToggleCollapseBursts={() => setCollapseBursts((prev) => !prev)}
              activeSearch={hybridSearch}
              searchMeta={searchMeta}
              onOpenCommandSearch={() => setCommandSearchOpen(true)}
              onOpenAsk={() => setAskOpen(true)}
              onOpenBriefing={() => setBriefingOpen(true)}
              onClearHybridSearch={() => {
                setAskGridOverride(null);
                setHybridSearch(EMPTY_HYBRID_SEARCH);
                setSearchMeta(null);
              }}
              onUpdateHybridSearch={(next) => {
                setAskGridOverride(null);
                setHybridSearch(next);
                if (!hasActiveHybridCriteria(next)) {
                  setSearchMeta(null);
                }
              }}
              peopleList={peopleList}
              manualCollections={manualCollections}
              onAddSelectedToCollection={handleAddToCollection}
              onBulkAddToCollection={handleBulkAddToCollection}
              onBulkPatchAssets={handleBulkPatchAssets}
              onAssetsPatched={applyAssetsPatchLocal}
              onBulkExportXmp={(ids) => setBulkXmpAssetIds(ids)}
              onBulkRetag={handleBulkRetag}
              onShareAssets={openShareModal}
              onSetLocation={(chosen) => openGeoTagModal(chosen)}
              onEditDate={openEditDateModal}
              onOpenCloudApproval={(launch) => setCloudApprovalLaunch(launch)}
              onCompareAssets={(selected) => setCompareAssets(selected)}
              onFindSimilar={(asset) => setSimilarTargetAsset(asset)}
              initialScrollTop={timelineScrollTopRef.current}
              onScrollTopChange={(scrollTop) => {
                timelineScrollTopRef.current = scrollTop;
              }}
            />
          </div>
        )}

        {activeView === 'folders' && (
          <FoldersView
            onOpenLoupeWithAssets={handleOpenLoupeWithAssets}
            onOpenSettings={handleOpenSettings}
            initialLibraryId={initialFolderTarget?.libraryId ?? null}
            initialFolderPath={initialFolderTarget?.folderPath ?? null}
            onConsumedInitialFolder={() => setInitialFolderTarget(null)}
            manualCollections={manualCollections}
            onBulkExportXmp={(ids) => setBulkXmpAssetIds(ids)}
            onBulkRetag={handleBulkRetag}
            onShareAssets={openShareModal}
            onSetLocation={(chosen) => openGeoTagModal(chosen)}
            onEditDate={openEditDateModal}
            onOpenCloudApproval={(launch) => setCloudApprovalLaunch(launch)}
            onCompareAssets={(selected) => setCompareAssets(selected)}
            refreshSignal={foldersRefreshSeq}
          />
        )}

        {activeView === 'inbox' && (
          <InboxView
            refreshSignal={inboxRefreshSeq}
            onOpenAsset={(asset, list) => {
              const targetList = list.length > 0 ? list : [asset];
              const idx = Math.max(
                0,
                targetList.findIndex((a) => a.id === asset.id),
              );
              handleOpenLoupeWithAssets(targetList, idx);
            }}
            onShareAssets={openShareModal}
            onSetLocation={(chosen) => openGeoTagModal(chosen)}
            onOpenCloudApproval={(launch) => setCloudApprovalLaunch(launch)}
            onLibraryChanged={() => {
              void refreshLibraries();
              void fetchFirstPage(effectiveFilters, hybridSearch, collapseBursts);
              void refreshBuckets(effectiveFilters.libraryId);
            }}
          />
        )}

        {activeView === 'shared_links' && (
          <SharedLinksView onBack={() => setActiveView('timeline')} />
        )}

        {activeView === 'people' && (
          <PeopleView
            initialPersonId={focusedPersonId}
            undoSignal={peopleUndoSignal}
            refreshSignal={peopleRefreshSeq}
            onConsumedInitialPerson={() => setFocusedPersonId(null)}
            onClearInitialPerson={() => setFocusedPersonId(null)}
            onOpenLoupeWithAssets={handleOpenLoupeWithAssets}
            onPeopleChanged={setPeopleList}
            manualCollections={manualCollections}
            onBulkExportXmp={(ids) => setBulkXmpAssetIds(ids)}
            onBulkRetag={handleBulkRetag}
            onShareAssets={openShareModal}
            onSetLocation={(chosen) => openGeoTagModal(chosen)}
            onEditDate={openEditDateModal}
            onOpenCloudApproval={(launch) => setCloudApprovalLaunch(launch)}
            onCompareAssets={(selected) => setCompareAssets(selected)}
          />
        )}

        {activeView === 'collections' && (
          <CollectionsView
            onOpenLoupeWithAssets={handleOpenLoupeWithAssets}
            refreshSignal={collectionsRefreshSeq}
            onShareAssets={openShareModal}
          />
        )}

        {activeView === 'trips' && (
          <TripsView
            onOpenLoupeWithAssets={handleOpenLoupeWithAssets}
            onShareAssets={openShareModal}
          />
        )}

        {activeView === 'map' && (
          <MapView
            libraries={libraries}
            offlineMode={offlineMode}
            mapOnlineTiles={mapOnlineTiles}
            onEnableOnlineTiles={handleEnableOnlineMapTiles}
            initialFocus={initialMapFocus}
            onConsumedInitialFocus={() => setInitialMapFocus(null)}
            onFilterByBbox={(bbox) => {
              setAskGridOverride(null);
              setHybridSearch({ ...EMPTY_HYBRID_SEARCH, bbox });
              setActiveView('timeline');
            }}
            onOpenLoupeWithAssets={handleOpenLoupeWithAssets}
            onSavedSmartCollection={() => setCollectionsRefreshSeq((s) => s + 1)}
            onAssetsGeoTagged={handleAssetsGeoTagged}
          />
        )}

        {activeView === 'books' && (
          <PhotoBookView
            cloudProvider={effectiveReasoningProvider}
            initialBookId={initialBookId}
            onConsumedInitialBook={() => setInitialBookId(null)}
            onOpenCloudApproval={(launch) => setCloudApprovalLaunch(launch)}
          />
        )}

        {activeView === 'on_this_day' && (
          <OnThisDayView onOpenLoupeWithAssets={handleOpenLoupeWithAssets} />
        )}

        {activeView === 'duplicates' && (
          <DuplicatesView
            onOpenLoupeWithAssets={handleOpenLoupeWithAssets}
            onOpenCloudApproval={(launch) => setCloudApprovalLaunch(launch)}
          />
        )}
      </main>

      {/* Fullscreen Loupe Overlay */}
      {activeLoupeSummary && loupeIndex !== null && (
        <LoupeView
          summary={activeLoupeSummary}
          detail={loupeDetail}
          loadingDetail={loadingDetail}
          index={loupeIndex}
          totalCount={loupeSourceAssets ? activeLoupeList.length : displayedTimelineTotal}
          hasPrev={loupeIndex > 0}
          hasNext={loupeIndex < activeLoupeList.length - 1}
          inspectorOpen={inspectorOpen}
          playToggleSeq={playToggleSeq}
          onClose={() => {
            setLoupeIndex(null);
            setLoupeSourceAssets(null);
            setLoupeInitialVariantId(null);
            setCompareMode('original');
          }}
          onPrev={() => {
            if (loupeIndex > 0) {
              setLoupeInitialVariantId(null);
              setLoupeIndex(loupeIndex - 1);
              if (!loupeSourceAssets) setSelectedIndex(loupeIndex - 1);
            }
          }}
          onNext={() => {
            if (loupeIndex < activeLoupeList.length - 1) {
              setLoupeInitialVariantId(null);
              setLoupeIndex(loupeIndex + 1);
              if (!loupeSourceAssets) setSelectedIndex(loupeIndex + 1);
            }
          }}
          onToggleInspector={() => setInspectorOpen((prev) => !prev)}
          onRate={(rating) => void mutateActiveAsset({ rating })}
          onFlag={(flag) => void mutateActiveAsset({ flag })}
          onSaveCaption={(caption) => mutateActiveAsset({ user_caption: caption })}
          onRetagVlm={async (assetId) => {
            await apiClient.retagAssetVlm(assetId);
            void refreshPipeline();
          }}
          burstStepSignal={burstStepSignal}
          burstPickSignal={burstPickSignal}
          manualCollections={manualCollections}
          onAddToCollection={handleAddToCollection}
          facesOverlayOpen={facesOverlayOpen}
          onToggleFacesOverlay={() => setFacesOverlayOpen((prev) => !prev)}
          peopleList={peopleList}
          onViewPerson={(personId) => {
            setLoupeIndex(null);
            setLoupeSourceAssets(null);
            setFocusedPersonId(personId);
            setActiveView('people');
          }}
          onOpenPerson={(personId) => {
            setLoupeIndex(null);
            setLoupeSourceAssets(null);
            setFocusedPersonId(personId);
            setActiveView('people');
          }}
          onFilterTimeline={(patch) => {
            setLoupeIndex(null);
            setLoupeSourceAssets(null);
            setAskGridOverride(null);
            setHybridSearch({
              ...EMPTY_HYBRID_SEARCH,
              tag: patch.tag ?? null,
              camera: patch.camera ?? null,
              lens: patch.lens ?? null,
              country: patch.country ?? null,
              city: patch.city ?? null,
              year_min: patch.year ?? null,
              year_max: patch.year ?? null,
            });
            setActiveView('timeline');
          }}
          onOpenInFolders={(libraryId, folderPath) => {
            setLoupeIndex(null);
            setLoupeSourceAssets(null);
            setInitialFolderTarget({ libraryId, folderPath });
            setActiveView('folders');
          }}
          onOpenOnMap={(lat, lon, assetId) => {
            setLoupeIndex(null);
            setLoupeSourceAssets(null);
            setInitialMapFocus({ lat, lon, assetId });
            setActiveView('map');
          }}
          onFacesChanged={() => {
            void refreshPeopleList();
          }}
          editModeOpen={editModeOpen}
          onToggleEditMode={() => setEditModeOpen((prev) => !prev)}
          compareMode={compareMode}
          onSetCompareMode={setCompareMode}
          initialVariantId={loupeInitialVariantId}
          managedNanoPolling={true}
          allowInPlaceXmp={Boolean(
            libraries.find((l) => l.id === activeLoupeSummary.library_id)?.allow_in_place_xmp,
          )}
          cloudProvider={effectiveReasoningProvider}
          lastCloudApproval={lastCloudApproval}
          onOpenCloudApproval={(launch) => setCloudApprovalLaunch(launch)}
          facesZoomToggleSeq={facesZoomToggleSeq}
          onFindSimilar={(asset) => setSimilarTargetAsset(asset)}
          onOpenLoupeWithAssets={handleOpenLoupeWithAssets}
          onShareAssets={openShareModal}
          onAssetDeleted={handleLoupeAssetDeleted}
          offlineMode={offlineMode}
          mapOnlineTiles={mapOnlineTiles}
          onSetLocation={openGeoTagModal}
          onEditDate={openEditDateModal}
          onBurstUpdated={() => {
            if (collapseBursts) {
              void fetchFirstPage(effectiveFilters, hybridSearch, collapseBursts);
            }
          }}
        />
      )}

      {/* Hybrid Search Command Bar (Ctrl+K) */}
      <SearchCommandBar
        open={commandSearchOpen}
        initialSearch={hybridSearch}
        libraryId={filters.libraryId}
        onClose={() => setCommandSearchOpen(false)}
        onApplySearch={handleApplyHybridSearch}
        onSavedSmartCollection={() => {
          setCollectionsRefreshSeq((s) => s + 1);
        }}
        onOpenAsk={(prompt) => {
          if (prompt) setAskInitialPrompt(prompt);
          setAskOpen(true);
        }}
      />

      {/* Ask Mirrormere Conversational Drawer (a) */}
      <AskDrawer
        open={askOpen}
        cloudProvider={effectiveReasoningProvider}
        onClose={() => setAskOpen(false)}
        onOpenAsset={(list, idx) => {
          setAskOpen(false);
          handleOpenLoupeWithAssets(list, idx);
        }}
        onViewAssetsInGrid={(assetIds, title) => {
          void handleViewAskAssetsInGrid(assetIds, title);
        }}
        onOpenCloudApproval={(launch) => setCloudApprovalLaunch(launch)}
        onSavedSmartCollection={() => {
          setCollectionsRefreshSeq((s) => s + 1);
        }}
        onCreatedBook={(bookId) => {
          setAskOpen(false);
          if (bookId != null) setInitialBookId(bookId);
          setActiveView('books');
        }}
        initialPrompt={askInitialPrompt}
        onConsumeInitialPrompt={() => setAskInitialPrompt(null)}
      />

      <PipelineDrawer
        open={pipelineOpen}
        status={pipelineStatus}
        onClose={() => setPipelineOpen(false)}
        onRefresh={refreshPipeline}
        onPauseLane={async (lane) => {
          await apiClient.pauseLane(lane);
          await refreshPipeline();
        }}
        onResumeLane={async (lane) => {
          await apiClient.resumeLane(lane);
          await refreshPipeline();
        }}
        onPauseAll={async () => {
          await apiClient.pauseAllLanes();
          await refreshPipeline();
        }}
        onResumeAll={async () => {
          await apiClient.resumeAllLanes();
          await refreshPipeline();
        }}
        onAccelerateCloudTagging={() => {
          setCloudApprovalLaunch({
            operationType: 'cloud_vlm_tag',
            assets: [],
            batchLimit: 500,
            syncExecute: false,
          });
        }}
        onOpenCloudAccelerate={() => {
          setCloudApprovalLaunch({
            operationType: 'cloud_vlm_tag',
            assets: [],
            batchLimit: 500,
            syncExecute: false,
          });
        }}
        onClearExpiredCloudJobs={async () => {
          await apiClient.clearExpiredCloudJobs();
          await refreshPipeline();
        }}
        onOpenAssetById={(assetId) => {
          void handleOpenAssetById(assetId);
        }}
        onOpenThermalSettings={() => {
          setPipelineOpen(false);
          setSettingsInitialTab(4);
          setSettingsOpen(true);
        }}
      />

      <SettingsView
        open={settingsOpen}
        initialTab={settingsInitialTab}
        libraries={libraries}
        onClose={() => setSettingsOpen(false)}
        onLibrariesChanged={async () => {
          await refreshLibraries();
          await fetchFirstPage(effectiveFilters, hybridSearch, collapseBursts);
          await refreshBuckets(effectiveFilters.libraryId);
        }}
        onSettingsChanged={(updated) => {
          if (updated.offline_mode !== undefined) {
            setOfflineMode(updated.offline_mode === 'true' || updated.offline_mode === '1');
          }
          if (updated.map_online_tiles !== undefined) {
            setMapOnlineTiles(
              updated.map_online_tiles === 'true' || updated.map_online_tiles === '1',
            );
          }
          if (updated.likeness_refs_default !== undefined) {
            setLikenessRefsDefault(
              updated.likeness_refs_default === 'true' || updated.likeness_refs_default === '1',
            );
          }
          if (updated.cloud_provider !== undefined) {
            setCloudProvider(
              updated.cloud_provider === 'openai_compat' ? 'openai_compat' : 'gemini',
            );
          }
          if (updated.cloud_provider_tagging !== undefined) {
            const v = updated.cloud_provider_tagging.trim();
            setCloudProviderTagging(v === 'openai_compat' || v === 'gemini' ? v : '');
          }
          if (updated.cloud_provider_reasoning !== undefined) {
            const v = updated.cloud_provider_reasoning.trim();
            setCloudProviderReasoning(v === 'openai_compat' || v === 'gemini' ? v : '');
          }
          if (updated.cloud_model_reasoning !== undefined) {
            setCloudReasoningModel(updated.cloud_model_reasoning || 'gemini-4-neon');
          }
          if (updated.cloud_tag_model !== undefined) {
            setCloudTagModel(updated.cloud_tag_model || 'gemini-3.8-flash');
          }
          if (updated.openai_compat_model !== undefined) {
            setOpenAiCompatModel(updated.openai_compat_model);
          }
          if (updated.openai_compat_reasoning_model !== undefined) {
            setOpenAiCompatReasoningModel(updated.openai_compat_reasoning_model);
          }
          void refreshPipeline();
        }}
        onSecretsChanged={(secrets) => {
          setGeminiConfigured(Boolean(secrets.gemini_api_key?.configured));
          setOpenAiCompatConfigured(Boolean(secrets.openai_compat_api_key?.configured));
        }}
      />

      <ShortcutOverlay open={helpOpen} onClose={() => setHelpOpen(false)} />

      <DarkroomBriefingPanel
        open={briefingOpen}
        onClose={() => setBriefingOpen(false)}
        onOpenLoupeWithAssets={handleOpenLoupeWithAssets}
        onOpenCloudApproval={(launch) => setCloudApprovalLaunch(launch)}
        onNavigateView={(view) => {
          setLoupeIndex(null);
          setLoupeSourceAssets(null);
          setActiveView(view);
        }}
      />

      <CloudApprovalModal
        launch={cloudApprovalLaunch}
        defaultAttachLikenessRefs={likenessRefsDefault}
        defaultCloudProvider={cloudProvider}
        defaultTagProvider={cloudProviderTagging || cloudProvider}
        defaultReasoningProvider={cloudProviderReasoning || cloudProvider}
        geminiConfigured={geminiConfigured}
        openAiCompatConfigured={openAiCompatConfigured}
        defaultReasoningModel={cloudReasoningModel}
        defaultTagModel={cloudTagModel}
        openAiCompatModel={openAiCompatModel}
        openAiCompatReasoningModel={openAiCompatReasoningModel}
        availableYears={availableYears}
        onClose={() => setCloudApprovalLaunch(null)}
        onApproved={(approved) => {
          const currentLaunch = cloudApprovalLaunch;
          setLastCloudApproval(approved);
          void refreshPipeline();
          if (approved.operation_type === 'cloud_burst_score') {
            setCloudApprovalLaunch(null);
            if (currentLaunch && !currentLaunch.bestShotContext?.handlesBestShotReview) {
              setBestShotReview({
                approvalId: approved.approval_id,
                assets: currentLaunch.assets,
                burstGroupId: currentLaunch.burstGroupId ?? null,
                sourceContext: currentLaunch.bestShotContext?.source,
                onStageOthersForTrash: currentLaunch.bestShotContext?.onStageOthersForTrash,
                onAssetsPatched: currentLaunch.bestShotContext?.onAssetsPatched,
              });
            }
            return;
          }
          if (
            approved.operation_type === 'cloud_synthesize_best' ||
            approved.operation_type === 'cloud_cleanup_nano'
          ) {
            const primaryAssetId =
              approved.base_asset_id ??
              currentLaunch?.baseAssetId ??
              approved.asset_ids[0] ??
              null;
            const resTag =
              approved.output_resolution ?? currentLaunch?.initialOutputResolution ?? '4K';
            const opLabel =
              approved.operation_type === 'cloud_synthesize_best' ? 'Best Take' : 'AI Cleanup';

            setCloudApprovalLaunch(null);
            if (approved.variant_id != null) {
              handleNanoJobSucceeded({
                operationType: approved.operation_type,
                assetId: primaryAssetId,
                variantId: approved.variant_id,
                width: approved.variant_width ?? null,
                height: approved.variant_height ?? null,
              });
            } else if (approved.status.toLowerCase() !== 'failed') {
              setBestShotReview(null);
              setCompareAssets(null);
              setPendingNanoJobs((prev) => [
                ...prev.filter((j) => j.approvalId !== approved.approval_id),
                {
                  approvalId: approved.approval_id,
                  operationType: approved.operation_type as
                    | 'cloud_synthesize_best'
                    | 'cloud_cleanup_nano',
                  primaryAssetId,
                  label: `${opLabel} (${resTag})`,
                  startedAt: Date.now(),
                },
              ]);
            }
          }
        }}
      />

      <BestShotReviewModal
        open={bestShotReview !== null}
        approvalId={bestShotReview?.approvalId ?? null}
        assets={bestShotReview?.assets ?? []}
        burstGroupId={bestShotReview?.burstGroupId ?? null}
        sourceContext={bestShotReview?.sourceContext}
        onClose={() => setBestShotReview(null)}
        onOpenWinnerInLoupe={(winner, allShots) => {
          const ordered = allShots.length > 0 ? allShots : [winner];
          const winnerIdx = Math.max(
            0,
            ordered.findIndex((a) => a.id === winner.id),
          );
          handleOpenLoupeWithAssets(ordered, winnerIdx);
        }}
        onAssetsPatched={(ids, patch) => {
          applyAssetsPatchLocal(ids, patch);
          bestShotReview?.onAssetsPatched?.(ids, patch);
        }}
        onStageOthersForTrash={(otherIds, winnerId) => {
          bestShotReview?.onStageOthersForTrash?.(otherIds, winnerId);
        }}
        onSynthesizeBest={(winner, allShots, bgId) => {
          const ordered = [
            winner,
            ...allShots.filter((s) => s.id !== winner.id),
          ].slice(0, 6);
          setCloudApprovalLaunch({
            operationType: 'cloud_synthesize_best',
            assets: ordered,
            baseAssetId: winner.id,
            burstGroupId: bgId ?? undefined,
            syncExecute: false,
          });
        }}
      />

      <CompareSelectedModal
        isOpen={compareAssets !== null && compareAssets.length > 0}
        assets={compareAssets ?? []}
        mode="library"
        onClose={() => setCompareAssets(null)}
        onOpenAsset={(asset, list) => {
          const ordered = list.length > 0 ? list : [asset];
          const idx = Math.max(
            0,
            ordered.findIndex((a) => a.id === asset.id),
          );
          setCompareAssets(null);
          handleOpenLoupeWithAssets(ordered, idx);
        }}
        onPickWinner={async (winnerId, otherIds, rejectOrTrashOthers) => {
          await Promise.all([
            apiClient.patchAsset(winnerId, { flag: 'pick' }),
            ...(rejectOrTrashOthers
              ? otherIds.map((id) => apiClient.patchAsset(id, { flag: 'reject' }))
              : []),
          ]);
          applyAssetsPatchLocal([winnerId], { flag: 'pick' });
          if (rejectOrTrashOthers && otherIds.length > 0) {
            applyAssetsPatchLocal(otherIds, { flag: 'reject' });
          }
          const rejectSet = new Set(rejectOrTrashOthers ? otherIds : []);
          setCompareAssets((prev) =>
            prev
              ? prev.map((a) =>
                  a.id === winnerId
                    ? { ...a, flag: 'pick' }
                    : rejectSet.has(a.id)
                      ? { ...a, flag: 'reject' }
                      : a,
                )
              : prev,
          );
        }}
        onRejectAsset={async (assetId) => {
          await apiClient.patchAsset(assetId, { flag: 'reject' });
          applyAssetsPatchLocal([assetId], { flag: 'reject' });
          setCompareAssets((prev) =>
            prev ? prev.map((a) => (a.id === assetId ? { ...a, flag: 'reject' } : a)) : prev,
          );
        }}
        onAskAiPickBest={(assetIds) => {
          const idSet = new Set(assetIds);
          const selected = (compareAssets ?? []).filter((a) => idSet.has(a.id));
          if (selected.length < 2) return;
          setCloudApprovalLaunch({
            operationType: 'cloud_burst_score',
            assets: selected,
            bestShotContext: {
              source: activeView === 'folders' ? 'folders' : 'timeline',
              onAssetsPatched: applyAssetsPatchLocal,
            },
          });
        }}
        onSynthesizeBestTake={(assetIds) => {
          const idSet = new Set(assetIds);
          const selected = (compareAssets ?? []).filter((a) => idSet.has(a.id));
          if (selected.length < 2) return;
          setCloudApprovalLaunch({
            operationType: 'cloud_synthesize_best',
            assets: selected.slice(0, 6),
            baseAssetId: selected[0]?.id,
            syncExecute: false,
          });
        }}
      />

      <SimilarPhotosModal
        open={similarTargetAsset !== null}
        sourceAsset={similarTargetAsset}
        onClose={() => setSimilarTargetAsset(null)}
        onOpenAsset={(list, idx) => {
          handleOpenLoupeWithAssets(list, idx);
        }}
      />

      <XmpExportModal
        open={bulkXmpAssetIds !== null}
        assetIds={bulkXmpAssetIds ?? []}
        allowInPlaceXmp={bulkXmpAllowInPlace}
        onClose={() => setBulkXmpAssetIds(null)}
      />

      <ShareModal
        isOpen={shareModalState.open}
        assetIds={shareModalState.assetIds}
        defaultTitle={shareModalState.defaultTitle}
        onClose={() => setShareModalState((prev) => ({ ...prev, open: false }))}
        onOpenSharedLinks={() => {
          setShareModalState((prev) => ({ ...prev, open: false }));
          setLoupeIndex(null);
          setLoupeSourceAssets(null);
          setActiveView('shared_links');
        }}
      />

      {geoTagTarget && (
        <GeoTagModal
          open={true}
          assets={geoTagTarget.assets}
          initialLat={geoTagTarget.initialLat}
          initialLon={geoTagTarget.initialLon}
          initialPlaceName={geoTagTarget.initialPlaceName}
          offlineMode={offlineMode}
          mapOnlineTiles={mapOnlineTiles}
          onEnableOnlineTiles={handleEnableOnlineMapTiles}
          onClose={() => setGeoTagTarget(null)}
          onTagged={handleAssetsGeoTagged}
          onCleared={(clearedIds) => {
            const idSet = new Set(clearedIds);
            setAssets((prev) =>
              prev.map((a) => (idSet.has(a.id) ? { ...a, location_short: null } : a)),
            );
            if (loupeDetail && idSet.has(loupeDetail.id)) {
              void apiClient.getAsset(loupeDetail.id).then(setLoupeDetail).catch(() => {});
            }
            setNanoToast({
              id: Date.now(),
              tone: 'success',
              title: `Cleared GPS from ${clearedIds.length} ${clearedIds.length === 1 ? 'photo' : 'photos'}`,
            });
          }}
        />
      )}

      {editDateTarget && (
        <EditDateModal
          open={true}
          assets={editDateTarget}
          onClose={() => setEditDateTarget(null)}
          onUpdated={handleAssetsDateUpdated}
        />
      )}

      {/* Global Background EXIF & Nano Banana Live Progress Pills */}
      {(pendingNanoJobs.length > 0 || nanoToast !== null || exifQueuePill !== null) && (
        <div className="fixed bottom-4 right-4 z-50 flex flex-col items-end gap-2 pointer-events-none max-w-sm">
          {exifQueuePill && (
            <div
              role="status"
              data-testid="exif-queue-pill"
              className={`pointer-events-auto flex items-center gap-2 px-3 py-2 text-xs border shadow-xl mm-radius ${
                exifQueuePill.active
                  ? 'border-[var(--mm-accent)]/60 bg-[var(--mm-bg-elevated)]/96 text-[var(--mm-fg)]'
                  : exifQueuePill.failed > 0
                    ? 'border-[var(--mm-danger)]/60 bg-[var(--mm-bg-elevated)]/96 text-[var(--mm-danger)]'
                    : 'border-[var(--mm-success)]/60 bg-[var(--mm-bg-elevated)]/96 text-[var(--mm-success)]'
              }`}
            >
              {exifQueuePill.active ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin text-[var(--mm-accent)] shrink-0" />
              ) : exifQueuePill.failed > 0 ? (
                <AlertTriangle className="w-3.5 h-3.5 shrink-0" />
              ) : (
                <CheckCircle2 className="w-3.5 h-3.5 shrink-0" />
              )}
              <span className="truncate">
                {exifQueuePill.active
                  ? `${exifQueuePill.label} (${exifQueuePill.done}/${exifQueuePill.total})…`
                  : exifQueuePill.failed > 0
                    ? `EXIF saved ${exifQueuePill.done}/${exifQueuePill.total} (${exifQueuePill.failed} failed)`
                    : `Saved EXIF to ${exifQueuePill.done} ${exifQueuePill.done === 1 ? 'file' : 'files'}`}
              </span>
              {!exifQueuePill.active && (
                <button
                  type="button"
                  aria-label="Dismiss EXIF status"
                  onClick={() => setExifQueuePill(null)}
                  className="p-0.5 opacity-75 hover:opacity-100"
                >
                  <X className="w-3 h-3" />
                </button>
              )}
            </div>
          )}
          {pendingNanoJobs.map((job) => (
            <div
              key={job.approvalId}
              data-testid="nano-pending-pill"
              role="status"
              aria-live="polite"
              className="pointer-events-auto inline-flex items-center gap-2 px-3 py-2 text-xs border border-[var(--mm-accent)]/50 bg-[var(--mm-bg-elevated)]/95 backdrop-blur-sm text-[var(--mm-fg)] shadow-xl rounded-full"
            >
              <Loader2 className="w-3.5 h-3.5 animate-spin text-[var(--mm-accent)] shrink-0" />
              <span className="font-medium">
                Nano Banana 3 is generating {job.label}…
              </span>
            </div>
          ))}

          {nanoToast && nanoToast.tone === 'success' && (
            <div
              data-testid="nano-ready-toast"
              role="status"
              aria-live="polite"
              className="pointer-events-auto flex items-center gap-2.5 px-3.5 py-2.5 text-xs border border-[var(--mm-success)]/50 bg-[var(--mm-bg-elevated)]/95 backdrop-blur-sm text-[var(--mm-fg)] shadow-2xl mm-radius"
            >
              <CheckCircle2 className="w-4 h-4 text-[var(--mm-success)] shrink-0" />
              <span className="font-medium">{nanoToast.title}</span>
              {nanoToast.assetId != null && (
                <button
                  type="button"
                  data-testid="nano-ready-view-btn"
                  onClick={() => {
                    void openAssetInBeforeAfterSplit(
                      nanoToast.assetId!,
                      nanoToast.variantId ?? null,
                    );
                  }}
                  className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 mm-radius shrink-0"
                >
                  <Columns2 className="w-3 h-3" />
                  <span>View Before / After</span>
                </button>
              )}
              <button
                type="button"
                aria-label="Dismiss notification"
                onClick={() => setNanoToast(null)}
                className="p-0.5 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] shrink-0"
              >
                <X className="w-3.5 h-3.5" />
              </button>
            </div>
          )}

          {nanoToast && nanoToast.tone === 'error' && (
            <div
              data-testid="nano-error-toast"
              role="alert"
              className="pointer-events-auto flex items-start gap-2.5 px-3.5 py-2.5 text-xs border border-[var(--mm-danger)]/50 bg-[var(--mm-bg-elevated)]/95 backdrop-blur-sm text-[var(--mm-danger)] shadow-2xl mm-radius"
            >
              <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
              <div className="space-y-0.5 min-w-0">
                <div className="font-medium">{nanoToast.title}</div>
                {nanoToast.detail && (
                  <div className="text-[11px] text-[var(--mm-fg-muted)] break-words">
                    {nanoToast.detail}
                  </div>
                )}
              </div>
              <button
                type="button"
                aria-label="Dismiss error"
                onClick={() => setNanoToast(null)}
                className="p-0.5 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] shrink-0"
              >
                <X className="w-3.5 h-3.5" />
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

export function App() {
  return (
    <ThemeProvider>
      <MirrormereShell />
    </ThemeProvider>
  );
}

export default App;
