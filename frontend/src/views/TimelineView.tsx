import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useVirtualizer } from '@tanstack/react-virtual';
import {
  Calendar,
  Camera,
  Check,
  Clock,
  Columns2,
  EyeOff,
  FileCode2,
  Film,
  Flag,
  FolderPlus,
  Images,
  Layers,
  MapPin,
  Minus,
  Plus,
  RefreshCw,
  Search,
  Share2,
  Sparkles,
  Star,
  Sunrise,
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
import type { CloudApprovalLaunch } from '../components/CloudApprovalModal';
import { StarRatingBadge } from '../components/StarRatingBadge';
import {
  type ActiveHybridSearch,
  EMPTY_HYBRID_SEARCH,
  hasActiveHybridCriteria,
} from '../components/SearchCommandBar';
import { formatSearchMode, formatTimestampMmSs } from '../utils/labels';

export type QuickFilter = 'all' | 'picks' | 'four_plus' | 'videos' | 'unreviewed';
export type TileDensity = 'cozy' | 'balanced' | 'dense';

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
  onBulkExportXmp?: (assetIds: number[]) => void;
  onBulkRetag?: (assetIds: number[]) => Promise<void> | void;
  onShareAssets?: (assetIds: number[], title?: string) => void;
  onSetLocation?: (assets: AssetSummary[]) => void;
  onEditDate?: (assets: AssetSummary[]) => void;
  onOpenCloudApproval?: (launch: CloudApprovalLaunch) => void;
  onCompareAssets?: (assets: AssetSummary[]) => void;
  onFindSimilar?: (asset: AssetSummary) => void;
  initialScrollTop?: number;
  onScrollTopChange?: (scrollTop: number) => void;
}

const MONTH_NAMES = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const FULL_MONTH_NAMES = [
  'January',
  'February',
  'March',
  'April',
  'May',
  'June',
  'July',
  'August',
  'September',
  'October',
  'November',
  'December',
];
const TILE_DENSITY_STORAGE_KEY = 'mirrormere.timeline.density';
const DENSITY_LABELS: Record<TileDensity, string> = {
  cozy: 'Cozy',
  balanced: 'Balanced',
  dense: 'Dense',
};
const HORIZONTAL_PADDING_PX = 24; // px-3 (12px left + 12px right)
const WIDTH_JITTER_THRESHOLD_PX = 2;

let lastMeasuredContainerWidth = 1280;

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

export function computeTimelineColumns(
  clientWidth: number,
  density: TileDensity = 'balanced',
): number {
  const safeWidth = Math.max(320, Math.round(clientWidth));
  const targetTilePx = safeWidth >= 2200 ? 250 : safeWidth >= 1400 ? 220 : 190;
  const base = Math.max(2, Math.min(12, Math.floor((safeWidth - HORIZONTAL_PADDING_PX) / targetTilePx)));
  if (density === 'cozy') return Math.max(2, base - 2);
  if (density === 'dense') return Math.min(12, base + 2);
  return base;
}

function readScrollerWidth(el: HTMLElement, entry?: ResizeObserverEntry): number {
  if (el.clientWidth > 0) {
    return Math.round(el.clientWidth);
  }
  if (entry && entry.contentRect.width > 0) {
    // ResizeObserver contentRect excludes px-3 horizontal padding; normalize to clientWidth box
    return Math.round(entry.contentRect.width + HORIZONTAL_PADDING_PX);
  }
  return 0;
}

const observeTimelineElementRect = (
  instance: { scrollElement: HTMLElement | null },
  cb: (rect: { width: number; height: number }) => void,
) => {
  const el = instance.scrollElement;
  if (!el) return;
  let lastW = -1;
  let lastH = -1;
  const emit = () => {
    const rect = el.getBoundingClientRect();
    const hasBox = rect.width > 0 || rect.height > 0;
    const width = hasBox ? Math.round(rect.width) : 1200;
    const height = hasBox ? Math.round(rect.height) : 800;
    if (width !== lastW || height !== lastH) {
      lastW = width;
      lastH = height;
      cb({ width, height });
    }
  };
  emit();
  if (typeof ResizeObserver !== 'undefined') {
    const ro = new ResizeObserver(emit);
    ro.observe(el);
    return () => ro.disconnect();
  }
  return undefined;
};

function formatDuration(sec?: number | null): string {
  if (sec === undefined || sec === null || !Number.isFinite(sec)) return 'VIDEO';
  const total = Math.max(0, Math.round(sec));
  const m = Math.floor(total / 60);
  const s = total % 60;
  return `${m}:${String(s).padStart(2, '0')}`;
}

function formatShortDate(iso: string | null): string {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 10);
  return `${MONTH_NAMES[d.getUTCMonth()] ?? ''} ${d.getUTCDate()}, ${d.getUTCFullYear()}`;
}

function placeholderBg(color: string | null): string {
  if (color && /^#[0-9a-fA-F]{3,8}$/.test(color.trim())) {
    return color.trim();
  }
  return 'var(--mm-bg-elevated)';
}

