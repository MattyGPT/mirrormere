import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Calendar,
  Camera,
  Clock,
  Eye,
  EyeOff,
  FolderPlus,
  Layers,
  LayoutGrid,
  MapPin,
  Minus,
  Plus,
  Rows3,
  Search,
  Sparkles,
  Sunrise,
  Trash2,
  WifiOff,
  X,
} from 'lucide-react';
import { apiClient } from '../api/client';
import type {
  AssetFlag,
  AssetSummary,
  CollectionOut,
  Library,
  PipelineStatusResponse,
  SearchMode,
  TimelineBucket,
} from '../api/types';
import type { BatchDeleteTarget } from '../components/BatchDeleteModal';
import { BatchDevelopBar } from '../components/BatchDevelopBar';
import type { CloudApprovalLaunch } from '../components/CloudApprovalModal';
import {
  type ActiveHybridSearch,
  EMPTY_HYBRID_SEARCH,
  hasActiveHybridCriteria,
} from '../components/SearchCommandBar';
import {
  computeTimelineColumns,
  type TileDensity,
  VirtualizedPhotoGrid,
} from '../components/VirtualizedPhotoGrid';
import { hasBlockingDialogOpen } from '../keyboard/useVimRouter';
import { useAppStore } from '../stores/appStore';
import { formatCaptureMonthYear } from '../utils/captureDate';
import { formatSearchMode } from '../utils/labels';

export { computeTimelineColumns };
export type { TileDensity };
export type QuickFilter = 'all' | 'picks' | 'four_plus' | 'videos' | 'unreviewed' | 'rejected';

export interface TimelineFilterState {
  quickFilter: QuickFilter;
  q: string;
  libraryId: number | null;
  year: number | null;
  month: number | null;
}

export interface TimelineViewProps {
  assets: AssetSummary[];
  totalCount: number;
  rejectedCount?: number;
  loading: boolean;
  loadingMore: boolean;
  hasMore: boolean;
  selectedIndex: number;
  columns: number;
  onColumnsChange: (cols: number) => void;
  onSelectIndex: (index: number) => void;
  onOpenAsset: (index: number) => void;
  onLoadMore: () => void;
  filters: TimelineFilterState;
  onFiltersChange: (next: TimelineFilterState) => void;
  buckets: TimelineBucket[];
  libraries: Library[];
  offlineMode: boolean;
  pipelineStatus?: PipelineStatusResponse | null;
  searchInputRef: React.RefObject<HTMLInputElement | null>;
  onOpenSettings?: (tab?: number) => void;
  onOpenPipeline?: () => void;
  onOpenHelp?: () => void;
  jumpSignal?: { type: 'top' | 'bottom'; seq: number } | null;
  collapseBursts?: boolean;
  onToggleCollapseBursts?: () => void;
  activeSearch?: ActiveHybridSearch | null;
  searchMeta?: { mode: SearchMode; queryMs: number } | null;
  onOpenCommandSearch?: () => void;
  onOpenAsk?: () => void;
  onOpenBriefing?: () => void;
  onClearHybridSearch?: () => void;
  onUpdateHybridSearch?: (next: ActiveHybridSearch) => void;
  peopleList?: Array<{ id: number; name: string }>;
  manualCollections?: CollectionOut[];
  onAddSelectedToCollection?: (collectionId: number, assetId: number) => Promise<void> | void;
  onBulkAddToCollection?: (collectionId: number, assetIds: number[]) => Promise<void> | void;
  onBulkPatchAssets?: (
    assetIds: number[],
    patch: { rating?: number; flag?: AssetFlag },
  ) => Promise<void> | void;
  onAssetsPatched?: (assetIds: number[], patch: { rating?: number; flag?: AssetFlag }) => void;
  onAssetsEdited?: (assetIds: number[]) => void;
  onBatchExportAssets?: (assets: AssetSummary[]) => void;
  onBulkExportXmp?: (assetIds: number[]) => void;
  onBulkRetag?: (assetIds: number[]) => Promise<void> | void;
  onShareAssets?: (assetIds: number[], title?: string) => void;
  onSetLocation?: (assets: AssetSummary[]) => void;
  onEditDate?: (assets: AssetSummary[]) => void;
  onOpenCloudApproval?: (launch: CloudApprovalLaunch) => void;
  onCompareAssets?: (assets: AssetSummary[]) => void;
  onDeleteAssets?: (target: BatchDeleteTarget) => void;
  onFindSimilar?: (asset: AssetSummary) => void;
  initialScrollTop?: number;
  onScrollTopChange?: (scrollTop: number) => void;
  selectedIds?: Set<number>;
  onSelectedIdsChange?: (next: Set<number>) => void;
}

const MONTH_NAMES = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const TILE_DENSITY_STORAGE_KEY = 'mirrormere.timeline.density';
const DENSITY_LABELS: Record<TileDensity, string> = {
  cozy: 'Cozy',
  balanced: 'Balanced',
  dense: 'Dense',
};

function readStoredDensity(): TileDensity {
  try {
    const raw = window.localStorage.getItem(TILE_DENSITY_STORAGE_KEY);
    if (raw === 'cozy' || raw === 'balanced' || raw === 'dense') {
      return raw;
    }
  } catch {
    // ignore storage errors
  }
  return 'balanced';
}

function isEditableTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target.isContentEditable;
}

