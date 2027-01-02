import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useVirtualizer } from '@tanstack/react-virtual';
import { Check, Film, Images, Layers, MapPin, Play, X } from 'lucide-react';
import type { AssetSummary } from '../api/types';
import {
  type BadgeOverlayMode,
  type GridLayoutMode,
  useAppStore,
} from '../stores/appStore';
import {
  formatCaptureShortDate,
  parseCaptureWallClock,
} from '../utils/captureDate';
import { formatTimestampMmSs } from '../utils/labels';
import { StarRatingBadge } from './StarRatingBadge';

export type TileDensity = 'cozy' | 'balanced' | 'dense';

export interface JustifiedTileLayout {
  asset: AssetSummary;
  index: number;
  widthPx: number;
  heightPx: number;
}

export type GridVirtualRow =
  | {
      type: 'header';
      key: string;
      dateKey: string;
      label: string;
      location: string | null;
      assetIds: number[];
      height: number;
    }
  | {
      type: 'row';
      key: string;
      height: number;
      items: JustifiedTileLayout[];
    };

export interface VirtualizedPhotoGridProps {
  assets: AssetSummary[];
  selectedIndex: number;
  selectedIds: Set<number>;
  onSelectIndex: (index: number) => void;
  onOpenAsset: (index: number) => void;
  onSelectedIdsChange: (next: Set<number>) => void;
  columns: number;
  onColumnsChange?: (cols: number) => void;
  density?: TileDensity;
  layoutMode?: GridLayoutMode;
  badgeOverlayMode?: BadgeOverlayMode;
  groupByDay?: boolean;
  selectionResetKey?: string;
  hasMore?: boolean;
  loading?: boolean;
  loadingMore?: boolean;
  onLoadMore?: () => void;
  jumpSignal?: { type: 'top' | 'bottom'; seq: number } | null;
  initialScrollTop?: number;
  onScrollTopChange?: (scrollTop: number) => void;
  onTopVisibleAssetChange?: (asset: AssetSummary | null) => void;
  onFindSimilar?: (asset: AssetSummary) => void;
  renderTileExtraActions?: (asset: AssetSummary, index: number) => React.ReactNode;
  draggableTiles?: boolean;
  onTileDragStart?: (
    event: React.DragEvent<HTMLDivElement>,
    asset: AssetSummary,
    draggedIds: number[],
  ) => void;
  onTileDragEnd?: (event: React.DragEvent<HTMLDivElement>) => void;
  scrollerTestId?: string;
  tileTestIdPrefix?: string;
  selectTestIdPrefix?: string;
  starTestIdPrefix?: string;
  footerSlot?: React.ReactNode;
}

const HORIZONTAL_PADDING_PX = 24; // px-3 (12px left + 12px right)
const WIDTH_JITTER_THRESHOLD_PX = 2;
const DAY_HEADER_HEIGHT_PX = 36;
const DEFAULT_GAP_PX = 8;

const SHORT_WEEKDAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'] as const;
const SHORT_MONTHS = [
  'Jan',
  'Feb',
  'Mar',
  'Apr',
  'May',
  'Jun',
  'Jul',
  'Aug',
  'Sep',
  'Oct',
  'Nov',
  'Dec',
] as const;

let lastMeasuredGridWidth = 1280;

export function computeTimelineColumns(
  clientWidth: number,
  density: TileDensity = 'balanced',
): number {
  const safeWidth = Math.max(320, Math.round(clientWidth));
  const targetTilePx = safeWidth >= 2200 ? 250 : safeWidth >= 1400 ? 220 : 190;
  const base = Math.max(
    2,
    Math.min(12, Math.floor((safeWidth - HORIZONTAL_PADDING_PX) / targetTilePx)),
  );
  if (density === 'cozy') return Math.max(2, base - 2);
  if (density === 'dense') return Math.min(12, base + 2);
  return base;
}

function appendRevParam(url: string, rev?: number): string {
  if (!rev || rev <= 0) return url;
  if (/[?&]rev=/.test(url)) return url;
  return `${url}${url.includes('?') ? '&' : '?'}rev=${encodeURIComponent(String(rev))}`;
}

/**
 * Builds responsive `src` and `srcSet` (`micro_320`, `grid_640`, `grid_1280`)
 * with `?rev=${edit_proxy_rev}` cache-busting whenever `edit_proxy_rev > 0`.
 */
export function buildAssetImageUrls(asset: AssetSummary): {
  src: string | null;
  srcSet?: string;
} {
  const rev = asset.edit_proxy_rev ?? 0;
  const rawMicro = asset.micro_url ?? null;
  const rawGrid = asset.grid_url ?? null;

  const micro = rawMicro ? appendRevParam(rawMicro, rev) : null;
  const grid = rawGrid ? appendRevParam(rawGrid, rev) : null;

  const proxyMatch = (rawGrid ?? rawMicro ?? '').match(
    /^(\/media\/proxy\/\d+)\/(micro_320|grid_640|grid_1280)/,
  );
  if (proxyMatch) {
    const base = proxyMatch[1]!;
    const u320 = appendRevParam(rawMicro || `${base}/micro_320`, rev);
    const u640 = appendRevParam(rawGrid || `${base}/grid_640`, rev);
    const u1280 = appendRevParam(`${base}/grid_1280`, rev);
    return {
      src: u640,
      srcSet: `${u320} 320w, ${u640} 640w, ${u1280} 1280w`,
    };
  }

  const src = grid || micro;
  if (!src) return { src: null };
  if (micro && grid && micro !== grid) {
    return {
      src: grid,
      srcSet: `${micro} 320w, ${grid} 640w`,
    };
  }
  return { src };
}

