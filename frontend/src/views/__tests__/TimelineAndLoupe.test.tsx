import { createRef, useState } from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { apiClient } from '../../api/client';
import type { AssetDetail, AssetSummary } from '../../api/types';
import { LoupeView } from '../LoupeView';
import { computeTimelineColumns, TimelineView } from '../TimelineView';

const SAMPLE_ASSETS: AssetSummary[] = [
  {
    id: 101,
    library_id: 1,
    rel_path: '2024/Japan/DSC01024.JPG',
    filename: 'DSC01024.JPG',
    media_type: 'photo',
    width: 6000,
    height: 4000,
    aspect_ratio: 1.5,
    captured_at: '2024-11-12T09:15:00Z',
    rating: 5,
    flag: 'pick',
    has_live_photo: true,
    has_raw_pair: true,
    location_short: 'Shibuya, Tokyo',
    scene_summary: 'Rainy neon crosswalk at dusk',
    blurhash_or_color: '#1e2433',
    micro_url: '/media/micro/101.webp',
    grid_url: '/media/grid/101.webp',
  },
  {
    id: 102,
    library_id: 1,
    rel_path: '2024/Japan/CLIP_004.MOV',
    filename: 'CLIP_004.MOV',
    media_type: 'video',
    width: 3840,
    height: 2160,
    aspect_ratio: 1.77,
    captured_at: '2024-11-13T18:40:00Z',
    rating: 0,
    flag: 'none',
    has_live_photo: false,
    has_raw_pair: false,
    location_short: 'Kyoto',
    scene_summary: null,
    blurhash_or_color: '#202636',
    micro_url: '/media/micro/102.webp',
    grid_url: '/media/grid/102.webp',
    duration_sec: 14,
  },
];

const SAMPLE_DETAIL: AssetDetail = {
  ...SAMPLE_ASSETS[0]!,
  loupe_url: '/media/loupe/101.webp',
  original_url: '/media/original/101.jpg',
  live_video_url: '/media/live/101.mov',
  byte_size: 4_820_000,
  metadata: {
    camera_make: 'Sony',
    camera_model: 'ILCE-7M4',
    lens_model: 'FE 35mm F1.4 GM',
    focal_length_mm: 35,
    aperture: 1.4,
    shutter_speed: '1/250',
    iso: 800,
    gps_lat: 35.6595,
    gps_lon: 139.7004,
  },
  location: {
    country: 'Japan',
    region: 'Tokyo',
    city: 'Shibuya',
    locality: 'Shibuya Crossing',
    source: 'gps',
  },
  vlm: {
    model_id: 'qwen/qwen4-35b-a3b',
    scene_summary: 'Pedestrians crossing a rain-slicked intersection illuminated by neon signs.',
    tags: ['street', 'rain', 'neon'],
    subjects: ['pedestrians'],
    objects: ['umbrellas'],
    setting: 'urban street',
    lighting: 'neon dusk',
    mood: ['cinematic', 'moody'],
    quality_sharpness: 'sharp',
    quality_exposure: 'balanced',
    quality_framing: 'strong',
    aesthetic_tier: 5,
    is_screenshot_or_doc: false,
    ocr_text: null,
  },
  pairs: [],
  user_caption: 'First night in Tokyo',
};

