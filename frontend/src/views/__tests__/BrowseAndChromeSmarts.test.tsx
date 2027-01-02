import { createRef, useState } from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../../api/client';
import * as foldersApiModule from '../../api/folders';
import type { FolderAssetsResponse, FolderTreeResponse } from '../../api/folders';
import type { AssetSummary, CollectionOut, PipelineStatusResponse } from '../../api/types';
import { LeftNavRail } from '../../components/LeftNavRail';
import {
  type ActiveHybridSearch,
  buildSmartAstFromSearch,
  EMPTY_HYBRID_SEARCH,
  SearchCommandBar,
} from '../../components/SearchCommandBar';
import { FoldersView } from '../FoldersView';
import { PipelineDrawer } from '../PipelineDrawer';
import { computeTimelineColumns, TimelineView } from '../TimelineView';

vi.mock('../../api/folders', async () => {
  const actual = await vi.importActual<typeof import('../../api/folders')>('../../api/folders');
  return {
    ...actual,
    getFolderTree: vi.fn(),
    getFolderAssets: vi.fn(),
  };
});

const mockedGetFolderTree = vi.mocked(foldersApiModule.getFolderTree);
const mockedGetFolderAssets = vi.mocked(foldersApiModule.getFolderAssets);

function makeAsset(overrides: Partial<AssetSummary> & { id: number; filename: string }): AssetSummary {
  return {
    library_id: 1,
    rel_path: `2024/Japan/${overrides.filename}`,
    media_type: 'photo',
    width: 4000,
    height: 3000,
    aspect_ratio: 1.33,
    captured_at: '2024-11-12T09:15:00Z',
    rating: 0,
    flag: 'none',
    has_live_photo: false,
    has_raw_pair: false,
    location_short: 'Tokyo',
    scene_summary: null,
    blurhash_or_color: '#1e2433',
    micro_url: `/media/micro/${overrides.id}.webp`,
    grid_url: `/media/grid/${overrides.id}.webp`,
    ...overrides,
  };
}

const SAMPLE_ASSETS: AssetSummary[] = [
  makeAsset({ id: 101, filename: 'DSC001.JPG', captured_at: '2024-11-12T09:15:00Z' }),
  makeAsset({ id: 102, filename: 'DSC002.JPG', captured_at: '2024-11-13T10:20:00Z' }),
  makeAsset({ id: 103, filename: 'DSC003.JPG', captured_at: '2024-11-14T11:30:00Z' }),
  makeAsset({ id: 104, filename: 'DSC004.JPG', captured_at: '2023-08-05T15:00:00Z' }),
];

const SAMPLE_COLLECTIONS: CollectionOut[] = [
  {
    id: 7,
    name: 'Japan Favorites',
    description: null,
    kind: 'manual',
    asset_count: 12,
    cover_urls: [],
    updated_at: '2024-11-20T00:00:00Z',
  },
];

const SAMPLE_TREE: FolderTreeResponse = {
  libraries: [
    {
      library_id: 1,
      library_name: 'Photos',
      root_path: '/catalog/photos',
      direct_count: 0,
      total_count: 20,
      cover_asset_id: 101,
      children: [
        {
          path: '2024',
          name: '2024',
          direct_count: 0,
          total_count: 20,
          cover_asset_id: 101,
          children: [
            {
              path: '2024/Japan',
              name: 'Japan',
              direct_count: 12,
              total_count: 20,
              cover_asset_id: 101,
              children: [
                {
                  path: '2024/Japan/Kyoto',
                  name: 'Kyoto',
                  direct_count: 8,
                  total_count: 8,
                  cover_asset_id: 102,
                  children: [],
                },
              ],
            },
          ],
        },
      ],
    },
  ],
};

