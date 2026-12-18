import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { apiClient } from './api/client';
import { MirrormereEventBus } from './api/events';
import type {
  AssetDetail,
  AssetFlag,
  AssetQueryParams,
  AssetSummary,
  Library,
  PipelineStatusResponse,
  ThemeResponse,
  TimelineBucket,
} from './api/types';
import { ShortcutOverlay } from './keyboard/ShortcutOverlay';
import { type RouterMode, useVimRouter } from './keyboard/useVimRouter';
import { ThemeProvider, useTheme } from './theme/ThemeProvider';
import { LoupeView } from './views/LoupeView';
import { PipelineDrawer } from './views/PipelineDrawer';
import { SettingsView } from './views/SettingsView';
import { type TimelineFilterState, TimelineView } from './views/TimelineView';

function buildAssetQuery(filters: TimelineFilterState, cursor?: string | null): AssetQueryParams {
  const params: AssetQueryParams = {
    limit: 120,
    cursor: cursor ?? undefined,
    library_id: filters.libraryId,
    q: filters.q.trim() || undefined,
    year: filters.year,
    month: filters.month,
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

function MirrormereShell() {
  const { setServerTheme } = useTheme();

  // Core catalog state
  const [libraries, setLibraries] = useState<Library[]>([]);
  const [offlineMode, setOfflineMode] = useState(false);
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

  // Filters (with debounced q)
  const [filters, setFilters] = useState<TimelineFilterState>({
    quickFilter: 'all',
    q: '',
    libraryId: null,
    year: null,
    month: null,
  });
  const [debouncedQ, setDebouncedQ] = useState('');

  // Grid & Loupe selection state
  const [columns, setColumns] = useState(5);
  const [selectedIndex, setSelectedIndex] = useState(0);
  const [loupeIndex, setLoupeIndex] = useState<number | null>(null);
  const [loupeDetail, setLoupeDetail] = useState<AssetDetail | null>(null);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [inspectorOpen, setInspectorOpen] = useState(true);
  const [playToggleSeq, setPlayToggleSeq] = useState(0);
  const [jumpSignal, setJumpSignal] = useState<{ type: 'top' | 'bottom'; seq: number } | null>(null);

  // Modals / Overlays
  const [pipelineOpen, setPipelineOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [settingsInitialTab, setSettingsInitialTab] = useState(0);
  const [helpOpen, setHelpOpen] = useState(false);

  const searchInputRef = useRef<HTMLInputElement | null>(null);
  const assetReqIdRef = useRef(0);

  // Debounce search text
  useEffect(() => {
    const timer = setTimeout(() => setDebouncedQ(filters.q), 180);
    return () => clearTimeout(timer);
  }, [filters.q]);

  const effectiveFilters = useMemo<TimelineFilterState>(
    () => ({ ...filters, q: debouncedQ }),
    [filters, debouncedQ],
  );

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

  const fetchFirstPage = useCallback(async (activeFilters: TimelineFilterState) => {
    const reqId = ++assetReqIdRef.current;
    setLoadingAssets(true);
    try {
      const res = await apiClient.getAssets(buildAssetQuery(activeFilters, null));
      if (reqId !== assetReqIdRef.current) return;
      setAssets(res.items);
      setNextCursor(res.next_cursor);
      setTotalCount(res.total_count);
      setSelectedIndex((prev) => (res.items.length === 0 ? 0 : Math.min(prev, res.items.length - 1)));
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
  }, []);

  const handleLoadMore = useCallback(async () => {
    if (!nextCursor || loadingMore || loadingAssets) return;
    const reqId = assetReqIdRef.current;
    setLoadingMore(true);
    try {
      const res = await apiClient.getAssets(buildAssetQuery(effectiveFilters, nextCursor));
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
  }, [nextCursor, loadingMore, loadingAssets, effectiveFilters]);

  // Initial Bootstrap
  useEffect(() => {
    let cancelled = false;
    setBootstrapping(true);
    apiClient
      .getBootstrap()
      .then((boot) => {
        if (cancelled) return;
        if (boot.theme) setServerTheme(boot.theme);
        setLibraries(boot.libraries ?? []);
        setOfflineMode(Boolean(boot.offline_mode));
        setBootstrapError(null);
      })
      .catch((err) => {
        if (!cancelled) {
          setBootstrapError(String(err));
        }
      })
      .finally(() => {
        if (!cancelled) {
          setBootstrapping(false);
          void refreshPipeline();
        }
      });

    return () => {
      cancelled = true;
    };
  }, [setServerTheme, refreshPipeline]);

  // Fetch assets & buckets when filters change (after bootstrap)
  useEffect(() => {
    if (bootstrapping) return;
    void fetchFirstPage(effectiveFilters);
  }, [bootstrapping, effectiveFilters, fetchFirstPage]);

  useEffect(() => {
    if (bootstrapping) return;
    void refreshBuckets(effectiveFilters.libraryId);
  }, [bootstrapping, effectiveFilters.libraryId, refreshBuckets]);

  // Fetch Loupe full detail when loupeIndex changes
  const activeLoupeSummary = loupeIndex !== null ? (assets[loupeIndex] ?? null) : null;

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
      if (payload && Array.isArray(payload.lanes) && payload.counts && payload.llama_status) {
        setPipelineStatus(payload as PipelineStatusResponse);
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
        setAssets((prev) =>
          prev.map((a) => (a.id === updatedId ? { ...a, ...payload, id: a.id } : a)),
        );
        setLoupeDetail((prev) => {
          if (prev && prev.id === updatedId) {
            void apiClient.getAsset(updatedId).then(setLoupeDetail).catch(() => {});
          }
          return prev;
        });
      },
    );

    const unsubScan = bus.on('scan_progress', () => {
      void refreshBuckets(effectiveFilters.libraryId);
      void refreshLibraries();
    });

    const unsubSettings = bus.on<{ offline_mode?: boolean }>('settings_updated', (payload) => {
      if (payload && typeof payload.offline_mode === 'boolean') {
        setOfflineMode(payload.offline_mode);
      }
      void refreshPipeline();
    });

    return () => {
      unsubTheme();
      unsubPipeline();
      unsubAsset();
      unsubScan();
      unsubSettings();
      bus.disconnect();
    };
  }, [setServerTheme, refreshPipeline, refreshBuckets, refreshLibraries, effectiveFilters.libraryId]);

  // Optimistic Rating / Flag Mutation
  const activeIndex = loupeIndex !== null ? loupeIndex : selectedIndex;
  const activeAsset = assets[activeIndex] ?? null;

  const mutateActiveAsset = useCallback(
    async (patch: { rating?: number; flag?: AssetFlag; user_caption?: string }) => {
      if (!activeAsset) return;
      const targetId = activeAsset.id;
      const prevSummary = activeAsset;

      // Optimistic update
      setAssets((prev) =>
        prev.map((item) =>
          item.id === targetId
            ? {
                ...item,
                rating: patch.rating !== undefined ? patch.rating : item.rating,
                flag: patch.flag !== undefined ? patch.flag : item.flag,
              }
            : item,
        ),
      );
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
        // Rollback on failure
        setAssets((prev) => prev.map((item) => (item.id === targetId ? prevSummary : item)));
      }
    },
    [activeAsset],
  );

  // Router Mode Resolution
  const routerMode: RouterMode = helpOpen
    ? 'help'
    : settingsOpen
      ? 'settings'
      : loupeIndex !== null
        ? 'loupe'
        : 'grid';

  useVimRouter({
    mode: routerMode,
    pipelineOpen,
    onMoveLeft: () => {
      if (loupeIndex !== null) {
        setLoupeIndex((idx) => (idx !== null && idx > 0 ? idx - 1 : idx));
        setSelectedIndex((idx) => Math.max(0, idx - 1));
      } else {
        setSelectedIndex((idx) => Math.max(0, idx - 1));
      }
    },
    onMoveRight: () => {
      if (assets.length === 0) return;
      if (loupeIndex !== null) {
        setLoupeIndex((idx) => (idx !== null && idx < assets.length - 1 ? idx + 1 : idx));
        setSelectedIndex((idx) => Math.min(assets.length - 1, idx + 1));
      } else {
        setSelectedIndex((idx) => Math.min(assets.length - 1, idx + 1));
      }
    },
    onMoveUp: () => {
      setSelectedIndex((idx) => Math.max(0, idx - columns));
    },
    onMoveDown: () => {
      if (assets.length === 0) return;
      setSelectedIndex((idx) => Math.min(assets.length - 1, idx + columns));
    },
    onJumpTop: () => {
      setSelectedIndex(0);
      setJumpSignal((prev) => ({ type: 'top', seq: (prev?.seq ?? 0) + 1 }));
    },
    onJumpBottom: () => {
      if (assets.length === 0) return;
      setSelectedIndex(assets.length - 1);
      setJumpSignal((prev) => ({ type: 'bottom', seq: (prev?.seq ?? 0) + 1 }));
    },
    onOpenLoupe: () => {
      if (assets.length > 0 && selectedIndex >= 0 && selectedIndex < assets.length) {
        setLoupeIndex(selectedIndex);
      }
    },
    onRate: (rating) => {
      void mutateActiveAsset({ rating });
    },
    onFlag: (flag) => {
      void mutateActiveAsset({ flag });
    },
    onFocusSearch: () => {
      searchInputRef.current?.focus();
      searchInputRef.current?.select();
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
    onTogglePlay: () => {
      setPlayToggleSeq((s) => s + 1);
    },
    onEscape: () => {
      if (helpOpen) {
        setHelpOpen(false);
      } else if (settingsOpen) {
        setSettingsOpen(false);
      } else if (pipelineOpen) {
        setPipelineOpen(false);
      } else if (loupeIndex !== null) {
        setLoupeIndex(null);
      }
    },
  });

  const handleOpenSettings = (tab = 0) => {
    setSettingsInitialTab(tab);
    setSettingsOpen(true);
  };

  return (
    <div className="h-full w-full relative overflow-hidden">
      {bootstrapError && (
        <div className="fixed bottom-3 left-3 z-50 px-3 py-2 text-xs border border-[var(--mm-danger)]/50 bg-[var(--mm-bg-elevated)] text-[var(--mm-danger)] mm-radius shadow-lg">
          Backend unavailable ({bootstrapError})
        </div>
      )}

      <TimelineView
        assets={assets}
        totalCount={totalCount}
        loading={bootstrapping || loadingAssets}
        loadingMore={loadingMore}
        hasMore={Boolean(nextCursor)}
        selectedIndex={selectedIndex}
        columns={columns}
        onColumnsChange={setColumns}
        onSelectIndex={setSelectedIndex}
        onOpenAsset={(idx) => {
          setSelectedIndex(idx);
          setLoupeIndex(idx);
        }}
        onLoadMore={() => void handleLoadMore()}
        filters={filters}
        onFiltersChange={setFilters}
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
      />

      {activeLoupeSummary && loupeIndex !== null && (
        <LoupeView
          summary={activeLoupeSummary}
          detail={loupeDetail}
          loadingDetail={loadingDetail}
          index={loupeIndex}
          totalCount={totalCount}
          hasPrev={loupeIndex > 0}
          hasNext={loupeIndex < assets.length - 1}
          inspectorOpen={inspectorOpen}
          playToggleSeq={playToggleSeq}
          onClose={() => setLoupeIndex(null)}
          onPrev={() => {
            if (loupeIndex > 0) {
              setLoupeIndex(loupeIndex - 1);
              setSelectedIndex(loupeIndex - 1);
            }
          }}
          onNext={() => {
            if (loupeIndex < assets.length - 1) {
              setLoupeIndex(loupeIndex + 1);
              setSelectedIndex(loupeIndex + 1);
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
        />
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
      />

      <SettingsView
        open={settingsOpen}
        initialTab={settingsInitialTab}
        libraries={libraries}
        onClose={() => setSettingsOpen(false)}
        onLibrariesChanged={async () => {
          await refreshLibraries();
          await fetchFirstPage(effectiveFilters);
          await refreshBuckets(effectiveFilters.libraryId);
        }}
        onSettingsChanged={(updated) => {
          if (updated.offline_mode !== undefined) {
            setOfflineMode(updated.offline_mode === 'true' || updated.offline_mode === '1');
          }
        }}
      />

      <ShortcutOverlay open={helpOpen} onClose={() => setHelpOpen(false)} />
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