export function TimelineView({
  assets,
  totalCount,
  rejectedCount = 0,
  loading,
  loadingMore,
  hasMore,
  selectedIndex,
  columns,
  onColumnsChange,
  onSelectIndex,
  onOpenAsset,
  onLoadMore,
  filters,
  onFiltersChange,
  buckets,
  libraries,
  offlineMode,
  searchInputRef,
  onOpenSettings,
  jumpSignal,
  collapseBursts = false,
  onToggleCollapseBursts,
  activeSearch = null,
  searchMeta = null,
  onOpenCommandSearch,
  onOpenBriefing,
  onClearHybridSearch,
  onUpdateHybridSearch,
  peopleList = [],
  manualCollections = [],
  onAddSelectedToCollection,
  onBulkAddToCollection,
  onBulkPatchAssets,
  onAssetsPatched,
  onAssetsEdited,
  onBatchExportAssets,
  onBulkExportXmp,
  onBulkRetag,
  onShareAssets,
  onSetLocation,
  onEditDate,
  onOpenCloudApproval,
  onCompareAssets,
  onDeleteAssets,
  onFindSimilar,
  initialScrollTop,
  onScrollTopChange,
  selectedIds: controlledSelectedIds,
  onSelectedIdsChange: controlledOnSelectedIdsChange,
}: TimelineViewProps) {
  const columnsRef = useRef<number>(columns);
  const onColumnsChangeRef = useRef(onColumnsChange);
  columnsRef.current = columns;
  onColumnsChangeRef.current = onColumnsChange;

  const [density, setDensity] = useState<TileDensity>(() => readStoredDensity());
  const densityRef = useRef<TileDensity>(density);
  densityRef.current = density;

  const gridLayoutMode = useAppStore((s) => s.gridLayoutMode);
  const toggleGridLayoutMode = useAppStore((s) => s.toggleGridLayoutMode);
  const badgeOverlayMode = useAppStore((s) => s.badgeOverlayMode);
  const cycleBadgeOverlayMode = useAppStore((s) => s.cycleBadgeOverlayMode);

  const [hoveredYear, setHoveredYear] = useState<number | null>(null);
  const [collectionMenuOpen, setCollectionMenuOpen] = useState(false);
  const [topVisibleAsset, setTopVisibleAsset] = useState<AssetSummary | null>(
    () => assets[0] ?? null,
  );

  // Scrubber pointer drag state
  const scrubberTrackRef = useRef<HTMLDivElement | null>(null);
  const [scrubberDragHud, setScrubberDragHud] = useState<{
    year: number;
    month: number | null;
    count: number;
    yPx: number;
  } | null>(null);
  const scrubberDraggingRef = useRef(false);

  // Multi-select state (controlled when passed from App, uncontrolled in standalone tests)
  const [internalSelectedIds, setInternalSelectedIds] = useState<Set<number>>(() => new Set());
  const isControlledSelection = controlledSelectedIds !== undefined;
  const selectedIds = isControlledSelection ? controlledSelectedIds : internalSelectedIds;
  const setSelectedIds = useCallback(
    (next: Set<number>) => {
      if (controlledOnSelectedIdsChange) {
        controlledOnSelectedIdsChange(next);
      } else {
        setInternalSelectedIds(next);
      }
    },
    [controlledOnSelectedIdsChange],
  );

  // Keep topVisibleAsset synced when assets array resets
  useEffect(() => {
    if (assets.length === 0) {
      setTopVisibleAsset(null);
    } else if (!topVisibleAsset || !assets.some((a) => a.id === topVisibleAsset.id)) {
      setTopVisibleAsset(assets[0] ?? null);
    }
  }, [assets, topVisibleAsset]);

  const applyDensity = useCallback((next: TileDensity) => {
    setDensity(next);
    densityRef.current = next;
    try {
      window.localStorage.setItem(TILE_DENSITY_STORAGE_KEY, next);
    } catch {
      // ignore storage errors
    }
    const approxWidth =
      typeof window !== 'undefined' && window.innerWidth > 0 ? window.innerWidth - 150 : 1280;
    const nextCols = computeTimelineColumns(approxWidth, next);
    if (nextCols !== columnsRef.current) {
      columnsRef.current = nextCols;
      onColumnsChangeRef.current(nextCols);
    }
  }, []);

  const stepDensity = useCallback(
    (direction: 'smaller' | 'larger') => {
      const order: TileDensity[] = ['cozy', 'balanced', 'dense'];
      const curIdx = order.indexOf(densityRef.current);
      const nextIdx =
        direction === 'smaller'
          ? Math.min(order.length - 1, curIdx + 1)
          : Math.max(0, curIdx - 1);
      const next = order[nextIdx];
      if (next && next !== densityRef.current) {
        applyDensity(next);
      }
    },
    [applyDensity],
  );

  // Keyboard shortcuts for Tile Density (- / +), Escape to clear selection,
  // and standalone fallback for V / J / Ctrl+A / batch 0-5 / p / x / u
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.defaultPrevented) return;
      if (isEditableTarget(e.target) || isEditableTarget(document.activeElement)) return;
      if (hasBlockingDialogOpen()) return;

      // Standalone TimelineView fallback when not managed by App's useVimRouter
      if (!isControlledSelection) {
        if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === 'a') {
          if (assets.length > 0) {
            e.preventDefault();
            setSelectedIds(new Set(assets.map((a) => a.id)));
          }
          return;
        }
        if ((e.ctrlKey || e.metaKey) && e.key === 'Backspace' && onDeleteAssets) {
          if (selectedIds.size > 0) {
            e.preventDefault();
            const chosen = assets.filter((a) => selectedIds.has(a.id));
            onDeleteAssets({
              kind: 'selection',
              assetIds: Array.from(selectedIds),
              loadedAssets: chosen,
            });
            return;
          }
          if (filters.quickFilter === 'rejected' && totalCount > 0) {
            e.preventDefault();
            const activeLib =
              filters.libraryId !== null
                ? libraries.find((l) => l.id === filters.libraryId)?.name
                : null;
            onDeleteAssets({
              kind: 'rejected',
              libraryId: filters.libraryId,
              year: filters.year,
              month: filters.month,
              q: filters.q.trim() || null,
              scopeLabel: activeLib ? `Rejected in ${activeLib}` : 'All Rejected Photos',
            });
            return;
          }
        }
        if (!e.ctrlKey && !e.metaKey && !e.altKey) {
          if (e.key === 'v' || e.key === 'V') {
            e.preventDefault();
            toggleGridLayoutMode();
            return;
          }
          if (e.key === 'J') {
            e.preventDefault();
            cycleBadgeOverlayMode();
            return;
          }
          if (selectedIds.size > 0) {
            const ids = Array.from(selectedIds);
            if (e.key >= '0' && e.key <= '5') {
              e.preventDefault();
              const rating = Number(e.key);
              if (onBulkPatchAssets) {
                void onBulkPatchAssets(ids, { rating });
              } else {
                void apiClient
                  .batchPatchAssets({ asset_ids: ids, rating })
                  .then(() => onAssetsPatched?.(ids, { rating }))
                  .catch(() => {});
              }
              return;
            }
            if (e.key === 'p' || e.key === 'x' || e.key === 'u') {
              e.preventDefault();
              const flag: AssetFlag = e.key === 'p' ? 'pick' : e.key === 'x' ? 'reject' : 'none';
              if (onBulkPatchAssets) {
                void onBulkPatchAssets(ids, { flag });
              } else {
                void apiClient
                  .batchPatchAssets({ asset_ids: ids, flag })
                  .then(() => onAssetsPatched?.(ids, { flag }))
                  .catch(() => {});
              }
              return;
            }
          }
        }
      }

      if (e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.key === '-' || e.key === '_') {
        e.preventDefault();
        stepDensity('smaller');
      } else if (e.key === '+' || e.key === '=') {
        e.preventDefault();
        stepDensity('larger');
      } else if (e.key === 'Escape' && selectedIds.size > 0) {
        setSelectedIds(new Set());
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [
    stepDensity,
    selectedIds,
    setSelectedIds,
    isControlledSelection,
    assets,
    toggleGridLayoutMode,
    cycleBadgeOverlayMode,
    onBulkPatchAssets,
    onAssetsPatched,
    onDeleteAssets,
    filters,
    totalCount,
    libraries,
  ]);

  // Group timeline buckets by year descending + calculate proportional weights
  const bucketsByYear = useMemo(() => {
    const map = new Map<number, { year: number; total: number; months: TimelineBucket[] }>();
    for (const b of buckets) {
      let entry = map.get(b.year);
      if (!entry) {
        entry = { year: b.year, total: 0, months: [] };
        map.set(b.year, entry);
      }
      entry.total += b.count;
      entry.months.push(b);
    }
    const list = Array.from(map.values()).sort((a, b) => b.year - a.year);
    for (const item of list) {
      item.months.sort((a, b) => b.month - a.month);
    }
    return list;
  }, [buckets]);

  // Flat sorted buckets (newest first) with cumulative photo-count offsets for proportional scrubbing
  const proportionalBuckets = useMemo(() => {
    const flat: Array<{
      year: number;
      month: number;
      count: number;
      startFraction: number;
      endFraction: number;
    }> = [];
    const sorted = [...buckets].sort((a, b) =>
      a.year !== b.year ? b.year - a.year : b.month - a.month,
    );
    const total = sorted.reduce((sum, b) => sum + Math.max(1, b.count), 0);
    if (total === 0) return flat;
    let acc = 0;
    for (const b of sorted) {
      const weight = Math.max(1, b.count);
      const startFraction = acc / total;
      acc += weight;
      flat.push({
        year: b.year,
        month: b.month,
        count: b.count,
        startFraction,
        endFraction: acc / total,
      });
    }
    return flat;
  }, [buckets]);

  const totalBucketPhotos = useMemo(
    () => bucketsByYear.reduce((sum, g) => sum + Math.max(1, g.total), 0),
    [bucketsByYear],
  );

  const resolveScrubberAtClientY = useCallback(
    (clientY: number) => {
      const track = scrubberTrackRef.current;
      if (!track || proportionalBuckets.length === 0) return null;
      const rect = track.getBoundingClientRect();
      const height = Math.max(1, rect.height);
      const relY = Math.max(0, Math.min(height, clientY - rect.top));
      const fraction = relY / height;
      const match =
        proportionalBuckets.find(
          (b) => fraction >= b.startFraction && fraction <= b.endFraction,
        ) ?? proportionalBuckets[proportionalBuckets.length - 1]!;
      return {
        year: match.year,
        month: match.month,
        count: match.count,
        yPx: relY,
      };
    },
    [proportionalBuckets],
  );

  useEffect(() => {
    const onPointerMove = (e: PointerEvent) => {
      if (!scrubberDraggingRef.current) return;
      const hit = resolveScrubberAtClientY(e.clientY);
      if (hit) {
        setScrubberDragHud(hit);
      }
    };
    const onPointerUp = (e: PointerEvent) => {
      if (!scrubberDraggingRef.current) return;
      scrubberDraggingRef.current = false;
      const hit = resolveScrubberAtClientY(e.clientY);
      setScrubberDragHud(null);
      if (hit) {
        onFiltersChange({
          ...filters,
          year: hit.year,
          month: hit.month,
        });
      }
    };
    window.addEventListener('pointermove', onPointerMove);
    window.addEventListener('pointerup', onPointerUp);
    return () => {
      window.removeEventListener('pointermove', onPointerMove);
      window.removeEventListener('pointerup', onPointerUp);
    };
  }, [resolveScrubberAtClientY, onFiltersChange, filters]);

  // Sticky Month/Year HUD derived from top visible photo
  const topVisibleInfo = useMemo(() => {
    const candidate = topVisibleAsset ?? assets[0] ?? null;
    if (!candidate) return null;
    const info = formatCaptureMonthYear(candidate.captured_at);
    if (!info) return null;
    return {
      label: info.label,
      year: info.year,
    };
  }, [topVisibleAsset, assets]);

  const peopleNameMap = useMemo(() => {
    const m = new Map<number, string>();
    for (const p of peopleList) {
      m.set(p.id, p.name);
    }
    return m;
  }, [peopleList]);

  const emitHybridSearchUpdate = useCallback(
    (next: ActiveHybridSearch) => {
      if (onUpdateHybridSearch) {
        onUpdateHybridSearch(next);
      } else if (!hasActiveHybridCriteria(next) && onClearHybridSearch) {
        onClearHybridSearch();
      }
    },
    [onUpdateHybridSearch, onClearHybridSearch],
  );

  const bestShotsActive = Boolean(
    activeSearch?.min_aesthetic !== null &&
      activeSearch?.min_aesthetic !== undefined &&
      activeSearch.min_aesthetic >= 7,
  );
  const hideClutterActive = Boolean(
    activeSearch?.exclude_clutter && activeSearch?.exclude_blinks,
  );

  const toggleBestShots = () => {
    const base = activeSearch ?? EMPTY_HYBRID_SEARCH;
    emitHybridSearchUpdate({
      ...base,
      min_aesthetic: bestShotsActive ? null : 7,
    });
  };

  const toggleHideClutter = () => {
    const base = activeSearch ?? EMPTY_HYBRID_SEARCH;
    const nextVal = !hideClutterActive;
    emitHybridSearchUpdate({
      ...base,
      exclude_clutter: nextVal,
      exclude_blinks: nextVal,
    });
  };

  const handleShareAllMatching = useCallback(async () => {
    if (!onShareAssets) return;
    const query: Parameters<typeof apiClient.getAssetIds>[0] = {
      library_id: filters.libraryId,
      q: activeSearch?.q.trim() || filters.q.trim() || undefined,
      year: filters.year,
      month: filters.month,
      collapse_bursts: collapseBursts,
    };
    if (filters.quickFilter === 'picks') query.flag = 'pick';
    else if (filters.quickFilter === 'four_plus') query.min_rating = 4;
    else if (filters.quickFilter === 'videos') query.media_type = 'video';
    else if (filters.quickFilter === 'unreviewed') query.flag = 'none';
    else if (filters.quickFilter === 'rejected') query.flag = 'reject';

    if (activeSearch && hasActiveHybridCriteria(activeSearch)) {
      if (activeSearch.country) query.country = activeSearch.country;
      if (activeSearch.city) query.city = activeSearch.city;
      if (activeSearch.min_rating !== null) query.min_rating = activeSearch.min_rating;
      if (activeSearch.media_type) query.media_type = activeSearch.media_type;
      if (activeSearch.person_ids.length > 0) query.person_ids = activeSearch.person_ids;
      if (activeSearch.min_aesthetic !== null) query.min_aesthetic = activeSearch.min_aesthetic;
      if (activeSearch.exclude_blinks) query.exclude_blinks = true;
      if (activeSearch.exclude_clutter) query.exclude_clutter = true;
      if (activeSearch.bbox) query.bbox = activeSearch.bbox;
    }

    try {
      const res = await apiClient.getAssetIds(query);
      if (res.asset_ids.length > 0) {
        onShareAssets(res.asset_ids, `${res.total_count.toLocaleString()} Matching Photos`);
        return;
      }
    } catch {
      // fall back to currently loaded IDs
    }
    if (assets.length > 0) {
      onShareAssets(
        assets.map((a) => a.id),
        `${assets.length.toLocaleString()} Photos`,
      );
    }
  }, [onShareAssets, filters, activeSearch, collapseBursts, assets]);

  // Selection auto-clear key whenever filters / hybrid search / burst mode change
  const selectionResetKey = useMemo(
    () =>
      JSON.stringify({
        filters,
        collapseBursts,
        activeSearch: activeSearch && hasActiveHybridCriteria(activeSearch) ? activeSearch : null,
      }),
    [filters, collapseBursts, activeSearch],
  );

  const quickPills: Array<{ id: QuickFilter; label: string }> = [
    { id: 'all', label: 'All' },
    { id: 'picks', label: 'Picks' },
    { id: 'four_plus', label: '4+ Stars' },
    { id: 'videos', label: 'Videos' },
    { id: 'unreviewed', label: 'Unreviewed' },
    { id: 'rejected', label: 'Rejected' },
  ];

  const hasActiveFilters =
    filters.quickFilter !== 'all' ||
    filters.q.trim().length > 0 ||
    filters.libraryId !== null ||
    filters.year !== null ||
    filters.month !== null;

  return (
    <div className="flex flex-col h-full w-full max-w-full overflow-hidden bg-[var(--mm-bg)] text-[var(--mm-fg)]">
      {/* Compact Top Bar */}
      <header className="shrink-0 min-h-11 py-1.5 md:py-0 md:h-11 px-2.5 md:px-3 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 flex flex-wrap md:flex-nowrap items-center justify-between gap-2 select-none overflow-hidden">
        {/* Left: Count + Quick Filter Pills + 1-Click Quality Pills */}
        <div className="flex items-center gap-2 min-w-0 max-w-full flex-1">
          <span
            className="font-mono-tabular mm-text-xs font-semibold text-[var(--mm-fg-muted)] pr-2 border-r border-[var(--mm-border)] shrink-0"
            data-testid="total-asset-count"
          >
            {totalCount.toLocaleString()}
          </span>

          <nav className="flex items-center gap-1 overflow-x-auto" aria-label="Quick filters">
            {quickPills.map((pill) => {
              const active = filters.quickFilter === pill.id;
              const isRejectedPill = pill.id === 'rejected';
              const displayRejectedCount =
                isRejectedPill && filters.quickFilter === 'rejected'
                  ? totalCount
                  : rejectedCount;
              return (
                <button
                  key={pill.id}
                  type="button"
                  data-testid={`quick-filter-${pill.id}`}
                  onClick={() => onFiltersChange({ ...filters, quickFilter: pill.id })}
                  className={`px-2 py-1 mm-text-xs font-medium mm-radius transition-colors whitespace-nowrap ${
                    active
                      ? isRejectedPill
                        ? 'bg-[var(--mm-danger)]/20 text-[var(--mm-danger)] border border-[var(--mm-danger)]/55'
                        : 'bg-[var(--mm-accent)]/20 text-[var(--mm-accent)] border border-[var(--mm-accent)]/50'
                      : isRejectedPill && displayRejectedCount > 0
                        ? 'text-rose-300 bg-[var(--mm-danger)]/10 hover:bg-[var(--mm-danger)]/18 border border-[var(--mm-danger)]/35'
                        : isRejectedPill
                          ? 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-danger)] hover:bg-[var(--mm-danger)]/10 border border-transparent'
                          : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:bg-[var(--mm-bg)]/60 border border-transparent'
                  }`}
                >
                  {isRejectedPill && displayRejectedCount > 0
                    ? `${pill.label} (${displayRejectedCount.toLocaleString()})`
                    : pill.label}
                </button>
              );
            })}

            {filters.quickFilter === 'rejected' && totalCount > 0 && onDeleteAssets && (
              <button
                type="button"
                data-testid="timeline-delete-all-rejected-btn"
                onClick={() => {
                  const activeLib =
                    filters.libraryId !== null
                      ? libraries.find((l) => l.id === filters.libraryId)?.name
                      : null;
                  const scopeParts = [
                    activeLib ? activeLib : 'All Libraries',
                    filters.year
                      ? `${filters.year}${filters.month ? `-${String(filters.month).padStart(2, '0')}` : ''}`
                      : null,
                    filters.q.trim() ? `matching "${filters.q.trim()}"` : null,
                  ].filter(Boolean);
                  onDeleteAssets({
                    kind: 'rejected',
                    libraryId: filters.libraryId,
                    year: filters.year,
                    month: filters.month,
                    q: filters.q.trim() || null,
                    scopeLabel: `Rejected in ${scopeParts.join(' · ')}`,
                  });
                }}
                title="Delete all rejected photos in this view from disk (Ctrl+Backspace)"
                className="inline-flex items-center gap-1 px-2 py-1 mm-text-xs font-semibold border border-[var(--mm-danger)]/70 bg-[var(--mm-danger)]/15 text-[var(--mm-danger)] hover:bg-[var(--mm-danger)]/25 mm-radius whitespace-nowrap shrink-0"
              >
                <Trash2 className="w-3 h-3" />
                <span>Delete Rejected ({totalCount.toLocaleString()})…</span>
              </button>
            )}

            <span className="h-4 w-px bg-[var(--mm-border)] mx-0.5 shrink-0" aria-hidden="true" />

            <button
              type="button"
              data-testid="quick-best-shots-pill"
              aria-pressed={bestShotsActive}
              onClick={toggleBestShots}
              title="Show highest quality shots (Quality Score 7+)"
              className={`inline-flex items-center gap-1 px-2 py-1 mm-text-xs font-medium mm-radius border transition-colors whitespace-nowrap ${
                bestShotsActive
                  ? 'border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/20 text-[var(--mm-accent)]'
                  : 'border-transparent text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:bg-[var(--mm-bg)]/60'
              }`}
            >
              <Sparkles className="w-3 h-3" />
              <span>Best Shots</span>
            </button>

            <button
              type="button"
              data-testid="quick-hide-clutter-pill"
              aria-pressed={hideClutterActive}
              onClick={toggleHideClutter}
              title="Hide screenshots, clutter, and blinking portraits"
              className={`inline-flex items-center gap-1 px-2 py-1 mm-text-xs font-medium mm-radius border transition-colors whitespace-nowrap ${
                hideClutterActive
                  ? 'border-[var(--mm-warning)]/60 bg-[var(--mm-warning)]/18 text-[var(--mm-warning)]'
                  : 'border-transparent text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:bg-[var(--mm-bg)]/60'
              }`}
            >
              <EyeOff className="w-3 h-3" />
              <span>Hide Clutter</span>
            </button>
          </nav>

          {filters.year !== null && (
            <button
              type="button"
              onClick={() => onFiltersChange({ ...filters, year: null, month: null })}
              className="flex items-center gap-1 px-2 py-0.5 mm-text-xs font-mono-tabular bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] border border-[var(--mm-accent)]/40 mm-radius"
              title="Clear date filter"
            >
              <span>
                {filters.year}
                {filters.month ? `-${String(filters.month).padStart(2, '0')}` : ''}
              </span>
              <X className="w-3 h-3" />
            </button>
          )}
        </div>

        {/* Right: Layout Mode (V), Badge Density (J), Tile Density (-/+), Stack Bursts, Search, Ctrl+K, Briefing, Library, Offline */}
        <div className="flex items-center gap-1.5 md:gap-2 min-w-0 max-w-full w-full md:w-auto md:shrink-0">
          {/* Justified vs Square Toggle (V) */}
          <button
            type="button"
            data-testid="grid-layout-toggle"
            aria-label={
              gridLayoutMode === 'justified'
                ? 'Switch to Square grid (V)'
                : 'Switch to Justified aspect-ratio grid (V)'
            }
            title={
              gridLayoutMode === 'justified'
                ? 'Layout: Justified rows — press V for Square grid'
                : 'Layout: Square grid — press V for Justified rows'
            }
            onClick={toggleGridLayoutMode}
            className="hidden md:inline-flex items-center gap-1 px-2 h-7 mm-text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius shrink-0"
          >
            {gridLayoutMode === 'justified' ? (
              <Rows3 className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
            ) : (
              <LayoutGrid className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
            )}
          </button>

          {/* Badge Overlay Density Toggle (J) */}
          <button
            type="button"
            data-testid="badge-overlay-toggle"
            aria-label={`Tile badges: ${badgeOverlayMode} (press J to cycle)`}
            title={`Tile overlays: ${badgeOverlayMode} (J)`}
            onClick={cycleBadgeOverlayMode}
            className="hidden lg:inline-flex items-center gap-1 px-1.5 h-7 mm-text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius shrink-0"
          >
            <Eye className="w-3 h-3" />
            <span className="capitalize">{badgeOverlayMode}</span>
          </button>

          {/* Tile Density (- / +) */}
          <div
            className="hidden md:inline-flex items-center h-7 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius overflow-hidden shrink-0"
            role="group"
            aria-label="Tile density"
            data-testid="tile-density-control"
          >
            <button
              type="button"
              data-testid="tile-density-decrease"
              aria-label="Smaller tiles (denser grid)"
              title="Smaller tiles (-)"
              disabled={density === 'dense'}
              onClick={() => stepDensity('smaller')}
              className="px-1.5 h-full text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:bg-[var(--mm-bg-elevated)] disabled:opacity-35 transition-colors"
            >
              <Minus className="w-3 h-3" />
            </button>
            <span
              data-testid="tile-density-label"
              className="px-1.5 mm-text-xs font-medium text-[var(--mm-fg-muted)] border-x border-[var(--mm-border)]/70"
            >
              {DENSITY_LABELS[density]}
            </span>
            <button
              type="button"
              data-testid="tile-density-increase"
              aria-label="Larger tiles (cozier grid)"
              title="Larger tiles (+)"
              disabled={density === 'cozy'}
              onClick={() => stepDensity('larger')}
              className="px-1.5 h-full text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:bg-[var(--mm-bg-elevated)] disabled:opacity-35 transition-colors"
            >
              <Plus className="w-3 h-3" />
            </button>
          </div>

          {onToggleCollapseBursts && (
            <button
              type="button"
              onClick={onToggleCollapseBursts}
              aria-pressed={collapseBursts}
              title="Collapse continuous burst shots into stacks"
              className={`hidden lg:inline-flex items-center gap-1 px-2 h-7 mm-text-xs font-medium border mm-radius transition-colors shrink-0 ${
                collapseBursts
                  ? 'border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/18 text-[var(--mm-accent)]'
                  : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
              }`}
            >
              <Layers className="w-3 h-3" />
              <span>Stack Bursts</span>
            </button>
          )}

          {onAddSelectedToCollection && manualCollections.length > 0 && assets[selectedIndex] && (
            <div className="relative">
              <button
                type="button"
                onClick={() => setCollectionMenuOpen((o) => !o)}
                className="inline-flex items-center gap-1 px-2 h-7 mm-text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
                title="Add selected photo to collection"
              >
                <FolderPlus className="w-3 h-3" />
                <span className="hidden xl:inline">Collect</span>
              </button>
              {collectionMenuOpen && (
                <div className="absolute right-0 mt-1 w-48 z-30 border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-xl mm-radius py-1">
                  {manualCollections.map((col) => (
                    <button
                      key={col.id}
                      type="button"
                      onClick={() => {
                        const target = assets[selectedIndex];
                        setCollectionMenuOpen(false);
                        if (target) void onAddSelectedToCollection(col.id, target.id);
                      }}
                      className="w-full px-3 py-1.5 text-left mm-text-xs hover:bg-[var(--mm-bg)] truncate"
                    >
                      {col.name}
                    </button>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* Quick Text Search (/) + Ctrl+K button */}
          <div className="relative flex items-center flex-1 min-w-0 md:flex-none">
            <Search className="w-3.5 h-3.5 text-[var(--mm-fg-muted)] absolute left-2 pointer-events-none" />
            <input
              ref={searchInputRef}
              type="search"
              enterKeyHint="search"
              value={filters.q}
              onChange={(e) => onFiltersChange({ ...filters, q: e.target.value })}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  e.currentTarget.blur();
                }
              }}
              placeholder="Search… (/)"
              aria-label="Search photos"
              className="w-full md:w-48 h-8 md:h-7 pl-7 pr-7 text-base md:text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none text-[var(--mm-fg)] placeholder:text-[var(--mm-fg-muted)] mm-radius"
            />
            {filters.q && (
              <button
                type="button"
                onClick={() => onFiltersChange({ ...filters, q: '' })}
                aria-label="Clear search"
                className="absolute right-1.5 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
              >
                <X className="w-3.5 h-3.5" />
              </button>
            )}
          </div>

          {onOpenCommandSearch && (
            <button
              type="button"
              onClick={onOpenCommandSearch}
              title="Search & Filters (Ctrl+K)"
              className="hidden md:inline-flex items-center px-2 h-7 mm-text-xs font-mono-tabular border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-accent)] mm-radius shrink-0"
            >
              Ctrl+K
            </button>
          )}

          {onOpenBriefing && (
            <button
              type="button"
              onClick={onOpenBriefing}
              data-testid="topbar-briefing-button"
              title="Darkroom Briefing — 100% local (g h)"
              className="inline-flex items-center gap-1 px-2 h-8 md:h-7 mm-text-xs font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] hover:text-[var(--mm-accent)] mm-radius transition-colors shrink-0"
            >
              <Sunrise className="w-3.5 h-3.5 text-[var(--mm-warning)]" />
              <span className="hidden sm:inline">Briefing</span>
            </button>
          )}

          {/* Library Selector */}
          {libraries.length > 0 && (
            <select
              aria-label="Filter by library"
              value={filters.libraryId ?? ''}
              onChange={(e) =>
                onFiltersChange({
                  ...filters,
                  libraryId: e.target.value ? Number(e.target.value) : null,
                })
              }
              className="hidden sm:block h-7 px-2 mm-text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none text-[var(--mm-fg)] mm-radius max-w-[150px] shrink-0"
            >
              <option value="">All Libraries</option>
              {libraries.map((lib) => (
                <option key={lib.id} value={lib.id}>
                  {lib.name}
                </option>
              ))}
            </select>
          )}

          {/* Offline Mode Pill */}
          {offlineMode && (
            <button
              type="button"
              onClick={() => onOpenSettings?.(2)}
              title="Offline Mode active — cloud AI disabled"
              className="flex items-center gap-1 px-2 h-7 mm-text-xs font-medium border border-[var(--mm-warning)]/50 bg-[var(--mm-warning)]/15 text-[var(--mm-warning)] mm-radius"
            >
              <WifiOff className="w-3 h-3" />
              <span>Offline</span>
            </button>
          )}
        </div>
      </header>

      {/* Active Hybrid Search Summary Bar with Per-Chip × Removal */}
      {activeSearch && hasActiveHybridCriteria(activeSearch) && (
        <div
          data-testid="active-hybrid-search-bar"
          className="shrink-0 px-3 py-1.5 border-b border-[var(--mm-accent)]/35 bg-[var(--mm-accent)]/10 flex items-center justify-between gap-2 mm-text-xs"
        >
          <div className="flex items-center gap-1.5 flex-wrap min-w-0">
            <span className="font-semibold text-[var(--mm-accent)] uppercase text-[0.6875rem] mr-0.5">
              {formatSearchMode(searchMeta?.mode ?? activeSearch.mode)} search
            </span>

            {activeSearch.q.trim() && (
              <span
                data-testid="active-chip-q"
                className="inline-flex items-center gap-1 px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded mm-text-xs"
              >
                <span>&ldquo;{activeSearch.q.trim()}&rdquo;</span>
                <button
                  type="button"
                  data-testid="remove-chip-q"
                  aria-label="Remove query filter"
                  onClick={() => emitHybridSearchUpdate({ ...activeSearch, q: '' })}
                  className="text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                >
                  <X className="w-2.5 h-2.5" />
                </button>
              </span>
            )}

            {activeSearch.person_ids.map((pid) => {
              const label = peopleNameMap.get(pid) ?? `Person #${pid}`;
              return (
                <span
                  key={`person-${pid}`}
                  data-testid={`active-chip-person-${pid}`}
                  className="inline-flex items-center gap-1 px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded mm-text-xs"
                >
                  <span>Person: {label}</span>
                  <button
                    type="button"
                    data-testid={`remove-chip-person-${pid}`}
                    aria-label={`Remove ${label} filter`}
                    onClick={() =>
                      emitHybridSearchUpdate({
                        ...activeSearch,
                        person_ids: activeSearch.person_ids.filter((id) => id !== pid),
                      })
                    }
                    className="text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                  >
                    <X className="w-2.5 h-2.5" />
                  </button>
                </span>
              );
            })}

            {activeSearch.country && (
              <span
                data-testid="active-chip-country"
                className="inline-flex items-center gap-1 px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded mm-text-xs"
              >
                <span>Country: {activeSearch.country}</span>
                <button
                  type="button"
                  data-testid="remove-chip-country"
                  aria-label="Remove country filter"
                  onClick={() => emitHybridSearchUpdate({ ...activeSearch, country: null })}
                  className="text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                >
                  <X className="w-2.5 h-2.5" />
                </button>
              </span>
            )}

            {activeSearch.city && (
              <span
                data-testid="active-chip-city"
                className="inline-flex items-center gap-1 px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded mm-text-xs"
              >
                <span>City: {activeSearch.city}</span>
                <button
                  type="button"
                  data-testid="remove-chip-city"
                  aria-label="Remove city filter"
                  onClick={() => emitHybridSearchUpdate({ ...activeSearch, city: null })}
                  className="text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                >
                  <X className="w-2.5 h-2.5" />
                </button>
              </span>
            )}

            {activeSearch.camera && (
              <span
                data-testid="active-chip-camera"
                className="inline-flex items-center gap-1 px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded mm-text-xs"
              >
                <span>Camera: {activeSearch.camera}</span>
                <button
                  type="button"
                  data-testid="remove-chip-camera"
                  aria-label="Remove camera filter"
                  onClick={() => emitHybridSearchUpdate({ ...activeSearch, camera: null })}
                  className="text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                >
                  <X className="w-2.5 h-2.5" />
                </button>
              </span>
            )}

            {activeSearch.lens && (
              <span
                data-testid="active-chip-lens"
                className="inline-flex items-center gap-1 px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded mm-text-xs"
              >
                <span>Lens: {activeSearch.lens}</span>
                <button
                  type="button"
                  data-testid="remove-chip-lens"
                  aria-label="Remove lens filter"
                  onClick={() => emitHybridSearchUpdate({ ...activeSearch, lens: null })}
                  className="text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                >
                  <X className="w-2.5 h-2.5" />
                </button>
              </span>
            )}

            {activeSearch.tag && (
              <span
                data-testid="active-chip-tag"
                className="inline-flex items-center gap-1 px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded mm-text-xs"
              >
                <span>#{activeSearch.tag}</span>
                <button
                  type="button"
                  data-testid="remove-chip-tag"
                  aria-label="Remove tag filter"
                  onClick={() => emitHybridSearchUpdate({ ...activeSearch, tag: null })}
                  className="text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                >
                  <X className="w-2.5 h-2.5" />
                </button>
              </span>
            )}

            {(activeSearch.year_min !== null || activeSearch.year_max !== null) && (
              <span
                data-testid="active-chip-year"
                className="inline-flex items-center gap-1 px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded mm-text-xs font-mono-tabular"
              >
                <span>
                  Year:{' '}
                  {activeSearch.year_min !== null && activeSearch.year_max !== null
                    ? activeSearch.year_min === activeSearch.year_max
                      ? `${activeSearch.year_min}`
                      : `${activeSearch.year_min}–${activeSearch.year_max}`
                    : activeSearch.year_min !== null
                      ? `${activeSearch.year_min}+`
                      : `≤${activeSearch.year_max}`}
                </span>
                <button
                  type="button"
                  data-testid="remove-chip-year"
                  aria-label="Remove year filter"
                  onClick={() =>
                    emitHybridSearchUpdate({ ...activeSearch, year_min: null, year_max: null })
                  }
                  className="text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                >
                  <X className="w-2.5 h-2.5" />
                </button>
              </span>
            )}

            {activeSearch.min_rating !== null && (
              <span
                data-testid="active-chip-rating"
                className="inline-flex items-center gap-1 px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded mm-text-xs"
              >
                <span>{activeSearch.min_rating}+ ★</span>
                <button
                  type="button"
                  data-testid="remove-chip-rating"
                  aria-label="Remove rating filter"
                  onClick={() => emitHybridSearchUpdate({ ...activeSearch, min_rating: null })}
                  className="text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                >
                  <X className="w-2.5 h-2.5" />
                </button>
              </span>
            )}

            {activeSearch.media_type && (
              <span
                data-testid="active-chip-media_type"
                className="inline-flex items-center gap-1 px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded mm-text-xs"
              >
                <span>Media: {activeSearch.media_type}</span>
                <button
                  type="button"
                  data-testid="remove-chip-media_type"
                  aria-label="Remove media type filter"
                  onClick={() => emitHybridSearchUpdate({ ...activeSearch, media_type: null })}
                  className="text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                >
                  <X className="w-2.5 h-2.5" />
                </button>
              </span>
            )}

            {activeSearch.quality_sharpness && (
              <span
                data-testid="active-chip-sharpness"
                className="inline-flex items-center gap-1 px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded mm-text-xs"
              >
                <span>Sharpness: {activeSearch.quality_sharpness}</span>
                <button
                  type="button"
                  data-testid="remove-chip-sharpness"
                  aria-label="Remove sharpness filter"
                  onClick={() =>
                    emitHybridSearchUpdate({ ...activeSearch, quality_sharpness: null })
                  }
                  className="text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                >
                  <X className="w-2.5 h-2.5" />
                </button>
              </span>
            )}

            {activeSearch.quality_exposure && (
              <span
                data-testid="active-chip-exposure"
                className="inline-flex items-center gap-1 px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded mm-text-xs"
              >
                <span>Exposure: {activeSearch.quality_exposure}</span>
                <button
                  type="button"
                  data-testid="remove-chip-exposure"
                  aria-label="Remove exposure filter"
                  onClick={() =>
                    emitHybridSearchUpdate({ ...activeSearch, quality_exposure: null })
                  }
                  className="text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                >
                  <X className="w-2.5 h-2.5" />
                </button>
              </span>
            )}

            {activeSearch.min_aesthetic !== null && (
              <span
                data-testid="active-chip-min_aesthetic"
                className="inline-flex items-center gap-1 px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-accent)]/50 text-[var(--mm-accent)] rounded mm-text-xs"
              >
                <span>Quality {activeSearch.min_aesthetic}+</span>
                <button
                  type="button"
                  data-testid="remove-chip-min_aesthetic"
                  aria-label="Remove quality score filter"
                  onClick={() => emitHybridSearchUpdate({ ...activeSearch, min_aesthetic: null })}
                  className="text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                >
                  <X className="w-2.5 h-2.5" />
                </button>
              </span>
            )}

            {activeSearch.exclude_blinks && (
              <span
                data-testid="active-chip-exclude_blinks"
                className="inline-flex items-center gap-1 px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-warning)]/50 text-[var(--mm-warning)] rounded mm-text-xs"
              >
                <span>Blinks Hidden</span>
                <button
                  type="button"
                  data-testid="remove-chip-exclude_blinks"
                  aria-label="Remove hide blinks filter"
                  onClick={() => emitHybridSearchUpdate({ ...activeSearch, exclude_blinks: false })}
                  className="text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                >
                  <X className="w-2.5 h-2.5" />
                </button>
              </span>
            )}

            {activeSearch.exclude_clutter && (
              <span
                data-testid="active-chip-exclude_clutter"
                className="inline-flex items-center gap-1 px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded mm-text-xs"
              >
                <span>Clutter Hidden</span>
                <button
                  type="button"
                  data-testid="remove-chip-exclude_clutter"
                  aria-label="Remove hide clutter filter"
                  onClick={() =>
                    emitHybridSearchUpdate({ ...activeSearch, exclude_clutter: false })
                  }
                  className="text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                >
                  <X className="w-2.5 h-2.5" />
                </button>
              </span>
            )}

            {activeSearch.bbox && (
              <span
                data-testid="timeline-map-area-pill"
                className="inline-flex items-center gap-1 px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-accent)]/60 text-[var(--mm-accent)] rounded mm-text-xs"
              >
                <MapPin className="w-3 h-3" />
                <span>Map Area</span>
                <button
                  type="button"
                  data-testid="remove-chip-bbox"
                  aria-label="Remove map area filter"
                  onClick={() => emitHybridSearchUpdate({ ...activeSearch, bbox: null })}
                  className="text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                >
                  <X className="w-2.5 h-2.5" />
                </button>
              </span>
            )}

            {searchMeta && (
              <span className="inline-flex items-center gap-1 font-mono-tabular mm-text-xs text-[var(--mm-fg-muted)]">
                <Clock className="w-3 h-3" />
                {searchMeta.queryMs.toFixed(1)} ms
              </span>
            )}
          </div>
          <div className="flex items-center gap-1.5 shrink-0">
            {onOpenCommandSearch && (
              <button
                type="button"
                onClick={onOpenCommandSearch}
                className="px-2 py-0.5 mm-text-xs border border-[var(--mm-border)] bg-[var(--mm-bg)] hover:border-[var(--mm-accent)] rounded"
              >
                Edit / Save Collection
              </button>
            )}
            {(onClearHybridSearch || onUpdateHybridSearch) && (
              <button
                type="button"
                data-testid="clear-all-hybrid-search"
                onClick={() => {
                  if (onClearHybridSearch) {
                    onClearHybridSearch();
                  } else {
                    emitHybridSearchUpdate(EMPTY_HYBRID_SEARCH);
                  }
                }}
                className="inline-flex items-center gap-1 px-2 py-0.5 mm-text-xs border border-[var(--mm-border)] bg-[var(--mm-bg)] hover:border-[var(--mm-danger)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] rounded"
              >
                <X className="w-3 h-3" />
                <span>Clear all</span>
              </button>
            )}
          </div>
        </div>
      )}

      {/* Main Content Area: Shared Virtualized Grid + Right-edge Proportional Date Scrubber */}
      <div className="flex-1 flex min-h-0 relative">
        {!loading && libraries.length === 0 ? (
          <div className="flex-1 flex items-center justify-center p-6">
            <div className="max-w-md w-full border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 p-6 mm-radius text-center space-y-4">
              <div className="w-11 h-11 mx-auto rounded-full bg-[var(--mm-accent)]/15 border border-[var(--mm-accent)]/40 flex items-center justify-center">
                <Camera className="w-5 h-5 text-[var(--mm-accent)]" />
              </div>
              <div className="space-y-1.5">
                <h1 className="mm-text-md font-semibold text-[var(--mm-fg)]">
                  Welcome to Mirrormere
                </h1>
                <p className="mm-text-xs text-[var(--mm-fg-muted)] leading-relaxed">
                  Add a photo folder to start indexing locally. Your original files are opened
                  strictly read-only and never modified.
                </p>
              </div>
              <button
                type="button"
                onClick={() => onOpenSettings?.(0)}
                className="inline-flex items-center gap-2 px-4 py-2 mm-text-xs font-medium bg-[var(--mm-accent)] text-[var(--mm-accent-fg)] hover:opacity-90 transition-opacity mm-radius"
              >
                <FolderPlus className="w-4 h-4" />
                <span>Add Photo Folder</span>
              </button>
            </div>
          </div>
        ) : !loading && assets.length === 0 ? (
          <div className="flex-1 flex items-center justify-center p-6">
            <div className="text-center space-y-3 max-w-sm">
              <p className="mm-text-base font-medium text-[var(--mm-fg)]">
                {hasActiveFilters ? 'No photos match your current filters' : 'No photos indexed yet'}
              </p>
              <p className="mm-text-xs text-[var(--mm-fg-muted)]">
                {hasActiveFilters
                  ? 'Try adjusting your quick filter, search query, or date selection.'
                  : 'Run a scan from Settings → Libraries & Storage or open Background Tasks.'}
              </p>
              {hasActiveFilters && (
                <button
                  type="button"
                  onClick={() =>
                    onFiltersChange({
                      quickFilter: 'all',
                      q: '',
                      libraryId: null,
                      year: null,
                      month: null,
                    })
                  }
                  className="px-3 py-1.5 mm-text-xs border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] hover:border-[var(--mm-accent)] text-[var(--mm-fg)] mm-radius"
                >
                  Clear all filters
                </button>
              )}
            </div>
          </div>
        ) : (
          <VirtualizedPhotoGrid
            assets={assets}
            selectedIndex={selectedIndex}
            selectedIds={selectedIds}
            onSelectIndex={onSelectIndex}
            onOpenAsset={onOpenAsset}
            onSelectedIdsChange={setSelectedIds}
            columns={columns}
            onColumnsChange={onColumnsChange}
            density={density}
            groupByDay={true}
            selectionResetKey={selectionResetKey}
            hasMore={hasMore}
            loading={loading}
            loadingMore={loadingMore}
            onLoadMore={onLoadMore}
            jumpSignal={jumpSignal}
            initialScrollTop={initialScrollTop}
            onScrollTopChange={onScrollTopChange}
            onTopVisibleAssetChange={setTopVisibleAsset}
            onFindSimilar={onFindSimilar}
            scrollerTestId="timeline-grid-scroller"
            tileTestIdPrefix="asset-tile"
            selectTestIdPrefix="tile-select"
            starTestIdPrefix="tile-stars"
          />
        )}

        {/* Floating Sticky Month/Year Date HUD */}
        {topVisibleInfo && (
          <div
            data-testid="timeline-sticky-date-hud"
            aria-live="off"
            className="pointer-events-none absolute top-2.5 right-20 z-20 inline-flex items-center gap-1.5 px-2.5 py-1 mm-text-xs font-medium bg-[var(--mm-bg-elevated)]/90 backdrop-blur-xs border border-[var(--mm-border)] shadow-md mm-radius text-[var(--mm-fg)]"
          >
            <Calendar className="w-3 h-3 text-[var(--mm-accent)]" />
            <span>{topVisibleInfo.label}</span>
          </div>
        )}

        {/* Floating Batch Develop & Bulk Action Bar */}
        <BatchDevelopBar
          assets={assets}
          selectedIds={selectedIds}
          totalMatchingCount={totalCount}
          sourceContext="timeline"
          onSelectAllLoaded={() => setSelectedIds(new Set(assets.map((a) => a.id)))}
          onClearSelection={() => setSelectedIds(new Set())}
          onBulkPatchAssets={onBulkPatchAssets}
          onAssetsPatched={onAssetsPatched}
          onAssetsEdited={onAssetsEdited}
          manualCollections={manualCollections}
          onBulkAddToCollection={onBulkAddToCollection}
          onBatchExportAssets={onBatchExportAssets}
          onBulkExportXmp={onBulkExportXmp}
          onBulkRetag={onBulkRetag}
          onShareAssets={onShareAssets}
          onShareAllMatching={onShareAssets ? handleShareAllMatching : undefined}
          onSetLocation={onSetLocation}
          onEditDate={onEditDate}
          onOpenCloudApproval={onOpenCloudApproval}
          onCompareAssets={onCompareAssets}
          onDeleteAssets={
            onDeleteAssets
              ? (chosen) =>
                  onDeleteAssets({
                    kind: 'selection',
                    assetIds: chosen.map((a) => a.id),
                    loadedAssets: chosen,
                  })
              : undefined
          }
        />

        {/* Right-edge Photo-Count-Proportional Draggable Date Scrubber */}
        {bucketsByYear.length > 0 && (
          <aside
            aria-label="Date scrubber"
            data-testid="date-scrubber"
            className="relative shrink-0 w-[68px] border-l border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/40 overflow-y-auto py-2 px-1 flex flex-col items-center gap-1 select-none"
          >
            <button
              type="button"
              onClick={() => onFiltersChange({ ...filters, year: null, month: null })}
              className={`w-full py-0.5 mm-text-xs font-mono-tabular rounded transition-colors shrink-0 ${
                filters.year === null
                  ? 'bg-[var(--mm-accent)]/20 text-[var(--mm-accent)] font-semibold'
                  : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
              }`}
            >
              All
            </button>

            {/* Draggable proportional rail */}
            <div
              ref={scrubberTrackRef}
              data-testid="date-scrubber-track"
              onPointerDown={(e) => {
                if ((e.target as HTMLElement).closest('button')) return;
                scrubberDraggingRef.current = true;
                const hit = resolveScrubberAtClientY(e.clientY);
                if (hit) setScrubberDragHud(hit);
              }}
              className="w-full flex-1 flex flex-col items-center gap-1 cursor-ns-resize"
            >
              {bucketsByYear.map((group) => {
                const yearActive = filters.year === group.year;
                const scrollActive = topVisibleInfo?.year === group.year;
                const showMonths = yearActive || hoveredYear === group.year;
                const proportion = totalBucketPhotos > 0 ? group.total / totalBucketPhotos : 0;
                const barWidthPct = Math.max(18, Math.min(100, Math.round(proportion * 100)));

                return (
                  <div
                    key={group.year}
                    data-photo-count={group.total}
                    data-proportion={proportion.toFixed(3)}
                    style={{ flexGrow: Math.max(1, Math.round(proportion * 100)) }}
                    className="w-full flex flex-col items-center min-h-[26px]"
                    onMouseEnter={() => setHoveredYear(group.year)}
                    onMouseLeave={() => setHoveredYear((cur) => (cur === group.year ? null : cur))}
                  >
                    <button
                      type="button"
                      data-active-scroll-year={scrollActive ? 'true' : 'false'}
                      onClick={() =>
                        onFiltersChange({
                          ...filters,
                          year: group.year,
                          month: null,
                        })
                      }
                      title={`${group.year}: ${group.total.toLocaleString()} items`}
                      className={`w-full py-0.5 mm-text-xs font-mono-tabular rounded transition-colors flex flex-col items-center gap-0.5 ${
                        yearActive && filters.month === null
                          ? 'bg-[var(--mm-accent)] text-[var(--mm-accent-fg)] font-semibold'
                          : yearActive
                            ? 'text-[var(--mm-accent)] font-semibold'
                            : scrollActive
                              ? 'bg-[var(--mm-accent)]/20 text-[var(--mm-accent)] font-semibold'
                              : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:bg-[var(--mm-bg)]/60'
                      }`}
                    >
                      <span>{group.year}</span>
                      <span
                        className="h-0.5 rounded-full bg-current opacity-45"
                        style={{ width: `${barWidthPct}%` }}
                        aria-hidden="true"
                      />
                    </button>

                    {showMonths && (
                      <div className="w-full flex flex-col gap-0.5 my-0.5 pl-1 border-l border-[var(--mm-border)]">
                        {group.months.map((m) => {
                          const monthActive = yearActive && filters.month === m.month;
                          return (
                            <button
                              key={`${m.year}-${m.month}`}
                              type="button"
                              onClick={() =>
                                onFiltersChange({
                                  ...filters,
                                  year: m.year,
                                  month: m.month,
                                })
                              }
                              title={`${MONTH_NAMES[m.month - 1] ?? m.month} ${m.year}: ${m.count.toLocaleString()}`}
                              className={`w-full py-0.5 text-[0.6875rem] font-mono-tabular text-center rounded transition-colors ${
                                monthActive
                                  ? 'bg-[var(--mm-accent)]/25 text-[var(--mm-accent)] font-semibold'
                                  : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                              }`}
                            >
                              {MONTH_NAMES[m.month - 1] ?? m.month}
                            </button>
                          );
                        })}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>

            {scrubberDragHud && (
              <div
                data-testid="date-scrubber-drag-hud"
                style={{ top: `${Math.max(8, scrubberDragHud.yPx + 24)}px` }}
                className="pointer-events-none fixed right-20 z-40 px-2.5 py-1 mm-text-xs font-mono-tabular font-semibold bg-[var(--mm-accent)] text-[var(--mm-accent-fg)] shadow-xl mm-radius whitespace-nowrap"
              >
                {scrubberDragHud.month
                  ? `${MONTH_NAMES[scrubberDragHud.month - 1] ?? scrubberDragHud.month} ${scrubberDragHud.year}`
                  : scrubberDragHud.year}
                {' · '}
                {scrubberDragHud.count.toLocaleString()}
              </div>
            )}
          </aside>
        )}
      </div>
    </div>
  );
}
