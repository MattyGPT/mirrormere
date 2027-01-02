import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import L from 'leaflet';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../../api/client';
import type {
  AssetSummary,
  FaceClusterOut,
  FaceDetectionOut,
  MapClusterOut,
  PersonSummaryOut,
} from '../../api/types';
import {
  declutterClusters,
  latFromMercatorY,
  mercatorYFromLat,
  projectViewportPointMercator,
} from '../../components/LeafletMapCanvas';
import { MapView, projectScreenPolygonToBbox } from '../MapView';
import { PeopleView } from '../PeopleView';

function makeAsset(id: number, overrides: Partial<AssetSummary> = {}): AssetSummary {
  return {
    id,
    library_id: 1,
    rel_path: `2025/Trip/IMG_${id}.JPG`,
    filename: `IMG_${id}.JPG`,
    media_type: 'photo',
    width: 6000,
    height: 4000,
    aspect_ratio: 1.5,
    captured_at: '2025-05-12T10:00:00Z',
    rating: 4,
    flag: 'none',
    has_live_photo: false,
    has_raw_pair: false,
    location_short: 'Kyoto, Japan',
    scene_summary: 'Temple garden',
    blurhash_or_color: '#1a1b26',
    micro_url: `/media/micro/${id}.webp`,
    grid_url: `/media/grid/${id}.webp`,
    ...overrides,
  };
}

function makePerson(
  overrides: Partial<PersonSummaryOut> & { id: number; name: string },
): PersonSummaryOut {
  return {
    entity_type: 'person',
    face_count: 15,
    asset_count: 12,
    suggestion_count: 0,
    cover_face_id: 500 + overrides.id,
    cover_crop_url: `/media/face/${500 + overrides.id}`,
    is_favorite: false,
    created_at: '2026-12-18T14:00:00Z',
    ...overrides,
  };
}

function makeFace(id: number, clusterId: number): FaceDetectionOut {
  return {
    id,
    asset_id: 2000 + id,
    bbox_x: 0.2,
    bbox_y: 0.2,
    bbox_w: 0.2,
    bbox_h: 0.25,
    det_score: 0.96,
    quality_score: 0.9,
    cluster_eligible: true,
    assignment_state: 'unassigned',
    person_id: null,
    person_name: null,
    suggested_person_id: null,
    suggested_person_name: null,
    suggestion_confidence: null,
    cluster_id: clusterId,
    crop_url: `/media/face/${id}`,
    is_exemplar: false,
    entity_type: 'person',
  };
}

