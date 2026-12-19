import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../../api/client';
import type {
  AssetDetail,
  AssetSummary,
  BurstGroupDetail,
  FaceDetectionOut,
  MapClustersResponse,
  PipelineStatusResponse,
} from '../../api/types';
import { FacesZoomStrip } from '../../components/FacesZoomStrip';
import {
  EMPTY_HYBRID_SEARCH,
  SearchCommandBar,
} from '../../components/SearchCommandBar';
import { type NavView, useVimRouter } from '../../keyboard/useVimRouter';
import { ThemeProvider } from '../../theme/ThemeProvider';
import { formatJobType, formatLaneLabel } from '../../utils/labels';
import { LoupeView } from '../LoupeView';
import { MapView } from '../MapView';
import { PipelineDrawer } from '../PipelineDrawer';
import { SettingsView } from '../SettingsView';
import { TripsView } from '../TripsView';

const SAMPLE_ASSET: AssetSummary = {
  id: 501,
  library_id: 1,
  rel_path: '2025/Kyoto/DSC_501.JPG',
  filename: 'DSC_501.JPG',
  media_type: 'photo',
  width: 6000,
  height: 4000,
  aspect_ratio: 1.5,
  captured_at: '2025-04-14T10:30:00Z',
  rating: 4,
  flag: 'none',
  has_live_photo: false,
  has_raw_pair: false,
  location_short: 'Kyoto, Japan',
  scene_summary: 'Temple gate sign in spring sunlight',
  blurhash_or_color: '#1a1b26',
  micro_url: '/media/micro/501.webp',
  grid_url: '/media/grid/501.webp',
};

const SAMPLE_FACES: FaceDetectionOut[] = [
  {
    id: 11,
    asset_id: 501,
    bbox_x: 0.2,
    bbox_y: 0.15,
    bbox_w: 0.18,
    bbox_h: 0.24,
    det_score: 0.96,
    quality_score: 0.91,
    cluster_eligible: true,
    assignment_state: 'user_confirmed',
    person_id: 1,
    person_name: 'Elena',
    suggested_person_id: null,
    suggested_person_name: null,
    suggestion_confidence: null,
    cluster_id: null,
    crop_url: '/media/faces/11.webp',
    is_exemplar: true,
    ear_min: 0.31,
    eye_sharpness: 145.0,
    smile_score: 0.82,
    is_blinking: false,
  },
  {
    id: 12,
    asset_id: 501,
    bbox_x: 0.55,
    bbox_y: 0.18,
    bbox_w: 0.18,
    bbox_h: 0.24,
    det_score: 0.94,
    quality_score: 0.72,
    cluster_eligible: true,
    assignment_state: 'user_confirmed',
    person_id: 2,
    person_name: 'Marcus',
    suggested_person_id: null,
    suggested_person_name: null,
    suggestion_confidence: null,
    cluster_id: null,
    crop_url: '/media/faces/12.webp',
    is_exemplar: false,
    ear_min: 0.12,
    eye_sharpness: 12.0,
    smile_score: 0.2,
    is_blinking: true,
  },
];

const SAMPLE_DETAIL: AssetDetail = {
  ...SAMPLE_ASSET,
  loupe_url: '/media/loupe/501.webp',
  original_url: '/media/original/501.jpg',
  live_video_url: null,
  byte_size: 4_200_000,
  metadata: null,
  location: {
    country: 'Japan',
    region: 'Kyoto',
    city: 'Kyoto',
    locality: 'Fushimi',
    source: 'gps',
  },
  vlm: null,
  pairs: [],
  user_caption: null,
  faces: SAMPLE_FACES,
  ocr_full_text: null,
  ocr_blocks: [],
};

