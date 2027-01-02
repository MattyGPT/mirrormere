import React, {
  lazy,
  Suspense,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { QueryClientContext, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, useInRouterContext, useLocation, useNavigate } from 'react-router';
import { AlertTriangle, CheckCircle2, Columns2, Loader2, Lock, Sparkles, X } from 'lucide-react';
import { trackAppEvent } from './api/analytics';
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
import { AuthGate } from './components/AuthGate';
import {
  BatchDeleteModal,
  type BatchDeleteTarget,
  formatDiskBytes,
} from './components/BatchDeleteModal';
import { BestShotReviewModal } from './components/BestShotReviewModal';
import {
  type CloudApprovalLaunch,
  CloudApprovalModal,
  type CloudApprovalResult,
} from './components/CloudApprovalModal';
import { CompareSelectedModal } from './components/CompareSelectedModal';
import { LeftNavRail } from './components/LeftNavRail';
import {
  type ActiveHybridSearch,
  EMPTY_HYBRID_SEARCH,
  hasActiveHybridCriteria,
  SearchCommandBar,
} from './components/SearchCommandBar';
import { ShortcutOverlay } from './keyboard/ShortcutOverlay';
import { type NavView, type RouterMode, useVimRouter } from './keyboard/useVimRouter';
import { useAppStore } from './stores/appStore';
import { LazyLoupeView } from './stores/loupeChunk';
import { createAppQueryClient } from './stores/queryClient';
import { ThemeProvider, useTheme } from './theme/ThemeProvider';
import type { MapFocusTarget } from './views/MapView';
import { PipelineDrawer } from './views/PipelineDrawer';
import { type TimelineFilterState, TimelineView } from './views/TimelineView';

// Code-split heavy views & on-demand overlays via React.lazy
const CollectionsView = lazy(() =>
  import('./views/CollectionsView').then((m) => ({ default: m.CollectionsView })),
);
const HelpView = lazy(() =>
  import('./views/HelpView').then((m) => ({ default: m.HelpView })),
);
const SettingsView = lazy(() =>
  import('./views/SettingsView').then((m) => ({ default: m.SettingsView })),
);
const PhotoBookView = lazy(() =>
  import('./views/PhotoBookView').then((m) => ({ default: m.PhotoBookView })),
);
const MapView = lazy(() => import('./views/MapView').then((m) => ({ default: m.MapView })));
const PeopleView = lazy(() =>
  import('./views/PeopleView').then((m) => ({ default: m.PeopleView })),
);
const FoldersView = lazy(() =>
  import('./views/FoldersView').then((m) => ({ default: m.FoldersView })),
);
const InboxView = lazy(() => import('./views/InboxView').then((m) => ({ default: m.InboxView })));
const DuplicatesView = lazy(() =>
  import('./views/DuplicatesView').then((m) => ({ default: m.DuplicatesView })),
);
const SharedLinksView = lazy(() =>
  import('./views/SharedLinksView').then((m) => ({ default: m.SharedLinksView })),
);
const AnalyticsView = lazy(() =>
  import('./views/AnalyticsView').then((m) => ({ default: m.AnalyticsView })),
);
const TripsView = lazy(() => import('./views/TripsView').then((m) => ({ default: m.TripsView })));
const OnThisDayView = lazy(() =>
  import('./views/OnThisDayView').then((m) => ({ default: m.OnThisDayView })),
);
const AskDrawer = lazy(() =>
  import('./components/AskDrawer').then((m) => ({ default: m.AskDrawer })),
);
const CardImportModal = lazy(() =>
  import('./components/CardImportModal').then((m) => ({ default: m.CardImportModal })),
);
const BatchExportModal = lazy(() =>
  import('./components/BatchExportModal').then((m) => ({ default: m.BatchExportModal })),
);
const DarkroomBriefingPanel = lazy(() =>
  import('./components/DarkroomBriefingPanel').then((m) => ({
    default: m.DarkroomBriefingPanel,
  })),
);
const EditDateModal = lazy(() =>
  import('./components/EditDateModal').then((m) => ({ default: m.EditDateModal })),
);
const GeoTagModal = lazy(() =>
  import('./components/GeoTagModal').then((m) => ({ default: m.GeoTagModal })),
);
const ShareModal = lazy(() =>
  import('./components/ShareModal').then((m) => ({ default: m.ShareModal })),
);
const SimilarPhotosModal = lazy(() =>
  import('./components/SimilarPhotosModal').then((m) => ({ default: m.SimilarPhotosModal })),
);
const XmpExportModal = lazy(() =>
  import('./components/XmpExportModal').then((m) => ({ default: m.XmpExportModal })),
);

const VIEW_TO_PATH: Record<NavView, string> = {
  timeline: '/',
  inbox: '/inbox',
  folders: '/folders',
  people: '/people',
  map: '/map',
  collections: '/collections',
  on_this_day: '/memories',
  trips: '/trips',
  books: '/books',
  duplicates: '/cleanup',
  shared_links: '/shares',
  analytics: '/analytics',
  help: '/help',
};

export function navViewToPath(view: NavView): string {
  return VIEW_TO_PATH[view] ?? '/';
}

export interface ParsedAppRoute {
  view: NavView | null;
  isSettings: boolean;
  photoId: number | null;
}

export function parseAppRoute(pathname: string): ParsedAppRoute {
  const clean = pathname.replace(/\/+$/, '') || '/';
  if (clean === '/') return { view: 'timeline', isSettings: false, photoId: null };
  if (clean === '/inbox') return { view: 'inbox', isSettings: false, photoId: null };
  if (clean === '/folders') return { view: 'folders', isSettings: false, photoId: null };
  if (clean === '/people') return { view: 'people', isSettings: false, photoId: null };
  if (clean === '/map') return { view: 'map', isSettings: false, photoId: null };
  if (clean === '/collections') return { view: 'collections', isSettings: false, photoId: null };
  if (clean === '/memories') return { view: 'on_this_day', isSettings: false, photoId: null };
  if (clean === '/trips') return { view: 'trips', isSettings: false, photoId: null };
  if (clean === '/books') return { view: 'books', isSettings: false, photoId: null };
  if (clean === '/cleanup' || clean === '/duplicates') {
    return { view: 'duplicates', isSettings: false, photoId: null };
  }
  if (clean === '/shares') return { view: 'shared_links', isSettings: false, photoId: null };
  if (clean === '/analytics') return { view: 'analytics', isSettings: false, photoId: null };
  if (clean === '/help') return { view: 'help', isSettings: false, photoId: null };
  if (clean === '/settings') return { view: null, isSettings: true, photoId: null };

  const photoMatch = /^\/photo\/(\d+)$/.exec(clean);
  if (photoMatch) {
    const id = Number(photoMatch[1]);
    if (Number.isFinite(id) && id > 0) {
      return { view: null, isSettings: false, photoId: id };
    }
  }
  return { view: 'timeline', isSettings: false, photoId: null };
}

function ViewLoadingFallback({ label = 'Loading view…' }: { label?: string }) {
  return (
    <div
      data-testid="view-loading-fallback"
      className="flex-1 h-full w-full flex items-center justify-center bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] mm-text-xs gap-2"
    >
      <Loader2 className="w-4 h-4 animate-spin text-[var(--mm-accent)]" />
      <span>{label}</span>
    </div>
  );
}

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
    case 'rejected':
      params.flag = 'reject';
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

function isCloudImageResult(res: unknown): res is CloudImageGenerationResult {
  return (
    typeof res === 'object' &&
    res !== null &&
    'asset_id' in res &&
    'variant_id' in res
  );
}

export interface CardImportSlotProps {
  open: boolean;
  onClose: () => void;
  libraries: Library[];
  onImportComplete: () => void;
}

export interface AppProps {
  /** Optional slot for mounting CardImportModal once merged into the main integration branch. */
  renderCardImportModal?: (props: CardImportSlotProps) => React.ReactNode;
}

function MirrormereShell({ renderCardImportModal }: AppProps) {
  const { setServerTheme } = useTheme();
  const location = useLocation();
  const navigate = useNavigate();

  // Shared Zustand store slices
  const cardImportOpen = useAppStore((s) => s.cardImportOpen);
  const setCardImportOpen = useAppStore((s) => s.setCardImportOpen);
  const setSseStatus = useAppStore((s) => s.setSseStatus);

  // Active primary view initialized from current route
  const initialRoute = useMemo(() => parseAppRoute(location.pathname), []);
  const [activeView, setActiveView] = useState<NavView>(initialRoute.view ?? 'timeline');
  const returnPathRef = useRef<string>(navViewToPath(initialRoute.view ?? 'timeline'));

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
  const [initialBookMode, setInitialBookMode] = useState<'books' | 'calendars'>('books');
  const [initialCalendarId, setInitialCalendarId] = useState<number | null>(null);
  const [askGridOverride, setAskGridOverride] = useState<{
    title: string;
    assets: AssetSummary[];
  } | null>(null);
  const [bulkXmpAssetIds, setBulkXmpAssetIds] = useState<number[] | null>(null);
  const [batchExportAssets, setBatchExportAssets] = useState<AssetSummary[] | null>(null);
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
  const [anthropicConfigured, setAnthropicConfigured] = useState(false);
  const [cloudReasoningModel, setCloudReasoningModel] = useState('gemini-4-neon');
  const [cloudTagModel, setCloudTagModel] = useState('gemini-3.8-flash');
  const [openAiCompatModel, setOpenAiCompatModel] = useState('');
  const [openAiCompatReasoningModel, setOpenAiCompatReasoningModel] = useState('');
  const [anthropicModel, setAnthropicModel] = useState('claude-haiku-4-5');
  const [anthropicReasoningModel, setAnthropicReasoningModel] = useState('claude-sonnet-4-6');
  const [assets, setAssets] = useState<AssetSummary[]>([]);
  const [totalCount, setTotalCount] = useState(0);
  const [timelineRejectedCount, setTimelineRejectedCount] = useState(0);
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
  const [timelineSelectedIds, setTimelineSelectedIds] = useState<Set<number>>(() => new Set());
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
  const [cropToggleSeq, setCropToggleSeq] = useState(0);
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
  const [settingsOpen, setSettingsOpen] = useState(initialRoute.isSettings);
  const [settingsInitialTab, setSettingsInitialTab] = useState<number | string>(0);
  const [helpOpen, setHelpOpen] = useState(false);
  const [batchDeleteTarget, setBatchDeleteTarget] = useState<BatchDeleteTarget | null>(null);

  const searchInputRef = useRef<HTMLInputElement | null>(null);
  const [analyticsShareId, setAnalyticsShareId] = useState<number | null>(null);
  const analyticsViewRef = useRef<{ path: string; startedAt: number } | null>(null);

  const assetReqIdRef = useRef(0);
  const timelineScrollTopRef = useRef(0);
  const pendingNanoJobsRef = useRef<PendingNanoJob[]>(pendingNanoJobs);
  pendingNanoJobsRef.current = pendingNanoJobs;
  const nanoInFlightRef = useRef<Set<number>>(new Set());

  useEffect(() => {
    const appPath = settingsOpen
      ? 'app:/settings'
      : loupeIndex !== null
        ? 'app:/loupe'
        : `app:${navViewToPath(activeView)}`;
    const now = Date.now();
    const prev = analyticsViewRef.current;
    if (prev && prev.path !== appPath) {
      const elapsed = now - prev.startedAt;
      if (elapsed >= 1500) {
        trackAppEvent({ event_type: 'engagement', path: prev.path, duration_ms: elapsed });
      }
    }
    if (!prev || prev.path !== appPath) {
      analyticsViewRef.current = { path: appPath, startedAt: now };
      trackAppEvent({ event_type: 'view_change', path: appPath });
    }
  }, [activeView, settingsOpen, loupeIndex]);

  useEffect(() => {
    const flushAppDwell = () => {
      const cur = analyticsViewRef.current;
      if (!cur) return;
      const elapsed = Date.now() - cur.startedAt;
      if (elapsed >= 1500) {
        trackAppEvent({ event_type: 'engagement', path: cur.path, duration_ms: elapsed }, true);
        cur.startedAt = Date.now();
      }
    };
    const onVis = () => {
      if (document.visibilityState === 'hidden') flushAppDwell();
    };
    document.addEventListener('visibilitychange', onVis);
    window.addEventListener('pagehide', flushAppDwell);
    return () => {
      document.removeEventListener('visibilitychange', onVis);
      window.removeEventListener('pagehide', flushAppDwell);
    };
  }, []);

  // Unified view navigation helper keeping URL & state synchronized
  const navigateToView = useCallback(
    (view: NavView, options?: { replace?: boolean }) => {
      const targetPath = navViewToPath(view);
      returnPathRef.current = targetPath;
      if (view !== 'analytics') {
        setAnalyticsShareId(null);
      }
      setLoupeIndex(null);
      setLoupeSourceAssets(null);
      setLoupeInitialVariantId(null);
      setCompareMode('original');
      setSettingsOpen(false);
      setActiveView(view);
      if (location.pathname !== targetPath) {
        navigate(targetPath, { replace: options?.replace });
      }
    },
    [location.pathname, navigate],
  );

  const closeLoupe = useCallback(() => {
    setLoupeIndex(null);
    setLoupeSourceAssets(null);
    setLoupeInitialVariantId(null);
    setCompareMode('original');
    if (location.pathname.startsWith('/photo/')) {
      navigate(returnPathRef.current || navViewToPath(activeView), { replace: true });
    }
  }, [location.pathname, navigate, activeView]);

  const closeSettings = useCallback(() => {
    setSettingsOpen(false);
    if (location.pathname === '/settings') {
      navigate(returnPathRef.current || navViewToPath(activeView), { replace: true });
    }
  }, [location.pathname, navigate, activeView]);

  // Sync route changes (browser Back/Forward or direct URL entry) -> app view / settings / /photo/:id
  const assetsRef = useRef<AssetSummary[]>(assets);
  assetsRef.current = assets;
  const activeLoupeIdRef = useRef<number | null>(null);

  useEffect(() => {
    const parsed = parseAppRoute(location.pathname);

    if (parsed.isSettings) {
      setSettingsOpen(true);
      return;
    }

    if (parsed.photoId !== null) {
      const targetId = parsed.photoId;
      if (activeLoupeIdRef.current === targetId) return;
      const idx = assetsRef.current.findIndex((a) => a.id === targetId);
      if (idx >= 0) {
        setLoupeSourceAssets(null);
        setSelectedIndex(idx);
        setLoupeIndex(idx);
        return;
      }
      let cancelled = false;
      void apiClient
        .getAsset(targetId)
        .then((detail) => {
          if (cancelled) return;
          setLoupeSourceAssets([detail]);
          setLoupeIndex(0);
          setLoupeDetail(detail);
        })
        .catch(() => {
          // photo not found or unauthorized
        });
      return () => {
        cancelled = true;
      };
    }

    // Standard view route
    if (parsed.view) {
      returnPathRef.current = navViewToPath(parsed.view);
      setActiveView(parsed.view);
      if (settingsOpen && location.pathname !== '/settings') {
        setSettingsOpen(false);
      }
    }
    return undefined;
  }, [location.pathname]);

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
          if (typeof res.rejected_count === 'number') {
            setTimelineRejectedCount(res.rejected_count);
          }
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
                setCloudProvider(
                  rawProvider === 'openai_compat' || rawProvider === 'anthropic'
                    ? rawProvider
                    : 'gemini',
                );
                const rawTagProv = (s.settings?.cloud_provider_tagging ?? '').trim();
                setCloudProviderTagging(
                  rawTagProv === 'openai_compat' ||
                    rawTagProv === 'anthropic' ||
                    rawTagProv === 'gemini'
                    ? rawTagProv
                    : '',
                );
                const rawReasonProv = (s.settings?.cloud_provider_reasoning ?? '').trim();
                setCloudProviderReasoning(
                  rawReasonProv === 'openai_compat' ||
                    rawReasonProv === 'anthropic' ||
                    rawReasonProv === 'gemini'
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
                if (s.settings?.anthropic_model !== undefined) {
                  setAnthropicModel(s.settings.anthropic_model || 'claude-haiku-4-5');
                }
                if (s.settings?.anthropic_reasoning_model !== undefined) {
                  setAnthropicReasoningModel(
                    s.settings.anthropic_reasoning_model || 'claude-sonnet-4-6',
                  );
                }
                setGeminiConfigured(Boolean(s.secrets?.gemini_api_key?.configured));
                setOpenAiCompatConfigured(Boolean(s.secrets?.openai_compat_api_key?.configured));
                setAnthropicConfigured(Boolean(s.secrets?.anthropic_api_key?.configured));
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

  // Loupe active list
  const displayedTimelineAssets = askGridOverride ? askGridOverride.assets : assets;
  const displayedTimelineTotal = askGridOverride ? askGridOverride.assets.length : totalCount;
  const activeLoupeList = loupeSourceAssets ?? displayedTimelineAssets;
  const activeLoupeSummary = loupeIndex !== null ? (activeLoupeList[loupeIndex] ?? null) : null;
  activeLoupeIdRef.current = activeLoupeSummary?.id ?? null;

  // Keep `/photo/:id` URL synced whenever Loupe opens or steps between photos
  useEffect(() => {
    if (!activeLoupeSummary) return;
    const expectedPath = `/photo/${activeLoupeSummary.id}`;
    if (location.pathname !== expectedPath) {
      if (!location.pathname.startsWith('/photo/')) {
        returnPathRef.current = location.pathname;
      }
      navigate(expectedPath, { replace: location.pathname.startsWith('/photo/') });
    }
  }, [activeLoupeSummary?.id]);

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

  // SSE Live Event Bus with BroadcastChannel multi-tab sharing + status tracking
  useEffect(() => {
    const bus = new MirrormereEventBus('/api/events');
    const unsubStatus =
      typeof bus.onStatusChange === 'function' ? bus.onStatusChange(setSseStatus) : () => {};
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
      unsubStatus();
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
    setSseStatus,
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
      setAssets((prev) => {
        if (patch.flag !== undefined) {
          let delta = 0;
          for (const item of prev) {
            if (!idSet.has(item.id)) continue;
            const wasRej = item.flag === 'reject';
            const nowRej = patch.flag === 'reject';
            if (!wasRej && nowRej) delta += 1;
            else if (wasRej && !nowRej) delta -= 1;
          }
          if (delta !== 0) {
            setTimelineRejectedCount((c) => Math.max(0, c + delta));
          }
        }
        return applyList(prev);
      });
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

  const handleAssetsEdited = useCallback((assetIds: number[]) => {
    if (assetIds.length === 0) return;
    const idSet = new Set(assetIds);
    const bump = (list: AssetSummary[]) =>
      list.map((item) =>
        idSet.has(item.id)
          ? { ...item, edit_proxy_rev: (item.edit_proxy_rev ?? 0) + 1 }
          : item,
      );
    setAssets(bump);
    setLoupeSourceAssets((prev) => (prev ? bump(prev) : prev));
    setAskGridOverride((prev) => (prev ? { ...prev, assets: bump(prev.assets) } : prev));
    setLoupeDetail((prev) =>
      prev && idSet.has(prev.id)
        ? { ...prev, edit_proxy_rev: (prev.edit_proxy_rev ?? 0) + 1 }
        : prev,
    );
  }, []);

  const handleBulkPatchAssets = useCallback(
    async (assetIds: number[], patch: { rating?: number; flag?: AssetFlag }) => {
      if (assetIds.length === 0) return;
      const prevById = new Map<number, AssetSummary>();
      for (const item of assets) {
        if (assetIds.includes(item.id)) prevById.set(item.id, item);
      }
      applyAssetsPatchLocal(assetIds, patch);
      try {
        await apiClient.batchPatchAssets({ asset_ids: assetIds, ...patch });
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

      setAssets((prev) => {
        if (patch.flag !== undefined) {
          const cur = prev.find((item) => item.id === targetId);
          if (cur) {
            const wasRej = cur.flag === 'reject';
            const nowRej = patch.flag === 'reject';
            if (!wasRej && nowRej) setTimelineRejectedCount((c) => c + 1);
            else if (wasRej && !nowRej) setTimelineRejectedCount((c) => Math.max(0, c - 1));
          }
        }
        return applyPatch(prev);
      });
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

  // Comprehensive modal/drawer focus guard — guarantees ZERO hotkey leaks
  const anyModalOpen =
    settingsOpen ||
    shareModalState.open ||
    cloudApprovalLaunch !== null ||
    bestShotReview !== null ||
    compareAssets !== null ||
    briefingOpen ||
    bulkXmpAssetIds !== null ||
    batchExportAssets !== null ||
    geoTagTarget !== null ||
    editDateTarget !== null ||
    cardImportOpen;

  const routerMode: RouterMode = helpOpen
    ? 'help'
    : anyModalOpen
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
    hasOpenModal: anyModalOpen || similarTargetAsset !== null,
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
          if (loupeIndex === null && activeView === 'timeline' && timelineSelectedIds.size > 0) {
            void handleBulkPatchAssets(Array.from(timelineSelectedIds), { rating });
          } else {
            void mutateActiveAsset({ rating });
          }
        }
      : undefined,
    onFlag: canMutateWithHotkeys
      ? (flag) => {
          if (loupeIndex === null && activeView === 'timeline' && timelineSelectedIds.size > 0) {
            void handleBulkPatchAssets(Array.from(timelineSelectedIds), { flag });
          } else {
            void mutateActiveAsset({ flag });
          }
        }
      : undefined,
    onToggleGridLayout: () => {
      useAppStore.getState().toggleGridLayoutMode();
    },
    onCycleBadgeOverlay: () => {
      useAppStore.getState().cycleBadgeOverlayMode();
    },
    onSelectAll:
      activeView === 'timeline'
        ? () => {
            if (displayedTimelineAssets.length > 0) {
              setTimelineSelectedIds(new Set(displayedTimelineAssets.map((a) => a.id)));
            }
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
      navigateToView(view);
    },
    onTogglePipeline: () => {
      setPipelineOpen((prev) => {
        const next = !prev;
        if (next) void refreshPipeline();
        return next;
      });
    },
    onToggleSettings: () => {
      if (settingsOpen) {
        closeSettings();
      } else {
        setSettingsOpen(true);
      }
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
    onToggleCrop: () => {
      setCropToggleSeq((s) => s + 1);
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
      } else if (cardImportOpen) {
        setCardImportOpen(false);
      } else if (geoTagTarget !== null) {
        setGeoTagTarget(null);
      } else if (editDateTarget !== null) {
        setEditDateTarget(null);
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
        closeSettings();
      } else if (pipelineOpen) {
        setPipelineOpen(false);
      } else if (loupeIndex !== null) {
        closeLoupe();
      } else if (timelineSelectedIds.size > 0) {
        setTimelineSelectedIds(new Set());
      }
    },
  });

  const handleOpenSettings = (tab: number | string = 0) => {
    setSettingsInitialTab(tab);
    setSettingsOpen(true);
  };

  const handleApplyHybridSearch = (
    next: ActiveHybridSearch,
    preview?: SearchResponse | null,
  ) => {
    setAskGridOverride(null);
    navigateToView('timeline');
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
        const removedRejected = prev.filter((a) => deletedSet.has(a.id) && a.flag === 'reject').length;
        if (removedRejected > 0) {
          setTimelineRejectedCount((c) => Math.max(0, c - removedRejected));
        }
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
        closeLoupe();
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
      closeLoupe,
    ],
  );

  const handleBatchAssetsDeleted = useCallback(
    (result: {
      deleted_count: number;
      deleted_asset_ids: number[];
      failed_count: number;
      mode: 'trash' | 'permanent';
      freed_bytes: number;
      deleted_sidecars_count: number;
    }) => {
      const deletedSet = new Set(result.deleted_asset_ids);
      if (deletedSet.size > 0) {
        setAssets((prev) => {
          const removedRejected = prev.filter((a) => deletedSet.has(a.id) && a.flag === 'reject').length;
          if (removedRejected > 0) {
            setTimelineRejectedCount((c) => Math.max(0, c - removedRejected));
          }
          const next = prev.filter((a) => !deletedSet.has(a.id));
          if (next.length !== prev.length) {
            setTotalCount((c) => Math.max(0, c - (prev.length - next.length)));
          }
          return next;
        });
        setTimelineSelectedIds((prev) => {
          if (prev.size === 0) return prev;
          const next = new Set(prev);
          for (const id of deletedSet) next.delete(id);
          return next;
        });
        setLoupeSourceAssets((prev) =>
          prev ? prev.filter((a) => !deletedSet.has(a.id)) : prev,
        );
        setAskGridOverride((prev) =>
          prev
            ? { ...prev, assets: prev.assets.filter((a) => !deletedSet.has(a.id)) }
            : prev,
        );
      }

      setInboxRefreshSeq((s) => s + 1);
      setFoldersRefreshSeq((s) => s + 1);
      setPeopleRefreshSeq((s) => s + 1);
      setCollectionsRefreshSeq((s) => s + 1);
      void refreshBuckets(effectiveFilters.libraryId);
      void refreshLibraries();
      if (effectiveFilters.quickFilter === 'rejected') {
        void fetchFirstPage(effectiveFilters, hybridSearch, collapseBursts);
      }

      const sizeLabel = result.freed_bytes > 0 ? ` (${formatDiskBytes(result.freed_bytes)})` : '';
      const sidecarNote =
        result.deleted_sidecars_count > 0
          ? ` + ${result.deleted_sidecars_count} sidecar${result.deleted_sidecars_count === 1 ? '' : 's'}`
          : '';
      const failNote =
        result.failed_count > 0 ? ` · ${result.failed_count} failed` : '';

      setNanoToast({
        id: Date.now(),
        tone: result.failed_count > 0 && result.deleted_count === 0 ? 'error' : 'success',
        title:
          result.mode === 'permanent'
            ? `Permanently deleted ${result.deleted_count.toLocaleString()} ${result.deleted_count === 1 ? 'file' : 'files'}${sizeLabel}`
            : `Moved ${result.deleted_count.toLocaleString()} ${result.deleted_count === 1 ? 'file' : 'files'} to Trash${sizeLabel}`,
        detail: `${sidecarNote}${failNote}`.replace(/^ · /, '').trim() || undefined,
      });
    },
    [
      effectiveFilters,
      hybridSearch,
      collapseBursts,
      fetchFirstPage,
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
      const dims = opts.width && opts.height ? ` (${opts.width}×${opts.height})` : '';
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
    closeLoupe();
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
      navigateToView('timeline');
    }
  };

  const handleCardImportComplete = useCallback(() => {
    setCardImportOpen(false);
    void refreshLibraries();
    void fetchFirstPage(effectiveFilters, hybridSearch, collapseBursts);
    void refreshBuckets(effectiveFilters.libraryId);
    setFoldersRefreshSeq((s) => s + 1);
  }, [
    setCardImportOpen,
    refreshLibraries,
    fetchFirstPage,
    effectiveFilters,
    hybridSearch,
    collapseBursts,
    refreshBuckets,
  ]);

  const handleSettingsLibrariesChanged = useCallback(async () => {
    await refreshLibraries();
    await fetchFirstPage(effectiveFilters, hybridSearch, collapseBursts);
    await refreshBuckets(effectiveFilters.libraryId);
  }, [refreshLibraries, fetchFirstPage, effectiveFilters, hybridSearch, collapseBursts, refreshBuckets]);

  const handleSettingsChanged = useCallback(
    (updated: Record<string, string>) => {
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
          updated.cloud_provider === 'openai_compat' || updated.cloud_provider === 'anthropic'
            ? updated.cloud_provider
            : 'gemini',
        );
      }
      if (updated.cloud_provider_tagging !== undefined) {
        const v = updated.cloud_provider_tagging.trim();
        setCloudProviderTagging(
          v === 'openai_compat' || v === 'anthropic' || v === 'gemini' ? v : '',
        );
      }
      if (updated.cloud_provider_reasoning !== undefined) {
        const v = updated.cloud_provider_reasoning.trim();
        setCloudProviderReasoning(
          v === 'openai_compat' || v === 'anthropic' || v === 'gemini' ? v : '',
        );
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
      if (updated.anthropic_model !== undefined) {
        setAnthropicModel(updated.anthropic_model || 'claude-haiku-4-5');
      }
      if (updated.anthropic_reasoning_model !== undefined) {
        setAnthropicReasoningModel(updated.anthropic_reasoning_model || 'claude-sonnet-4-6');
      }
      void refreshPipeline();
    },
    [refreshPipeline],
  );

  const handleSettingsSecretsChanged = useCallback(
    (secrets: {
      gemini_api_key?: { configured?: boolean };
      openai_compat_api_key?: { configured?: boolean };
      anthropic_api_key?: { configured?: boolean };
    }) => {
      setGeminiConfigured(Boolean(secrets.gemini_api_key?.configured));
      setOpenAiCompatConfigured(Boolean(secrets.openai_compat_api_key?.configured));
      setAnthropicConfigured(Boolean(secrets.anthropic_api_key?.configured));
    },
    [],
  );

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
        <div className="fixed bottom-3 left-16 z-50 px-3 py-2 mm-text-xs border border-[var(--mm-danger)]/50 bg-[var(--mm-bg-elevated)] text-[var(--mm-danger)] mm-radius shadow-lg">
          Cannot reach Mirrormere server ({bootstrapError})
        </div>
      )}

      {/* Compact Left Navigation Rail */}
      <LeftNavRail
        activeView={activeView}
        onSelectView={(v) => navigateToView(v)}
        onOpenCommandSearch={() => setCommandSearchOpen(true)}
        onOpenAsk={() => setAskOpen(true)}
        onOpenPipeline={() => {
          setPipelineOpen(true);
          void refreshPipeline();
        }}
        onOpenHelp={() => setHelpOpen(true)}
        onOpenSettings={() => handleOpenSettings(0)}
        onOpenCardImport={() => setCardImportOpen(true)}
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
            className="shrink-0 px-3 py-1.5 border-b border-[var(--mm-warning)]/40 bg-[var(--mm-warning)]/12 flex items-center justify-between gap-2 mm-text-xs text-[var(--mm-warning)]"
          >
            <div className="flex items-center gap-2 min-w-0">
              <Lock className="w-3.5 h-3.5 shrink-0" />
              <span className="truncate">
                Home PC offline — browsing cached OCI standby library (read-only)
              </span>
            </div>
          </div>
        )}
        {activeView === 'timeline' && askGridOverride && (
          <div
            data-testid="ask-cited-grid-banner"
            className="shrink-0 px-3 py-1.5 border-b border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/12 flex items-center justify-between gap-2 mm-text-xs"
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
              className="inline-flex items-center gap-1 px-2 py-0.5 mm-text-xs font-medium border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] hover:border-[var(--mm-accent)] mm-radius shrink-0"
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
              rejectedCount={timelineRejectedCount}
              loading={askGridOverride ? false : bootstrapping || loadingAssets}
              loadingMore={askGridOverride ? false : loadingMore}
              hasMore={askGridOverride ? false : Boolean(nextCursor)}
              selectedIndex={selectedIndex}
              selectedIds={timelineSelectedIds}
              onSelectedIdsChange={setTimelineSelectedIds}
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
              onAssetsEdited={handleAssetsEdited}
              onBatchExportAssets={(chosen) => setBatchExportAssets(chosen)}
              onBulkExportXmp={(ids) => setBulkXmpAssetIds(ids)}
              onBulkRetag={handleBulkRetag}
              onShareAssets={openShareModal}
              onSetLocation={(chosen) => openGeoTagModal(chosen)}
              onEditDate={openEditDateModal}
              onOpenCloudApproval={(launch) => setCloudApprovalLaunch(launch)}
              onCompareAssets={(selected) => setCompareAssets(selected)}
              onDeleteAssets={(target) => setBatchDeleteTarget(target)}
              onFindSimilar={(asset) => setSimilarTargetAsset(asset)}
              initialScrollTop={timelineScrollTopRef.current}
              onScrollTopChange={(scrollTop) => {
                timelineScrollTopRef.current = scrollTop;
              }}
            />
          </div>
        )}

        {activeView === 'folders' && (
          <Suspense fallback={<ViewLoadingFallback label="Loading Folders…" />}>
            <FoldersView
              onOpenLoupeWithAssets={handleOpenLoupeWithAssets}
              onOpenSettings={handleOpenSettings}
              initialLibraryId={initialFolderTarget?.libraryId ?? null}
              initialFolderPath={initialFolderTarget?.folderPath ?? null}
              onConsumedInitialFolder={() => setInitialFolderTarget(null)}
              manualCollections={manualCollections}
              onBatchExportAssets={(chosen) => setBatchExportAssets(chosen)}
              onBulkExportXmp={(ids) => setBulkXmpAssetIds(ids)}
              onBulkRetag={handleBulkRetag}
              onShareAssets={openShareModal}
              onSetLocation={(chosen) => openGeoTagModal(chosen)}
              onEditDate={openEditDateModal}
              onOpenCloudApproval={(launch) => setCloudApprovalLaunch(launch)}
              onCompareAssets={(selected) => setCompareAssets(selected)}
              onDeleteAssets={(target) => setBatchDeleteTarget(target)}
              refreshSignal={foldersRefreshSeq}
            />
          </Suspense>
        )}

        {activeView === 'inbox' && (
          <Suspense fallback={<ViewLoadingFallback label="Loading Inbox…" />}>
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
          </Suspense>
        )}

        {activeView === 'shared_links' && (
          <Suspense fallback={<ViewLoadingFallback label="Loading Shared Links…" />}>
            <SharedLinksView
              onBack={() => navigateToView('timeline')}
              onOpenBook={(bookId) => {
                setInitialBookMode('books');
                setInitialBookId(bookId);
                navigateToView('books');
              }}
              onCreatedBook={(book) => {
                setInitialBookMode('books');
                setInitialBookId(book.id);
                navigateToView('books');
              }}
              onOpenCalendar={(calendarId) => {
                setInitialBookMode('calendars');
                setInitialCalendarId(calendarId);
                navigateToView('books');
              }}
              onCreatedCalendar={(calendar) => {
                setInitialBookMode('calendars');
                setInitialCalendarId(calendar.id);
                navigateToView('books');
              }}
              onOpenAnalytics={(shareLinkId) => {
                setAnalyticsShareId(shareLinkId ?? null);
                navigateToView('analytics');
              }}
            />
          </Suspense>
        )}

        {activeView === 'analytics' && (
          <Suspense fallback={<ViewLoadingFallback label="Loading Analytics…" />}>
            <AnalyticsView
              initialShareLinkId={analyticsShareId}
              onBack={() => navigateToView('timeline')}
              onOpenShares={() => navigateToView('shared_links')}
            />
          </Suspense>
        )}

        {activeView === 'people' && (
          <Suspense fallback={<ViewLoadingFallback label="Loading People…" />}>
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
          </Suspense>
        )}

        {activeView === 'collections' && (
          <Suspense fallback={<ViewLoadingFallback label="Loading Collections…" />}>
            <CollectionsView
              onOpenLoupeWithAssets={handleOpenLoupeWithAssets}
              refreshSignal={collectionsRefreshSeq}
              onShareAssets={openShareModal}
              onCompareAssets={(selected) => setCompareAssets(selected)}
              onDeleteAssets={(target) => setBatchDeleteTarget(target)}
            />
          </Suspense>
        )}

        {activeView === 'trips' && (
          <Suspense fallback={<ViewLoadingFallback label="Loading Trips…" />}>
            <TripsView
              onOpenLoupeWithAssets={handleOpenLoupeWithAssets}
              onShareAssets={openShareModal}
            />
          </Suspense>
        )}

        {activeView === 'map' && (
          <Suspense fallback={<ViewLoadingFallback label="Loading Map…" />}>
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
                navigateToView('timeline');
              }}
              onOpenLoupeWithAssets={handleOpenLoupeWithAssets}
              onSavedSmartCollection={() => setCollectionsRefreshSeq((s) => s + 1)}
              onAssetsGeoTagged={handleAssetsGeoTagged}
            />
          </Suspense>
        )}

        {activeView === 'books' && (
          <Suspense fallback={<ViewLoadingFallback label="Loading Print Studio…" />}>
            <PhotoBookView
              cloudProvider={effectiveReasoningProvider}
              initialBookId={initialBookId}
              onConsumedInitialBook={() => setInitialBookId(null)}
              initialMode={initialBookMode}
              initialCalendarId={initialCalendarId}
              onConsumedInitialCalendar={() => setInitialCalendarId(null)}
              onOpenCloudApproval={(launch) => setCloudApprovalLaunch(launch)}
            />
          </Suspense>
        )}

        {activeView === 'on_this_day' && (
          <Suspense fallback={<ViewLoadingFallback label="Loading Memories…" />}>
            <OnThisDayView onOpenLoupeWithAssets={handleOpenLoupeWithAssets} />
          </Suspense>
        )}

        {activeView === 'duplicates' && (
          <Suspense fallback={<ViewLoadingFallback label="Loading Clean Up…" />}>
            <DuplicatesView
              onOpenLoupeWithAssets={handleOpenLoupeWithAssets}
              onOpenCloudApproval={(launch) => setCloudApprovalLaunch(launch)}
            />
          </Suspense>
        )}

        {activeView === 'help' && (
          <Suspense fallback={<ViewLoadingFallback label="Loading Help & Reference…" />}>
            <HelpView
              onClose={() => navigateToView('timeline')}
              onNavigateView={(view) => navigateToView(view as NavView)}
              onOpenSettings={handleOpenSettings}
              onOpenCardImport={() => setCardImportOpen(true)}
              onOpenShortcuts={() => setHelpOpen(true)}
            />
          </Suspense>
        )}
      </main>

      {/* Fullscreen Loupe Overlay (code-split via React.lazy in production) */}
      {activeLoupeSummary && loupeIndex !== null && (
        <Suspense fallback={<ViewLoadingFallback label="Opening Loupe…" />}>
          <LazyLoupeView
            summary={activeLoupeSummary}
            detail={loupeDetail}
            loadingDetail={loadingDetail}
            index={loupeIndex}
            totalCount={loupeSourceAssets ? activeLoupeList.length : displayedTimelineTotal}
            hasPrev={loupeIndex > 0}
            hasNext={loupeIndex < activeLoupeList.length - 1}
            inspectorOpen={inspectorOpen}
            playToggleSeq={playToggleSeq}
            onClose={closeLoupe}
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
              setFocusedPersonId(personId);
              navigateToView('people');
            }}
            onOpenPerson={(personId) => {
              setFocusedPersonId(personId);
              navigateToView('people');
            }}
            onFilterTimeline={(patch) => {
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
              navigateToView('timeline');
            }}
            onOpenInFolders={(libraryId, folderPath) => {
              setInitialFolderTarget({ libraryId, folderPath });
              navigateToView('folders');
            }}
            onOpenOnMap={(lat, lon, assetId) => {
              setInitialMapFocus({ lat, lon, assetId });
              navigateToView('map');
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
            cropToggleSeq={cropToggleSeq}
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
        </Suspense>
      )}

      {/* Hybrid Search Command Bar (Ctrl+K) */}
      {commandSearchOpen && (
        <SearchCommandBar
          open={commandSearchOpen}
          initialSearch={hybridSearch}
          libraryId={filters.libraryId}
          onClose={() => setCommandSearchOpen(false)}
          onApplySearch={handleApplyHybridSearch}
          onOpenFolder={(libId, folderPath) => {
            setCommandSearchOpen(false);
            setInitialFolderTarget({ libraryId: libId, folderPath });
            navigateToView('folders');
          }}
          onSavedSmartCollection={() => {
            setCollectionsRefreshSeq((s) => s + 1);
          }}
          onOpenAsk={(prompt) => {
            if (prompt) setAskInitialPrompt(prompt);
            setAskOpen(true);
          }}
        />
      )}

      {/* Ask Mirrormere Conversational Drawer (a) */}
      {askOpen && (
        <Suspense fallback={null}>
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
              navigateToView('books');
            }}
            initialPrompt={askInitialPrompt}
            onConsumeInitialPrompt={() => setAskInitialPrompt(null)}
          />
        </Suspense>
      )}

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

      {/* Batch Delete / Delete All Rejected Confirmation Modal */}
      <BatchDeleteModal
        target={batchDeleteTarget}
        onClose={() => setBatchDeleteTarget(null)}
        onCompleted={handleBatchAssetsDeleted}
      />

      {/* Lazy-loaded SettingsView (mounted only when open to avoid loading on initial paint) */}
      {settingsOpen && (
        <Suspense fallback={<ViewLoadingFallback label="Loading Settings…" />}>
          <SettingsView
            open={settingsOpen}
            initialTab={settingsInitialTab}
            libraries={libraries}
            onClose={closeSettings}
            onLibrariesChanged={handleSettingsLibrariesChanged}
            onSettingsChanged={handleSettingsChanged}
            onSecretsChanged={handleSettingsSecretsChanged}
          />
        </Suspense>
      )}

      {/* CardImportModal (driven by useAppStore.cardImportOpen, with optional test slot) */}
      {renderCardImportModal
        ? renderCardImportModal({
            open: cardImportOpen,
            onClose: () => setCardImportOpen(false),
            libraries,
            onImportComplete: handleCardImportComplete,
          })
        : cardImportOpen && (
            <Suspense fallback={null}>
              <CardImportModal
                open={cardImportOpen}
                onClose={() => setCardImportOpen(false)}
                libraries={libraries}
                onImportComplete={handleCardImportComplete}
                onOpenSettings={(tab) => {
                  setCardImportOpen(false);
                  handleOpenSettings(tab ?? 0);
                }}
                onOpenImportedFolder={(libraryId, folderPath) => {
                  setCardImportOpen(false);
                  setInitialFolderTarget({ libraryId, folderPath });
                  navigateToView('folders');
                }}
              />
            </Suspense>
          )}

      <ShortcutOverlay
        open={helpOpen}
        onClose={() => setHelpOpen(false)}
        onOpenHelpGuide={() => {
          setHelpOpen(false);
          navigateToView('help');
        }}
      />

      {briefingOpen && (
        <Suspense fallback={null}>
          <DarkroomBriefingPanel
            open={briefingOpen}
            onClose={() => setBriefingOpen(false)}
            onOpenLoupeWithAssets={handleOpenLoupeWithAssets}
            onOpenCloudApproval={(launch) => setCloudApprovalLaunch(launch)}
            onNavigateView={(view) => navigateToView(view)}
          />
        </Suspense>
      )}

      <CloudApprovalModal
        launch={cloudApprovalLaunch}
        defaultAttachLikenessRefs={likenessRefsDefault}
        defaultCloudProvider={cloudProvider}
        defaultTagProvider={cloudProviderTagging || cloudProvider}
        defaultReasoningProvider={cloudProviderReasoning || cloudProvider}
        geminiConfigured={geminiConfigured}
        openAiCompatConfigured={openAiCompatConfigured}
        anthropicConfigured={anthropicConfigured}
        defaultReasoningModel={cloudReasoningModel}
        defaultTagModel={cloudTagModel}
        openAiCompatModel={openAiCompatModel}
        openAiCompatReasoningModel={openAiCompatReasoningModel}
        anthropicModel={anthropicModel}
        anthropicReasoningModel={anthropicReasoningModel}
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
          const ordered = [winner, ...allShots.filter((s) => s.id !== winner.id)].slice(0, 6);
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
          await apiClient.batchPatchAssets({ asset_ids: [winnerId], flag: 'pick' });
          if (rejectOrTrashOthers && otherIds.length > 0) {
            await apiClient.batchPatchAssets({ asset_ids: otherIds, flag: 'reject' });
          }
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

      {similarTargetAsset !== null && (
        <Suspense fallback={null}>
          <SimilarPhotosModal
            open={true}
            sourceAsset={similarTargetAsset}
            onClose={() => setSimilarTargetAsset(null)}
            onOpenAsset={(list, idx) => {
              handleOpenLoupeWithAssets(list, idx);
            }}
          />
        </Suspense>
      )}

      {batchExportAssets !== null && (
        <Suspense fallback={null}>
          <BatchExportModal
            open={true}
            assets={batchExportAssets}
            libraries={libraries}
            onClose={() => setBatchExportAssets(null)}
            onExportComplete={() => {
              setFoldersRefreshSeq((s) => s + 1);
            }}
            onOpenExportedFolder={(libraryId, folderPath) => {
              setBatchExportAssets(null);
              setInitialFolderTarget({ libraryId, folderPath });
              navigateToView('folders');
            }}
          />
        </Suspense>
      )}

      {bulkXmpAssetIds !== null && (
        <Suspense fallback={null}>
          <XmpExportModal
            open={true}
            assetIds={bulkXmpAssetIds}
            allowInPlaceXmp={bulkXmpAllowInPlace}
            onClose={() => setBulkXmpAssetIds(null)}
          />
        </Suspense>
      )}

      {shareModalState.open && (
        <Suspense fallback={null}>
          <ShareModal
            isOpen={shareModalState.open}
            assetIds={shareModalState.assetIds}
            defaultTitle={shareModalState.defaultTitle}
            onClose={() => setShareModalState((prev) => ({ ...prev, open: false }))}
            onOpenSharedLinks={() => {
              setShareModalState((prev) => ({ ...prev, open: false }));
              navigateToView('shared_links');
            }}
            onOpenSettings={(tab) => {
              setShareModalState((prev) => ({ ...prev, open: false }));
              handleOpenSettings(tab ?? 'remote');
            }}
          />
        </Suspense>
      )}

      {geoTagTarget && (
        <Suspense fallback={null}>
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
        </Suspense>
      )}

      {editDateTarget && (
        <Suspense fallback={null}>
          <EditDateModal
            open={true}
            assets={editDateTarget}
            onClose={() => setEditDateTarget(null)}
            onUpdated={handleAssetsDateUpdated}
          />
        </Suspense>
      )}

      {/* Global Background EXIF & Nano Banana Live Progress Pills */}
      {(pendingNanoJobs.length > 0 || nanoToast !== null || exifQueuePill !== null) && (
        <div className="fixed bottom-4 right-4 z-50 flex flex-col items-end gap-2 pointer-events-none max-w-sm">
          {exifQueuePill && (
            <div
              role="status"
              data-testid="exif-queue-pill"
              className={`pointer-events-auto flex items-center gap-2 px-3 py-2 mm-text-xs border shadow-xl mm-radius ${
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
              className="pointer-events-auto inline-flex items-center gap-2 px-3 py-2 mm-text-xs border border-[var(--mm-accent)]/50 bg-[var(--mm-bg-elevated)]/95 backdrop-blur-sm text-[var(--mm-fg)] shadow-xl rounded-full"
            >
              <Loader2 className="w-3.5 h-3.5 animate-spin text-[var(--mm-accent)] shrink-0" />
              <span className="font-medium">Nano Banana 3 is generating {job.label}…</span>
            </div>
          ))}

          {nanoToast && nanoToast.tone === 'success' && (
            <div
              data-testid="nano-ready-toast"
              role="status"
              aria-live="polite"
              className="pointer-events-auto flex items-center gap-2.5 px-3.5 py-2.5 mm-text-xs border border-[var(--mm-success)]/50 bg-[var(--mm-bg-elevated)]/95 backdrop-blur-sm text-[var(--mm-fg)] shadow-2xl mm-radius"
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
                  className="inline-flex items-center gap-1 px-2.5 py-1 mm-text-xs font-medium bg-[var(--mm-accent)] text-[var(--mm-accent-fg)] hover:opacity-90 mm-radius shrink-0"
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
              className="pointer-events-auto flex items-start gap-2.5 px-3.5 py-2.5 mm-text-xs border border-[var(--mm-danger)]/50 bg-[var(--mm-bg-elevated)]/95 backdrop-blur-sm text-[var(--mm-danger)] shadow-2xl mm-radius"
            >
              <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
              <div className="space-y-0.5 min-w-0">
                <div className="font-medium">{nanoToast.title}</div>
                {nanoToast.detail && (
                  <div className="mm-text-xs text-[var(--mm-fg-muted)] break-words">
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

/**
 * Root App component. Transparently provides fallback `QueryClientProvider` and
 * `MemoryRouter` when mounted standalone in tests without `main.tsx` wrappers.
 */
export function App(props: AppProps = {}) {
  const inRouter = useInRouterContext();
  const existingQueryClient = useContext(QueryClientContext);
  const fallbackQueryClient = useMemo(
    () => (existingQueryClient ? null : createAppQueryClient()),
    [existingQueryClient],
  );

  const shell = (
    <ThemeProvider>
      <MirrormereShell {...props} />
    </ThemeProvider>
  );

  const routed = inRouter ? shell : <MemoryRouter initialEntries={['/']}>{shell}</MemoryRouter>;

  if (existingQueryClient) {
    return routed;
  }

  return <QueryClientProvider client={fallbackQueryClient!}>{routed}</QueryClientProvider>;
}

export default App;