export function formatDaySectionHeader(
  iso: string | null | undefined,
  datePrecision?: 'year' | 'month' | 'day' | 'time' | null,
): {
  dateKey: string;
  label: string;
} {
  const parts = parseCaptureWallClock(iso, datePrecision);
  if (!parts) {
    return { dateKey: 'undated', label: 'Undated' };
  }
  const dt = new Date(Date.UTC(parts.year, parts.month - 1, parts.day));
  const weekday = SHORT_WEEKDAYS[dt.getUTCDay()] ?? '';
  const month = SHORT_MONTHS[parts.month - 1] ?? '';
  const dateKey = `${parts.year}-${String(parts.month).padStart(2, '0')}-${String(parts.day).padStart(2, '0')}`;
  return {
    dateKey,
    label: `${weekday}, ${month} ${parts.day}, ${parts.year}`,
  };
}

function getAssetAspectRatio(asset: AssetSummary): number {
  let ar = 4 / 3;
  if (
    typeof asset.aspect_ratio === 'number' &&
    Number.isFinite(asset.aspect_ratio) &&
    asset.aspect_ratio > 0
  ) {
    ar = asset.aspect_ratio;
  } else if (
    typeof asset.width === 'number' &&
    typeof asset.height === 'number' &&
    asset.width > 0 &&
    asset.height > 0
  ) {
    ar = asset.width / asset.height;
  }
  return Math.max(0.5, Math.min(2.6, ar));
}

function targetRowHeightForDensity(density: TileDensity): {
  target: number;
  min: number;
  max: number;
} {
  switch (density) {
    case 'cozy':
      return { target: 256, min: 176, max: 360 };
    case 'dense':
      return { target: 148, min: 104, max: 220 };
    default:
      return { target: 200, min: 136, max: 290 };
  }
}

function packJustifiedSection(
  entries: Array<{ asset: AssetSummary; index: number }>,
  contentWidth: number,
  density: TileDensity,
  gap: number,
  sectionKeyPrefix: string,
): GridVirtualRow[] {
  const rows: GridVirtualRow[] = [];
  const safeWidth = Math.max(300, Math.floor(contentWidth));
  const { target, min, max } = targetRowHeightForDensity(density);

  let current: Array<{ asset: AssetSummary; index: number; ar: number }> = [];
  let sumAr = 0;

  const flushRow = (isLastRow: boolean, rowIdx: number) => {
    if (current.length === 0) return;
    const totalGap = gap * (current.length - 1);
    const available = Math.max(120, safeWidth - totalGap);
    const naturalWidth = sumAr * target;

    let rowHeight: number;
    let justifyToEdge = true;

    if (isLastRow && naturalWidth < available * 0.72) {
      // Do not wildly stretch an incomplete trailing row (prevents giant portrait blowups)
      rowHeight = target;
      justifyToEdge = false;
    } else {
      rowHeight = Math.max(min, Math.min(max, Math.round(available / Math.max(0.1, sumAr))));
    }

    const items: JustifiedTileLayout[] = [];
    let usedWidth = 0;
    for (let i = 0; i < current.length; i += 1) {
      const item = current[i]!;
      const isLastTile = i === current.length - 1;
      let widthPx: number;
      if (justifyToEdge && isLastTile) {
        widthPx = Math.max(60, available - usedWidth);
      } else {
        widthPx = Math.max(60, Math.min(available, Math.round(item.ar * rowHeight)));
      }
      usedWidth += widthPx;
      items.push({
        asset: item.asset,
        index: item.index,
        widthPx,
        heightPx: rowHeight,
      });
    }

    rows.push({
      type: 'row',
      key: `${sectionKeyPrefix}-jrow-${rowIdx}-${current[0]!.asset.id}`,
      height: rowHeight,
      items,
    });
    current = [];
    sumAr = 0;
  };

  let rowCounter = 0;
  for (const entry of entries) {
    const ar = getAssetAspectRatio(entry.asset);
    const candidateCount = current.length + 1;
    const candidateWidth = (sumAr + ar) * target + gap * (candidateCount - 1);

    if (current.length > 0 && candidateWidth > safeWidth) {
      // Decide whether adding this item or flushing now produces a height closer to target
      const availWithout = Math.max(120, safeWidth - gap * (current.length - 1));
      const availWith = Math.max(120, safeWidth - gap * current.length);
      const heightWithout = availWithout / Math.max(0.1, sumAr);
      const heightWith = availWith / Math.max(0.1, sumAr + ar);

      if (heightWith >= min && Math.abs(heightWith - target) < Math.abs(heightWithout - target)) {
        current.push({ ...entry, ar });
        sumAr += ar;
        flushRow(false, rowCounter++);
        continue;
      }

      flushRow(false, rowCounter++);
    }

    current.push({ ...entry, ar });
    sumAr += ar;
  }

  flushRow(true, rowCounter++);
  return rows;
}