function makeCluster(id: number, faceCount = 5): FaceClusterOut {
  const faceId = 4000 + id;
  return {
    id,
    entity_type: 'person',
    face_count: faceCount,
    representative_face_id: faceId,
    sample_faces: [makeFace(faceId, id)],
    suggested_person_id: null,
    suggested_person_name: null,
    suggestion_confidence: null,
  };
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe('MapView & LeafletMapCanvas Overhaul', () => {
  it('computes accurate Web Mercator projection at high latitudes (deviating significantly from broken linear interpolation)', () => {
    const highLatBounds = {
      min_lat: 30,
      max_lat: 80,
      min_lon: 0,
      max_lon: 60,
    };

    // Exact vertical midpoint of container (py = 300 of 600)
    const mercatorMid = projectViewportPointMercator(500, 300, 1000, 600, highLatBounds);
    const linearMidLat = (highLatBounds.min_lat + highLatBounds.max_lat) / 2; // 55 deg (wrong!)

    // Compare against Leaflet EPSG:3857 Mercator math directly
    const pTop = L.CRS.EPSG3857.latLngToPoint(L.latLng(80, 30), 4);
    const pBot = L.CRS.EPSG3857.latLngToPoint(L.latLng(30, 30), 4);
    const leafletMid = L.CRS.EPSG3857.pointToLatLng(
      L.point((pTop.x + pBot.x) / 2, (pTop.y + pBot.y) / 2),
      4,
    );

    expect(mercatorMid.lat).toBeCloseTo(leafletMid.lat, 2);
    expect(mercatorMid.lon).toBeCloseTo(30, 4);
    // High-latitude Mercator midpoint (~64.9°) differs from naive linear interpolation (55°) by ~10°
    expect(Math.abs(mercatorMid.lat - linearMidLat)).toBeGreaterThan(8);

    // Round-trip sanity check on Mercator Y helpers
    expect(latFromMercatorY(mercatorYFromLat(68.5))).toBeCloseTo(68.5, 6);

    // Graceful fallback in projectScreenPolygonToBbox when Leaflet handle is null still uses Mercator
    const fallbackBbox = projectScreenPolygonToBbox(
      [
        [250, 300],
        [750, 300],
        [750, 600],
        [250, 600],
      ],
      null,
      { width: 1000, height: 600 },
      highLatBounds,
    );
    expect(fallbackBbox).not.toBeNull();
    expect(fallbackBbox!.max_lat).toBeCloseTo(leafletMid.lat, 2);
    expect(fallbackBbox!.min_lat).toBeCloseTo(30, 2);
    expect(fallbackBbox!.min_lon).toBeCloseTo(15, 2);
    expect(fallbackBbox!.max_lon).toBeCloseTo(45, 2);
  });

  it('projects lasso screen polygon corners through Leaflet map.containerPointToLatLng', async () => {
    vi.spyOn(apiClient, 'getMapClusters').mockResolvedValue({
      clusters: [],
      total_geotagged: 20,
      total_in_viewport: 20,
    });
    vi.spyOn(apiClient, 'getCollections').mockResolvedValue({ items: [] });
    vi.spyOn(apiClient, 'getAssets').mockResolvedValue({
      items: [],
      next_cursor: null,
      total_count: 0,
    });

    // Spy on Leaflet's real containerPointToLatLng to verify screen polygon projection uses it
    const containerPointSpy = vi.spyOn(L.Map.prototype, 'containerPointToLatLng');
    const onFilterByBbox = vi.fn();

    render(
      <MapView
        libraries={[{ id: 1, name: 'Photos', root_path: '/photos' }]}
        offlineMode={false}
        mapOnlineTiles={false}
        onFilterByBbox={onFilterByBbox}
        onOpenLoupeWithAssets={vi.fn()}
      />,
    );

    const canvas = await screen.findByTestId('map-canvas');
    containerPointSpy.mockClear();

    fireEvent.mouseDown(canvas, { button: 0, shiftKey: true, clientX: 100, clientY: 80 });
    fireEvent.mouseMove(canvas, { clientX: 400, clientY: 320 });
    fireEvent.mouseUp(canvas);

    expect(await screen.findByTestId('map-lasso-action-bar')).toBeInTheDocument();
    // All 4 screen rectangle vertices projected through Leaflet's containerPointToLatLng
    expect(containerPointSpy).toHaveBeenCalledTimes(4);

    // Extract projected bbox via Show Photos in Area and verify it matches Leaflet's returned values
    const returnedLatLngs = containerPointSpy.mock.results.map(
      (r) => r.value as L.LatLng,
    );
    const expectedMinLat = Math.max(-85, Math.min(...returnedLatLngs.map((p) => p.lat)));
    const expectedMaxLat = Math.min(85, Math.max(...returnedLatLngs.map((p) => p.lat)));
    const expectedMinLon = Math.max(-180, Math.min(...returnedLatLngs.map((p) => p.lng)));
    const expectedMaxLon = Math.min(180, Math.max(...returnedLatLngs.map((p) => p.lng)));

    fireEvent.click(screen.getByRole('button', { name: /Show Photos in Area/i }));
    expect(onFilterByBbox).toHaveBeenCalledWith(
      [
        expectedMinLat.toFixed(4),
        expectedMaxLat.toFixed(4),
        expectedMinLon.toFixed(4),
        expectedMaxLon.toFixed(4),
      ].join(','),
    );
  });

  it('declutters tightly overlapping cluster pins in screen space and separates them at higher zoom', async () => {
    const overlappingClusters: MapClusterOut[] = [
      {
        id: 'c-kyoto-main',
        lat: 35.0116,
        lon: 135.7681,
        count: 25,
        is_cluster: true,
        asset_id: null,
        cover_micro_url: '/media/micro/101.webp',
        bbox: [35.0, 35.02, 135.75, 135.78],
        place_label: 'Kyoto',
      },
      {
        id: 'c-kyoto-sub',
        lat: 35.025,
        lon: 135.782,
        count: 10,
        is_cluster: true,
        asset_id: null,
        cover_micro_url: '/media/micro/102.webp',
        bbox: [35.02, 35.04, 135.77, 135.8],
        place_label: 'Arashiyama',
      },
      {
        id: 'c-seattle',
        lat: 47.6062,
        lon: -122.3321,
        count: 8,
        is_cluster: true,
        asset_id: null,
        cover_micro_url: '/media/micro/201.webp',
        bbox: [47.5, 47.7, -122.4, -122.2],
        place_label: 'Seattle',
      },
    ];

    // At low zoom (z=6), Kyoto & Arashiyama are < 5px apart -> merged; Seattle is far away -> separate
    const declutteredLowZoom = declutterClusters(overlappingClusters, 6, 54);
    expect(declutteredLowZoom).toHaveLength(2);
    const mergedHub = declutteredLowZoom.find((c) => c.id === 'c-kyoto-main')!;
    expect(mergedHub.count).toBe(35);
    expect(mergedHub.mergedCount).toBe(2);
    expect(mergedHub.mergedIds).toEqual(['c-kyoto-main', 'c-kyoto-sub']);
    expect(mergedHub.bbox).toEqual([35.0, 35.04, 135.75, 135.8]);

    // At high zoom (z=14), all 3 pins are > 54px apart -> separated cleanly
    const declutteredHighZoom = declutterClusters(overlappingClusters, 14, 54);
    expect(declutteredHighZoom).toHaveLength(3);
    expect(declutteredHighZoom.every((c) => c.mergedCount === 1)).toBe(true);

    // Verify rendered DOM in MapView merges overlapping Kyoto+Arashiyama badges at zoom 2 while keeping Seattle separate
    vi.spyOn(apiClient, 'getMapClusters').mockResolvedValue({
      clusters: overlappingClusters,
      total_geotagged: 43,
      total_in_viewport: 43,
    });
    vi.spyOn(apiClient, 'getCollections').mockResolvedValue({ items: [] });
    vi.spyOn(apiClient, 'getAssets').mockResolvedValue({
      items: [],
      next_cursor: null,
      total_count: 0,
    });

    render(
      <MapView
        libraries={[{ id: 1, name: 'Photos', root_path: '/photos' }]}
        offlineMode={false}
        mapOnlineTiles={false}
        onFilterByBbox={vi.fn()}
        onOpenLoupeWithAssets={vi.fn()}
      />,
    );

    const kyotoPin = await screen.findByTestId('map-cluster-c-kyoto-main');
    expect(kyotoPin).toHaveAttribute('data-decluttered-count', '2');
    expect(kyotoPin).toHaveTextContent('35');
    expect(kyotoPin).toHaveTextContent('Kyoto +1');
    expect(screen.queryByTestId('map-cluster-c-kyoto-sub')).not.toBeInTheDocument();
    expect(screen.getByTestId('map-cluster-c-seattle')).toHaveAttribute(
      'data-decluttered-count',
      '1',
    );
  });

  it('renders synchronized bottom Photo Filmstrip with hover pin highlight, Loupe open on click, and lasso sync', async () => {
    const kyotoAsset = makeAsset(101, {
      filename: 'KYOTO_GATE.JPG',
      location_short: 'Kyoto, Japan',
      micro_url: '/media/micro/101.webp',
    });
    const seattleAsset = makeAsset(202, {
      filename: 'SEATTLE_BAY.JPG',
      location_short: 'Seattle, WA',
      micro_url: '/media/micro/202.webp',
    });

    vi.spyOn(apiClient, 'getMapClusters').mockResolvedValue({
      total_geotagged: 20,
      total_in_viewport: 20,
      clusters: [
        {
          id: 'c-kyoto',
          lat: 35.0116,
          lon: 135.7681,
          count: 12,
          is_cluster: true,
          asset_id: null,
          cover_micro_url: '/media/micro/101.webp',
          bbox: [34.9, 35.1, 135.6, 135.9],
          place_label: 'Kyoto',
        },
        {
          id: 'c-seattle',
          lat: 47.6062,
          lon: -122.3321,
          count: 8,
          is_cluster: true,
          asset_id: null,
          cover_micro_url: '/media/micro/202.webp',
          bbox: [47.5, 47.7, -122.4, -122.2],
          place_label: 'Seattle',
        },
      ],
    });
    vi.spyOn(apiClient, 'getCollections').mockResolvedValue({ items: [] });

    const getAssetsSpy = vi
      .spyOn(apiClient, 'getAssets')
      .mockResolvedValueOnce({
        items: [kyotoAsset, seattleAsset],
        next_cursor: null,
        total_count: 2,
      })
      .mockResolvedValue({
        items: [kyotoAsset],
        next_cursor: null,
        total_count: 1,
      });

    const onOpenLoupeWithAssets = vi.fn();

    render(
      <MapView
        libraries={[{ id: 1, name: 'Photos', root_path: '/photos' }]}
        offlineMode={false}
        mapOnlineTiles={false}
        onFilterByBbox={vi.fn()}
        onOpenLoupeWithAssets={onOpenLoupeWithAssets}
      />,
    );

    const filmstrip = await screen.findByTestId('map-photo-filmstrip');
    expect(within(filmstrip).getByTestId('map-filmstrip-count')).toHaveTextContent('2 photos');

    const kyotoThumb = await screen.findByTestId('map-filmstrip-item-101');
    const seattleThumb = screen.getByTestId('map-filmstrip-item-202');
    expect(kyotoThumb).toBeInTheDocument();
    expect(seattleThumb).toBeInTheDocument();

    // Hovering Kyoto filmstrip thumbnail highlights Kyoto pin on map (and not Seattle)
    fireEvent.mouseEnter(kyotoThumb);
    await waitFor(() => {
      expect(screen.getByTestId('map-cluster-c-kyoto')).toHaveAttribute(
        'data-highlighted',
        'true',
      );
      expect(screen.getByTestId('map-cluster-c-seattle')).toHaveAttribute(
        'data-highlighted',
        'false',
      );
    });

    fireEvent.mouseLeave(kyotoThumb);
    await waitFor(() => {
      expect(screen.getByTestId('map-cluster-c-kyoto')).toHaveAttribute(
        'data-highlighted',
        'false',
      );
    });

    // Clicking a filmstrip thumbnail opens Loupe with the filmstrip assets & index
    fireEvent.click(seattleThumb);
    expect(onOpenLoupeWithAssets).toHaveBeenCalledWith([kyotoAsset, seattleAsset], 1);

    // Shift-drag lasso syncs the bottom filmstrip to the selected area
    const canvas = screen.getByTestId('map-canvas');
    fireEvent.mouseDown(canvas, { button: 0, shiftKey: true, clientX: 150, clientY: 120 });
    fireEvent.mouseMove(canvas, { clientX: 380, clientY: 280 });
    fireEvent.mouseUp(canvas);

    expect(await screen.findByTestId('map-filmstrip-selection-badge')).toHaveTextContent(
      'Lasso Selection',
    );
    await waitFor(() => {
      expect(getAssetsSpy).toHaveBeenCalledTimes(2);
      expect(screen.getByTestId('map-filmstrip-count')).toHaveTextContent('1 photo');
    });

    // Collapsing and expanding the filmstrip track works cleanly
    const toggleBtn = screen.getByTestId('map-filmstrip-toggle');
    fireEvent.click(toggleBtn);
    expect(screen.queryByTestId('map-filmstrip-track')).not.toBeInTheDocument();
    fireEvent.click(toggleBtn);
    expect(screen.getByTestId('map-filmstrip-track')).toBeInTheDocument();
  });
});

describe('PeopleView Smart Combobox & Batch Merge/Assign Toolbar Overhaul', () => {
  it('collapses duplicate naming inputs into ONE smart combobox supporting filter+assign (click/Enter) and Create "<name>"', async () => {
    const evie = makePerson({ id: 1, name: 'Evie', is_favorite: true });
    const matt = makePerson({ id: 2, name: 'Matt' });
    const clusters = [makeCluster(10, 6), makeCluster(11, 4), makeCluster(12, 3)];

    vi.spyOn(apiClient, 'getPeople').mockResolvedValue({
      people: [evie, matt],
      clusters,
      latest_undo_batch_uuid: null,
      stats: {
        total_faces: 43,
        assigned_faces: 30,
        suggested_faces: 0,
        unnamed_clusters: 3,
        named_people: 2,
      },
    });

    const nameClusterSpy = vi
      .spyOn(apiClient, 'nameCluster')
      .mockResolvedValueOnce({
        person: { ...matt, face_count: 21, asset_count: 18 },
        batch_uuid: 'b-assign-matt',
      })
      .mockResolvedValueOnce({
        person: makePerson({ id: 30, name: 'Aunt Clara', face_count: 4, asset_count: 4 }),
        batch_uuid: 'b-create-clara',
      })
      .mockResolvedValueOnce({
        person: makePerson({ id: 31, name: 'Ev', face_count: 3, asset_count: 3 }),
        batch_uuid: 'b-create-ev',
      });

    render(<PeopleView onOpenLoupeWithAssets={vi.fn()} />);

    const card10 = await screen.findByTestId('cluster-card-10');
    // Strictly ONE text input per unnamed cluster card (no duplicate second picker!)
    expect(card10.querySelectorAll('input[type="text"]')).toHaveLength(1);
    expect(
      within(card10).queryByLabelText(/Assign cluster 10 to existing person/i),
    ).not.toBeInTheDocument();

    // 1. Keyboard Enter assigns highlighted existing person ("Matt")
    const combo10 = within(card10).getByLabelText('Name cluster 10');
    fireEvent.focus(combo10);
    fireEvent.change(combo10, { target: { value: 'ma' } });
    expect(within(card10).getByRole('option', { name: /Matt/i })).toBeInTheDocument();
    fireEvent.keyDown(combo10, { key: 'Enter' });

    await waitFor(() => {
      expect(nameClusterSpy).toHaveBeenCalledWith(10, {
        person_id: 2,
        sample_face_ids: [4010],
      });
      expect(screen.queryByTestId('cluster-card-10')).not.toBeInTheDocument();
    });

    // 2. Typing a brand new name and clicking "Create 'Aunt Clara'" option creates new person
    const card11 = screen.getByTestId('cluster-card-11');
    const combo11 = within(card11).getByLabelText('Name cluster 11');
    fireEvent.focus(combo11);
    fireEvent.change(combo11, { target: { value: 'Aunt Clara' } });
    const createClaraOption = within(card11).getByTestId('cluster-combobox-11-create-option');
    expect(createClaraOption).toHaveTextContent(/Create .*Aunt Clara/i);
    fireEvent.mouseDown(createClaraOption);

    await waitFor(() => {
      expect(nameClusterSpy).toHaveBeenCalledWith(11, {
        name: 'Aunt Clara',
        sample_face_ids: [4011],
      });
      expect(screen.getByTestId('person-card-30')).toHaveTextContent('Aunt Clara');
    });

    // 3. Typing a prefix of existing person ("Ev"), pressing ArrowDown to "Create 'Ev'", then Enter creates new person
    const card12 = screen.getByTestId('cluster-card-12');
    const combo12 = within(card12).getByLabelText('Name cluster 12');
    fireEvent.focus(combo12);
    fireEvent.change(combo12, { target: { value: 'Ev' } });
    fireEvent.keyDown(combo12, { key: 'ArrowDown' });
    fireEvent.keyDown(combo12, { key: 'Enter' });

    await waitFor(() => {
      expect(nameClusterSpy).toHaveBeenCalledWith(12, {
        name: 'Ev',
        sample_face_ids: [4012],
      });
      expect(screen.getByTestId('person-card-31')).toHaveTextContent('Ev');
    });
  });

  it('batch-assigns multiple selected unnamed clusters to an existing person via "Merge / Assign Selected Groups"', async () => {
    const evie = makePerson({ id: 1, name: 'Evie', face_count: 10, asset_count: 10 });
    const clusters = [makeCluster(21, 4), makeCluster(22, 6), makeCluster(23, 5)];

    vi.spyOn(apiClient, 'getPeople').mockResolvedValue({
      people: [evie],
      clusters,
      latest_undo_batch_uuid: null,
      stats: {
        total_faces: 25,
        assigned_faces: 10,
        suggested_faces: 0,
        unnamed_clusters: 3,
        named_people: 1,
      },
    });

    const nameClusterSpy = vi
      .spyOn(apiClient, 'nameCluster')
      .mockResolvedValueOnce({
        person: { ...evie, face_count: 14, asset_count: 14 },
        batch_uuid: 'batch-1',
      })
      .mockResolvedValueOnce({
        person: { ...evie, face_count: 20, asset_count: 19 },
        batch_uuid: 'batch-2',
      });

    render(<PeopleView onOpenLoupeWithAssets={vi.fn()} />);

    fireEvent.click(await screen.findByTestId('select-cluster-checkbox-21'));
    fireEvent.click(screen.getByTestId('select-cluster-checkbox-22'));

    const batchBar = screen.getByTestId('batch-clusters-bar');
    expect(batchBar).toHaveTextContent('2 selected');
    expect(screen.getByTestId('batch-merge-assign-submit-btn')).toHaveTextContent(
      'Merge / Assign Selected Groups',
    );

    const batchCombo = screen.getByTestId('batch-clusters-combobox');
    fireEvent.focus(batchCombo);
    fireEvent.change(batchCombo, { target: { value: 'Evie' } });
    fireEvent.click(screen.getByTestId('batch-merge-assign-submit-btn'));

    // 0ms optimistic removal of 21 & 22 while 23 remains
    expect(screen.queryByTestId('cluster-card-21')).not.toBeInTheDocument();
    expect(screen.queryByTestId('cluster-card-22')).not.toBeInTheDocument();
    expect(screen.getByTestId('cluster-card-23')).toBeInTheDocument();

    await waitFor(() => {
      expect(nameClusterSpy).toHaveBeenNthCalledWith(1, 21, {
        person_id: 1,
        sample_face_ids: [4021],
      });
      expect(nameClusterSpy).toHaveBeenNthCalledWith(2, 22, {
        person_id: 1,
        sample_face_ids: [4022],
      });
      expect(screen.getByTestId('person-card-1')).toHaveTextContent('19 photos');
      expect(screen.getByTestId('people-toast')).toHaveTextContent(
        /Assigned 2 face groups to "Evie"/i,
      );
    });
  });

  it('batch-merges all selected unnamed clusters into a brand-new named person in one batch action and rolls back on error', async () => {
    const clusters = [makeCluster(31, 6), makeCluster(32, 4), makeCluster(33, 2)];

    vi.spyOn(apiClient, 'getPeople').mockResolvedValue({
      people: [],
      clusters,
      latest_undo_batch_uuid: null,
      stats: {
        total_faces: 12,
        assigned_faces: 0,
        suggested_faces: 0,
        unnamed_clusters: 3,
        named_people: 0,
      },
    });

    const uncleBob = makePerson({
      id: 99,
      name: 'Uncle Robert',
      face_count: 12,
      asset_count: 11,
    });

    const nameClusterSpy = vi
      .spyOn(apiClient, 'nameCluster')
      // First attempt fails -> tests rollback
      .mockRejectedValueOnce(new Error('500 Database Busy'))
      // Second attempt creates Uncle Robert from #31, then merges #32 and #33 into person_id 99
      .mockResolvedValueOnce({
        person: { ...uncleBob, face_count: 4, asset_count: 4 },
        batch_uuid: 'b-bob-1',
      })
      .mockResolvedValueOnce({
        person: { ...uncleBob, face_count: 7, asset_count: 7 },
        batch_uuid: 'b-bob-2',
      })
      .mockResolvedValueOnce({
        person: uncleBob,
        batch_uuid: 'b-bob-3',
      });

    render(<PeopleView onOpenLoupeWithAssets={vi.fn()} />);

    // Select #31 then click Select All (3)
    fireEvent.click(await screen.findByTestId('select-cluster-checkbox-31'));
    fireEvent.click(screen.getByTestId('select-visible-clusters-btn'));
    expect(screen.getByTestId('batch-clusters-bar')).toHaveTextContent('3 selected');

    // Attempt 1: fails -> rolls back all 3 clusters cleanly
    fireEvent.change(screen.getByTestId('batch-clusters-combobox'), {
      target: { value: 'Uncle Robert' },
    });
    fireEvent.click(screen.getByTestId('batch-merge-assign-submit-btn'));

    expect(await screen.findByTestId('cluster-card-31')).toBeInTheDocument();
    expect(screen.getByTestId('cluster-card-32')).toBeInTheDocument();
    expect(screen.getByTestId('cluster-card-33')).toBeInTheDocument();
    expect(screen.getByTestId('people-toast')).toHaveTextContent(
      /Failed to name "Uncle Robert"/i,
    );

    // Attempt 2: select all 3 and submit -> creates Uncle Robert & merges all 3 clusters into id 99
    fireEvent.click(screen.getByTestId('select-cluster-checkbox-31'));
    fireEvent.click(screen.getByTestId('select-visible-clusters-btn'));
    fireEvent.change(screen.getByTestId('batch-clusters-combobox'), {
      target: { value: 'Uncle Robert' },
    });
    fireEvent.click(screen.getByTestId('batch-merge-assign-submit-btn'));

    await waitFor(() => {
      expect(nameClusterSpy).toHaveBeenCalledWith(31, {
        name: 'Uncle Robert',
        sample_face_ids: [4031],
      });
      expect(nameClusterSpy).toHaveBeenCalledWith(32, {
        person_id: 99,
        sample_face_ids: [4032],
      });
      expect(nameClusterSpy).toHaveBeenCalledWith(33, {
        person_id: 99,
        sample_face_ids: [4033],
      });
      expect(screen.getByTestId('person-card-99')).toHaveTextContent('Uncle Robert');
      expect(screen.getByTestId('person-card-99')).toHaveTextContent('11 photos');
      expect(screen.queryByTestId('cluster-card-31')).not.toBeInTheDocument();
      expect(screen.queryByTestId('cluster-card-32')).not.toBeInTheDocument();
      expect(screen.queryByTestId('cluster-card-33')).not.toBeInTheDocument();
      expect(screen.getByTestId('people-toast')).toHaveTextContent(
        /Merged 3 face groups into "Uncle Robert"/i,
      );
    });
  });
});
