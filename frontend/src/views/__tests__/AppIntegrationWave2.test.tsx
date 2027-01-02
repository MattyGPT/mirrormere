import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App, navViewToPath, parseAppRoute } from '../../App';
import { apiClient } from '../../api/client';
import type {
  AssetDetail,
  AssetSummary,
  Library,
  PipelineStatusResponse,
} from '../../api/types';
import { ShortcutOverlay } from '../../keyboard/ShortcutOverlay';
import { resetAppStore, useAppStore } from '../../stores/appStore';
import { CollectionsView } from '../CollectionsView';
import { MapView } from '../MapView';

function makeAsset(id: number, overrides: Partial<AssetSummary> = {}): AssetSummary {
  return {
    id,
    library_id: 1,
    rel_path: `2025/trip/IMG_${String(id).padStart(4, '0')}.jpg`,
    filename: `IMG_${String(id).padStart(4, '0')}.jpg`,
    media_type: 'photo',
    width: 4000,
    height: 3000,
    aspect_ratio: 4 / 3,
    captured_at: '2025-07-12T12:00:00Z',
    rating: 0,
    flag: 'none',
    duration_ms: null,
    burst_group_id: null,
    burst_count: 1,
    sharpness_score: 0.9,
    location_short: 'Kyoto, Japan',
    scene_summary: 'Temple garden',
    blurhash_or_color: '#1a1b26',
    micro_url: `/media/proxy/${id}/micro_320`,
    grid_url: `/media/proxy/${id}/grid_640`,
    has_live_photo: false,
    has_raw_pair: false,
    ...overrides,
  };
}

function makeDetail(summary: AssetSummary, overrides: Partial<AssetDetail> = {}): AssetDetail {
  return {
    ...summary,
    loupe_url: `/media/proxy/${summary.id}/loupe_2560`,
    original_url: `/media/original/${summary.id}`,
    live_video_url: null,
    byte_size: 4_000_000,
    metadata: {
      camera_make: 'Fujifilm',
      camera_model: 'X-T5',
      lens_model: 'XF 23mm F1.4',
      focal_length_mm: 23,
      aperture: 2.0,
      shutter_speed: '1/500',
      iso: 160,
      gps_lat: 35.0116,
      gps_lon: 135.7681,
    },
    location: {
      city: 'Kyoto',
      region: 'Kyoto',
      country: 'Japan',
      locality: 'Gion',
      source: 'exif_gps',
    },
    vlm: {
      model_id: 'qwen',
      scene_summary: 'Temple garden',
      tags: ['temple', 'garden'],
      subjects: [],
      objects: [],
      setting: 'outdoor',
      lighting: 'daylight',
      mood: [],
      quality_sharpness: 'sharp',
      quality_exposure: 'balanced',
      quality_framing: 'clean',
      aesthetic_tier: 8,
      is_screenshot_or_doc: false,
      ocr_text: null,
    },
    pairs: [],
    faces: [],
    user_caption: null,
    ...overrides,
  };
}

const SAMPLE_LIBRARIES: Library[] = [
  {
    id: 1,
    name: 'Main Archive',
    root_path: '/photos/main',
    is_available: true,
    allow_in_place_xmp: false,
    is_inbox: false,
    settle_seconds: 5,
    asset_count: 10,
    last_scan_at: '2026-01-01T00:00:00Z',
    created_at: '2026-01-01T00:00:00Z',
  },
];

const IDLE_PIPELINE: PipelineStatusResponse = {
  lanes: [
    {
      lane: 'cloud_optin',
      state: 'running',
      circuit_state: 'closed',
      concurrency_limit: 4,
      queued: 0,
      expired_queued: 2,
      running: 0,
      succeeded: 5,
      failed: 0,
    },
  ],
  counts: { queued: 0, running: 0, succeeded: 5, failed: 0, dead_letter: 0 },
  llama_status: {
    reachable: true,
    base_url: 'http://127.0.0.1:1234',
    loaded_models: [],
    active_model: null,
  },
  offline_mode: false,
};