function packSquareSection(
  entries: Array<{ asset: AssetSummary; index: number }>,
  contentWidth: number,
  columns: number,
  gap: number,
  sectionKeyPrefix: string,
): GridVirtualRow[] {
  const safeCols = Math.max(1, columns);
  const safeWidth = Math.max(300, Math.floor(contentWidth));
  const tileSize = Math.max(
    120,
    Math.floor((safeWidth - gap * (safeCols - 1)) / safeCols),
  );
  const rows: GridVirtualRow[] = [];

  for (let start = 0; start < entries.length; start += safeCols) {
    const slice = entries.slice(start, start + safeCols);
    rows.push({
      type: 'row',
      key: `${sectionKeyPrefix}-srow-${start}-${slice[0]!.asset.id}`,
      height: tileSize,
      items: slice.map((entry) => ({
        asset: entry.asset,
        index: entry.index,
        widthPx: tileSize,
        heightPx: tileSize,
      })),
    });
  }
  return rows;
}

/**
 * Computes the virtualized row list (optional Day/Location headers + Justified or Square tile rows).
 */
export function buildGridVirtualRows(options: {
  assets: AssetSummary[];
  contentWidth: number;
  layoutMode: GridLayoutMode;
  density: TileDensity;
  columns: number;
  gap: number;
  groupByDay: boolean;
}): GridVirtualRow[] {
  const { assets, contentWidth, layoutMode, density, columns, gap, groupByDay } = options;
  if (assets.length === 0) return [];

  if (!groupByDay) {
    const allEntries = assets.map((asset, index) => ({ asset, index }));
    return layoutMode === 'justified'
      ? packJustifiedSection(allEntries, contentWidth, density, gap, 'flat')
      : packSquareSection(allEntries, contentWidth, columns, gap, 'flat');
  }

  // Group consecutive assets sharing the same calendar day (preserves exact index order)
  const sections: Array<{
    dateKey: string;
    label: string;
    location: string | null;
    entries: Array<{ asset: AssetSummary; index: number }>;
  }> = [];

  for (let i = 0; i < assets.length; i += 1) {
    const asset = assets[i]!;
    const { dateKey, label } = formatDaySectionHeader(asset.captured_at, asset.date_precision);
    const prev = sections[sections.length - 1];
    if (prev && prev.dateKey === dateKey) {
      prev.entries.push({ asset, index: i });
    } else {
      sections.push({
        dateKey,
        label,
        location: null,
        entries: [{ asset, index: i }],
      });
    }
  }

  const out: GridVirtualRow[] = [];
  sections.forEach((sec, secIdx) => {
    // Pick dominant non-empty location_short for the day header
    const locCounts = new Map<string, number>();
    for (const e of sec.entries) {
      const loc = e.asset.location_short?.trim();
      if (loc) {
        locCounts.set(loc, (locCounts.get(loc) ?? 0) + 1);
      }
    }
    let topLoc: string | null = null;
    let topCount = 0;
    for (const [loc, count] of locCounts.entries()) {
      if (count > topCount) {
        topLoc = loc;
        topCount = count;
      }
    }

    const prefix = `sec-${secIdx}-${sec.dateKey}`;
    out.push({
      type: 'header',
      key: `${prefix}-hdr`,
      dateKey: sec.dateKey,
      label: sec.label,
      location: topLoc,
      assetIds: sec.entries.map((e) => e.asset.id),
      height: DAY_HEADER_HEIGHT_PX,
    });

    const packed =
      layoutMode === 'justified'
        ? packJustifiedSection(sec.entries, contentWidth, density, gap, prefix)
        : packSquareSection(sec.entries, contentWidth, columns, gap, prefix);
    out.push(...packed);
  });

  return out;
}

function readScrollerWidth(el: HTMLElement, entry?: ResizeObserverEntry): number {
  if (el.clientWidth > 0) {
    return Math.round(el.clientWidth);
  }
  if (entry && entry.contentRect.width > 0) {
    return Math.round(entry.contentRect.width + HORIZONTAL_PADDING_PX);
  }
  return 0;
}

const observeGridElementRect = (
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
  return formatCaptureShortDate(iso) || (iso ? iso.slice(0, 10) : '');
}

function placeholderBg(color: string | null): string {
  if (color && /^#[0-9a-fA-F]{3,8}$/.test(color.trim())) {
    return color.trim();
  }
  return 'var(--mm-bg-elevated)';
}

interface MarqueeRect {
  left: number;
  top: number;
  width: number;
  height: number;
}