function ChordHarness({
  onNavigateView,
  onToggleFacesZoom,
}: {
  onNavigateView: (v: NavView) => void;
  onToggleFacesZoom: () => void;
}) {
  useVimRouter({
    mode: 'grid',
    pipelineOpen: false,
    onNavigateView,
  });
  useVimRouter({
    mode: 'loupe',
    pipelineOpen: false,
    onToggleFacesZoom,
  });
  return null;
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe('Sprint 2A Frontend Views & Interactions', () => {
  it('T1.1: FacesZoomStrip renders Sharp Eyes, Blinking, and Smiling badges and Loupe z toggles strip (auto-visible on Burst)', async () => {
    const onSelectFace = vi.fn();
    const softEyesFace: FaceDetectionOut = {
      ...SAMPLE_FACES[0]!,
      id: 13,
      person_id: 3,
      person_name: 'Nora',
      eye_sharpness: 12.0,
      smile_score: 0.1,
      is_blinking: false,
    };
    const { unmount } = render(
      <FacesZoomStrip faces={[...SAMPLE_FACES, softEyesFace]} onSelectFace={onSelectFace} />,
    );

    expect(screen.getByTestId('face-badge-sharp-11')).toHaveTextContent('Sharp Eyes');
    expect(screen.getByTestId('face-badge-smiling-11')).toHaveTextContent('Smiling');
    expect(screen.getByTestId('face-badge-blinking-12')).toHaveTextContent('Blinking');
    expect(within(screen.getByTestId('face-zoom-card-13')).getByText('Soft Eyes')).toBeInTheDocument();
    expect(screen.queryByTestId('face-badge-sharp-13')).not.toBeInTheDocument();
    expect(screen.getByText('Elena')).toBeInTheDocument();
    expect(screen.getByText('Marcus')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('face-zoom-card-12'));
    expect(onSelectFace).toHaveBeenCalledWith(SAMPLE_FACES[1]);
    unmount();

    // Non-burst Loupe: strip closed initially, 'z' toggles it open and closed
    const { rerender } = render(
      <LoupeView
        summary={SAMPLE_ASSET}
        detail={SAMPLE_DETAIL}
        loadingDetail={false}
        index={0}
        totalCount={1}
        hasPrev={false}
        hasNext={false}
        inspectorOpen={true}
        playToggleSeq={0}
        onClose={vi.fn()}
        onPrev={vi.fn()}
        onNext={vi.fn()}
        onToggleInspector={vi.fn()}
        onRate={vi.fn()}
        onFlag={vi.fn()}
        onSaveCaption={vi.fn()}
        onRetagVlm={vi.fn()}
      />,
    );

    expect(screen.queryByTestId('faces-zoom-strip')).not.toBeInTheDocument();

    fireEvent.keyDown(window, { key: 'z' });
    const strip = await screen.findByTestId('faces-zoom-strip');
    expect(within(strip).getByTestId('face-badge-blinking-12')).toBeInTheDocument();
    expect(within(strip).getByTestId('face-badge-sharp-11')).toBeInTheDocument();

    // Toggle closed again via 'z'
    fireEvent.keyDown(window, { key: 'z' });
    expect(screen.queryByTestId('faces-zoom-strip')).not.toBeInTheDocument();

    // Burst asset auto-opens Faces Close-Up strip
    const burstDetail: BurstGroupDetail = {
      group: {
        id: 77,
        best_asset_id: 501,
        frame_count: 2,
        captured_start_utc: '2025-04-14T10:30:00Z',
        captured_end_utc: '2025-04-14T10:30:01Z',
      },
      frames: [
        { ...SAMPLE_ASSET, id: 501, burst_group_id: 77, is_best: true },
        { ...SAMPLE_ASSET, id: 502, filename: 'DSC_502.JPG', burst_group_id: 77, is_best: false },
      ],
    };

    rerender(
      <LoupeView
        summary={{ ...SAMPLE_ASSET, burst_group_id: 77, burst_count: 2 }}
        detail={{ ...SAMPLE_DETAIL, burst_group_id: 77, burst_count: 2 }}
        loadingDetail={false}
        index={0}
        totalCount={1}
        hasPrev={false}
        hasNext={false}
        inspectorOpen={true}
        playToggleSeq={0}
        burstDetail={burstDetail}
        onClose={vi.fn()}
        onPrev={vi.fn()}
        onNext={vi.fn()}
        onToggleInspector={vi.fn()}
        onRate={vi.fn()}
        onFlag={vi.fn()}
        onSaveCaption={vi.fn()}
        onRetagVlm={vi.fn()}
      />,
    );

    expect(await screen.findByTestId('faces-zoom-strip')).toBeInTheDocument();
  });

  it('T2.1: Find Similar modal calls GET /api/assets/{id}/similar with exclude_same_day toggle and opens clicked photo', async () => {
    const similarSpy = vi
      .spyOn(apiClient, 'getSimilarAssets')
      .mockResolvedValueOnce({
        source_asset_id: 501,
        query_ms: 6.2,
        items: [
          {
            ...SAMPLE_ASSET,
            id: 601,
            filename: 'SIMILAR_SAME_DAY.JPG',
            location_short: 'Kyoto',
            similarity: 0.94,
          },
          {
            ...SAMPLE_ASSET,
            id: 602,
            filename: 'SIMILAR_OTHER_DAY.JPG',
            location_short: 'Nara',
            similarity: 0.87,
          },
        ],
      })
      .mockResolvedValueOnce({
        source_asset_id: 501,
        query_ms: 5.1,
        items: [
          {
            ...SAMPLE_ASSET,
            id: 602,
            filename: 'SIMILAR_OTHER_DAY.JPG',
            location_short: 'Nara',
            similarity: 0.87,
          },
        ],
      });

    const onOpenLoupeWithAssets = vi.fn();

    render(
      <LoupeView
        summary={SAMPLE_ASSET}
        detail={SAMPLE_DETAIL}
        loadingDetail={false}
        index={0}
        totalCount={1}
        hasPrev={false}
        hasNext={false}
        inspectorOpen={false}
        playToggleSeq={0}
        onClose={vi.fn()}
        onPrev={vi.fn()}
        onNext={vi.fn()}
        onToggleInspector={vi.fn()}
        onRate={vi.fn()}
        onFlag={vi.fn()}
        onSaveCaption={vi.fn()}
        onRetagVlm={vi.fn()}
        onOpenLoupeWithAssets={onOpenLoupeWithAssets}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: /Find Similar/i }));

    await waitFor(() => {
      expect(similarSpy).toHaveBeenCalledWith(501, {
        limit: 50,
        exclude_same_day: false,
      });
    });

    expect(await screen.findByTestId('similar-photos-modal')).toBeInTheDocument();
    expect(screen.getByTestId('similar-score-601')).toHaveTextContent('94%');
    expect(screen.getByTestId('similar-score-602')).toHaveTextContent('87%');

    // Toggle "Hide same-day shots"
    fireEvent.click(screen.getByLabelText(/Hide same-day shots/i));
    await waitFor(() => {
      expect(similarSpy).toHaveBeenLastCalledWith(501, {
        limit: 50,
        exclude_same_day: true,
      });
    });

    await waitFor(() => {
      expect(screen.queryByTestId('similar-photo-tile-601')).not.toBeInTheDocument();
      expect(screen.getByTestId('similar-photo-tile-602')).toBeInTheDocument();
    });

    // Click similar photo to open in Loupe
    fireEvent.click(screen.getByTestId('similar-photo-tile-602'));
    expect(onOpenLoupeWithAssets).toHaveBeenCalledWith(
      [expect.objectContaining({ id: 602 })],
      0,
    );
  });

  it('T2.1: SearchCommandBar sends min_aesthetic, exclude_blinks, exclude_clutter, and displays Map Area bbox pill', async () => {
    vi.spyOn(apiClient, 'getSearchFacets').mockResolvedValue({
      cameras: [],
      lenses: [],
      countries: ['Japan'],
      regions: [],
      cities: [],
      tags: [],
      years: [2025],
      media_types: ['photo'],
    });
    const searchSpy = vi.spyOn(apiClient, 'search').mockResolvedValue({
      items: [SAMPLE_ASSET],
      total_count: 1,
      mode: 'hybrid',
      query_ms: 4.3,
      next_cursor: null,
    });

    render(
      <SearchCommandBar
        open
        initialSearch={{ ...EMPTY_HYBRID_SEARCH, bbox: '34.9000,35.1000,135.6000,135.9000' }}
        libraryId={1}
        onClose={vi.fn()}
        onApplySearch={vi.fn()}
      />,
    );

    expect(screen.getByTestId('search-map-area-pill')).toHaveTextContent('Map Area');

    fireEvent.click(screen.getByRole('button', { name: '8+' }));
    fireEvent.click(screen.getByRole('button', { name: /Hide Blinking Shots/i }));
    fireEvent.click(screen.getByRole('button', { name: /Hide Clutter & Screenshots/i }));

    await waitFor(() => {
      expect(searchSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({
          min_aesthetic: 8,
          exclude_blinks: true,
          exclude_clutter: true,
          bbox: '34.9000,35.1000,135.6000,135.9000',
        }),
      );
    });
  });

  it('T1.2: MapView (g m) renders offline clusters, zooms on cluster click, and Shift-drag lasso triggers bbox filter & Smart Collection', async () => {
    const onNavigateView = vi.fn();
    const onToggleFacesZoom = vi.fn();
    const { unmount: unmountRouter } = render(
      <ChordHarness onNavigateView={onNavigateView} onToggleFacesZoom={onToggleFacesZoom} />,
    );
    fireEvent.keyDown(window, { key: 'g' });
    fireEvent.keyDown(window, { key: 'm' });
    expect(onNavigateView).toHaveBeenCalledWith('map');
    fireEvent.keyDown(window, { key: 'z' });
    expect(onToggleFacesZoom).toHaveBeenCalledTimes(1);
    unmountRouter();

    const initialClusters: MapClustersResponse = {
      total_in_viewport: 42,
      total_geotagged: 120,
      clusters: [
        {
          id: 'c-kyoto',
          lat: 35.0116,
          lon: 135.7681,
          count: 42,
          is_cluster: true,
          asset_id: null,
          cover_micro_url: '/media/micro/501.webp',
          bbox: [34.9, 35.1, 135.6, 135.9],
          place_label: 'Kyoto',
        },
      ],
    };

    const clustersSpy = vi.spyOn(apiClient, 'getMapClusters').mockResolvedValue(initialClusters);
    const createColSpy = vi.spyOn(apiClient, 'createCollection').mockResolvedValue({
      id: 88,
      name: 'Kansai Area',
      description: null,
      kind: 'smart',
      asset_count: 15,
      cover_urls: [],
      updated_at: '2026-12-19T00:00:00Z',
    });
    const onFilterByBbox = vi.fn();

    render(
      <MapView
        libraries={[{ id: 1, name: 'Personal', root_path: '/photos' }]}
        offlineMode={false}
        mapOnlineTiles={false}
        onFilterByBbox={onFilterByBbox}
        onOpenLoupeWithAssets={vi.fn()}
      />,
    );

    const clusterBtn = await screen.findByTestId('map-cluster-c-kyoto');
    expect(clusterBtn).toBeInTheDocument();
    expect(screen.getByText('Kyoto')).toBeInTheDocument();
    expect(screen.getByTestId('map-tile-mode-badge')).toHaveTextContent('100% Offline Map');

    // Verify 100% offline: zero external tile requests
    const imgs = Array.from(document.querySelectorAll('img'));
    expect(imgs.every((img) => !img.src.includes('openstreetmap.org'))).toBe(true);

    // Click cluster -> zooms in and re-queries getMapClusters with higher zoom
    fireEvent.click(clusterBtn);
    await waitFor(() => {
      const lastCall = clustersSpy.mock.calls[clustersSpy.mock.calls.length - 1]?.[0];
      expect(lastCall?.zoom).toBeGreaterThan(2);
    });

    // Shift-drag lasso selection on map canvas
    const canvas = screen.getByTestId('map-canvas');
    fireEvent.mouseDown(canvas, { button: 0, shiftKey: true, clientX: 200, clientY: 150 });
    fireEvent.mouseMove(canvas, { clientX: 420, clientY: 320 });
    fireEvent.mouseUp(canvas);

    expect(await screen.findByTestId('map-lasso-action-bar')).toBeInTheDocument();

    // Save area as Smart Collection
    fireEvent.click(screen.getByRole('button', { name: /Save Area as Smart Collection/i }));
    const nameInput = screen.getByLabelText('Map area smart collection name');
    fireEvent.change(nameInput, { target: { value: 'Kansai Area' } });
    fireEvent.submit(nameInput.closest('form')!);

    await waitFor(() => {
      expect(createColSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          name: 'Kansai Area',
          kind: 'smart',
          smart_query_json: {
            match: 'all',
            rules: [
              {
                field: 'bbox',
                op: 'eq',
                value: expect.stringMatching(/^-?\d+\.\d+,-?\d+\.\d+,-?\d+\.\d+,-?\d+\.\d+$/),
              },
            ],
          },
        }),
      );
    });

    // Show Photos in Area triggers bbox filter callback
    fireEvent.click(screen.getByRole('button', { name: /Show Photos in Area/i }));
    expect(onFilterByBbox).toHaveBeenCalledWith(
      expect.stringMatching(/^-?\d+\.\d+,-?\d+\.\d+,-?\d+\.\d+,-?\d+\.\d+$/),
    );
  });

  it('T1.2: TripsView renders Trip Route Map polyline and stops from GET /api/trips/{id}/route', async () => {
    vi.spyOn(apiClient, 'getCollections').mockResolvedValue({
      items: [
        {
          id: 40,
          name: 'Japan Autumn',
          description: null,
          kind: 'trip',
          asset_count: 2,
          cover_urls: ['/media/micro/501.webp'],
          trip_start_utc: '2025-11-01T09:00:00Z',
          trip_end_utc: '2025-11-05T18:00:00Z',
          trip_location_label: 'Tokyo → Kyoto',
          updated_at: '2026-12-19T00:00:00Z',
        },
      ],
    });
    vi.spyOn(apiClient, 'getCollectionAssets').mockResolvedValue({
      items: [SAMPLE_ASSET, { ...SAMPLE_ASSET, id: 502, filename: 'DSC_502.JPG' }],
      next_cursor: null,
      total_count: 2,
    });
    const routeSpy = vi.spyOn(apiClient, 'getTripRoute').mockResolvedValue({
      collection_id: 40,
      points: [
        {
          asset_id: 501,
          lat: 35.6762,
          lon: 139.6503,
          captured_at: '2025-11-01T09:00:00Z',
          place_label: 'Tokyo',
          micro_url: '/media/micro/501.webp',
        },
        {
          asset_id: 502,
          lat: 35.0116,
          lon: 135.7681,
          captured_at: '2025-11-04T14:00:00Z',
          place_label: 'Kyoto',
          micro_url: '/media/micro/502.webp',
        },
      ],
    });

    const onOpenLoupe = vi.fn();
    render(<TripsView onOpenLoupeWithAssets={onOpenLoupe} />);

    fireEvent.click(await screen.findByTestId('trip-card-40'));

    await waitFor(() => {
      expect(routeSpy).toHaveBeenCalledWith(40);
      expect(screen.getByTestId('trip-route-map')).toBeInTheDocument();
      expect(screen.getByTestId('trip-route-polyline')).toBeInTheDocument();
      expect(screen.getByTestId('trip-route-stop-501')).toBeInTheDocument();
      expect(screen.getByTestId('trip-route-stop-502')).toBeInTheDocument();
    });
  });

  it('T1.4: Loupe Scan Text Now calls POST /api/assets/{id}/ocr and Copy Text copies to clipboard', async () => {
    const scanSpy = vi.spyOn(apiClient, 'scanAssetOcr').mockResolvedValue({
      asset_id: 501,
      full_text: 'FUSHIMI INARI TAISHA\nOPEN 24 HOURS',
      blocks: [
        { text: 'FUSHIMI INARI TAISHA', confidence: 0.98 },
        { text: 'OPEN 24 HOURS', confidence: 0.96 },
      ],
      model_version: 'rapidocr-v1',
      updated_at: '2026-12-19T01:00:00Z',
    });

    const writeTextMock = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText: writeTextMock },
      configurable: true,
    });

    render(
      <LoupeView
        summary={SAMPLE_ASSET}
        detail={SAMPLE_DETAIL}
        loadingDetail={false}
        index={0}
        totalCount={1}
        hasPrev={false}
        hasNext={false}
        inspectorOpen={true}
        playToggleSeq={0}
        onClose={vi.fn()}
        onPrev={vi.fn()}
        onNext={vi.fn()}
        onToggleInspector={vi.fn()}
        onRate={vi.fn()}
        onFlag={vi.fn()}
        onSaveCaption={vi.fn()}
        onRetagVlm={vi.fn()}
      />,
    );

    const ocrSection = screen.getByTestId('loupe-ocr-section');
    fireEvent.click(within(ocrSection).getByRole('button', { name: /Scan Text Now/i }));

    await waitFor(() => {
      expect(scanSpy).toHaveBeenCalledWith(501);
      expect(screen.getByTestId('loupe-ocr-text')).toHaveTextContent('FUSHIMI INARI TAISHA');
    });

    fireEvent.click(within(ocrSection).getByRole('button', { name: /Copy Text/i }));
    await waitFor(() => {
      expect(writeTextMock).toHaveBeenCalledWith('FUSHIMI INARI TAISHA\nOPEN 24 HOURS');
      expect(within(ocrSection).getByText('Copied')).toBeInTheDocument();
    });
  });

  it('Labels, PipelineDrawer lanes, and SettingsView toggles for OCR and Online Map Tiles use plain English', async () => {
    expect(formatLaneLabel('visual_embed_cpu')).toBe('Visual Search Index');
    expect(formatLaneLabel('ocr_cpu')).toBe('Text Recognition (OCR)');
    expect(formatJobType('visual_embed')).toBe('Visual Search Index');
    expect(formatJobType('ocr_extract')).toBe('Text Recognition (OCR)');

    const status: PipelineStatusResponse = {
      lanes: [
        {
          lane: 'visual_embed_cpu',
          state: 'running',
          concurrency_limit: 2,
          circuit_state: 'closed',
          queued: 5,
          running: 1,
          failed: 0,
        },
        {
          lane: 'ocr_cpu',
          state: 'running',
          concurrency_limit: 2,
          circuit_state: 'closed',
          queued: 3,
          running: 0,
          failed: 0,
        },
      ],
      counts: { queued: 8, running: 1, succeeded: 100, failed: 0, dead_letter: 0 },
      llama_status: {
        reachable: true,
        base_url: 'http://127.0.0.1:1234',
        loaded_models: [],
        active_model: null,
      },
      offline_mode: false,
    };

    const { unmount } = render(
      <PipelineDrawer
        open
        status={status}
        onClose={vi.fn()}
        onRefresh={vi.fn()}
        onPauseLane={vi.fn()}
        onResumeLane={vi.fn()}
        onPauseAll={vi.fn()}
        onResumeAll={vi.fn()}
      />,
    );

    expect(screen.getByTestId('pipeline-lane-visual_embed_cpu')).toHaveTextContent(
      'Visual Search Index',
    );
    expect(screen.getByTestId('pipeline-lane-ocr_cpu')).toHaveTextContent(
      'Text Recognition (OCR)',
    );
    unmount();

    vi.spyOn(apiClient, 'getSettings').mockResolvedValue({
      settings_version: 10,
      settings: {
        offline_mode: 'false',
        ocr_enabled: 'true',
        map_online_tiles: 'false',
      },
      secrets: { gemini_api_key: { configured: false, hint: null } },
      hardware_profile: {
        cpu_cores: 8,
        ram_gib: 32,
        gpu_name: null,
        vram_mib: null,
        disk_free_gib: 500,
      },
    });
    vi.spyOn(apiClient, 'getGeoNamesStatus').mockResolvedValue({
      installed: true,
      path: null,
      place_count: 1000,
      has_landmarks: true,
    });
    vi.spyOn(apiClient, 'getCloudLedger').mockResolvedValue({
      month_utc: '2026-12',
      monthly_spent_usd: 0,
      monthly_budget_usd: 10,
      total_calls: 0,
      blocked_calls: 0,
      entries: [],
    });
    const patchSpy = vi.spyOn(apiClient, 'patchSettings').mockImplementation(async (updates) => ({
      settings_version: 11,
      settings: updates,
    }));

    render(
      <ThemeProvider>
        <SettingsView
          open
          initialTab={3}
          libraries={[]}
          onClose={vi.fn()}
          onLibrariesChanged={vi.fn()}
          onSettingsChanged={vi.fn()}
        />
      </ThemeProvider>,
    );

    const ocrCheckbox = (await screen.findByLabelText(
      /Automatic Text Recognition \(OCR\)/i,
    )) as HTMLInputElement;
    const mapTilesCheckbox = screen.getByLabelText(
      /Online Map Background Tiles/i,
    ) as HTMLInputElement;

    expect(ocrCheckbox.checked).toBe(true);
    expect(mapTilesCheckbox.checked).toBe(false);

    fireEvent.click(mapTilesCheckbox);
    await waitFor(() => {
      expect(patchSpy).toHaveBeenCalledWith({ map_online_tiles: 'true' });
    });

    fireEvent.click(ocrCheckbox);
    await waitFor(() => {
      expect(patchSpy).toHaveBeenCalledWith({ ocr_enabled: 'false' });
    });
  });
});
