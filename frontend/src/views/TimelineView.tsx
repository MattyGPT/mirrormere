import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useVirtualizer } from '@tanstack/react-virtual';
import {
  Activity,
  Camera,
  Check,
  Clock,
  Film,
  FolderPlus,
  HelpCircle,
  Images,
  Layers,
  MapPin,
  Search,
  Settings,
  Sparkles,
  Star,
  Sunrise,
  WifiOff,
  X,
} from 'lucide-react';
import type {
  AssetSummary,
  CollectionOut,
  Library,
  PipelineStatusResponse,
  SearchMode,
  TimelineBucket,
} from '../api/types';
import {
  type ActiveHybridSearch,
  hasActiveHybridCriteria,
} from '../components/SearchCommandBar';
import { formatSearchMode, formatTimestampMmSs } from '../utils/labels';

export type QuickFilter = 'all' | 'picks' | 'four_plus' | 'videos' | 'unreviewed';

export interface TimelineFilterState {
  quickFilter: QuickFilter;
  q: string;
  libraryId: number | null;
  year: number | null;
  month: number | null;
}

interface TimelineViewProps {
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
  pipelineStatus: PipelineStatusResponse | null;
  searchInputRef: React.RefObject<HTMLInputElement | null>;
  onOpenSettings: (tab?: number) => void;
  onOpenPipeline: () => void;
  onOpenHelp: () => void;
  jumpSignal?: { type: 'top' | 'bottom'; seq: number } | null;
  collapseBursts?: boolean;
  onToggleCollapseBursts?: () => void;
  activeSearch?: ActiveHybridSearch | null;
  searchMeta?: { mode: SearchMode; queryMs: number } | null;
  onOpenCommandSearch?: () => void;
  onOpenAsk?: () => void;
  onOpenBriefing?: () => void;
  onClearHybridSearch?: () => void;
  manualCollections?: CollectionOut[];
  onAddSelectedToCollection?: (collectionId: number, assetId: number) => Promise<void> | void;
  onFindSimilar?: (asset: AssetSummary) => void;
}

const MONTH_NAMES = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const HORIZONTAL_PADDING_PX = 24; // px-3 (12px left + 12px right)
const WIDTH_JITTER_THRESHOLD_PX = 2;

let lastMeasuredContainerWidth = 1280;