describe('Browse & Chrome UX Smarts (Wave 1 Worker 4)', () => {
  const storageMap = new Map<string, string>();
  const mockLocalStorage: Storage = {
    get length() {
      return storageMap.size;
    },
    clear: () => storageMap.clear(),
    getItem: (key: string) => storageMap.get(key) ?? null,
    key: (index: number) => Array.from(storageMap.keys())[index] ?? null,
    removeItem: (key: string) => {
      storageMap.delete(key);
    },
    setItem: (key: string, value: string) => {
      storageMap.set(key, String(value));
    },
  };

  beforeEach(() => {
    storageMap.clear();
    Object.defineProperty(window, 'localStorage', {
      configurable: true,
      value: mockLocalStorage,
    });
    vi.clearAllMocks();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('LeftNavRail widens to prevent label truncation and gives Ask a distinct icon from Brand', () => {
    render(
      <LeftNavRail
        activeView="timeline"
        onSelectView={vi.fn()}
        onOpenCommandSearch={vi.fn()}
        onOpenAsk={vi.fn()}
        onOpenPipeline={vi.fn()}
        onOpenHelp={vi.fn()}
        onOpenSettings={vi.fn()}
        pipelineActiveCount={42}
      />,
    );

    const rail = screen.getByTestId('left-nav-rail');
    expect(rail.className).toContain('w-[72px]');

    const collectionsLabel = within(screen.getByTestId('nav-collections')).getByText('Collections');
    const duplicatesLabel = within(screen.getByTestId('nav-duplicates')).getByText('Duplicates');
    expect(collectionsLabel.className).not.toContain('truncate');
    expect(duplicatesLabel.className).not.toContain('truncate');

    // Brand uses Sparkles; Ask uses MessageSquare (distinct SVG class)
    const brandSvg = screen.getByTestId('nav-brand-button').querySelector('svg');
    const askSvg = screen.getByTestId('nav-ask-button').querySelector('svg');
    expect(brandSvg?.getAttribute('class') ?? '').toContain('lucide-sparkles');
    expect(askSvg?.getAttribute('class') ?? '').not.toContain('lucide-sparkles');
    expect(askSvg?.getAttribute('class') ?? '').toContain('lucide-message-square');

    // Pipeline count badge is surfaced on the rail
    expect(screen.getByTestId('topbar-pipeline-count')).toHaveTextContent('42');
  });

  it('TimelineView removes duplicate chrome buttons, provides Best Shots & Hide Clutter pills, and dismissible per-criterion filter chips', () => {
    function TimelineFilterHarness() {
      const [search, setSearch] = useState<ActiveHybridSearch>({
        ...EMPTY_HYBRID_SEARCH,
        q: 'neon rain',
        person_ids: [11],
        country: 'Japan',
        city: 'Tokyo',
        camera: 'Sony A7IV',
        lens: '35mm GM',
        tag: 'street',
        year_min: 2023,
        year_max: 2024,
        min_rating: 4,
        media_type: 'photo',
        quality_sharpness: 'sharp',
        quality_exposure: 'balanced',
        min_aesthetic: 8,
        exclude_blinks: true,
        exclude_clutter: true,
        bbox: '35.0,36.0,139.0,140.0',
      });

      return (
        <TimelineView
          assets={SAMPLE_ASSETS}
          totalCount={SAMPLE_ASSETS.length}
          loading={false}
          loadingMore={false}
          hasMore={false}
          selectedIndex={0}
          columns={4}
          onColumnsChange={vi.fn()}
          onSelectIndex={vi.fn()}
          onOpenAsset={vi.fn()}
          onLoadMore={vi.fn()}
          filters={{ quickFilter: 'all', q: '', libraryId: null, year: null, month: null }}
          onFiltersChange={vi.fn()}
          buckets={[{ year: 2024, month: 11, count: 3 }]}
          libraries={[{ id: 1, name: 'Photos', root_path: '/photos' }]}
          offlineMode={false}
          searchInputRef={createRef<HTMLInputElement>()}
          activeSearch={search}
          peopleList={[{ id: 11, name: 'Alice' }]}
          onUpdateHybridSearch={setSearch}
          onClearHybridSearch={() => setSearch(EMPTY_HYBRID_SEARCH)}
          onOpenAsk={vi.fn()}
          onOpenPipeline={vi.fn()}
          onOpenHelp={vi.fn()}
          onOpenSettings={vi.fn()}
        />
      );
    }

    render(<TimelineFilterHarness />);

    // Duplicate chrome buttons removed from Timeline top bar
    expect(screen.queryByTestId('topbar-ask-button')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Open background tasks' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Keyboard shortcuts' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Open Settings' })).not.toBeInTheDocument();
    expect(screen.queryByText('Mirrormere')).not.toBeInTheDocument();

    // All active criteria rendered as individual chips
    expect(screen.getByTestId('active-chip-q')).toHaveTextContent('neon rain');
    expect(screen.getByTestId('active-chip-person-11')).toHaveTextContent('Alice');
    expect(screen.getByTestId('active-chip-country')).toHaveTextContent('Japan');
    expect(screen.getByTestId('active-chip-city')).toHaveTextContent('Tokyo');
    expect(screen.getByTestId('active-chip-camera')).toHaveTextContent('Sony A7IV');
    expect(screen.getByTestId('active-chip-lens')).toHaveTextContent('35mm GM');
    expect(screen.getByTestId('active-chip-tag')).toHaveTextContent('#street');
    expect(screen.getByTestId('active-chip-year')).toHaveTextContent('2023–2024');
    expect(screen.getByTestId('active-chip-rating')).toHaveTextContent('4+');
    expect(screen.getByTestId('active-chip-media_type')).toHaveTextContent('photo');
    expect(screen.getByTestId('active-chip-sharpness')).toHaveTextContent('sharp');
    expect(screen.getByTestId('active-chip-exposure')).toHaveTextContent('balanced');
    expect(screen.getByTestId('active-chip-min_aesthetic')).toHaveTextContent('Quality 8+');
    expect(screen.getByTestId('active-chip-exclude_blinks')).toHaveTextContent('Blinks Hidden');
    expect(screen.getByTestId('active-chip-exclude_clutter')).toHaveTextContent('Clutter Hidden');
    expect(screen.getByTestId('timeline-map-area-pill')).toHaveTextContent('Map Area');

    // Dismiss individual chip without clearing others
    fireEvent.click(screen.getByTestId('remove-chip-lens'));
    expect(screen.queryByTestId('active-chip-lens')).not.toBeInTheDocument();
    expect(screen.getByTestId('active-chip-camera')).toBeInTheDocument();

    // Toggle Best Shots & Hide Clutter pills off and back on
    const bestPill = screen.getByTestId('quick-best-shots-pill');
    const clutterPill = screen.getByTestId('quick-hide-clutter-pill');
    expect(bestPill).toHaveAttribute('aria-pressed', 'true');
    expect(clutterPill).toHaveAttribute('aria-pressed', 'true');

    fireEvent.click(bestPill);
    expect(bestPill).toHaveAttribute('aria-pressed', 'false');
    expect(screen.queryByTestId('active-chip-min_aesthetic')).not.toBeInTheDocument();

    fireEvent.click(bestPill);
    expect(bestPill).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByTestId('active-chip-min_aesthetic')).toHaveTextContent('Quality 7+');

    fireEvent.click(clutterPill);
    expect(clutterPill).toHaveAttribute('aria-pressed', 'false');
    expect(screen.queryByTestId('active-chip-exclude_blinks')).not.toBeInTheDocument();
    expect(screen.queryByTestId('active-chip-exclude_clutter')).not.toBeInTheDocument();

    // Clear all dismisses the active search bar
    fireEvent.click(screen.getByTestId('clear-all-hybrid-search'));
    expect(screen.queryByTestId('active-hybrid-search-bar')).not.toBeInTheDocument();
  });

  it('TimelineView supports multi-select Shift+click, Ctrl+click, hover checkbox, and Bulk Action Bar operations', async () => {
    const batchPatchSpy = vi.spyOn(apiClient, 'batchPatchAssets').mockResolvedValue({
      updated_ids: [101, 103],
      updated_count: 2,
      rating: 5,
      flag: null,
    });
    const addColSpy = vi.spyOn(apiClient, 'addCollectionItems').mockResolvedValue(undefined);
    const onBulkExportXmp = vi.fn();
    const onBulkRetag = vi.fn().mockResolvedValue(undefined);

    render(
      <TimelineView
        assets={SAMPLE_ASSETS}
        totalCount={SAMPLE_ASSETS.length}
        loading={false}
        loadingMore={false}
        hasMore={false}
        selectedIndex={0}
        columns={4}
        onColumnsChange={vi.fn()}
        onSelectIndex={vi.fn()}
        onOpenAsset={vi.fn()}
        onLoadMore={vi.fn()}
        filters={{ quickFilter: 'all', q: '', libraryId: null, year: null, month: null }}
        onFiltersChange={vi.fn()}
        buckets={[{ year: 2024, month: 11, count: 3 }]}
        libraries={[{ id: 1, name: 'Photos', root_path: '/photos' }]}
        offlineMode={false}
        searchInputRef={createRef<HTMLInputElement>()}
        manualCollections={SAMPLE_COLLECTIONS}
        onBulkExportXmp={onBulkExportXmp}
        onBulkRetag={onBulkRetag}
      />,
    );

    expect(screen.queryByTestId('bulk-action-bar')).not.toBeInTheDocument();

    // Click hover checkbox on tile 101
    fireEvent.click(screen.getByTestId('tile-select-101'));
    expect(screen.getByTestId('bulk-selected-count')).toHaveTextContent('1 selected');

    // Shift+click tile 103 selects contiguous range [101, 102, 103]
    fireEvent.click(screen.getByTestId('asset-tile-103'), { shiftKey: true });
    expect(screen.getByTestId('bulk-selected-count')).toHaveTextContent('3 selected');

    // Ctrl+click tile 102 toggles it off -> [101, 103]
    fireEvent.click(screen.getByTestId('asset-tile-102'), { ctrlKey: true });
    expect(screen.getByTestId('bulk-selected-count')).toHaveTextContent('2 selected');

    // Bulk rate 5 stars (single atomic batch PATCH request)
    fireEvent.click(screen.getByTestId('bulk-rate-5'));
    await waitFor(() => {
      expect(batchPatchSpy).toHaveBeenCalledWith({
        asset_ids: expect.arrayContaining([101, 103]),
        rating: 5,
      });
    });

    // Bulk pick flag (single atomic batch PATCH request)
    fireEvent.click(screen.getByTestId('bulk-flag-pick'));
    await waitFor(() => {
      expect(batchPatchSpy).toHaveBeenCalledWith({
        asset_ids: expect.arrayContaining([101, 103]),
        flag: 'pick',
      });
    });

    // Add to Collection popover
    fireEvent.click(screen.getByTestId('bulk-add-collection-btn'));
    fireEvent.click(screen.getByTestId('bulk-collection-option-7'));
    await waitFor(() => {
      expect(addColSpy).toHaveBeenCalledWith(7, expect.arrayContaining([101, 103]));
    });

    // Export .xmp and Re-tag
    fireEvent.click(screen.getByTestId('bulk-export-xmp-btn'));
    expect(onBulkExportXmp).toHaveBeenCalledWith(expect.arrayContaining([101, 103]));

    fireEvent.click(screen.getByTestId('bulk-retag-btn'));
    await waitFor(() => {
      expect(onBulkRetag).toHaveBeenCalledWith(expect.arrayContaining([101, 103]));
    });

    // Clear selection hides bulk bar
    fireEvent.click(screen.getByTestId('bulk-clear-selection'));
    expect(screen.queryByTestId('bulk-action-bar')).not.toBeInTheDocument();
  });

  it('TimelineView shows Sticky Month/Year HUD, preserves scrollTop, and switches Tile Density with -/+ buttons and keyboard', () => {
    const onScrollTopChange = vi.fn();
    const onColumnsChange = vi.fn();

    render(
      <TimelineView
        assets={SAMPLE_ASSETS}
        totalCount={SAMPLE_ASSETS.length}
        loading={false}
        loadingMore={false}
        hasMore={false}
        selectedIndex={0}
        columns={6}
        onColumnsChange={onColumnsChange}
        onSelectIndex={vi.fn()}
        onOpenAsset={vi.fn()}
        onLoadMore={vi.fn()}
        filters={{ quickFilter: 'all', q: '', libraryId: null, year: null, month: null }}
        onFiltersChange={vi.fn()}
        buckets={[
          { year: 2024, month: 11, count: 3 },
          { year: 2023, month: 8, count: 1 },
        ]}
        libraries={[{ id: 1, name: 'Photos', root_path: '/photos' }]}
        offlineMode={false}
        searchInputRef={createRef<HTMLInputElement>()}
        initialScrollTop={240}
        onScrollTopChange={onScrollTopChange}
      />,
    );

    // Sticky Date HUD synced to top visible row (2024-11-12 -> November 2024)
    expect(screen.getByTestId('timeline-sticky-date-hud')).toHaveTextContent('November 2024');
    expect(screen.getByRole('button', { name: '2024' })).toHaveAttribute(
      'data-active-scroll-year',
      'true',
    );
    expect(screen.getByRole('button', { name: '2023' })).toHaveAttribute(
      'data-active-scroll-year',
      'false',
    );

    // Scroll memory restored and reported on scroll
    const scroller = screen.getByTestId('timeline-grid-scroller');
    expect(scroller.scrollTop).toBe(240);
    scroller.scrollTop = 480;
    fireEvent.scroll(scroller);
    expect(onScrollTopChange).toHaveBeenCalledWith(480);

    // Tile Density starts at Balanced; click - -> Dense; keyboard + -> Balanced -> Cozy
    expect(screen.getByTestId('tile-density-label')).toHaveTextContent('Balanced');
    fireEvent.click(screen.getByTestId('tile-density-decrease'));
    expect(screen.getByTestId('tile-density-label')).toHaveTextContent('Dense');
    expect(window.localStorage.getItem('mirrormere.timeline.density')).toBe('dense');
    expect(computeTimelineColumns(1280, 'dense')).toBeGreaterThan(
      computeTimelineColumns(1280, 'balanced'),
    );

    fireEvent.keyDown(window, { key: '+' });
    expect(screen.getByTestId('tile-density-label')).toHaveTextContent('Balanced');

    fireEvent.keyDown(window, { key: '+' });
    expect(screen.getByTestId('tile-density-label')).toHaveTextContent('Cozy');
    expect(window.localStorage.getItem('mirrormere.timeline.density')).toBe('cozy');
    expect(computeTimelineColumns(1280, 'cozy')).toBeLessThan(
      computeTimelineColumns(1280, 'balanced'),
    );

    // Typing '-' inside search input must NOT change density
    const searchInput = screen.getByLabelText('Search photos');
    fireEvent.keyDown(searchInput, { key: '-' });
    expect(screen.getByTestId('tile-density-label')).toHaveTextContent('Cozy');
  });

  it('SearchCommandBar persists exclude_blinks & exclude_clutter in buildSmartAstFromSearch and supports searchable People & Tags beyond 14 tags', async () => {
    const ast = buildSmartAstFromSearch({
      ...EMPTY_HYBRID_SEARCH,
      min_aesthetic: 8,
      exclude_blinks: true,
      exclude_clutter: true,
    });
    expect(ast.rules).toEqual(
      expect.arrayContaining([
        { field: 'aesthetic_score', op: 'gte', value: 8 },
        { field: 'exclude_blinks', op: 'eq', value: true },
        { field: 'exclude_clutter', op: 'eq', value: true },
      ]),
    );

    const manyTags = Array.from({ length: 32 }, (_, i) => `tag-${String(i + 1).padStart(2, '0')}`);
    manyTags[30] = 'aurora-borealis';

    vi.spyOn(apiClient, 'getSearchFacets').mockResolvedValue({
      cameras: [],
      lenses: [],
      countries: [],
      regions: [],
      cities: [],
      tags: manyTags,
      years: [2024],
      media_types: ['photo'],
      people: [
        { id: 1, name: 'Alice', asset_count: 50 },
        { id: 2, name: 'Bob', asset_count: 40 },
        { id: 3, name: 'Zelda', asset_count: 15 },
      ],
    });
    vi.spyOn(apiClient, 'search').mockResolvedValue({
      items: [],
      total_count: 0,
      mode: 'hybrid',
      query_ms: 2.0,
      next_cursor: null,
    });

    render(
      <SearchCommandBar
        open
        initialSearch={EMPTY_HYBRID_SEARCH}
        libraryId={1}
        onClose={vi.fn()}
        onApplySearch={vi.fn()}
      />,
    );

    // Shows top 24 tags (beyond old 14 cap), hides tag #31 until searched
    expect(await screen.findByText('#tag-20')).toBeInTheDocument();
    expect(screen.queryByText('#aurora-borealis')).not.toBeInTheDocument();

    // Searching in tags facet finds #aurora-borealis across ALL tags
    fireEvent.change(screen.getByTestId('search-tags-filter'), { target: { value: 'aurora' } });
    expect(screen.getByText('#aurora-borealis')).toBeInTheDocument();
    expect(screen.queryByText('#tag-01')).not.toBeInTheDocument();

    // Searching in people facet filters people inline
    fireEvent.change(screen.getByTestId('search-people-filter'), { target: { value: 'zel' } });
    expect(screen.getByRole('button', { name: /Zelda/i })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Alice/i })).not.toBeInTheDocument();
  });

  it('FoldersView supports initialFolderPath deep-link, keyboard h/j/k/l + Enter nav, and multi-select Bulk Action Bar', async () => {
    mockedGetFolderTree.mockResolvedValue(SAMPLE_TREE);
    mockedGetFolderAssets.mockResolvedValue({
      items: SAMPLE_ASSETS,
      total: SAMPLE_ASSETS.length,
      has_more: false,
      next_offset: null,
    } satisfies FolderAssetsResponse);

    const onOpenLoupeWithAssets = vi.fn();
    const onConsumedInitialFolder = vi.fn();
    const patchSpy = vi.spyOn(apiClient, 'patchAsset').mockResolvedValue({} as never);
    vi.spyOn(apiClient, 'getCollections').mockResolvedValue({ items: SAMPLE_COLLECTIONS });
    const addColSpy = vi.spyOn(apiClient, 'addCollectionItems').mockResolvedValue(undefined);

    render(
      <FoldersView
        initialLibraryId={1}
        initialFolderPath="2024/Japan/Kyoto"
        onConsumedInitialFolder={onConsumedInitialFolder}
        onOpenLoupeWithAssets={onOpenLoupeWithAssets}
      />,
    );

    // Deep-link expands tree to 2024/Japan/Kyoto and notifies parent
    await waitFor(() => {
      expect(mockedGetFolderAssets).toHaveBeenCalledWith(
        expect.objectContaining({
          library_id: 1,
          folder_path: '2024/Japan/Kyoto',
        }),
        expect.any(AbortSignal),
      );
      expect(onConsumedInitialFolder).toHaveBeenCalledTimes(1);
    });
    expect(screen.getByTestId('tree-node-1-2024/Japan/Kyoto')).toBeInTheDocument();

    // Wait for tiles to render
    await screen.findByTestId('folder-asset-tile-101');

    // Keyboard nav: l focuses index 0, l moves to index 1, Enter opens Loupe at index 1
    fireEvent.keyDown(window, { key: 'l' });
    expect(screen.getByTestId('folder-asset-tile-101')).toHaveAttribute('data-focused', 'true');
    fireEvent.keyDown(window, { key: 'l' });
    expect(screen.getByTestId('folder-asset-tile-102')).toHaveAttribute('data-focused', 'true');

    // Keypress inside filter input is ignored for grid navigation
    const filterInput = screen.getByTestId('folders-filter-input');
    fireEvent.keyDown(filterInput, { key: 'h' });
    expect(screen.getByTestId('folder-asset-tile-102')).toHaveAttribute('data-focused', 'true');

    fireEvent.keyDown(window, { key: 'Enter' });
    expect(onOpenLoupeWithAssets).toHaveBeenCalledWith(SAMPLE_ASSETS, 1);

    // Multi-select via checkbox + Shift+click + Bulk Action Bar
    fireEvent.click(screen.getByTestId('folder-tile-select-101'));
    fireEvent.click(screen.getByTestId('folder-asset-tile-103'), { shiftKey: true });
    expect(screen.getByTestId('bulk-selected-count')).toHaveTextContent('3 selected');

    fireEvent.click(screen.getByTestId('bulk-flag-reject'));
    await waitFor(() => {
      expect(patchSpy).toHaveBeenCalledWith(101, { flag: 'reject' });
      expect(patchSpy).toHaveBeenCalledWith(102, { flag: 'reject' });
      expect(patchSpy).toHaveBeenCalledWith(103, { flag: 'reject' });
    });

    fireEvent.click(screen.getByTestId('bulk-add-collection-btn'));
    const colOption = await screen.findByTestId('bulk-collection-option-7');
    fireEvent.click(colOption);
    await waitFor(() => {
      expect(addColSpy).toHaveBeenCalledWith(7, expect.arrayContaining([101, 102, 103]));
    });
  });

  it('PipelineDrawer makes failed filenames clickable to open in Loupe and exposes Clear Expired & Re-approve controls', async () => {
    const onOpenAssetById = vi.fn();
    const onOpenCloudAccelerate = vi.fn();
    const onRefresh = vi.fn().mockResolvedValue(undefined);

    vi.spyOn(apiClient, 'getDeadLetterJobs').mockResolvedValue({
      items: [
        {
          id: 901,
          lane: 'cloud_optin',
          job_type: 'cloud_vlm_tag',
          asset_id: 555,
          asset_filename: 'DSC_EXPIRED.JPG',
          asset_rel_path: '2024/DSC_EXPIRED.JPG',
          attempts: 3,
          error_code: 'APPROVAL_EXPIRED',
          last_error: 'Cloud approval expired',
          updated_at: '2026-12-23T12:00:00Z',
        },
      ],
    });
    const cancelJobSpy = vi.spyOn(apiClient, 'cancelJob').mockResolvedValue({ ok: true });

    const status: PipelineStatusResponse = {
      lanes: [
        {
          lane: 'cloud_optin',
          state: 'running',
          concurrency_limit: 4,
          circuit_state: 'closed',
          queued: 0,
          expired_queued: 12,
          running: 0,
          succeeded: 100,
          failed: 0,
        },
      ],
      counts: { queued: 0, running: 0, succeeded: 100, failed: 0, dead_letter: 1 },
      llama_status: {
        reachable: true,
        base_url: 'http://127.0.0.1:1234',
        loaded_models: [],
        active_model: null,
      },
      offline_mode: false,
    };

    render(
      <PipelineDrawer
        open
        status={status}
        onClose={vi.fn()}
        onRefresh={onRefresh}
        onPauseLane={vi.fn()}
        onResumeLane={vi.fn()}
        onPauseAll={vi.fn()}
        onResumeAll={vi.fn()}
        onOpenAssetById={onOpenAssetById}
        onOpenCloudAccelerate={onOpenCloudAccelerate}
      />,
    );

    // Clickable failed filename opens Loupe with asset_id
    const filenameBtn = await screen.findByTestId('dead-letter-filename-901');
    expect(filenameBtn.tagName).toBe('BUTTON');
    expect(filenameBtn).toHaveAttribute('title', 'Open photo in Loupe');
    fireEvent.click(filenameBtn);
    expect(onOpenAssetById).toHaveBeenCalledWith(555);

    // Expired approval banner shows inline Clear Expired and Re-approve buttons
    const reapproveBtn = screen.getByTestId('cloud-expired-reapprove-btn');
    fireEvent.click(reapproveBtn);
    expect(onOpenCloudAccelerate).toHaveBeenCalledTimes(1);

    const clearExpiredBtn = screen.getByTestId('cloud-expired-clear-btn');
    fireEvent.click(clearExpiredBtn);
    await waitFor(() => {
      expect(cancelJobSpy).toHaveBeenCalledWith(901);
      expect(onRefresh).toHaveBeenCalled();
    });
  });
});