describe('TimelineView & LoupeView', () => {
  it('renders graceful empty state when no libraries are configured', () => {
    const onOpenSettings = vi.fn();

    render(
      <TimelineView
        assets={[]}
        totalCount={0}
        loading={false}
        loadingMore={false}
        hasMore={false}
        selectedIndex={0}
        columns={5}
        onColumnsChange={vi.fn()}
        onSelectIndex={vi.fn()}
        onOpenAsset={vi.fn()}
        onLoadMore={vi.fn()}
        filters={{ quickFilter: 'all', q: '', libraryId: null, year: null, month: null }}
        onFiltersChange={vi.fn()}
        buckets={[]}
        libraries={[]}
        offlineMode={false}
        pipelineStatus={null}
        searchInputRef={createRef<HTMLInputElement>()}
        onOpenSettings={onOpenSettings}
        onOpenPipeline={vi.fn()}
        onOpenHelp={vi.fn()}
      />,
    );

    const addBtn = screen.getByRole('button', { name: /Add Photo Folder/i });
    expect(addBtn).toBeInTheDocument();
    fireEvent.click(addBtn);
    expect(onOpenSettings).toHaveBeenCalledWith(0);
  });

  it('renders virtualized grid tiles with badges and right-edge date scrubber', () => {
    const onFiltersChange = vi.fn();

    render(
      <TimelineView
        assets={SAMPLE_ASSETS}
        totalCount={2}
        loading={false}
        loadingMore={false}
        hasMore={false}
        selectedIndex={0}
        columns={5}
        onColumnsChange={vi.fn()}
        onSelectIndex={vi.fn()}
        onOpenAsset={vi.fn()}
        onLoadMore={vi.fn()}
        filters={{ quickFilter: 'all', q: '', libraryId: null, year: null, month: null }}
        onFiltersChange={onFiltersChange}
        buckets={[{ year: 2024, month: 11, count: 2 }]}
        libraries={[{ id: 1, name: 'Personal', root_path: '/data/photos' }]}
        offlineMode
        pipelineStatus={null}
        searchInputRef={createRef<HTMLInputElement>()}
        onOpenSettings={vi.fn()}
        onOpenPipeline={vi.fn()}
        onOpenHelp={vi.fn()}
      />,
    );

    expect(screen.getByTestId('asset-tile-101')).toBeInTheDocument();
    expect(screen.getByTestId('asset-tile-102')).toBeInTheDocument();
    // Rated asset (5 stars) shows superimposed star badge; unrated asset (0 stars) shows none
    const starBadge = screen.getByTestId('tile-stars-101');
    expect(starBadge).toHaveAttribute('aria-label', 'Rated 5 stars');
    expect(starBadge.querySelectorAll('svg')).toHaveLength(5);
    expect(screen.queryByTestId('tile-stars-102')).not.toBeInTheDocument();
    expect(screen.getByText('LIVE')).toBeInTheDocument();
    expect(screen.getByText('RAW')).toBeInTheDocument();
    expect(screen.getByText('0:14')).toBeInTheDocument();
    expect(screen.getByText('Offline')).toBeInTheDocument();

    // Click year in Date Scrubber
    fireEvent.click(screen.getByRole('button', { name: '2024' }));
    expect(onFiltersChange).toHaveBeenCalledWith(
      expect.objectContaining({ year: 2024, month: null }),
    );
  });

  it('renders LoupeView with loupe_2560 image, EXIF, GeoNames hierarchy, VLM tags, and Re-tag action', async () => {
    const onRetagVlm = vi.fn().mockResolvedValue(undefined);

    render(
      <LoupeView
        summary={SAMPLE_ASSETS[0]!}
        detail={SAMPLE_DETAIL}
        loadingDetail={false}
        index={0}
        totalCount={2}
        hasPrev={false}
        hasNext={true}
        inspectorOpen={true}
        playToggleSeq={0}
        onClose={vi.fn()}
        onPrev={vi.fn()}
        onNext={vi.fn()}
        onToggleInspector={vi.fn()}
        onRate={vi.fn()}
        onFlag={vi.fn()}
        onSaveCaption={vi.fn()}
        onRetagVlm={onRetagVlm}
      />,
    );

    const img = screen.getByAltText('DSC01024.JPG') as HTMLImageElement;
    expect(img.src).toContain('/media/loupe/101.webp');

    expect(screen.getByText('Sony ILCE-7M4')).toBeInTheDocument();
    expect(screen.getByText('FE 35mm F1.4 GM')).toBeInTheDocument();
    expect(screen.getByText('Japan › Tokyo › Shibuya › Shibuya Crossing')).toBeInTheDocument();
    expect(screen.getByText('GPS')).toBeInTheDocument();
    expect(screen.getByText(/Pedestrians crossing a rain-slicked intersection/i)).toBeInTheDocument();
    expect(screen.getByText('#neon')).toBeInTheDocument();
    expect(screen.getByText('Quality 5/5')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /Re-tag with Local AI/i }));
    expect(onRetagVlm).toHaveBeenCalledWith(101);
    expect(await screen.findByText('Queued')).toBeInTheDocument();
  });

  it('loads loupe_2560 progressively over grid_640 underlay, falls back cleanly on error, and resets when stepping photos', () => {
    const PHOTO_B: AssetSummary = {
      ...SAMPLE_ASSETS[0]!,
      id: 103,
      rel_path: '2024/Japan/DSC02634.JPG',
      filename: 'DSC02634.JPG',
      micro_url: '/media/micro/103.webp',
      grid_url: '/media/grid/103.webp',
    };
    const PHOTO_B_DETAIL: AssetDetail = {
      ...SAMPLE_DETAIL,
      ...PHOTO_B,
      loupe_url: '/media/loupe/103.webp',
      original_url: '/media/original/103.jpg',
    };

    const baseProps = {
      loadingDetail: false,
      index: 0,
      totalCount: 2,
      hasPrev: false,
      hasNext: true,
      inspectorOpen: false,
      playToggleSeq: 0,
      onClose: vi.fn(),
      onPrev: vi.fn(),
      onNext: vi.fn(),
      onToggleInspector: vi.fn(),
      onRate: vi.fn(),
      onFlag: vi.fn(),
      onSaveCaption: vi.fn(),
      onRetagVlm: vi.fn(),
    };

    const { rerender } = render(
      <LoupeView {...baseProps} summary={SAMPLE_ASSETS[0]!} detail={SAMPLE_DETAIL} />,
    );

    // While loupe_2560 is loading, grid_640 stays visible as progressive underlay
    const underlay = screen.getByTestId('loupe-preview-underlay') as HTMLImageElement;
    expect(underlay.src).toContain('/media/grid/101.webp');
    let img = screen.getByAltText('DSC01024.JPG') as HTMLImageElement;
    expect(img.src).toContain('/media/loupe/101.webp');

    // If loupe_2560 fails (e.g. transient 500/503), fall back smoothly to grid_640 -> micro_320
    fireEvent.error(img);
    img = screen.getByAltText('DSC01024.JPG') as HTMLImageElement;
    expect(img.src).toContain('/media/grid/101.webp');

    fireEvent.error(img);
    img = screen.getByAltText('DSC01024.JPG') as HTMLImageElement;
    expect(img.src).toContain('/media/micro/101.webp');

    // Step to next photo while previous asset detail is still momentarily passed:
    // must NOT flash photo 101's loupe_url or retain failed URL state
    rerender(<LoupeView {...baseProps} index={1} summary={PHOTO_B} detail={SAMPLE_DETAIL} />);
    img = screen.getByAltText('DSC02634.JPG') as HTMLImageElement;
    expect(img.src).toContain('/media/grid/103.webp');
    expect(img.src).not.toContain('/media/loupe/101.webp');

    // Once photo B detail arrives, loupe_2560 loads over grid_640 underlay and promotes cleanly onLoad
    rerender(<LoupeView {...baseProps} index={1} summary={PHOTO_B} detail={PHOTO_B_DETAIL} />);
    expect((screen.getByTestId('loupe-preview-underlay') as HTMLImageElement).src).toContain(
      '/media/grid/103.webp',
    );
    img = screen.getByAltText('DSC02634.JPG') as HTMLImageElement;
    expect(img.src).toContain('/media/loupe/103.webp');

    fireEvent.load(img);
    expect(screen.queryByTestId('loupe-preview-underlay')).not.toBeInTheDocument();
    expect(img.className).not.toContain('opacity-0');
  });

  it('measures scroller width synchronously and keeps column count stable without ResizeObserver oscillation', () => {
    let observedEl: HTMLElement | null = null;
    const observerCallbacks: ResizeObserverCallback[] = [];
    const observeSpy = vi.fn();

    class MockResizeObserver {
      private cb: ResizeObserverCallback;
      constructor(cb: ResizeObserverCallback) {
        this.cb = cb;
      }
      observe(target: Element) {
        if ((target as HTMLElement).dataset?.testid === 'timeline-grid-scroller') {
          observedEl = target as HTMLElement;
          observerCallbacks.push(this.cb);
          observeSpy(target);
        }
      }
      unobserve() {}
      disconnect() {}
    }

    const emitResize = (contentWidth: number) => {
      const entry = {
        target: observedEl!,
        contentRect: { width: contentWidth, height: 1500 } as DOMRectReadOnly,
      } as unknown as ResizeObserverEntry;
      for (const cb of observerCallbacks) {
        cb([entry], {} as ResizeObserver);
      }
    };

    const originalRO = globalThis.ResizeObserver;
    const originalClientWidth = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'clientWidth');
    let mockedClientWidth = 1359; // Exact breakpoint width on 1485px window (padding-box = 1359, contentRect = 1335)

    Object.defineProperty(HTMLElement.prototype, 'clientWidth', {
      configurable: true,
      get() {
        if ((this as HTMLElement).dataset?.testid === 'timeline-grid-scroller') {
          return mockedClientWidth;
        }
        return 0;
      },
    });
    globalThis.ResizeObserver = MockResizeObserver as unknown as typeof ResizeObserver;

    try {
      const columnChanges: number[] = [];

      function Harness() {
        const [columns, setColumns] = useState(5);
        return (
          <TimelineView
            assets={SAMPLE_ASSETS}
            totalCount={SAMPLE_ASSETS.length}
            loading={false}
            loadingMore={false}
            hasMore={false}
            selectedIndex={0}
            columns={columns}
            onColumnsChange={(next) => {
              columnChanges.push(next);
              setColumns(next);
            }}
            onSelectIndex={vi.fn()}
            onOpenAsset={vi.fn()}
            onLoadMore={vi.fn()}
            filters={{ quickFilter: 'all', q: '', libraryId: null, year: null, month: null }}
            onFiltersChange={vi.fn()}
            buckets={[{ year: 2024, month: 11, count: 2 }]}
            libraries={[{ id: 1, name: 'Personal', root_path: '/data/photos' }]}
            offlineMode={false}
            pipelineStatus={null}
            searchInputRef={createRef<HTMLInputElement>()}
            onOpenSettings={vi.fn()}
            onOpenPipeline={vi.fn()}
            onOpenHelp={vi.fn()}
          />
        );
      }

      render(<Harness />);

      // Synchronous pre-paint measurement jumps directly to 7 columns on a 1359px scroller
      expect(computeTimelineColumns(1359)).toBe(7);
      expect(columnChanges).toEqual([7]);
      const initialObserveCalls = observeSpy.mock.calls.length;
      expect(initialObserveCalls).toBeGreaterThanOrEqual(1);

      const scroller = screen.getByTestId('timeline-grid-scroller');
      expect(scroller.style.scrollbarGutter).toBe('stable');

      // Simulate ResizeObserver firing contentRect.width = 1335 (excluding px-3 24px padding)
      // plus subpixel jitter; must NOT oscillate 7 -> 6 -> 7 or re-attach ResizeObserver
      act(() => {
        for (const contentWidth of [1335, 1334.6, 1335.4, 1335]) {
          emitResize(contentWidth);
        }
      });

      expect(columnChanges).toEqual([7]);
      expect(observeSpy).toHaveBeenCalledTimes(initialObserveCalls);

      // Genuine resize to 1920px fullscreen (scroller clientWidth = 1794, contentRect = 1770) -> 8 cols, stable
      mockedClientWidth = 1794;
      act(() => {
        emitResize(1770);
        emitResize(1770);
      });

      expect(computeTimelineColumns(1794)).toBe(8);
      expect(columnChanges).toEqual([7, 8]);
      expect(observeSpy).toHaveBeenCalledTimes(initialObserveCalls);
    } finally {
      globalThis.ResizeObserver = originalRO;
      if (originalClientWidth) {
        Object.defineProperty(HTMLElement.prototype, 'clientWidth', originalClientWidth);
      } else {
        delete (HTMLElement.prototype as { clientWidth?: number }).clientWidth;
      }
    }
  });

  it('opens Loupe on single-click, batch-rates/flags all selected items via atomic batchPatchAssets on keyboard 0-5 & p/x/u, and renders proportional draggable Date Scrubber', async () => {
    const onOpenAsset = vi.fn();
    const onFiltersChange = vi.fn();
    const batchSpy = vi.spyOn(apiClient, 'batchPatchAssets').mockResolvedValue({
      updated_ids: [101, 102],
      updated_count: 2,
      rating: 4,
      flag: null,
    });

    render(
      <TimelineView
        assets={SAMPLE_ASSETS}
        totalCount={2}
        loading={false}
        loadingMore={false}
        hasMore={false}
        selectedIndex={0}
        columns={4}
        onColumnsChange={vi.fn()}
        onSelectIndex={vi.fn()}
        onOpenAsset={onOpenAsset}
        onLoadMore={vi.fn()}
        filters={{ quickFilter: 'all', q: '', libraryId: null, year: null, month: null }}
        onFiltersChange={onFiltersChange}
        buckets={[
          { year: 2024, month: 11, count: 90 },
          { year: 2023, month: 6, count: 10 },
        ]}
        libraries={[{ id: 1, name: 'Personal', root_path: '/data/photos' }]}
        offlineMode={false}
        pipelineStatus={null}
        searchInputRef={createRef<HTMLInputElement>()}
      />,
    );

    // Single-click opens Loupe directly
    fireEvent.click(screen.getByTestId('asset-tile-102'));
    expect(onOpenAsset).toHaveBeenCalledWith(1);

    // Ctrl+A selects all loaded photos, then pressing '4' and 'p' calls batchPatchAssets atomically
    fireEvent.keyDown(window, { key: 'a', ctrlKey: true });
    expect(screen.getByTestId('bulk-selected-count')).toHaveTextContent('2 selected');

    fireEvent.keyDown(window, { key: '4' });
    await waitFor(() => {
      expect(batchSpy).toHaveBeenCalledWith({
        asset_ids: expect.arrayContaining([101, 102]),
        rating: 4,
      });
    });

    fireEvent.keyDown(window, { key: 'p' });
    await waitFor(() => {
      expect(batchSpy).toHaveBeenCalledWith({
        asset_ids: expect.arrayContaining([101, 102]),
        flag: 'pick',
      });
    });

    // Proportional Date Scrubber exposes photo-count proportions (90% vs 10%)
    const scrubber = screen.getByTestId('date-scrubber');
    const prop2024 = scrubber.querySelector('[data-photo-count="90"]');
    const prop2023 = scrubber.querySelector('[data-photo-count="10"]');
    expect(prop2024?.getAttribute('data-proportion')).toBe('0.900');
    expect(prop2023?.getAttribute('data-proportion')).toBe('0.100');
  });
});