export function computeTimelineColumns(clientWidth: number): number {
  const safeWidth = Math.max(320, Math.round(clientWidth));
  const targetTilePx = safeWidth >= 2200 ? 250 : safeWidth >= 1400 ? 220 : 190;
  return Math.max(2, Math.min(12, Math.floor((safeWidth - HORIZONTAL_PADDING_PX) / targetTilePx)));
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
  pipelineStatus,
  searchInputRef,
  onOpenSettings,
  onOpenPipeline,
  onOpenHelp,
  jumpSignal,
  collapseBursts = false,
  onToggleCollapseBursts,
  activeSearch = null,
  searchMeta = null,
  onOpenCommandSearch,
  onOpenAsk,
  onOpenBriefing,
  onClearHybridSearch,
  manualCollections = [],
  onAddSelectedToCollection,
  onFindSimilar,
}: TimelineViewProps) {
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const [containerWidth, setContainerWidth] = useState<number>(() => lastMeasuredContainerWidth);
  const containerWidthRef = useRef<number>(containerWidth);
  const columnsRef = useRef<number>(columns);
  const onColumnsChangeRef = useRef(onColumnsChange);
  columnsRef.current = columns;
  onColumnsChangeRef.current = onColumnsChange;

  const [hoveredYear, setHoveredYear] = useState<number | null>(null);
  const [collectionMenuOpen, setCollectionMenuOpen] = useState(false);
  const [videoScrub, setVideoScrub] = useState<{
    assetId: number;
    frameIndex: number;
    timeSec: number;
    pct: number;
  } | null>(null);

  const hasScrollContainer = loading || (libraries.length > 0 && assets.length > 0);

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
      const nextCols = computeTimelineColumns(measured);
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

  // Compute background task status indicator state
  const pipelineIndicator = useMemo(() => {
    if (!pipelineStatus) {
      return { color: 'var(--mm-fg-muted)', label: 'Background tasks idle', pulsing: false };
    }
    const hasOpenCircuit = pipelineStatus.lanes.some((l) => l.circuit_state === 'open');
    const running = pipelineStatus.counts.running;
    const queued = pipelineStatus.counts.queued;
    const allPaused =
      pipelineStatus.lanes.length > 0 && pipelineStatus.lanes.every((l) => l.state !== 'running');

    if (hasOpenCircuit) {
      return {
        color: 'var(--mm-danger)',
        label: 'Background task waiting to retry',
        pulsing: false,
      };
    }
    if (allPaused) {
      return { color: 'var(--mm-warning)', label: 'Background tasks paused', pulsing: false };
    }
    if (running > 0 || queued > 0) {
      return {
        color: 'var(--mm-accent)',
        label: `Background tasks active: ${running} running, ${queued} queued`,
        pulsing: true,
      };
    }
    return { color: 'var(--mm-success)', label: 'Background tasks up to date', pulsing: false };
  }, [pipelineStatus]);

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
    <div className="flex flex-col h-full w-full bg-[var(--mm-bg)] text-[var(--mm-fg)]">
      {/* Compact Top Bar */}
      <header className="shrink-0 h-11 px-3 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 flex items-center justify-between gap-2 select-none">
        {/* Left: Brand + Quick Filter Pills */}
        <div className="flex items-center gap-2 min-w-0">
          <div className="flex items-center gap-1.5 pr-2 border-r border-[var(--mm-border)] shrink-0">
            <Sparkles className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
            <span className="text-xs font-semibold tracking-tight">Mirrormere</span>
            <span
              className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)] ml-1"
              data-testid="total-asset-count"
            >
              {totalCount.toLocaleString()}
            </span>
          </div>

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

        {/* Right: Search, Stack Bursts, Add to Collection, Library Selector, Offline Pill, Pipeline Dot, Help, Settings */}
        <div className="flex items-center gap-2 shrink-0">
          {onToggleCollapseBursts && (
            <button
              type="button"
              onClick={onToggleCollapseBursts}
              aria-pressed={collapseBursts}
              title="Collapse continuous burst shots into stacks"
              className={`inline-flex items-center gap-1 px-2 h-7 text-[11px] font-medium border mm-radius transition-colors ${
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
          <div className="relative flex items-center">
            <Search className="w-3.5 h-3.5 text-[var(--mm-fg-muted)] absolute left-2 pointer-events-none" />
            <input
              ref={searchInputRef}
              type="text"
              value={filters.q}
              onChange={(e) => onFiltersChange({ ...filters, q: e.target.value })}
              placeholder="Search… (/)"
              aria-label="Search photos"
              className="w-40 sm:w-52 h-7 pl-7 pr-6 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none text-[var(--mm-fg)] placeholder:text-[var(--mm-fg-muted)] mm-radius"
            />
            {filters.q && (
              <button
                type="button"
                onClick={() => onFiltersChange({ ...filters, q: '' })}
                aria-label="Clear search"
                className="absolute right-1.5 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
              >
                <X className="w-3 h-3" />
              </button>
            )}
          </div>

          {onOpenCommandSearch && (
            <button
              type="button"
              onClick={onOpenCommandSearch}
              title="Search & Filters (Ctrl+K)"
              className="px-2 h-7 text-[11px] font-mono-tabular border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-accent)] mm-radius"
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
              className="inline-flex items-center gap-1 px-2 h-7 text-[11px] font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] hover:text-[var(--mm-accent)] mm-radius transition-colors"
            >
              <Sunrise className="w-3.5 h-3.5 text-[var(--mm-warning)]" />
              <span>Briefing</span>
            </button>
          )}

          {onOpenAsk && (
            <button
              type="button"
              onClick={onOpenAsk}
              data-testid="topbar-ask-button"
              title="Ask Mirrormere (a)"
              className="inline-flex items-center gap-1 px-2 h-7 text-[11px] font-medium border border-[var(--mm-accent)]/50 hover:border-[var(--mm-accent)] bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/20 mm-radius transition-colors"
            >
              <Sparkles className="w-3 h-3" />
              <span>Ask</span>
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
              className="h-7 px-2 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none text-[var(--mm-fg)] mm-radius max-w-[150px]"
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
              onClick={() => onOpenSettings(2)}
              title="Offline Mode active — cloud AI disabled"
              className="flex items-center gap-1 px-2 h-7 text-[11px] font-medium border border-[var(--mm-warning)]/50 bg-[var(--mm-warning)]/15 text-[var(--mm-warning)] mm-radius"
            >
              <WifiOff className="w-3 h-3" />
              <span>Offline</span>
            </button>
          )}

          {/* Pipeline Status Indicator */}
          <button
            type="button"
            onClick={onOpenPipeline}
            title={`${pipelineIndicator.label} (g p)`}
            aria-label="Open background tasks"
            className="flex items-center gap-1.5 px-2 h-7 text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)]/60 bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius transition-colors"
          >
            <span className="relative flex h-2 w-2">
              {pipelineIndicator.pulsing && (
                <span
                  className="animate-ping absolute inline-flex h-full w-full rounded-full opacity-75"
                  style={{ backgroundColor: pipelineIndicator.color }}
                />
              )}
              <span
                className="relative inline-flex rounded-full h-2 w-2"
                style={{ backgroundColor: pipelineIndicator.color }}
              />
            </span>
            <Activity className="w-3.5 h-3.5 text-[var(--mm-fg-muted)]" />
            {pipelineStatus && pipelineStatus.counts.queued + pipelineStatus.counts.running > 0 && (
              <span
                data-testid="topbar-pipeline-count"
                className="font-mono-tabular tabular-nums text-[11px] text-[var(--mm-fg-muted)]"
              >
                {(pipelineStatus.counts.running + pipelineStatus.counts.queued).toLocaleString()}
              </span>
            )}
          </button>

          {/* Shortcut Help (?) */}
          <button
            type="button"
            onClick={onOpenHelp}
            title="Keyboard shortcuts (?)"
            aria-label="Keyboard shortcuts"
            className="p-1.5 h-7 w-7 flex items-center justify-center border border-[var(--mm-border)] hover:border-[var(--mm-accent)]/60 bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius transition-colors"
          >
            <HelpCircle className="w-3.5 h-3.5" />
          </button>

          {/* Settings Gear (,) */}
          <button
            type="button"
            onClick={() => onOpenSettings(0)}
            title="Settings (, or Ctrl+,)"
            aria-label="Open Settings"
            className="p-1.5 h-7 w-7 flex items-center justify-center border border-[var(--mm-border)] hover:border-[var(--mm-accent)]/60 bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius transition-colors"
          >
            <Settings className="w-3.5 h-3.5" />
          </button>
        </div>
      </header>

      {/* Active Hybrid Search Summary Bar */}
      {activeSearch && hasActiveHybridCriteria(activeSearch) && (
        <div
          data-testid="active-hybrid-search-bar"
          className="shrink-0 px-3 py-1.5 border-b border-[var(--mm-accent)]/35 bg-[var(--mm-accent)]/10 flex items-center justify-between gap-2 text-xs"
        >
          <div className="flex items-center gap-2 flex-wrap min-w-0">
            <span className="font-semibold text-[var(--mm-accent)] uppercase text-[10px]">
              {formatSearchMode(searchMeta?.mode ?? activeSearch.mode)} search
            </span>
            {activeSearch.q.trim() && (
              <span className="px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded text-[11px]">
                &ldquo;{activeSearch.q.trim()}&rdquo;
              </span>
            )}
            {activeSearch.country && (
              <span className="px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded text-[11px]">
                Country: {activeSearch.country}
              </span>
            )}
            {activeSearch.city && (
              <span className="px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded text-[11px]">
                City: {activeSearch.city}
              </span>
            )}
            {activeSearch.camera && (
              <span className="px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded text-[11px]">
                Camera: {activeSearch.camera}
              </span>
            )}
            {activeSearch.min_rating !== null && (
              <span className="px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded text-[11px]">
                {activeSearch.min_rating}+ ★
              </span>
            )}
            {activeSearch.tag && (
              <span className="px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded text-[11px]">
                #{activeSearch.tag}
              </span>
            )}
            {activeSearch.person_ids.length > 0 && (
              <span className="px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded text-[11px]">
                People: {activeSearch.person_ids.length} selected
              </span>
            )}
            {activeSearch.min_aesthetic !== null && (
              <span className="px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded text-[11px]">
                Quality {activeSearch.min_aesthetic}+
              </span>
            )}
            {activeSearch.exclude_blinks && (
              <span className="px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-warning)]/50 text-[var(--mm-warning)] rounded text-[11px]">
                Blinks Hidden
              </span>
            )}
            {activeSearch.exclude_clutter && (
              <span className="px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded text-[11px]">
                Clutter Hidden
              </span>
            )}
            {activeSearch.bbox && (
              <span
                data-testid="timeline-map-area-pill"
                className="inline-flex items-center gap-1 px-1.5 py-0.5 bg-[var(--mm-bg)] border border-[var(--mm-accent)]/60 text-[var(--mm-accent)] rounded text-[11px]"
              >
                <MapPin className="w-3 h-3" />
                <span>Map Area</span>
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
            {onClearHybridSearch && (
              <button
                type="button"
                onClick={onClearHybridSearch}
                className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-border)] bg-[var(--mm-bg)] hover:border-[var(--mm-danger)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] rounded"
              >
                <X className="w-3 h-3" />
                <span>Clear</span>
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
                onClick={() => onOpenSettings(0)}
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
                            onClick={() => onSelectIndex(itemIndex)}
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
                              isSelected
                                ? 'border-[var(--mm-accent)] ring-2 ring-[var(--mm-accent)] z-10'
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

                            {/* Top-left Media Badges */}
                            <div className="absolute top-1.5 left-1.5 flex items-center gap-1 pointer-events-none">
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

                            {/* Bottom Metadata / Rating Strip */}
                            <div
                              className={`absolute inset-x-0 bottom-0 px-2 py-1.5 bg-gradient-to-t from-black/80 via-black/40 to-transparent flex items-end justify-between gap-1 transition-opacity ${
                                asset.rating > 0 || isSelected
                                  ? 'opacity-100'
                                  : 'opacity-0 group-hover:opacity-100'
                              }`}
                            >
                              <div className="min-w-0 truncate text-[10px] text-white/90">
                                {asset.location_short || formatShortDate(asset.captured_at) || asset.filename}
                              </div>
                              {asset.rating > 0 && (
                                <div
                                  className="flex items-center gap-0.5 shrink-0"
                                  aria-label={`Rated ${asset.rating} stars`}
                                >
                                  {Array.from({ length: asset.rating }).map((_, s) => (
                                    <Star
                                      key={s}
                                      className="w-2.5 h-2.5 fill-[var(--mm-warning)] text-[var(--mm-warning)]"
                                    />
                                  ))}
                                </div>
                              )}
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
