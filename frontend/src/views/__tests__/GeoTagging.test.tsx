import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../../api/client';
import * as geoApi from '../../api/geo';
import type { AssetDetail, AssetSummary } from '../../api/types';
import { GeoTagModal } from '../../components/GeoTagModal';
import { LoupeView } from '../LoupeView';
import { MapView } from '../MapView';

const SONY_ASSET: AssetSummary = {
  id: 801,
  library_id: 1,
  rel_path: '2026/Concert/DSC0801.ARW',
  filename: 'DSC0801.ARW',
  media_type: 'photo',
  width: 6000,
  height: 4000,
  aspect_ratio: 1.5,
  captured_at: '2026-12-20T18:05:00Z',
  rating: 4,
  flag: 'pick',
  has_live_photo: false,
  has_raw_pair: false,
  location_short: null,
  scene_summary: null,
  blurhash_or_color: '#1e2433',
  micro_url: '/media/proxy/801/micro_320',
  grid_url: '/media/proxy/801/grid_640',
};

const TAGGED_DETAIL: AssetDetail = {
  ...SONY_ASSET,
  id: 802,
  filename: '20261220_Epiphany.jpg',
  rel_path: '2026/20261220_Epiphany.jpg',
  loupe_url: '/media/proxy/802/loupe_2560',
  original_url: '/media/original/802',
  live_video_url: null,
  byte_size: 4_200_000,
  metadata: {
    camera_make: 'OPPO',
    camera_model: 'OPPO Find X9 Ultra',
    lens_model: null,
    focal_length_mm: 23,
    aperture: 1.5,
    shutter_speed: '1/120',
    iso: 100,
    gps_lat: 40.44,
    gps_lon: -79.98975,
  },
  location: {
    country: 'United States',
    region: 'Pennsylvania',
    city: 'Pittsburgh',
    locality: 'Epiphany Church',
    source: 'exif_gps',
  },
  vlm: null,
  pairs: [],
  user_caption: null,
  faces: [],
  active_edit_stack: null,
  variants: [],
  edit_proposals: [],
};

afterEach(() => {
  vi.restoreAllMocks();
});