export function VirtualizedPhotoGrid({
  assets,
  selectedIndex,
  selectedIds,
  onSelectIndex,
  onOpenAsset,
  onSelectedIdsChange,
  columns,
  onColumnsChange,
  density = 'balanced',
  layoutMode: layoutModeProp,
  badgeOverlayMode: badgeModeProp,
  groupByDay = true,
  selectionResetKey,
  hasMore = false,
  loading = false,
  loadingMore = false,
  onLoadMore,
  jumpSignal = null,
  initialScrollTop,
  onScrollTopChange,
  onTopVisibleAssetChange,
  onFindSimilar,
  renderTileExtraActions,
  draggableTiles = false,
  onTileDragStart,
  onTileDragEnd,
  scrollerTestId = 'timeline-grid-scroller',
  tileTestIdPrefix = 'asset-tile',
  selectTestIdPrefix = 'tile-select',
  starTestIdPrefix = 'tile-stars',
  footerSlot,
}: VirtualizedPhotoGridProps) {
  const storeLayoutMode = useAppStore((s) => s.gridLayoutMode);
  const storeBadgeMode = useAppStore((s) => s.badgeOverlayMode);
  const layoutMode = layoutModeProp ?? storeLayoutMode;
  const badgeOverlayMode = badgeModeProp ?? storeBadgeMode;

  const scrollRef = useRef<HTMLDivElement | null>(null);
  const [containerWidth, setContainerWidth] = useState<number>(() => lastMeasuredGridWidth);
  const containerWidthRef = useRef<number>(containerWidth);
  const columnsRef = useRef<number>(columns);
  const densityRef = useRef<TileDensity>(density);
  const onColumnsChangeRef = useRef(onColumnsChange);
  columnsRef.current = columns;
  densityRef.current = density;
  onColumnsChangeRef.current = onColumnsChange;

  const [lastClickedIndex, setLastClickedIndex] = useState<number | null>(null);
  const [videoScrub, setVideoScrub] = useState<{
    assetId: number;
    frameIndex: number;
    timeSec: number;
    pct: number;
  } | null>(null);

  // Rubber-band drag marquee state
  const [marqueeRect, setMarqueeRect] = useState<MarqueeRect | null>(null);
  const marqueeAnchorRef = useRef<{
    clientX: number;
    clientY: number;
    contentX: number;
    contentY: number;
    additive: boolean;
    baseSelection: Set<number>;
    active: boolean;
  } | null>(null);
  const justFinishedMarqueeRef = useRef(false);

  const restoredScrollRef = useRef(false);
  const latestScrollTopRef = useRef<number>(initialScrollTop ?? 0);
  const onScrollTopChangeRef = useRef(onScrollTopChange);
  onScrollTopChangeRef.current = onScrollTopChange;

  const selectedIdsRef = useRef(selectedIds);
  selectedIdsRef.current = selectedIds;
  const onSelectedIdsChangeRef = useRef(onSelectedIdsChange);
  onSelectedIdsChangeRef.current = onSelectedIdsChange;

  // Automatically clear selectedIds whenever active filters / search / folder change
  const prevResetKeyRef = useRef<string | undefined>(selectionResetKey);
  useEffect(() => {
    if (prevResetKeyRef.current !== selectionResetKey) {
      prevResetKeyRef.current = selectionResetKey;
      setLastClickedIndex(null);
      if (selectedIdsRef.current.size > 0) {
        onSelectedIdsChangeRef.current(new Set());
      }
    }
  }, [selectionResetKey]);

  // Synchronous pre-paint container width measurement + stable ResizeObserver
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
      lastMeasuredGridWidth = measured;
      setContainerWidth(measured);
      const nextCols = computeTimelineColumns(measured, densityRef.current);
      if (nextCols !== columnsRef.current) {
        columnsRef.current = nextCols;
        onColumnsChangeRef.current?.(nextCols);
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
  }, [assets.length > 0, loading]);

  // Restore saved scrollTop across view switches
  useLayoutEffect(() => {
    const el = scrollRef.current;
    if (!el || restoredScrollRef.current) return;
    if (initialScrollTop !== undefined && initialScrollTop > 0 && assets.length > 0) {
      el.scrollTop = initialScrollTop;
      latestScrollTopRef.current = initialScrollTop;
      restoredScrollRef.current = true;
    }
  }, [initialScrollTop, assets.length]);

  useEffect(() => {
    return () => {
      onScrollTopChangeRef.current?.(latestScrollTopRef.current);
    };
  }, []);

  const gap = DEFAULT_GAP_PX;
  const contentWidth = Math.max(320, containerWidth - HORIZONTAL_PADDING_PX);

  const virtualRowModels = useMemo(
    () =>
      buildGridVirtualRows({
        assets,
        contentWidth,
        layoutMode,
        density,
        columns,
        gap,
        groupByDay,
      }),
    [assets, contentWidth, layoutMode, density, columns, gap, groupByDay],
  );

  // Map asset index -> virtual row index for O(1) keyboard scrollToIndex
  const assetIndexToRowIndex = useMemo(() => {
    const map = new Map<number, number>();
    virtualRowModels.forEach((row, rIdx) => {
      if (row.type === 'row') {
        for (const item of row.items) {
          map.set(item.index, rIdx);
        }
      }
    });
    return map;
  }, [virtualRowModels]);

  const getScrollElement = useCallback(() => scrollRef.current, []);
  const estimateSize = useCallback(
    (rowIdx: number) => {
      const model = virtualRowModels[rowIdx];
      return model ? model.height + gap : 208;
    },
    [virtualRowModels, gap],
  );

  const virtualizer = useVirtualizer({
    count: virtualRowModels.length,
    getScrollElement,
    estimateSize,
    overscan: 5,
    initialRect: { width: 1200, height: 800 },
    observeElementRect: observeGridElementRect,
  });

  useLayoutEffect(() => {
    virtualizer.measure();
  }, [virtualRowModels, virtualizer]);

  const virtualItems = virtualizer.getVirtualItems();

  // Keyset infinite loading when nearing bottom (skip premature mount fetch on tiny un-scrolled lists)
  useEffect(() => {
    const last = virtualItems[virtualItems.length - 1];
    if (!last || !onLoadMore) return;
    const scroller = scrollRef.current;
    const hasScrolled = (scroller?.scrollTop ?? 0) > 0;
    if (
      (hasScrolled || virtualRowModels.length > 6) &&
      last.index >= virtualRowModels.length - 3 &&
      hasMore &&
      !loadingMore &&
      !loading
    ) {
      onLoadMore();
    }
  }, [virtualItems, virtualRowModels.length, hasMore, loadingMore, loading, onLoadMore]);

  // Report top visible photo to parent (e.g. Sticky Month/Year HUD)
  const lastReportedAssetIdRef = useRef<number | null>(null);
  useEffect(() => {
    if (!onTopVisibleAssetChange) return;
    if (assets.length === 0) {
      if (lastReportedAssetIdRef.current !== null) {
        lastReportedAssetIdRef.current = null;
        onTopVisibleAssetChange(null);
      }
      return;
    }
    let candidate: AssetSummary | null = null;
    for (const vItem of virtualItems) {
      const model = virtualRowModels[vItem.index];
      if (model && model.type === 'row' && model.items.length > 0) {
        candidate = model.items[0]!.asset;
        break;
      }
    }
    if (!candidate) {
      candidate = assets[0] ?? null;
    }
    const nextId = candidate?.id ?? null;
    if (nextId !== lastReportedAssetIdRef.current) {
      lastReportedAssetIdRef.current = nextId;
      onTopVisibleAssetChange(candidate);
    }
  }, [virtualItems, virtualRowModels, assets, onTopVisibleAssetChange]);

  // Keep keyboard-selected row scrolled into view when selection index changes
  const prevSelectedIndexRef = useRef<number>(selectedIndex);
  useEffect(() => {
    if (prevSelectedIndexRef.current === selectedIndex) return;
    prevSelectedIndexRef.current = selectedIndex;
    if (assets.length === 0 || selectedIndex < 0) return;
    const targetRow = assetIndexToRowIndex.get(selectedIndex);
    if (targetRow !== undefined) {
      virtualizer.scrollToIndex(targetRow, { align: 'auto' });
    }
  }, [selectedIndex, assets.length, assetIndexToRowIndex, virtualizer]);

  // Handle explicit gg / G jump signals
  useEffect(() => {
    if (!jumpSignal || virtualRowModels.length === 0) return;
    if (jumpSignal.type === 'top') {
      virtualizer.scrollToIndex(0, { align: 'start' });
    } else {
      virtualizer.scrollToIndex(virtualRowModels.length - 1, { align: 'end' });
    }
  }, [jumpSignal, virtualRowModels.length, virtualizer]);

  // Multi-select helpers
  const toggleAssetSelected = useCallback(
    (itemIndex: number, shiftKey: boolean) => {
      const target = assets[itemIndex];
      if (!target) return;
      const next = new Set(selectedIdsRef.current);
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
      setLastClickedIndex(itemIndex);
      onSelectedIdsChangeRef.current(next);
    },
    [assets, lastClickedIndex, selectedIndex],
  );

  const toggleDaySelected = useCallback((dayAssetIds: number[]) => {
    const next = new Set(selectedIdsRef.current);
    const allSelected = dayAssetIds.length > 0 && dayAssetIds.every((id) => next.has(id));
    if (allSelected) {
      for (const id of dayAssetIds) next.delete(id);
    } else {
      for (const id of dayAssetIds) next.add(id);
    }
    onSelectedIdsChangeRef.current(next);
  }, []);

  // Rubber-band drag-marquee multi-select listeners
  useEffect(() => {
    const handleMouseMove = (e: MouseEvent) => {
      const anchor = marqueeAnchorRef.current;
      const scroller = scrollRef.current;
      if (!anchor || !scroller) return;

      const dx = Math.abs(e.clientX - anchor.clientX);
      const dy = Math.abs(e.clientY - anchor.clientY);
      if (!anchor.active && dx < 6 && dy < 6) {
        return;
      }
      anchor.active = true;

      const scrollerRect = scroller.getBoundingClientRect();
      const curContentX = e.clientX - scrollerRect.left + scroller.scrollLeft;
      const curContentY = e.clientY - scrollerRect.top + scroller.scrollTop;

      const left = Math.min(anchor.contentX, curContentX);
      const top = Math.min(anchor.contentY, curContentY);
      const width = Math.abs(curContentX - anchor.contentX);
      const height = Math.abs(curContentY - anchor.contentY);
      setMarqueeRect({ left, top, width, height });

      // Viewport-space box for DOM tile intersection
      const vLeft = Math.min(anchor.clientX, e.clientX);
      const vRight = Math.max(anchor.clientX, e.clientX);
      const vTop = Math.min(anchor.clientY, e.clientY);
      const vBottom = Math.max(anchor.clientY, e.clientY);

      const next = anchor.additive ? new Set(anchor.baseSelection) : new Set<number>();
      const tileNodes = scroller.querySelectorAll<HTMLElement>('[data-tile-asset-id]');
      tileNodes.forEach((node) => {
        const rect = node.getBoundingClientRect();
        const intersects =
          rect.right >= vLeft &&
          rect.left <= vRight &&
          rect.bottom >= vTop &&
          rect.top <= vBottom;
        if (intersects) {
          const idNum = Number(node.dataset.tileAssetId);
          if (Number.isFinite(idNum)) {
            next.add(idNum);
          }
        }
      });
      onSelectedIdsChangeRef.current(next);
    };

    const handleMouseUp = () => {
      const anchor = marqueeAnchorRef.current;
      if (!anchor) return;
      const wasActive = anchor.active;
      marqueeAnchorRef.current = null;
      setMarqueeRect(null);
      if (wasActive) {
        justFinishedMarqueeRef.current = true;
        window.setTimeout(() => {
          justFinishedMarqueeRef.current = false;
        }, 60);
      }
    };

    window.addEventListener('mousemove', handleMouseMove);
    window.addEventListener('mouseup', handleMouseUp);
    return () => {
      window.removeEventListener('mousemove', handleMouseMove);
      window.removeEventListener('mouseup', handleMouseUp);
    };
  }, []);

  const handleScrollerMouseDown = (e: React.MouseEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    if (draggableTiles) return;
    const target = e.target as HTMLElement | null;
    if (!target) return;
    // Never hijack clicks on checkboxes, buttons, inputs, or day headers
    if (target.closest('button, input, [role="checkbox"], [data-day-header="true"]')) {
      return;
    }
    const scroller = scrollRef.current;
    if (!scroller) return;
    const rect = scroller.getBoundingClientRect();
    marqueeAnchorRef.current = {
      clientX: e.clientX,
      clientY: e.clientY,
      contentX: e.clientX - rect.left + scroller.scrollLeft,
      contentY: e.clientY - rect.top + scroller.scrollTop,
      additive: e.shiftKey || e.ctrlKey || e.metaKey,
      baseSelection: new Set(selectedIdsRef.current),
      active: false,
    };
  };

  const showAllBadges = badgeOverlayMode === 'all';
  const showMinimalBadges = badgeOverlayMode === 'all' || badgeOverlayMode === 'minimal';

  return (
    <div
      ref={scrollRef}
      onMouseDown={handleScrollerMouseDown}
      onScroll={(e) => {
        const nextTop = e.currentTarget.scrollTop;
        latestScrollTopRef.current = nextTop;
        onScrollTopChangeRef.current?.(nextTop);
      }}
      style={{ scrollbarGutter: 'stable' }}
      className="flex-1 overflow-y-auto overflow-x-hidden px-3 py-3 focus:outline-none relative select-none"
      data-testid={scrollerTestId}
      data-layout-mode={layoutMode}
      data-badge-mode={badgeOverlayMode}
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
          {virtualItems.map((virtualRow) => {
            const model = virtualRowModels[virtualRow.index];
            if (!model) return null;

            if (model.type === 'header') {
              const allInDaySelected =
                model.assetIds.length > 0 && model.assetIds.every((id) => selectedIds.has(id));
              const someInDaySelected =
                !allInDaySelected && model.assetIds.some((id) => selectedIds.has(id));

              return (
                <div
                  key={model.key}
                  data-index={virtualRow.index}
                  data-day-header="true"
                  data-testid={`day-header-${model.dateKey}`}
                  style={{
                    position: 'absolute',
                    top: 0,
                    left: 0,
                    width: '100%',
                    height: `${model.height}px`,
                    transform: `translateY(${virtualRow.start}px)`,
                  }}
                  className="flex items-center justify-between gap-2 pt-2 pb-1 px-0.5"
                >
                  <div className="flex items-center gap-2 min-w-0">
                    <button
                      type="button"
                      role="checkbox"
                      aria-checked={
                        allInDaySelected ? true : someInDaySelected ? 'mixed' : false
                      }
                      aria-label={`Select all photos from ${model.label}`}
                      data-testid={`day-select-${model.dateKey}`}
                      onClick={(e) => {
                        e.stopPropagation();
                        toggleDaySelected(model.assetIds);
                      }}
                      className={`w-4 h-4 rounded flex items-center justify-center border transition-colors shrink-0 ${
                        allInDaySelected
                          ? 'bg-[var(--mm-accent)] border-[var(--mm-accent)] text-[var(--mm-accent-fg)]'
                          : someInDaySelected
                            ? 'bg-[var(--mm-accent)]/35 border-[var(--mm-accent)] text-[var(--mm-fg)]'
                            : 'border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-transparent hover:border-[var(--mm-accent)]'
                      }`}
                    >
                      <Check className="w-3 h-3 stroke-[3]" />
                    </button>
                    <h2 className="mm-text-sm font-semibold text-[var(--mm-fg)] truncate">
                      {model.label}
                      {model.location && (
                        <span className="font-normal text-[var(--mm-fg-muted)]">
                          {' — '}
                          <MapPin className="w-3 h-3 inline-block -mt-0.5 mr-0.5 text-[var(--mm-accent)]/80" />
                          {model.location}
                        </span>
                      )}
                    </h2>
                  </div>
                  <span className="font-mono-tabular mm-text-xs text-[var(--mm-fg-muted)] shrink-0">
                    {model.assetIds.length}
                  </span>
                </div>
              );
            }

            return (
              <div
                key={model.key}
                data-index={virtualRow.index}
                data-testid="grid-photo-row"
                style={{
                  position: 'absolute',
                  top: 0,
                  left: 0,
                  width: '100%',
                  height: `${model.height}px`,
                  transform: `translateY(${virtualRow.start}px)`,
                  display: 'flex',
                  alignItems: 'stretch',
                  gap: `${gap}px`,
                }}
              >
                {model.items.map(({ asset, index: itemIndex, widthPx, heightPx }) => {
                  const isSelected = itemIndex === selectedIndex;
                  const isMultiSelected = selectedIds.has(asset.id);
                  const isRejected = asset.flag === 'reject';
                  const { src: thumbSrc, srcSet } = buildAssetImageUrls(asset);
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
                  const scrubRow = activeScrub ? Math.floor(activeScrub.frameIndex / scrubCols) : 0;
                  const scrubBgPosX = scrubCols > 1 ? (scrubCol / (scrubCols - 1)) * 100 : 0;
                  const scrubBgPosY = scrubRows > 1 ? (scrubRow / (scrubRows - 1)) * 100 : 0;

                  return (
                    <div
                      key={asset.id}
                      role="button"
                      tabIndex={-1}
                      draggable={draggableTiles}
                      data-tile-asset-id={asset.id}
                      data-testid={`${tileTestIdPrefix}-${asset.id}`}
                      data-selected={isSelected ? 'true' : 'false'}
                      data-focused={isSelected ? 'true' : 'false'}
                      data-multi-selected={isMultiSelected ? 'true' : 'false'}
                      onDragStart={(e) => {
                        if (!draggableTiles) return;
                        const draggedIds = selectedIdsRef.current.has(asset.id)
                          ? Array.from(selectedIdsRef.current)
                          : [asset.id];
                        try {
                          e.dataTransfer.setData(
                            'application/x-mirrormere-assets',
                            JSON.stringify(draggedIds),
                          );
                          e.dataTransfer.effectAllowed = 'move';
                        } catch {
                          // ignore in synthetic test environments
                        }
                        onTileDragStart?.(e, asset, draggedIds);
                      }}
                      onDragEnd={(e) => {
                        if (draggableTiles) onTileDragEnd?.(e);
                      }}
                      onClick={(e) => {
                        if (justFinishedMarqueeRef.current) {
                          e.preventDefault();
                          return;
                        }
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
                        onOpenAsset(itemIndex);
                      }}
                      onMouseMove={(e) => {
                        if (!canScrubVideo || !spriteMeta) return;
                        const rect = e.currentTarget.getBoundingClientRect();
                        const width = rect.width > 0 ? rect.width : widthPx;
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
                      style={{
                        width: `${widthPx}px`,
                        height: `${heightPx}px`,
                        flex: '0 0 auto',
                        backgroundColor: placeholderBg(asset.blurhash_or_color),
                      }}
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
                          srcSet={srcSet}
                          sizes={`${Math.ceil(widthPx)}px`}
                          alt={asset.filename}
                          loading="lazy"
                          decoding="async"
                          draggable={false}
                          className="w-full h-full object-cover transition-transform duration-200 group-hover:scale-[1.015]"
                        />
                      ) : (
                        <div className="w-full h-full flex items-center justify-center mm-text-xs font-mono-tabular text-[var(--mm-fg-muted)] px-2 text-center truncate">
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
                          data-testid={`${selectTestIdPrefix}-${asset.id}`}
                          onClick={(e) => {
                            e.stopPropagation();
                            toggleAssetSelected(itemIndex, e.shiftKey);
                          }}
                          onDoubleClick={(e) => e.stopPropagation()}
                          className={`pointer-events-auto w-5 h-5 rounded flex items-center justify-center border shadow transition-opacity ${
                            isMultiSelected
                              ? 'opacity-100 bg-[var(--mm-accent)] border-[var(--mm-accent)] text-[var(--mm-accent-fg)]'
                              : selectedIds.size > 0
                                ? 'opacity-90 bg-black/65 border-white/60 text-transparent hover:border-[var(--mm-accent)]'
                                : 'opacity-0 group-hover:opacity-100 focus:opacity-100 bg-black/65 border-white/60 text-transparent hover:border-[var(--mm-accent)]'
                          }`}
                        >
                          <Check className="w-3 h-3 stroke-[3]" />
                        </button>

                        {showMinimalBadges && asset.media_type === 'video' && (
                          <span
                            data-testid={
                              activeScrub
                                ? `video-scrub-time-${asset.id}`
                                : `video-duration-${asset.id}`
                            }
                            className={`inline-flex items-center gap-1 px-1.5 py-0.5 text-[0.6875rem] font-mono-tabular font-semibold rounded ${
                              activeScrub
                                ? 'bg-[var(--mm-accent)] text-[var(--mm-accent-fg)]'
                                : 'bg-black/75 text-white'
                            }`}
                          >
                            <Film className="w-2.5 h-2.5" />
                            {activeScrub
                              ? formatTimestampMmSs(activeScrub.timeSec)
                              : formatDuration(asset.duration_sec)}
                          </span>
                        )}
                        {showAllBadges &&
                          asset.media_type === 'video' &&
                          asset.matched_timestamp_sec != null &&
                          !activeScrub && (
                            <span
                              data-testid={`video-matched-ts-${asset.id}`}
                              className="px-1.5 py-0.5 text-[0.6875rem] font-mono-tabular font-semibold bg-[var(--mm-accent)]/90 text-[var(--mm-accent-fg)] rounded"
                            >
                              Match {formatTimestampMmSs(asset.matched_timestamp_sec)}
                            </span>
                          )}
                        {showMinimalBadges && asset.has_live_photo && (
                          <span className="px-1.5 py-0.5 text-[0.6875rem] font-mono-tabular font-semibold bg-black/75 text-[var(--mm-warning)] rounded">
                            LIVE
                          </span>
                        )}
                        {showMinimalBadges && asset.has_motion_photo && !asset.has_live_photo && (
                          <span
                            data-testid={`motion-badge-${asset.id}`}
                            className="inline-flex items-center gap-0.5 px-1.5 py-0.5 text-[0.6875rem] font-mono-tabular font-semibold bg-black/75 text-[var(--mm-warning)] rounded"
                          >
                            <Play className="w-2.5 h-2.5 fill-current" />
                            MOTION
                          </span>
                        )}
                        {showAllBadges && asset.has_raw_pair && (
                          <span className="px-1.5 py-0.5 text-[0.6875rem] font-mono-tabular font-semibold bg-black/75 text-[var(--mm-accent)] rounded">
                            RAW
                          </span>
                        )}
                        {showAllBadges && (asset.burst_count ?? 1) > 1 && (
                          <span
                            data-testid={`burst-badge-${asset.id}`}
                            className="inline-flex items-center gap-0.5 px-1.5 py-0.5 text-[0.6875rem] font-mono-tabular font-semibold bg-black/80 text-white border border-white/20 rounded"
                          >
                            <Layers className="w-2.5 h-2.5 text-[var(--mm-accent)]" />
                            <span>{asset.burst_count}</span>
                          </span>
                        )}
                      </div>

                      {/* Top-right Quick Hover Find Similar + Extra Actions + Pick/Reject Badge */}
                      <div className="absolute top-1.5 right-1.5 z-20 flex items-center gap-1">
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
                            className="opacity-0 group-hover:opacity-100 focus:opacity-100 w-6 h-6 rounded-full bg-black/75 hover:bg-[var(--mm-accent)] text-white hover:text-[var(--mm-accent-fg)] border border-white/20 flex items-center justify-center shadow transition-all"
                          >
                            <Images className="w-3 h-3" />
                          </button>
                        )}
                        {renderTileExtraActions?.(asset, itemIndex)}
                        {showMinimalBadges && asset.flag !== 'none' && (
                          <div
                            className="w-5 h-5 rounded-full flex items-center justify-center shadow"
                            style={{
                              backgroundColor:
                                asset.flag === 'pick'
                                  ? 'var(--mm-success)'
                                  : 'var(--mm-danger)',
                              color:
                                asset.flag === 'pick'
                                  ? 'var(--mm-success-fg)'
                                  : 'var(--mm-danger-fg)',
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

                      {/* Superimposed Star Rating Badge */}
                      {showMinimalBadges && asset.rating > 0 && (
                        <StarRatingBadge
                          rating={asset.rating}
                          testId={`${starTestIdPrefix}-${asset.id}`}
                          className="absolute bottom-1.5 right-1.5 z-10"
                        />
                      )}

                      {/* Bottom Metadata Strip (hover / keyboard focus) */}
                      {showAllBadges && (
                        <div
                          className={`pointer-events-none absolute inset-x-0 bottom-0 px-2 py-1.5 bg-gradient-to-t from-black/80 via-black/40 to-transparent flex items-end justify-between gap-1 transition-opacity ${
                            isSelected ? 'opacity-100' : 'opacity-0 group-hover:opacity-100'
                          }`}
                        >
                          <div
                            className={`min-w-0 truncate text-[0.6875rem] text-white/90 ${
                              asset.rating > 0 ? 'pr-20' : ''
                            }`}
                          >
                            {asset.location_short ||
                              formatShortDate(asset.captured_at) ||
                              asset.filename}
                          </div>
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            );
          })}
        </div>
      )}

      {/* Rubber-band Drag-Marquee Overlay */}
      {marqueeRect && marqueeRect.width > 2 && marqueeRect.height > 2 && (
        <div
          data-testid="grid-marquee-box"
          style={{
            left: `${marqueeRect.left}px`,
            top: `${marqueeRect.top}px`,
            width: `${marqueeRect.width}px`,
            height: `${marqueeRect.height}px`,
          }}
          className="pointer-events-none absolute z-30 border-2 border-[var(--mm-accent)] bg-[var(--mm-accent)]/18 rounded-xs"
        />
      )}

      {loadingMore && (
        <div className="py-4 text-center mm-text-xs text-[var(--mm-fg-muted)]">
          Loading more photos…
        </div>
      )}

      {footerSlot}
    </div>
  );
}