describe('Wave-2 App Integration & Smart Wiring', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    class MockEventSource {
      onmessage = null;
      onerror = null;
      addEventListener = vi.fn();
      close = vi.fn();
    }
    vi.stubGlobal('EventSource', MockEventSource);
    vi.stubGlobal(
      'ResizeObserver',
      class {
        observe = vi.fn();
        disconnect = vi.fn();
        unobserve = vi.fn();
      },
    );
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  function stubCommonAppApis(page1Assets: AssetSummary[], nextCursor: string | null = null) {
    vi.spyOn(apiClient, 'getBootstrap').mockResolvedValue({
      csrf_token: 'csrf-wave2',
      offline_mode: false,
      libraries: SAMPLE_LIBRARIES,
      theme: null,
    } as never);
    vi.spyOn(apiClient, 'getAssets').mockResolvedValue({
      items: page1Assets,
      next_cursor: nextCursor,
      total_count: nextCursor ? page1Assets.length + 5 : page1Assets.length,
    });
    vi.spyOn(apiClient, 'getTimelineBuckets').mockResolvedValue({
      buckets: [{ year: 2025, month: 7, count: page1Assets.length }],
    });
    vi.spyOn(apiClient, 'getPipelineStatus').mockResolvedValue(IDLE_PIPELINE);
    vi.spyOn(apiClient, 'getCollections').mockResolvedValue({ items: [] });
    vi.spyOn(apiClient, 'getPeople').mockResolvedValue({
      people: [],
      clusters: [],
      ignored_cluster_count: 0,
    } as never);
    vi.spyOn(apiClient, 'getSettings').mockResolvedValue({
      settings: {
        cloud_provider: 'gemini',
        cloud_provider_reasoning: 'openai_compat',
      },
      secrets: {},
    } as never);
    vi.spyOn(apiClient, 'getDeadLetterJobs').mockResolvedValue({ items: [] });
  }

  it('guards rating/flagging hotkeys outside Timeline unless Loupe is open', async () => {
    const a1 = makeAsset(101);
    stubCommonAppApis([a1]);
    vi.spyOn(apiClient, 'getAsset').mockResolvedValue(makeDetail(a1));
    vi.spyOn(apiClient, 'getAssetEdits').mockResolvedValue({
      asset_id: 101,
      active_stack: null,
      stack_history: [],
      proposals: [],
      variants: [],
      shadow_xmp_exists: false,
    });
    vi.spyOn(apiClient, 'getAssetFaces').mockResolvedValue({ faces: [] });
    vi.spyOn(apiClient, 'getLuts').mockResolvedValue({ items: [] });
    vi.spyOn(apiClient, 'getDuplicateGroups').mockResolvedValue({ items: [], total_count: 0 });
    const patchSpy = vi.spyOn(apiClient, 'patchAsset').mockResolvedValue(makeDetail(a1, { rating: 5 }));

    render(<App />);
    await waitFor(() => expect(apiClient.getAssets).toHaveBeenCalled());

    // Switch to Duplicates view (non-Timeline)
    fireEvent.click(screen.getByRole('button', { name: /Duplicates/i }));
    await waitFor(() => expect(screen.getByTestId('duplicates-view')).toBeInTheDocument());

    // Rating / Flagging bare keys MUST NOT mutate hidden Timeline photo
    fireEvent.keyDown(window, { key: '5' });
    fireEvent.keyDown(window, { key: 'p' });
    fireEvent.keyDown(window, { key: 'x' });
    expect(patchSpy).not.toHaveBeenCalled();

    // Switch back to Timeline -> rating hotkey works
    fireEvent.click(screen.getByTestId('nav-timeline'));
    await waitFor(() => expect(screen.getByTestId('timeline-grid-scroller')).toBeInTheDocument());
    fireEvent.keyDown(window, { key: '5' });
    await waitFor(() => expect(patchSpy).toHaveBeenCalledWith(101, { rating: 5 }));
  });

  it('auto-paginates Timeline assets when stepping near the end in Loupe', async () => {
    const page1 = Array.from({ length: 6 }, (_, i) => makeAsset(i + 1));
    const page2 = [makeAsset(7), makeAsset(8)];
    stubCommonAppApis(page1, 'cursor-page-2');

    const getAssetsSpy = vi
      .spyOn(apiClient, 'getAssets')
      .mockResolvedValueOnce({ items: page1, next_cursor: 'cursor-page-2', total_count: 8 })
      .mockResolvedValueOnce({ items: page2, next_cursor: null, total_count: 8 });
    vi.spyOn(apiClient, 'getAsset').mockImplementation(async (id) => makeDetail(makeAsset(id)));
    vi.spyOn(apiClient, 'getAssetEdits').mockResolvedValue({
      asset_id: 1,
      active_stack: null,
      stack_history: [],
      proposals: [],
      variants: [],
      shadow_xmp_exists: false,
    });
    vi.spyOn(apiClient, 'getAssetFaces').mockResolvedValue({ faces: [] });
    vi.spyOn(apiClient, 'getLuts').mockResolvedValue({ items: [] });

    render(<App />);
    await waitFor(() => expect(getAssetsSpy).toHaveBeenCalledTimes(1));

    // Open photo 0 in Loupe via Enter, then step to index 1 (which is >= 6 - 5 = 1)
    fireEvent.keyDown(window, { key: 'Enter' });
    await waitFor(() => expect(screen.getByTestId('loupe-view')).toBeInTheDocument());

    fireEvent.keyDown(window, { key: 'l' });
    await waitFor(() => {
      expect(getAssetsSpy).toHaveBeenCalledWith(
        expect.objectContaining({ cursor: 'cursor-page-2' }),
      );
    });
  });

  it('wires PipelineDrawer Clear Expired to clearExpiredCloudJobs', async () => {
    stubCommonAppApis([makeAsset(1)]);
    const clearSpy = vi.spyOn(apiClient, 'clearExpiredCloudJobs').mockResolvedValue({
      ok: true,
      expired_approvals: 1,
      cancelled_jobs: 2,
    });

    render(<App />);
    await waitFor(() => expect(apiClient.getPipelineStatus).toHaveBeenCalled());

    fireEvent.click(screen.getByRole('button', { name: /Open background tasks/i }));
    await waitFor(() => expect(screen.getByTestId('cloud-expired-clear-btn')).toBeInTheDocument());

    fireEvent.click(screen.getByTestId('cloud-expired-clear-btn'));
    await waitFor(() => expect(clearSpy).toHaveBeenCalledTimes(1));
  });

  it('renders MapView focused pin and consumes initialFocus', async () => {
    vi.spyOn(apiClient, 'getMapClusters').mockResolvedValue({
      clusters: [],
      total_geotagged: 1,
      total_in_viewport: 1,
    });
    const onConsumed = vi.fn();

    render(
      <MapView
        libraries={SAMPLE_LIBRARIES}
        offlineMode={true}
        mapOnlineTiles={false}
        initialFocus={{ lat: 35.0116, lon: 135.7681, assetId: 42 }}
        onConsumedInitialFocus={onConsumed}
        onFilterByBbox={vi.fn()}
        onOpenLoupeWithAssets={vi.fn()}
      />,
    );

    await waitFor(() => expect(onConsumed).toHaveBeenCalledTimes(1));
    expect(screen.getByTestId('map-focused-pin')).toBeInTheDocument();
    expect(screen.getByTestId('map-zoom-level')).toHaveTextContent('z11');
  });

  it('documents tile density, multi-select, Folders/Collections nav, and slider reset in ShortcutOverlay', () => {
    render(<ShortcutOverlay open={true} onClose={vi.fn()} />);
    expect(screen.getByText(/Timeline, Folders & Collections/i)).toBeInTheDocument();
    expect(screen.getByText(/Timeline tile density/i)).toBeInTheDocument();
    expect(screen.getByText(/Range multi-select photos/i)).toBeInTheDocument();
    expect(screen.getByText(/Reset any edit slider or label to default/i)).toBeInTheDocument();
    expect(screen.getByText(/Justified Aspect-Ratio vs\. Square/i)).toBeInTheDocument();
    expect(screen.getByText(/Cycle tile badge density/i)).toBeInTheDocument();
    expect(screen.getByText(/Select all loaded photos/i)).toBeInTheDocument();
  });

  it('maps clean URLs via react-router, supports Import SD Card store button, and shares all collection IDs via apiClient.getAssetIds', async () => {
    resetAppStore();
    expect(navViewToPath('timeline')).toBe('/');
    expect(navViewToPath('on_this_day')).toBe('/memories');
    expect(navViewToPath('duplicates')).toBe('/cleanup');
    expect(navViewToPath('shared_links')).toBe('/shares');
    expect(parseAppRoute('/cleanup')).toEqual({ view: 'duplicates', isSettings: false, photoId: null });
    expect(parseAppRoute('/duplicates')).toEqual({ view: 'duplicates', isSettings: false, photoId: null });
    expect(parseAppRoute('/memories')).toEqual({ view: 'on_this_day', isSettings: false, photoId: null });
    expect(parseAppRoute('/settings')).toEqual({ view: null, isSettings: true, photoId: null });
    expect(parseAppRoute('/photo/42')).toEqual({ view: null, isSettings: false, photoId: 42 });

    // Mounting App inside MemoryRouter on /cleanup opens DuplicatesView directly
    stubCommonAppApis([makeAsset(1)]);
    vi.spyOn(apiClient, 'getDuplicateGroups').mockResolvedValue({ items: [], total_count: 0 });
    const renderSlot = vi.fn(({ open }: { open: boolean }) =>
      open ? <div data-testid="card-import-modal-stub">Card Import Open</div> : null,
    );

    const { unmount } = render(
      <MemoryRouter initialEntries={['/cleanup']}>
        <App renderCardImportModal={renderSlot} />
      </MemoryRouter>,
    );

    await waitFor(() => expect(screen.getByTestId('duplicates-view')).toBeInTheDocument());

    // Clicking Import SD Card in LeftNavRail sets cardImportOpen = true in Zustand store
    fireEvent.click(screen.getByTestId('nav-import-sd-card'));
    expect(useAppStore.getState().cardImportOpen).toBe(true);
    expect(screen.getByTestId('card-import-modal-stub')).toBeInTheDocument();
    unmount();
    resetAppStore();

    // CollectionsView Share button fetches ALL matching IDs via apiClient.getAssetIds
    vi.spyOn(apiClient, 'getCollections').mockResolvedValue({
      items: [
        {
          id: 99,
          name: 'Kyoto Full Archive',
          description: null,
          kind: 'manual',
          asset_count: 350,
          cover_urls: [],
          updated_at: '2026-01-01T00:00:00Z',
        },
      ],
    });
    vi.spyOn(apiClient, 'getCollectionAssets').mockResolvedValue({
      items: [makeAsset(1), makeAsset(2)],
      next_cursor: 'next-page',
      total_count: 350,
    });
    const getIdsSpy = vi.spyOn(apiClient, 'getAssetIds').mockResolvedValue({
      asset_ids: [1, 2, 3, 4, 5],
      total_count: 5,
      truncated: false,
    });
    const onShareAssets = vi.fn();

    render(<CollectionsView onOpenLoupeWithAssets={vi.fn()} onShareAssets={onShareAssets} />);
    fireEvent.click(await screen.findByTestId('collection-card-99'));
    fireEvent.click(await screen.findByTestId('collection-share-btn'));

    await waitFor(() => {
      expect(getIdsSpy).toHaveBeenCalledWith({ collection_id: 99 });
      expect(onShareAssets).toHaveBeenCalledWith([1, 2, 3, 4, 5], 'Kyoto Full Archive');
    });
  });
});