export function TimelineView({
  assets,
  totalCount,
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
  onBulkExportXmp,
  onBulkRetag,
  onShareAssets,
  onSetLocation,
  onEditDate,
  onOpenCloudApproval,
  onCompareAssets,
  onFindSimilar,
  initialScrollTop,
  onScrollTopChange,
}: TimelineViewProps) {
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const [containerWidth, setContainerWidth] = useState<number>(() => lastMeasuredContainerWidth);
  const containerWidthRef = useRef<number>(containerWidth);
  const columnsRef = useRef<number>(columns);
  const onColumnsChangeRef = useRef(onColumnsChange);
  columnsRef.current = columns;
  onColumnsChangeRef.current = onColumnsChange;

  const [density, setDensity] = useState<TileDensity>(() => readStoredDensity());
  const densityRef = useRef<TileDensity>(density);
  densityRef.current = density;

  const [hoveredYear, setHoveredYear] = useState<number | null>(null);
  const [collectionMenuOpen, setCollectionMenuOpen] = useState(false);
  const [videoScrub, setVideoScrub] = useState<{
    assetId: number;
    frameIndex: number;
    timeSec: number;
    pct: number;
  } | null>(null);

  // Multi-select & bulk action state
  const [selectedIds, setSelectedIds] = useState<Set<number>>(() => new Set());
  const [lastClickedIndex, setLastClickedIndex] = useState<number | null>(null);
  const [bulkBusy, setBulkBusy] = useState(false);
  const [bulkFeedback, setBulkFeedback] = useState<string | null>(null);
  const [bulkCollectionOpen, setBulkCollectionOpen] = useState(false);
  const [fetchedCollections, setFetchedCollections] = useState<CollectionOut[] | null>(null);

  const restoredScrollRef = useRef(false);
  const latestScrollTopRef = useRef<number>(initialScrollTop ?? 0);
  const onScrollTopChangeRef = useRef(onScrollTopChange);
  onScrollTopChangeRef.current = onScrollTopChange;

  const hasScrollContainer = loading || (libraries.length > 0 && assets.length > 0);

  const applyDensity = useCallback((next: TileDensity) => {
    setDensity(next);
    densityRef.current = next;
    try {
      window.localStorage.setItem(TILE_DENSITY_STORAGE_KEY, next);
    } catch {
      // ignore storage errors
    }
    const nextCols = computeTimelineColumns(containerWidthRef.current, next);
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

  // Keyboard shortcuts for Tile Density (- / +) and Escape to clear multi-select
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      if (isEditableTarget(e.target)) return;
      if (e.key === '-' || e.key === '_') {
        e.preventDefault();
        stepDensity('smaller');
      } else if (e.key === '+' || e.key === '=') {
        e.preventDefault();
        stepDensity('larger');
      } else if (e.key === 'Escape' && selectedIds.size > 0) {
        setSelectedIds(new Set());
        setLastClickedIndex(null);
        setBulkCollectionOpen(false);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [stepDensity, selectedIds.size]);

  // Responsive column sizing for 6K@2x HiDPI down to compact laptops.
  // Measure synchronously before paint and always use a consistent width box
  // (clientWidth / padding-box) so ResizeObserver never oscillates across column breakpoints.
  useLayoutEffect(() => {
    const el = scrollRef.current;
    if (!el) return;

    const applyWidth = (measured: number, force = false) => {
      if (measured <= 0) return;
      const prev = containerWidthRef.current;
      if (!force && Math.abs(measured - prev) <= WIDTH_JITTER_THRESHOLD_PX) {
        return;
      }
      containerWidthRef.current = measured;
      lastMeasuredContainerWidth = measured;
      setContainerWidth(measured);
      const nextCols = computeTimelineColumns(measured, densityRef.current);
      if (nextCols !== columnsRef.current) {
        columnsRef.current = nextCols;
        onColumnsChangeRef.current(nextCols);
      }
    };

    const initialWidth = readScrollerWidth(el);
    if (initialWidth > 0) {
      applyWidth(initialWidth, true);
    }

    if (typeof ResizeObserver !== 'undefined') {
      const ro = new ResizeObserver((entries) => {
        const entry = entries[0];
        const measured = readScrollerWidth(el, entry);
        if (measured > 0) {
          applyWidth(measured);
        }
      });
      ro.observe(el);
      return () => ro.disconnect();
    }
    return undefined;
  }, [hasScrollContainer]);

  // Restore saved scrollTop across view switches
  useLayoutEffect(() => {
    const el = scrollRef.current;
    if (!el || restoredScrollRef.current) return;
    if (initialScrollTop !== undefined && initialScrollTop > 0 && assets.length > 0) {
      el.scrollTop = initialScrollTop;
      latestScrollTopRef.current = initialScrollTop;
      restoredScrollRef.current = true;
    }
  }, [initialScrollTop, assets.length, hasScrollContainer]);

  // Report latest scrollTop on unmount
  useEffect(() => {
    return () => {
      onScrollTopChangeRef.current?.(latestScrollTopRef.current);
    };
  }, []);

  const rowCount = Math.ceil(assets.length / Math.max(1, columns));
  const gap = 8;
  const tileSize = Math.max(
    140,
    Math.floor(
      (Math.max(containerWidth, 640) - HORIZONTAL_PADDING_PX - gap * (columns - 1)) /
        Math.max(1, columns),
    ),
  );
  const rowHeight = tileSize + gap;

  const getScrollElement = useCallback(() => scrollRef.current, []);
  const estimateSize = useCallback(() => rowHeight, [rowHeight]);

  const virtualizer = useVirtualizer({
    count: rowCount,
    getScrollElement,
    estimateSize,
    overscan: 4,
    initialRect: { width: 1200, height: 800 },
    observeElementRect: observeTimelineElementRect,
  });

  // Trigger measurement refresh synchronously before paint when tileSize changes
  useLayoutEffect(() => {
    virtualizer.measure();
  }, [rowHeight, virtualizer]);

  const virtualRows = virtualizer.getVirtualItems();

  // Keyset infinite loading when nearing bottom
  useEffect(() => {
    const lastRow = virtualRows[virtualRows.length - 1];
    if (!lastRow) return;
    if (lastRow.index >= rowCount - 3 && hasMore && !loadingMore && !loading) {
      onLoadMore();
    }
  }, [virtualRows, rowCount, hasMore, loadingMore, loading, onLoadMore]);

  // Keep keyboard-selected row scrolled into view only when selection actually changes
  const prevSelectedIndexRef = useRef<number>(selectedIndex);
  useEffect(() => {
    if (prevSelectedIndexRef.current === selectedIndex) return;
    prevSelectedIndexRef.current = selectedIndex;
    if (assets.length === 0 || selectedIndex < 0) return;
    const targetRow = Math.floor(selectedIndex / Math.max(1, columns));
    if (targetRow >= 0 && targetRow < rowCount) {
      virtualizer.scrollToIndex(targetRow, { align: 'auto' });
    }
  }, [selectedIndex, columns, rowCount, assets.length, virtualizer]);

  // Handle explicit gg / G jump signals
  useEffect(() => {
    if (!jumpSignal || rowCount === 0) return;
    if (jumpSignal.type === 'top') {
      virtualizer.scrollToIndex(0, { align: 'start' });
    } else {
      virtualizer.scrollToIndex(rowCount - 1, { align: 'end' });
    }
  }, [jumpSignal, rowCount, virtualizer]);

  // Group timeline buckets by year descending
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

  // Sticky Month/Year HUD derived from top visible virtual row
  const topVisibleInfo = useMemo(() => {
    if (assets.length === 0) return null;
    const firstRowIdx = virtualRows[0]?.index ?? 0;
    const rowStart = firstRowIdx * Math.max(1, columns);
    const candidate = assets[rowStart] ?? assets[0];
    if (!candidate?.captured_at) return null;
    const d = new Date(candidate.captured_at);
    if (Number.isNaN(d.getTime())) return null;
    const monthName = FULL_MONTH_NAMES[d.getUTCMonth()] ?? '';
    const year = d.getUTCFullYear();
    return {
      label: `${monthName} ${year}`,
      year,
    };
  }, [assets, virtualRows, columns]);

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

  // Multi-select helpers
  const toggleAssetSelected = useCallback(
    (itemIndex: number, shiftKey: boolean) => {
      const target = assets[itemIndex];
      if (!target) return;
      setSelectedIds((prev) => {
        const next = new Set(prev);
        if (shiftKey) {
          const anchor = lastClickedIndex ?? (selectedIndex >= 0 ? selectedIndex : itemIndex);
          const lo = Math.max(0, Math.min(anchor, itemIndex));
          const hi = Math.min(assets.length - 1, Math.max(anchor, itemIndex));
          for (let i = lo; i <= hi; i += 1) {
            const a = assets[i];
            if (a) next.add(a.id);
          }
        } else if (next.has(target.id)) {
          next.delete(target.id);
        } else {
          next.add(target.id);
        }
        return next;
      });
      setLastClickedIndex(itemIndex);
      setBulkFeedback(null);
    },
    [assets, lastClickedIndex, selectedIndex],
  );

  const bulkCollectionsList =
    manualCollections.length > 0 ? manualCollections : (fetchedCollections ?? []);

  const handleToggleBulkCollections = async () => {
    const nextOpen = !bulkCollectionOpen;
    setBulkCollectionOpen(nextOpen);
    if (nextOpen && manualCollections.length === 0 && fetchedCollections === null) {
      try {
        const res = await apiClient.getCollections('manual');
        setFetchedCollections(res.items ?? []);
      } catch {
        setFetchedCollections([]);
      }
    }
  };

  const runBulkPatch = async (patch: { rating?: number; flag?: AssetFlag }, label: string) => {
    const ids = Array.from(selectedIds);
    if (ids.length === 0 || bulkBusy) return;
    setBulkBusy(true);
    setBulkFeedback(null);
    try {
      if (onBulkPatchAssets) {
        await onBulkPatchAssets(ids, patch);
      } else {
        await Promise.all(ids.map((id) => apiClient.patchAsset(id, patch)));
        onAssetsPatched?.(ids, patch);
      }
      setBulkFeedback(`${label} (${ids.length})`);
    } catch (err) {
      setBulkFeedback(`Failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBulkBusy(false);
    }
  };

  const runBulkAddToCollection = async (col: CollectionOut) => {
    const ids = Array.from(selectedIds);
    if (ids.length === 0 || bulkBusy) return;
    setBulkCollectionOpen(false);
    setBulkBusy(true);
    setBulkFeedback(null);
    try {
      if (onBulkAddToCollection) {
        await onBulkAddToCollection(col.id, ids);
      } else {
        await apiClient.addCollectionItems(col.id, ids);
      }
      setBulkFeedback(`Added ${ids.length} to "${col.name}"`);
    } catch (err) {
      setBulkFeedback(`Failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBulkBusy(false);
    }
  };

  const runBulkExportXmp = async () => {
    const ids = Array.from(selectedIds);
    if (ids.length === 0 || bulkBusy) return;
    if (onBulkExportXmp) {
      onBulkExportXmp(ids);
      return;
    }
    setBulkBusy(true);
    setBulkFeedback(null);
    try {
      const res = await apiClient.exportXmp({ asset_ids: ids, mode: 'export_bundle' });
      setBulkFeedback(`Exported ${res.exported_count} .xmp`);
    } catch (err) {
      setBulkFeedback(`Export failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBulkBusy(false);
    }
  };

  const runBulkRetag = async () => {
    const ids = Array.from(selectedIds);
    if (ids.length === 0 || bulkBusy) return;
    setBulkBusy(true);
    setBulkFeedback(null);
    try {
      if (onBulkRetag) {
        await onBulkRetag(ids);
      } else {
        await Promise.all(ids.map((id) => apiClient.retagAssetVlm(id)));
      }
      setBulkFeedback(`Queued ${ids.length} for re-tag`);
    } catch (err) {
      setBulkFeedback(`Re-tag failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBulkBusy(false);
    }
  };

  const quickPills: Array<{ id: QuickFilter; label: string }> = [
    { id: 'all', label: 'All' },
    { id: 'picks', label: 'Picks' },
    { id: 'four_plus', label: '4+ Stars' },
    { id: 'videos', label: 'Videos' },
    { id: 'unreviewed', label: 'Unreviewed' },
  ];

  const hasActiveFilters =
    filters.quickFilter !== 'all' ||
    filters.q.trim().length > 0 ||
    filters.libraryId !== null ||
    filters.year !== null ||
    filters.month !== null;

  return (
    <div className="flex flex-col h-full w-full max-w-full overflow-hidden bg-[var(--mm-bg)] text-[var(--mm-fg)]">
      {/* Compact Top Bar (deduplicated from LeftNavRail) */}
      <header className="shrink-0 min-h-11 py-1.5 md:py-0 md:h-11 px-2.5 md:px-3 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 flex flex-wrap md:flex-nowrap items-center justify-between gap-2 select-none overflow-hidden">
        {/* Left: Count + Quick Filter Pills + 1-Click Quality Pills */}
        <div className="flex items-center gap-2 min-w-0 max-w-full flex-1">
          <span
            className="font-mono-tabular text-[11px] font-semibold text-[var(--mm-fg-muted)] pr-2 border-r border-[var(--mm-border)] shrink-0"
            data-testid="total-asset-count"
          >
            {totalCount.toLocaleString()}
          </span>

          <nav className="flex items-center gap-1 overflow-x-auto" aria-label="Quick filters">
            {quickPills.map((pill) => {
              const active = filters.quickFilter === pill.id;
              return (
                <button
                  key={pill.id}
                  type="button"
                  onClick={() => onFiltersChange({ ...filters, quickFilter: pill.id })}
                  className={`px-2 py-1 text-[11px] font-medium mm-radius transition-colors whitespace-nowrap ${
                    active
                      ? 'bg-[var(--mm-accent)]/20 text-[var(--mm-accent)] border border-[var(--mm-accent)]/50'
                      : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:bg-[var(--mm-bg)]/60 border border-transparent'
                  }`}
                >
                  {pill.label}
                </button>
              );
            })}

            <span className="h-4 w-px bg-[var(--mm-border)] mx-0.5 shrink-0" aria-hidden="true" />

            <button
              type="button"
              data-testid="quick-best-shots-pill"
              aria-pressed={bestShotsActive}
              onClick={toggleBestShots}
              title="Show highest quality shots (Quality Score 7+)"
              className={`inline-flex items-center gap-1 px-2 py-1 text-[11px] font-medium mm-radius border transition-colors whitespace-nowrap ${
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
              className={`inline-flex items-center gap-1 px-2 py-1 text-[11px] font-medium mm-radius border transition-colors whitespace-nowrap ${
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
              className="flex items-center gap-1 px-2 py-0.5 text-[11px] font-mono-tabular bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] border border-[var(--mm-accent)]/40 mm-radius"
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

        {/* Right: Density, Stack Bursts, Collect, Search, Ctrl+K, Briefing, Library, Offline */}
        <div className="flex items-center gap-1.5 md:gap-2 min-w-0 max-w-full w-full md:w-auto md:shrink-0">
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
              className="px-1.5 text-[10px] font-medium text-[var(--mm-fg-muted)] border-x border-[var(--mm-border)]/70"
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
              className={`hidden lg:inline-flex items-center gap-1 px-2 h-7 text-[11px] font-medium border mm-radius transition-colors shrink-0 ${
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
                className="inline-flex items-center gap-1 px-2 h-7 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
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
                      className="w-full px-3 py-1.5 text-left text-xs hover:bg-[var(--mm-bg)] truncate"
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
              className="hidden md:inline-flex items-center px-2 h-7 text-[11px] font-mono-tabular border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-accent)] mm-radius shrink-0"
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
              className="inline-flex items-center gap-1 px-2 h-8 md:h-7 text-[11px] font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] hover:text-[var(--mm-accent)] mm-radius transition-colors shrink-0"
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
              className="hidden sm:block h-7 px-2 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none text-[var(--mm-fg)] mm-radius max-w-[150px] shrink-0"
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
              className="flex items-center gap-1 px-2 h-7 text-[11px] font-medium border border-[var(--mm-warning)]/50 bg-[var(--mm-warning)]/15 text-[var(--mm-warning)] mm-radius"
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
          className="shrink-0 px-3 py-1.5 border-b border-[var(--mm-accent)]/35 bg-[var(--mm-accent)]/10 flex items-center justify-between gap-2 text-xs"
        >
          <div className="flex items-center gap-1.5 flex-wrap min-w-0">
            <span className="font-semibold text-[var(--mm-accent)] uppercase text-[10px] mr-0.5">
              {formatSearchMode(searchMeta?.mode ?? activeSearch.mode)} search
            </span>

            {activeSearch.q.trim() && (
              <span
                data-testid="active-chip-q"
                className="inline-flex items-center gap-1 px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded text-[11px]"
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
                  className="inline-flex items-center gap-1 px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded text-[11px]"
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
                className="inline-flex items-center gap-1 px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded text-[11px]"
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
                className="inline-flex items-center gap-1 px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded text-[11px]"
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
                className="inline-flex items-center gap-1 px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded text-[11px]"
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
                className="inline-flex items-center gap-1 px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded text-[11px]"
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
                className="inline-flex items-center gap-1 px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded text-[11px]"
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
                className="inline-flex items-center gap-1 px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded text-[11px] font-mono-tabular"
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
                className="inline-flex items-center gap-1 px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded text-[11px]"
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
                className="inline-flex items-center gap-1 px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded text-[11px]"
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
                className="inline-flex items-center gap-1 px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded text-[11px]"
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
                className="inline-flex items-center gap-1 px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded text-[11px]"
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
                className="inline-flex items-center gap-1 px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-accent)]/50 text-[var(--mm-accent)] rounded text-[11px]"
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
                className="inline-flex items-center gap-1 px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-warning)]/50 text-[var(--mm-warning)] rounded text-[11px]"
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
                className="inline-flex items-center gap-1 px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded text-[11px]"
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
                className="inline-flex items-center gap-1 px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-accent)]/60 text-[var(--mm-accent)] rounded text-[11px]"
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
              <span className="inline-flex items-center gap-1 font-mono-tabular text-[10px] text-[var(--mm-fg-muted)]">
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
                className="px-2 py-0.5 text-[11px] border border-[var(--mm-border)] bg-[var(--mm-bg)] hover:border-[var(--mm-accent)] rounded"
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
                className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-border)] bg-[var(--mm-bg)] hover:border-[var(--mm-danger)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] rounded"
              >
                <X className="w-3 h-3" />
                <span>Clear all</span>
              </button>
            )}
          </div>
        </div>
      )}

      {/* Main Content Area: Grid + Right-edge Date Scrubber */}
      <div className="flex-1 flex min-h-0 relative">
        {/* Empty State: No Libraries */}
        {!loading && libraries.length === 0 ? (
          <div className="flex-1 flex items-center justify-center p-6">
            <div className="max-w-md w-full border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 p-6 mm-radius text-center space-y-4">
              <div className="w-11 h-11 mx-auto rounded-full bg-[var(--mm-accent)]/15 border border-[var(--mm-accent)]/40 flex items-center justify-center">
                <Camera className="w-5 h-5 text-[var(--mm-accent)]" />
              </div>
              <div className="space-y-1.5">
                <h1 className="text-base font-semibold text-[var(--mm-fg)]">
                  Welcome to Mirrormere
                </h1>
                <p className="text-xs text-[var(--mm-fg-muted)] leading-relaxed">
                  Add a photo folder to start indexing locally. Your original files are opened
                  strictly read-only and never modified.
                </p>
              </div>
              <button
                type="button"
                onClick={() => onOpenSettings?.(0)}
                className="inline-flex items-center gap-2 px-4 py-2 text-xs font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 transition-opacity mm-radius"
              >
                <FolderPlus className="w-4 h-4" />
                <span>Add Photo Folder</span>
              </button>
            </div>
          </div>
        ) : !loading && assets.length === 0 ? (
          /* Empty State: Filtered or empty library */
          <div className="flex-1 flex items-center justify-center p-6">
            <div className="text-center space-y-3 max-w-sm">
              <p className="text-sm font-medium text-[var(--mm-fg)]">
                {hasActiveFilters ? 'No photos match your current filters' : 'No photos indexed yet'}
              </p>
              <p className="text-xs text-[var(--mm-fg-muted)]">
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
                  className="px-3 py-1.5 text-xs border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] hover:border-[var(--mm-accent)] text-[var(--mm-fg)] mm-radius"
                >
                  Clear all filters
                </button>
              )}
            </div>
          </div>
        ) : (
          /* Virtualized Photo Grid */
          <div
            ref={scrollRef}
            onScroll={(e) => {
              const nextTop = e.currentTarget.scrollTop;
              latestScrollTopRef.current = nextTop;
              onScrollTopChangeRef.current?.(nextTop);
            }}
            style={{ scrollbarGutter: 'stable' }}
            className="flex-1 overflow-y-auto overflow-x-hidden px-3 py-3 focus:outline-none"
            data-testid="timeline-grid-scroller"
          >
            {loading && assets.length === 0 ? (
              <div className="grid grid-cols-5 gap-2">
                {Array.from({ length: 15 }).map((_, i) => (
                  <div
                    key={i}
                    className="aspect-square bg-[var(--mm-bg-elevated)] animate-pulse mm-radius border border-[var(--mm-border)]/40"
                  />
                ))}
              </div>
            ) : (
              <div
                style={{
                  height: `${virtualizer.getTotalSize()}px`,
                  width: '100%',
                  position: 'relative',
                }}
              >
                {virtualRows.map((virtualRow) => {
                  const startIndex = virtualRow.index * columns;
                  const rowItems = assets.slice(startIndex, startIndex + columns);

                  return (
                    <div
                      key={virtualRow.key}
                      data-index={virtualRow.index}
                      style={{
                        position: 'absolute',
                        top: 0,
                        left: 0,
                        width: '100%',
                        height: `${tileSize}px`,
                        transform: `translateY(${virtualRow.start}px)`,
                        display: 'grid',
                        gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))`,
                        gap: `${gap}px`,
                      }}
                    >
                      {rowItems.map((asset, colOffset) => {
                        const itemIndex = startIndex + colOffset;
                        const isSelected = itemIndex === selectedIndex;
                        const isMultiSelected = selectedIds.has(asset.id);
                        const isRejected = asset.flag === 'reject';
                        const thumbSrc = asset.grid_url || asset.micro_url;
                        const spriteMeta = asset.video_sprite_meta ?? null;
                        const canScrubVideo = Boolean(
                          asset.media_type === 'video' &&
                            asset.video_sprite_url &&
                            spriteMeta &&
                            spriteMeta.frame_count > 0,
                        );
                        const activeScrub =
                          canScrubVideo && videoScrub?.assetId === asset.id ? videoScrub : null;
                        const scrubCols = Math.max(1, spriteMeta?.cols ?? 1);
                        const scrubRows = Math.max(1, spriteMeta?.rows ?? 1);
                        const scrubCol = activeScrub ? activeScrub.frameIndex % scrubCols : 0;
                        const scrubRow = activeScrub
                          ? Math.floor(activeScrub.frameIndex / scrubCols)
                          : 0;
                        const scrubBgPosX =
                          scrubCols > 1 ? (scrubCol / (scrubCols - 1)) * 100 : 0;
                        const scrubBgPosY =
                          scrubRows > 1 ? (scrubRow / (scrubRows - 1)) * 100 : 0;

                        return (
                          <div
                            key={asset.id}
                            role="button"
                            tabIndex={-1}
                            data-testid={`asset-tile-${asset.id}`}
                            data-selected={isSelected ? 'true' : 'false'}
                            data-multi-selected={isMultiSelected ? 'true' : 'false'}
                            onClick={(e) => {
                              if (e.shiftKey) {
                                e.preventDefault();
                                toggleAssetSelected(itemIndex, true);
                                onSelectIndex(itemIndex);
                                return;
                              }
                              if (e.ctrlKey || e.metaKey) {
                                e.preventDefault();
                                toggleAssetSelected(itemIndex, false);
                                onSelectIndex(itemIndex);
                                return;
                              }
                              setLastClickedIndex(itemIndex);
                              onSelectIndex(itemIndex);
                            }}
                            onDoubleClick={() => onOpenAsset(itemIndex)}
                            onMouseMove={(e) => {
                              if (!canScrubVideo || !spriteMeta) return;
                              const rect = e.currentTarget.getBoundingClientRect();
                              const width = rect.width > 0 ? rect.width : tileSize;
                              const rawPct = (e.clientX - rect.left) / Math.max(1, width);
                              const pct = Math.max(0, Math.min(0.9999, rawPct));
                              const frameIndex = Math.min(
                                spriteMeta.frame_count - 1,
                                Math.floor(pct * spriteMeta.frame_count),
                              );
                              const duration = spriteMeta.duration_sec || asset.duration_sec || 0;
                              setVideoScrub({
                                assetId: asset.id,
                                frameIndex,
                                timeSec: pct * duration,
                                pct,
                              });
                            }}
                            onMouseLeave={() => {
                              if (videoScrub?.assetId === asset.id) {
                                setVideoScrub(null);
                              }
                            }}
                            style={{ backgroundColor: placeholderBg(asset.blurhash_or_color) }}
                            className={`group relative overflow-hidden mm-radius cursor-pointer select-none border transition-[border-color,opacity] duration-150 ${
                              isMultiSelected
                                ? 'border-[var(--mm-accent)] ring-2 ring-[var(--mm-accent)] z-10'
                                : isSelected
                                  ? 'border-[var(--mm-accent)] ring-2 ring-[var(--mm-accent)]/70 z-10'
                                  : 'border-[var(--mm-border)]/60 hover:border-[var(--mm-fg-muted)]/70'
                            } ${isRejected ? 'opacity-45' : 'opacity-100'}`}
                          >
                            {thumbSrc ? (
                              <img
                                src={thumbSrc}
                                alt={asset.filename}
                                loading="lazy"
                                decoding="async"
                                className="w-full h-full object-cover transition-transform duration-200 group-hover:scale-[1.015]"
                              />
                            ) : (
                              <div className="w-full h-full flex items-center justify-center text-[11px] font-mono-tabular text-[var(--mm-fg-muted)] px-2 text-center truncate">
                                {asset.filename}
                              </div>
                            )}

                            {/* Video Hover-Scrub Sprite Sheet Preview */}
                            {activeScrub && asset.video_sprite_url && (
                              <div
                                data-testid={`video-sprite-scrub-${asset.id}`}
                                data-frame-index={activeScrub.frameIndex}
                                style={{
                                  backgroundImage: `url(${asset.video_sprite_url})`,
                                  backgroundSize: `${scrubCols * 100}% ${scrubRows * 100}%`,
                                  backgroundPosition: `${scrubBgPosX.toFixed(2)}% ${scrubBgPosY.toFixed(2)}%`,
                                  backgroundRepeat: 'no-repeat',
                                }}
                                className="absolute inset-0 pointer-events-none"
                              >
                                <div className="absolute inset-x-0 bottom-0 h-1 bg-black/50">
                                  <div
                                    className="h-full bg-[var(--mm-accent)]"
                                    style={{ width: `${(activeScrub.pct * 100).toFixed(1)}%` }}
                                  />
                                </div>
                              </div>
                            )}

                            {/* Top-left Selection Checkbox + Media Badges */}
                            <div className="absolute top-1.5 left-1.5 z-20 flex items-center gap-1 pointer-events-none">
                              <button
                                type="button"
                                role="checkbox"
                                aria-checked={isMultiSelected}
                                aria-label={`Select ${asset.filename}`}
                                data-testid={`tile-select-${asset.id}`}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  toggleAssetSelected(itemIndex, e.shiftKey);
                                }}
                                onDoubleClick={(e) => e.stopPropagation()}
                                className={`pointer-events-auto w-5 h-5 rounded flex items-center justify-center border shadow transition-opacity ${
                                  isMultiSelected
                                    ? 'opacity-100 bg-[var(--mm-accent)] border-[var(--mm-accent)] text-[#11121a]'
                                    : selectedIds.size > 0
                                      ? 'opacity-90 bg-black/65 border-white/60 text-transparent hover:border-[var(--mm-accent)]'
                                      : 'opacity-0 group-hover:opacity-100 focus:opacity-100 bg-black/65 border-white/60 text-transparent hover:border-[var(--mm-accent)]'
                                }`}
                              >
                                <Check className="w-3 h-3 stroke-[3]" />
                              </button>

                              {asset.media_type === 'video' && (
                                <span
                                  data-testid={
                                    activeScrub
                                      ? `video-scrub-time-${asset.id}`
                                      : `video-duration-${asset.id}`
                                  }
                                  className={`inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] font-mono-tabular font-semibold rounded ${
                                    activeScrub
                                      ? 'bg-[var(--mm-accent)] text-[#11121a]'
                                      : 'bg-black/75 text-white'
                                  }`}
                                >
                                  <Film className="w-2.5 h-2.5" />
                                  {activeScrub
                                    ? formatTimestampMmSs(activeScrub.timeSec)
                                    : formatDuration(asset.duration_sec)}
                                </span>
                              )}
                              {asset.media_type === 'video' &&
                                asset.matched_timestamp_sec != null &&
                                !activeScrub && (
                                  <span
                                    data-testid={`video-matched-ts-${asset.id}`}
                                    className="px-1.5 py-0.5 text-[10px] font-mono-tabular font-semibold bg-[var(--mm-accent)]/90 text-[#11121a] rounded"
                                  >
                                    Match {formatTimestampMmSs(asset.matched_timestamp_sec)}
                                  </span>
                                )}
                              {asset.has_live_photo && (
                                <span className="px-1.5 py-0.5 text-[10px] font-mono-tabular font-semibold bg-black/75 text-[var(--mm-warning)] rounded">
                                  LIVE
                                </span>
                              )}
                              {asset.has_raw_pair && (
                                <span className="px-1.5 py-0.5 text-[10px] font-mono-tabular font-semibold bg-black/75 text-[var(--mm-accent)] rounded">
                                  RAW
                                </span>
                              )}
                              {(asset.burst_count ?? 1) > 1 && (
                                <span
                                  data-testid={`burst-badge-${asset.id}`}
                                  className="inline-flex items-center gap-0.5 px-1.5 py-0.5 text-[10px] font-mono-tabular font-semibold bg-black/80 text-white border border-white/20 rounded"
                                >
                                  <Layers className="w-2.5 h-2.5 text-[var(--mm-accent)]" />
                                  <span>{asset.burst_count}</span>
                                </span>
                              )}
                            </div>

                            {/* Top-right Quick Hover Find Similar + Pick / Reject Badge */}
                            <div className="absolute top-1.5 right-1.5 flex items-center gap-1">
                              {onFindSimilar && asset.media_type !== 'video' && (
                                <button
                                  type="button"
                                  data-testid={`tile-find-similar-${asset.id}`}
                                  aria-label={`Find similar to ${asset.filename}`}
                                  title="Find Visually Similar"
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    onFindSimilar(asset);
                                  }}
                                  className="opacity-0 group-hover:opacity-100 focus:opacity-100 w-6 h-6 rounded-full bg-black/75 hover:bg-[var(--mm-accent)] text-white hover:text-[#11121a] border border-white/20 flex items-center justify-center shadow transition-all"
                                >
                                  <Images className="w-3 h-3" />
                                </button>
                              )}
                              {asset.flag !== 'none' && (
                                <div
                                  className="w-5 h-5 rounded-full flex items-center justify-center shadow"
                                  style={{
                                    backgroundColor:
                                      asset.flag === 'pick'
                                        ? 'var(--mm-success)'
                                        : 'var(--mm-danger)',
                                    color: '#11121a',
                                  }}
                                  title={asset.flag === 'pick' ? 'Picked' : 'Rejected'}
                                >
                                  {asset.flag === 'pick' ? (
                                    <Check className="w-3 h-3 stroke-[3]" />
                                  ) : (
                                    <X className="w-3 h-3 stroke-[3]" />
                                  )}
                                </div>
                              )}
                            </div>

                            {/* Superimposed Star Rating Badge (only shown when rating > 0) */}
                            {asset.rating > 0 && (
                              <StarRatingBadge
                                rating={asset.rating}
                                testId={`tile-stars-${asset.id}`}
                                className="absolute bottom-1.5 right-1.5 z-10"
                              />
                            )}

                            {/* Bottom Metadata Strip (hover / keyboard focus) */}
                            <div
                              className={`pointer-events-none absolute inset-x-0 bottom-0 px-2 py-1.5 bg-gradient-to-t from-black/80 via-black/40 to-transparent flex items-end justify-between gap-1 transition-opacity ${
                                isSelected ? 'opacity-100' : 'opacity-0 group-hover:opacity-100'
                              }`}
                            >
                              <div
                                className={`min-w-0 truncate text-[10px] text-white/90 ${
                                  asset.rating > 0 ? 'pr-20' : ''
                                }`}
                              >
                                {asset.location_short || formatShortDate(asset.captured_at) || asset.filename}
                              </div>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  );
                })}
              </div>
            )}

            {loadingMore && (
              <div className="py-4 text-center text-xs text-[var(--mm-fg-muted)]">
                Loading more photos…
              </div>
            )}
          </div>
        )}

        {/* Floating Sticky Month/Year Date HUD */}
        {topVisibleInfo && (
          <div
            data-testid="timeline-sticky-date-hud"
            aria-live="off"
            className="pointer-events-none absolute top-2.5 right-20 z-20 inline-flex items-center gap-1.5 px-2.5 py-1 text-[11px] font-medium bg-[var(--mm-bg-elevated)]/90 backdrop-blur-xs border border-[var(--mm-border)] shadow-md mm-radius text-[var(--mm-fg)]"
          >
            <Calendar className="w-3 h-3 text-[var(--mm-accent)]" />
            <span>{topVisibleInfo.label}</span>
          </div>
        )}

        {/* Floating Bulk Action Bar */}
        {selectedIds.size > 0 && (
          <div
            role="region"
            aria-label="Bulk actions"
            data-testid="bulk-action-bar"
            className="absolute bottom-3 left-1/2 -translate-x-1/2 z-30 max-w-[95%] flex flex-wrap items-center gap-2 px-3 py-2 border border-[var(--mm-accent)]/60 bg-[var(--mm-bg-elevated)]/95 backdrop-blur-xs shadow-2xl mm-radius text-xs"
          >
            <span
              data-testid="bulk-selected-count"
              className="font-mono-tabular font-semibold text-[var(--mm-accent)] whitespace-nowrap"
            >
              {selectedIds.size} selected
            </span>

            <button
              type="button"
              data-testid="bulk-select-all"
              onClick={() => setSelectedIds(new Set(assets.map((a) => a.id)))}
              className="px-2 py-0.5 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] mm-radius whitespace-nowrap"
            >
              Select All Loaded
            </button>

            <button
              type="button"
              data-testid="bulk-clear-selection"
              onClick={() => {
                setSelectedIds(new Set());
                setLastClickedIndex(null);
                setBulkCollectionOpen(false);
                setBulkFeedback(null);
              }}
              className="px-2 py-0.5 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-danger)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] bg-[var(--mm-bg)] mm-radius whitespace-nowrap"
            >
              Clear
            </button>

            <span className="h-4 w-px bg-[var(--mm-border)]" aria-hidden="true" />

            {/* Quick Rate 0-5 */}
            <div className="flex items-center gap-0.5" role="group" aria-label="Bulk rate">
              {[0, 1, 2, 3, 4, 5].map((r) => (
                <button
                  key={r}
                  type="button"
                  disabled={bulkBusy}
                  data-testid={`bulk-rate-${r}`}
                  aria-label={r === 0 ? 'Clear rating for selected' : `Rate selected ${r} stars`}
                  onClick={() => void runBulkPatch({ rating: r }, r === 0 ? 'Cleared rating' : `Rated ${r}★`)}
                  className="inline-flex items-center gap-0.5 px-1.5 py-0.5 text-[11px] font-mono-tabular border border-[var(--mm-border)] hover:border-[var(--mm-warning)] hover:text-[var(--mm-warning)] bg-[var(--mm-bg)] mm-radius disabled:opacity-50"
                >
                  <span>{r}</span>
                  {r > 0 && <Star className="w-2.5 h-2.5 fill-current" />}
                </button>
              ))}
            </div>

            <span className="h-4 w-px bg-[var(--mm-border)]" aria-hidden="true" />

            {/* Pick / Reject / Unflag */}
            <div className="flex items-center gap-1" role="group" aria-label="Bulk flag">
              <button
                type="button"
                disabled={bulkBusy}
                data-testid="bulk-flag-pick"
                onClick={() => void runBulkPatch({ flag: 'pick' }, 'Picked')}
                className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-success)]/50 text-[var(--mm-success)] hover:bg-[var(--mm-success)]/15 bg-[var(--mm-bg)] mm-radius disabled:opacity-50"
              >
                <Check className="w-3 h-3" />
                <span>Pick</span>
              </button>
              <button
                type="button"
                disabled={bulkBusy}
                data-testid="bulk-flag-reject"
                onClick={() => void runBulkPatch({ flag: 'reject' }, 'Rejected')}
                className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-danger)]/50 text-[var(--mm-danger)] hover:bg-[var(--mm-danger)]/15 bg-[var(--mm-bg)] mm-radius disabled:opacity-50"
              >
                <X className="w-3 h-3" />
                <span>Reject</span>
              </button>
              <button
                type="button"
                disabled={bulkBusy}
                data-testid="bulk-flag-none"
                onClick={() => void runBulkPatch({ flag: 'none' }, 'Unflagged')}
                className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-border)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] bg-[var(--mm-bg)] mm-radius disabled:opacity-50"
              >
                <Flag className="w-3 h-3" />
                <span>Unflag</span>
              </button>
            </div>

            <span className="h-4 w-px bg-[var(--mm-border)]" aria-hidden="true" />

            {/* Add to Collection Popover */}
            <div className="relative">
              <button
                type="button"
                disabled={bulkBusy}
                data-testid="bulk-add-collection-btn"
                onClick={() => void handleToggleBulkCollections()}
                className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50 whitespace-nowrap"
              >
                <FolderPlus className="w-3 h-3 text-[var(--mm-accent)]" />
                <span>Add to Collection</span>
              </button>
              {bulkCollectionOpen && (
                <div
                  data-testid="bulk-collection-popover"
                  className="absolute bottom-full right-0 mb-1.5 w-52 max-h-48 overflow-y-auto z-40 border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-xl mm-radius py-1"
                >
                  {bulkCollectionsList.length === 0 ? (
                    <div className="px-3 py-2 text-[11px] text-[var(--mm-fg-muted)]">
                      No manual collections yet
                    </div>
                  ) : (
                    bulkCollectionsList.map((col) => (
                      <button
                        key={col.id}
                        type="button"
                        data-testid={`bulk-collection-option-${col.id}`}
                        onClick={() => void runBulkAddToCollection(col)}
                        className="w-full px-3 py-1.5 text-left text-xs hover:bg-[var(--mm-bg)] truncate"
                      >
                        {col.name}
                      </button>
                    ))
                  )}
                </div>
              )}
            </div>

            {/* Compare Side-by-Side (2-12 selected photos) */}
            {onCompareAssets && selectedIds.size >= 2 && selectedIds.size <= 12 && (
              <button
                type="button"
                disabled={bulkBusy}
                data-testid="timeline-compare-btn"
                onClick={() => {
                  const selectedAssets = assets.filter((a) => selectedIds.has(a.id));
                  if (selectedAssets.length >= 2) {
                    onCompareAssets(selectedAssets);
                  }
                }}
                title="Compare selected photos side-by-side"
                className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/25 mm-radius disabled:opacity-50 whitespace-nowrap"
              >
                <Columns2 className="w-3 h-3" />
                <span>Compare</span>
              </button>
            )}

            {/* Pick Best Shot (2-12 selected photos) */}
            {onOpenCloudApproval && selectedIds.size >= 2 && selectedIds.size <= 12 && (
              <button
                type="button"
                disabled={bulkBusy}
                data-testid="timeline-pick-best-shot-btn"
                onClick={() => {
                  const selectedAssets = assets.filter((a) => selectedIds.has(a.id));
                  if (selectedAssets.length < 2) return;
                  onOpenCloudApproval({
                    operationType: 'cloud_burst_score',
                    assets: selectedAssets,
                    bestShotContext: {
                      source: 'timeline',
                      onAssetsPatched,
                    },
                  });
                }}
                title="Ask Cloud AI to compare these selected photos and pick the best shot"
                className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] font-medium border border-amber-400/55 bg-amber-500/15 text-amber-300 hover:bg-amber-500/25 mm-radius disabled:opacity-50 whitespace-nowrap"
              >
                <Sparkles className="w-3 h-3" />
                <span>Pick Best Shot</span>
              </button>
            )}

            {/* Set GPS Location */}
            {onSetLocation && (
              <button
                type="button"
                disabled={bulkBusy}
                data-testid="bulk-geotag-btn"
                onClick={() => {
                  const chosen = assets.filter((a) => selectedIds.has(a.id));
                  if (chosen.length > 0) onSetLocation(chosen);
                }}
                title="Set or recommend GPS location for selected photos"
                className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50 whitespace-nowrap"
              >
                <MapPin className="w-3 h-3 text-[var(--mm-accent)]" />
                <span>Set Location</span>
              </button>
            )}

            {/* Edit Capture Date */}
            {onEditDate && (
              <button
                type="button"
                disabled={bulkBusy}
                data-testid="bulk-edit-date-btn"
                onClick={() => {
                  const chosen = assets.filter((a) => selectedIds.has(a.id));
                  if (chosen.length > 0) onEditDate(chosen);
                }}
                title="Edit capture date & EXIF DateTimeOriginal for selected photos"
                className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50 whitespace-nowrap"
              >
                <Calendar className="w-3 h-3 text-[var(--mm-accent)]" />
                <span>Edit Date</span>
              </button>
            )}

            {/* Share Selected */}
            {onShareAssets && (
              <button
                type="button"
                disabled={bulkBusy}
                data-testid="bulk-share-btn"
                onClick={() => {
                  const ids = Array.from(selectedIds);
                  const title =
                    ids.length === 1
                      ? (assets.find((a) => a.id === ids[0])?.filename ?? 'Shared Photo')
                      : `${ids.length} Selected Photos`;
                  onShareAssets(ids, title);
                }}
                className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/22 mm-radius disabled:opacity-50 whitespace-nowrap"
              >
                <Share2 className="w-3 h-3" />
                <span>Share</span>
              </button>
            )}

            {/* Export .xmp */}
            <button
              type="button"
              disabled={bulkBusy}
              data-testid="bulk-export-xmp-btn"
              onClick={() => void runBulkExportXmp()}
              className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50 whitespace-nowrap"
            >
              <FileCode2 className="w-3 h-3 text-[var(--mm-accent)]" />
              <span>Export .xmp</span>
            </button>

            {/* Re-tag */}
            <button
              type="button"
              disabled={bulkBusy}
              data-testid="bulk-retag-btn"
              onClick={() => void runBulkRetag()}
              className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50 whitespace-nowrap"
            >
              <RefreshCw className="w-3 h-3 text-[var(--mm-accent)]" />
              <span>Re-tag</span>
            </button>

            {bulkFeedback && (
              <span
                data-testid="bulk-feedback"
                className="text-[11px] text-[var(--mm-success)] font-medium whitespace-nowrap"
              >
                {bulkFeedback}
              </span>
            )}
          </div>
        )}

        {/* Right-edge Year/Month Date Scrubber */}
        {bucketsByYear.length > 0 && (
          <aside
            aria-label="Date scrubber"
            className="shrink-0 w-16 border-l border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/40 overflow-y-auto py-2 px-1 flex flex-col items-center gap-1 select-none"
          >
            <button
              type="button"
              onClick={() => onFiltersChange({ ...filters, year: null, month: null })}
              className={`w-full py-0.5 text-[10px] font-mono-tabular rounded transition-colors ${
                filters.year === null
                  ? 'bg-[var(--mm-accent)]/20 text-[var(--mm-accent)] font-semibold'
                  : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
              }`}
            >
              All
            </button>

            {bucketsByYear.map((group) => {
              const yearActive = filters.year === group.year;
              const scrollActive = topVisibleInfo?.year === group.year;
              const showMonths = yearActive || hoveredYear === group.year;

              return (
                <div
                  key={group.year}
                  className="w-full flex flex-col items-center"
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
                    className={`w-full py-0.5 text-[11px] font-mono-tabular rounded transition-colors ${
                      yearActive && filters.month === null
                        ? 'bg-[var(--mm-accent)] text-[#11121a] font-semibold'
                        : yearActive
                          ? 'text-[var(--mm-accent)] font-semibold'
                          : scrollActive
                            ? 'bg-[var(--mm-accent)]/20 text-[var(--mm-accent)] font-semibold'
                            : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:bg-[var(--mm-bg)]/60'
                    }`}
                  >
                    {group.year}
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
                            className={`w-full py-0.5 text-[10px] font-mono-tabular text-center rounded transition-colors ${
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
          </aside>
        )}
      </div>
    </div>
  );
}