describe('GeoTagModal, Map Needs GPS Studio & Loupe Mini-Map', () => {
  it('GeoTagModal loads AI recommendations, toggles RAW mode, runs Cloud AI, and saves GPS + EXIF', async () => {
    vi.spyOn(geoApi, 'getRecentLocations').mockResolvedValue([]);
    vi.spyOn(geoApi, 'getSavedPlaces').mockResolvedValue([]);
    vi.spyOn(geoApi, 'getGeoRecommendations').mockResolvedValue([
      {
        lat: 40.4406,
        lon: -79.9959,
        place_name: 'PPG Paints Arena',
        display_path: 'United States > Pennsylvania > Pittsburgh > PPG Paints Arena',
        confidence: 0.96,
        signals: ['temporal_sync'],
        reason: 'Taken 2 min away from OPPO Find X9 Ultra',
        clues: [],
        evidence: [],
      },
    ]);
    vi.spyOn(geoApi, 'estimateCloudGeo').mockResolvedValue({
      provider: 'openai_compat',
      model_id: 'qwen3.7-flash',
      sample_asset_ids: [801],
      image_count: 1,
      max_long_edge_px: 1024,
      estimated_cost_usd: 0.0004,
      offline_mode: false,
      privacy_note: 'Sends 1 stripped preview',
    });
    vi.spyOn(geoApi, 'runCloudGeo').mockResolvedValue({
      found: true,
      provider: 'openai_compat',
      model_id: 'qwen3.7-flash',
      estimated_cost_usd: 0.0004,
      latency_ms: 850,
      reasoning: 'Arena scoreboard reads Pittsburgh.',
      clues: ['Scoreboard'],
      recommendation: {
        lat: 40.4395,
        lon: -79.9894,
        place_name: 'PPG Paints Arena',
        display_path: 'United States > Pennsylvania > Pittsburgh > PPG Paints Arena',
        confidence: 0.94,
        signals: ['cloud_ai'],
        reason: 'Arena scoreboard reads Pittsburgh.',
        clues: ['Scoreboard'],
        evidence: [],
      },
    });
    const tagSpy = vi.spyOn(geoApi, 'tagAssetsGeo').mockResolvedValue({
      tagged_count: 1,
      exif_written_count: 1,
      sidecar_written_count: 0,
      failed_count: 0,
      display_path: 'United States > Pennsylvania > Pittsburgh > PPG Paints Arena',
      lat: 40.4395,
      lon: -79.9894,
      results: [{ asset_id: 801, status: 'tagged', exif_written: true, wrote_sidecar: false }],
    });
    const onTagged = vi.fn();
    const onClose = vi.fn();

    render(
      <GeoTagModal
        open={true}
        assets={[SONY_ASSET]}
        offlineMode={false}
        mapOnlineTiles={true}
        onClose={onClose}
        onTagged={onTagged}
      />,
    );

    // Local recommendation card appears
    const recCard = await screen.findByTestId('geotag-rec-0');
    expect(recCard).toHaveTextContent('Phone / Time Sync');
    expect(recCard).toHaveTextContent('96%');

    // Ask Cloud AI -> confirm box -> run
    fireEvent.click(screen.getByTestId('geotag-cloud-ask-btn'));
    expect(await screen.findByTestId('geotag-cloud-confirm-box')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('geotag-cloud-confirm-btn'));
    await waitFor(() => expect(screen.getByTestId('geotag-lat-input')).toHaveValue(40.4395));

    // Toggle RAW mode to in-place
    fireEvent.click(screen.getByTestId('geotag-raw-inplace'));

    // Save GPS tag
    fireEvent.click(screen.getByTestId('geotag-save-btn'));
    await waitFor(() => {
      expect(tagSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          asset_ids: [801],
          lat: 40.4395,
          lon: -79.9894,
          write_exif: true,
          raw_mode: 'in_place',
        }),
      );
    });
    expect(onTagged).toHaveBeenCalledTimes(1);
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('MapView Needs GPS studio lists untagged groups and accepts 1-click AI recommendation', async () => {
    vi.spyOn(apiClient, 'getMapClusters').mockResolvedValue({
      clusters: [],
      total_geotagged: 100,
      total_in_viewport: 100,
    });
    vi.spyOn(apiClient, 'getCollections').mockResolvedValue({ items: [] });
    vi.spyOn(geoApi, 'getUntaggedGroups').mockResolvedValue({
      total_untagged_assets: 12,
      has_more: false,
      next_offset: null,
      cameras: [{ camera: 'ILCE-7M4', count: 12 }],
      years: [{ year: 2026, count: 12 }],
      groups: [
        {
          group_key: '2026-12-20|1|2026/Concert|ILCE-7M4',
          capture_day: '2026-12-20',
          library_id: 1,
          dir_path: '2026/Concert',
          folder_name: 'Concert',
          camera_model: 'ILCE-7M4',
          photo_count: 12,
          has_raw_files: true,
          first_captured_at: '2026-12-20T18:00:00Z',
          last_captured_at: '2026-12-20T18:45:00Z',
          asset_ids: [801, 803],
          previews: [
            {
              id: 801,
              filename: 'DSC0801.ARW',
              captured_at: '2026-12-20T18:05:00Z',
              micro_url: '/media/proxy/801/micro_320',
              grid_url: '/media/proxy/801/grid_640',
            },
          ],
          top_recommendation: {
            lat: 40.4406,
            lon: -79.9959,
            place_name: 'PPG Paints Arena',
            display_path: 'United States > Pennsylvania > Pittsburgh > PPG Paints Arena',
            confidence: 0.97,
            signals: ['temporal_sync'],
            reason: 'Taken 2 min away from OPPO Find X9 Ultra',
            clues: [],
            evidence: [],
          },
          recommendations: [],
        },
      ],
    });
    const tagSpy = vi.spyOn(geoApi, 'tagAssetsGeo').mockResolvedValue({
      tagged_count: 2,
      exif_written_count: 2,
      sidecar_written_count: 2,
      failed_count: 0,
      display_path: 'United States > Pennsylvania > Pittsburgh > PPG Paints Arena',
      lat: 40.4406,
      lon: -79.9959,
      results: [
        { asset_id: 801, status: 'tagged', exif_written: true, wrote_sidecar: true },
        { asset_id: 803, status: 'tagged', exif_written: true, wrote_sidecar: true },
      ],
    });

    render(
      <MapView
        libraries={[{ id: 1, name: 'Photos', root_path: '/photos' }]}
        offlineMode={false}
        mapOnlineTiles={true}
        onFilterByBbox={vi.fn()}
        onOpenLoupeWithAssets={vi.fn()}
      />,
    );

    fireEvent.click(screen.getByTestId('map-mode-needs-gps'));
    expect(await screen.findByTestId('untagged-group-2026-12-20')).toBeInTheDocument();
    expect(screen.getByTestId('needs-gps-cam-ILCE-7M4')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('untagged-accept-2026-12-20'));
    await waitFor(() => {
      expect(tagSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          asset_ids: [801, 803],
          lat: 40.4406,
          lon: -79.9959,
          write_exif: true,
        }),
      );
    });
    expect(await screen.findByTestId('needs-gps-toast')).toHaveTextContent(/Tagged 2 photos/i);
  });

  it('MapView Needs GPS studio lets user ignore a group and toggle Ignored view to restore it', async () => {
    vi.spyOn(apiClient, 'getMapClusters').mockResolvedValue({
      clusters: [],
      total_geotagged: 100,
      total_in_viewport: 100,
    });
    vi.spyOn(apiClient, 'getCollections').mockResolvedValue({ items: [] });

    const sampleGroup = {
      group_key: '2026-06-10|1|2026/Scans|Unknown',
      capture_day: '2026-06-10',
      library_id: 1,
      dir_path: '2026/Scans',
      folder_name: 'Scans',
      camera_model: 'Unknown',
      photo_count: 2,
      has_raw_files: false,
      first_captured_at: '2026-06-10T10:00:00Z',
      last_captured_at: '2026-06-10T10:01:00Z',
      asset_ids: [901, 902],
      previews: [
        {
          id: 901,
          filename: 'scan1.jpg',
          captured_at: '2026-06-10T10:00:00Z',
          micro_url: '/media/proxy/901/micro_320',
          grid_url: '/media/proxy/901/grid_640',
        },
      ],
      top_recommendation: null,
      recommendations: [],
    };

    const getUntaggedSpy = vi
      .spyOn(geoApi, 'getUntaggedGroups')
      .mockImplementation(async (params) => {
        if (params?.show_ignored) {
          return {
            total_untagged_assets: 2,
            ignored_count: 2,
            has_more: false,
            next_offset: null,
            cameras: [],
            years: [],
            groups: [sampleGroup],
          };
        }
        return {
          total_untagged_assets: 2,
          ignored_count: 0,
          has_more: false,
          next_offset: null,
          cameras: [],
          years: [],
          groups: [sampleGroup],
        };
      });
    const ignoreSpy = vi
      .spyOn(geoApi, 'ignoreUntaggedAssets')
      .mockResolvedValue({ count: 2 });
    const unignoreSpy = vi
      .spyOn(geoApi, 'unignoreUntaggedAssets')
      .mockResolvedValue({ count: 2 });

    render(
      <MapView
        libraries={[{ id: 1, name: 'Photos', root_path: '/photos' }]}
        offlineMode={false}
        mapOnlineTiles={true}
        onFilterByBbox={vi.fn()}
        onOpenLoupeWithAssets={vi.fn()}
      />,
    );

    fireEvent.click(screen.getByTestId('map-mode-needs-gps'));
    expect(await screen.findByTestId('untagged-ignore-2026-06-10')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('untagged-ignore-2026-06-10'));
    await waitFor(() => {
      expect(ignoreSpy).toHaveBeenCalledWith([901, 902]);
    });

    fireEvent.click(screen.getByTestId('needs-gps-toggle-ignored'));
    await waitFor(() => {
      expect(getUntaggedSpy).toHaveBeenCalledWith(expect.objectContaining({ show_ignored: true }));
    });
    const restoreBtn = await screen.findByTestId('untagged-restore-2026-06-10');
    fireEvent.click(restoreBtn);
    await waitFor(() => {
      expect(unignoreSpy).toHaveBeenCalledWith([901, 902]);
    });
  });

  it('LoupeView Inspector renders local Mini-Map with Open Full Map and Edit GPS actions', async () => {
    vi.spyOn(apiClient, 'getAssetEdits').mockResolvedValue({
      asset_id: 802,
      active_stack: null,
      stack_history: [],
      variants: [],
      proposals: [],
      shadow_xmp_exists: false,
    });
    vi.spyOn(apiClient, 'getLuts').mockResolvedValue({ items: [] });

    const onOpenOnMap = vi.fn();
    const onSetLocation = vi.fn();

    render(
      <LoupeView
        summary={TAGGED_DETAIL}
        detail={TAGGED_DETAIL}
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
        onOpenOnMap={onOpenOnMap}
        onSetLocation={onSetLocation}
        mapOnlineTiles={true}
        offlineMode={false}
      />,
    );

    expect(screen.getByTestId('inspector-mini-map')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('inspector-mini-map-open-btn'));
    expect(onOpenOnMap).toHaveBeenCalledWith(40.44, -79.98975, 802);

    fireEvent.click(screen.getByTestId('inspector-set-location-btn'));
    expect(onSetLocation).toHaveBeenCalledWith(
      [TAGGED_DETAIL],
      expect.objectContaining({ lat: 40.44, lon: -79.98975, placeName: 'Epiphany Church' }),
    );
  });
});
