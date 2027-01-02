import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  BookmarkPlus,
  Calendar,
  Camera,
  Check,
  ChevronDown,
  ChevronUp,
  Clock,
  Cloud,
  Compass,
  Crosshair,
  Eye,
  EyeOff,
  FolderOpen,
  Globe,
  HardDrive,
  Images,
  Layers,
  Loader2,
  MapPin,
  Minus,
  Plus,
  RotateCcw,
  Route,
  Search,
  SlidersHorizontal,
  Sparkles,
  SquareDashedMousePointer,
  WifiOff,
  X,
  ZoomIn,
} from 'lucide-react';
import { apiClient } from '../api/client';
import {
  estimateCloudGeo,
  type GeoRecommendation,
  type GeoSearchItem,
  type GeoTagResponse,
  getUntaggedGroups,
  ignoreUntaggedAssets,
  type RawExifMode,
  runCloudGeo,
  searchGeo,
  tagAssetsGeo,
  unignoreUntaggedAssets,
  type UntaggedGroup,
  type UntaggedGroupsResponse,
} from '../api/geo';
import type {
  AssetSummary,
  CollectionOut,
  Library,
  MapClusterOut,
  MapClustersResponse,
} from '../api/types';
import { EditDateModal } from '../components/EditDateModal';
import { GeoTagModal } from '../components/GeoTagModal';
import {
  LeafletMapCanvas,
  type LeafletMapCanvasHandle,
  type MapBoundsChange,
  type MapCandidatePin,
  type MapLayerStyle,
  type MapRoutePoint,
  projectViewportPointMercator,
} from '../components/LeafletMapCanvas';

export interface MapFocusTarget {
  lat: number;
  lon: number;
  assetId?: number;
}

export interface MapViewProps {
  libraries: Library[];
  offlineMode: boolean;
  mapOnlineTiles: boolean;
  onEnableOnlineTiles?: () => void;
  onFilterByBbox: (bbox: string) => void;
  onOpenLoupeWithAssets: (assets: AssetSummary[], index: number) => void;
  onSavedSmartCollection?: () => void;
  onAssetsGeoTagged?: (result: GeoTagResponse) => void;
  initialFocus?: MapFocusTarget | null;
  onConsumedInitialFocus?: () => void;
}

interface GeoBbox {
  min_lat: number;
  max_lat: number;
  min_lon: number;
  max_lon: number;
}

const MIN_ZOOM = 2;
const MAX_ZOOM = 18;
const MAX_MERCATOR_LAT = 85;

function clamp(val: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, val));
}

export function formatBboxQuery(bbox: GeoBbox): string {
  return [
    bbox.min_lat.toFixed(4),
    bbox.max_lat.toFixed(4),
    bbox.min_lon.toFixed(4),
    bbox.max_lon.toFixed(4),
  ].join(',');
}

/**
 * Project screen-space lasso polygon vertices `[x, y]` into a geographic bounding box
 * via Leaflet's real Web Mercator `map.containerPointToLatLng(...)`, falling back to
 * analytical Web Mercator projection ONLY when no live Leaflet map instance exists.
 */
export function projectScreenPolygonToBbox(
  screenPoints: Array<[number, number]>,
  handle: LeafletMapCanvasHandle | null,
  fallbackRect: { width: number; height: number } | null,
  fallbackBounds: GeoBbox,
): GeoBbox | null {
  if (screenPoints.length < 2) return null;

  // Primary path: project through live Leaflet map's containerPointToLatLng
  if (handle) {
    const projected = handle.projectScreenPolygon(screenPoints);
    if (projected.length >= 2) {
      let minLat = Infinity;
      let maxLat = -Infinity;
      let minLon = Infinity;
      let maxLon = -Infinity;
      for (const [lat, lon] of projected) {
        if (lat < minLat) minLat = lat;
        if (lat > maxLat) maxLat = lat;
        if (lon < minLon) minLon = lon;
        if (lon > maxLon) maxLon = lon;
      }
      if (
        Number.isFinite(minLat) &&
        Number.isFinite(maxLat) &&
        Number.isFinite(minLon) &&
        Number.isFinite(maxLon) &&
        maxLat - minLat > 1e-6 &&
        maxLon - minLon > 1e-6
      ) {
        return {
          min_lat: clamp(minLat, -MAX_MERCATOR_LAT, MAX_MERCATOR_LAT),
          max_lat: clamp(maxLat, -MAX_MERCATOR_LAT, MAX_MERCATOR_LAT),
          min_lon: clamp(minLon, -180, 180),
          max_lon: clamp(maxLon, -180, 180),
        };
      }
    }
  }

  // Fallback path (non-Leaflet / jsdom mock mode): exact Web Mercator inverse projection
  const w = fallbackRect && fallbackRect.width > 10 ? fallbackRect.width : 1000;
  const h = fallbackRect && fallbackRect.height > 10 ? fallbackRect.height : 600;
  let minLat = Infinity;
  let maxLat = -Infinity;
  let minLon = Infinity;
  let maxLon = -Infinity;
  for (const [px, py] of screenPoints) {
    const pt = projectViewportPointMercator(px, py, w, h, fallbackBounds);
    if (pt.lat < minLat) minLat = pt.lat;
    if (pt.lat > maxLat) maxLat = pt.lat;
    if (pt.lon < minLon) minLon = pt.lon;
    if (pt.lon > maxLon) maxLon = pt.lon;
  }
  return {
    min_lat: clamp(minLat, -MAX_MERCATOR_LAT, MAX_MERCATOR_LAT),
    max_lat: clamp(maxLat, -MAX_MERCATOR_LAT, MAX_MERCATOR_LAT),
    min_lon: clamp(minLon, -180, 180),
    max_lon: clamp(maxLon, -180, 180),
  };
}

function findMatchingClusterIdForAsset(
  asset: AssetSummary,
  clusters: MapClusterOut[],
  activeClusterId: string | null,
): string | null {
  if (clusters.length === 0) return activeClusterId;

  // 1. Optional coordinates directly attached to asset summary
  const maybeGeo = asset as AssetSummary & {
    gps_lat?: number | null;
    gps_lon?: number | null;
    lat?: number | null;
    lon?: number | null;
  };
  const assetLat = maybeGeo.gps_lat ?? maybeGeo.lat ?? null;
  const assetLon = maybeGeo.gps_lon ?? maybeGeo.lon ?? null;
  if (
    typeof assetLat === 'number' &&
    typeof assetLon === 'number' &&
    Number.isFinite(assetLat) &&
    Number.isFinite(assetLon)
  ) {
    const inside = clusters.find(
      (c) =>
        Array.isArray(c.bbox) &&
        c.bbox.length === 4 &&
        assetLat >= c.bbox[0] &&
        assetLat <= c.bbox[1] &&
        assetLon >= c.bbox[2] &&
        assetLon <= c.bbox[3],
    );
    if (inside) return inside.id;

    let nearest: MapClusterOut | null = null;
    let bestDist = Infinity;
    for (const c of clusters) {
      const d = Math.hypot(c.lat - assetLat, c.lon - assetLon);
      if (d < bestDist) {
        bestDist = d;
        nearest = c;
      }
    }
    if (nearest) return nearest.id;
  }

  // 2. Exact single-asset cluster match
  const byAssetId = clusters.find((c) => c.asset_id === asset.id);
  if (byAssetId) return byAssetId.id;

  // 3. Exact cover thumbnail match
  if (asset.micro_url) {
    const byCover = clusters.find((c) => c.cover_micro_url === asset.micro_url);
    if (byCover) return byCover.id;
  }

  // 4. Place label / location_short match
  const loc = asset.location_short?.trim().toLowerCase();
  if (loc) {
    const byPlace = clusters.find((c) => {
      const lbl = c.place_label?.trim().toLowerCase();
      return Boolean(lbl && (loc.includes(lbl) || lbl.includes(loc)));
    });
    if (byPlace) return byPlace.id;
  }

  // 5. Active cluster fallback or sole cluster in viewport
  if (activeClusterId) return activeClusterId;
  if (clusters.length === 1) return clusters[0]!.id;
  return null;
}

function formatSignalChip(sig: string): string {
  switch (sig) {
    case 'temporal_sync':
      return 'Phone Sync';
    case 'visual_similarity':
      return 'Visual Match';
    case 'folder_sibling':
      return 'Folder Match';
    case 'clue_match':
      return 'Scene Clue';
    case 'cloud_ai':
      return 'Cloud AI';
    default:
      return sig;
  }
}

export function MapView({
  libraries,
  offlineMode,
  mapOnlineTiles,
  onEnableOnlineTiles,
  onFilterByBbox,
  onOpenLoupeWithAssets,
  onSavedSmartCollection,
  onAssetsGeoTagged,
  initialFocus = null,
  onConsumedInitialFocus,
}: MapViewProps) {
  const mapHostRef = useRef<HTMLDivElement | null>(null);
  const exploreMapHandleRef = useRef<LeafletMapCanvasHandle | null>(null);

  // Mode: Explore Map vs Needs GPS Studio
  const [mode, setMode] = useState<'explore' | 'needs_gps'>('explore');

  // Shared layer style (auto-uses Dark when online tiles enabled, Offline when disabled)
  const showOnlineTiles = mapOnlineTiles && !offlineMode;
  const [layerStyle, setLayerStyle] = useState<MapLayerStyle>('dark');

  // Camera state for Explore Map
  const [centerLat, setCenterLat] = useState<number>(() =>
    initialFocus ? clamp(initialFocus.lat, -MAX_MERCATOR_LAT, MAX_MERCATOR_LAT) : 25,
  );
  const [centerLon, setCenterLon] = useState<number>(() =>
    initialFocus ? clamp(initialFocus.lon, -180, 180) : -35,
  );
  const [zoom, setZoom] = useState<number>(() => (initialFocus ? 11 : 2));
  const [flyToSeq, setFlyToSeq] = useState<number>(0);
  const [focusedPin, setFocusedPin] = useState<MapFocusTarget | null>(initialFocus);
  const consumedFocusRef = useRef<MapFocusTarget | null>(null);

  const [visibleBounds, setVisibleBounds] = useState<GeoBbox>({
    min_lat: -80,
    max_lat: 80,
    min_lon: -180,
    max_lon: 180,
  });

  useEffect(() => {
    if (!initialFocus || consumedFocusRef.current === initialFocus) return;
    consumedFocusRef.current = initialFocus;
    setMode('explore');
    setCenterLat(clamp(initialFocus.lat, -MAX_MERCATOR_LAT, MAX_MERCATOR_LAT));
    setCenterLon(clamp(initialFocus.lon, -180, 180));
    setZoom(11);
    setFlyToSeq((s) => s + 1);
    setFocusedPin(initialFocus);
    onConsumedInitialFocus?.();
  }, [initialFocus, onConsumedInitialFocus]);

  // Explore Map filters
  const [libraryId, setLibraryId] = useState<number | null>(null);
  const [yearMin, setYearMin] = useState<number | null>(null);
  const [yearMax, setYearMax] = useState<number | null>(null);

  // Explore Map place search
  const [placeQuery, setPlaceQuery] = useState('');
  const [placeSearching, setPlaceSearching] = useState(false);
  const [placeResults, setPlaceResults] = useState<GeoSearchItem[]>([]);
  const [placeMenuOpen, setPlaceMenuOpen] = useState(false);
  const searchTimerRef = useRef<number | null>(null);

  // Trip Route Overlay
  const [trips, setTrips] = useState<CollectionOut[]>([]);
  const [selectedTripId, setSelectedTripId] = useState<number | null>(null);
  const [routePoints, setRoutePoints] = useState<MapRoutePoint[]>([]);

  // Cluster data & Synchronized Bottom Photo Filmstrip
  const [clusterData, setClusterData] = useState<MapClustersResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const [clusterRefreshSeq, setClusterRefreshSeq] = useState<number>(0);
  const [activeClusterScope, setActiveClusterScope] = useState<{
    id: string;
    label: string;
    bbox: string;
  } | null>(null);
  const [filmstripOpen, setFilmstripOpen] = useState<boolean>(true);
  const [filmstripAssets, setFilmstripAssets] = useState<AssetSummary[]>([]);
  const [filmstripTotalCount, setFilmstripTotalCount] = useState<number>(0);
  const [filmstripLoading, setFilmstripLoading] = useState<boolean>(false);
  const [hoveredFilmstripAssetId, setHoveredFilmstripAssetId] = useState<number | null>(null);
  const [hoveredMapClusterId, setHoveredMapClusterId] = useState<string | null>(null);

  // Lasso state (Shift+Drag or button)
  const [lassoMode, setLassoMode] = useState<boolean>(false);
  const [lassoDrag, setLassoDrag] = useState<{
    startX: number;
    startY: number;
    curX: number;
    curY: number;
  } | null>(null);
  const [selectedBbox, setSelectedBbox] = useState<GeoBbox | null>(null);

  // Save area as Smart Collection inline form
  const [savingSmart, setSavingSmart] = useState<boolean>(false);
  const [smartName, setSmartName] = useState<string>('');
  const [smartNotice, setSmartNotice] = useState<string | null>(null);

  // ---------------------------------------------------------------------------
  // Needs GPS Studio state
  // ---------------------------------------------------------------------------
  const [untaggedData, setUntaggedData] = useState<UntaggedGroupsResponse | null>(null);
  const [loadingUntagged, setLoadingUntagged] = useState(false);
  const [untaggedCamera, setUntaggedCamera] = useState<string>('');
  const [untaggedYear, setUntaggedYear] = useState<number | null>(null);
  const [untaggedFolder, setUntaggedFolder] = useState<string>('');
  const [showIgnored, setShowIgnored] = useState<boolean>(false);
  const [clockOffsetMinutes, setClockOffsetMinutes] = useState<number>(0);
  const [studioWriteExif, setStudioWriteExif] = useState<boolean>(true);
  const [studioRawMode, setStudioRawMode] = useState<RawExifMode>('sidecar_xmp');
  const [focusedGroupKey, setFocusedGroupKey] = useState<string | null>(null);
  const [studioPin, setStudioPin] = useState<{
    lat: number;
    lon: number;
    label?: string;
  } | null>(null);
  const [studioMapCenter, setStudioMapCenter] = useState<{
    lat: number;
    lon: number;
    zoom: number;
  }>({ lat: 40.44, lon: -79.99, zoom: 5 });
  const [studioFlySeq, setStudioFlySeq] = useState(0);
  const [applyingGroupKey, setApplyingGroupKey] = useState<string | null>(null);
  const [cloudGroupState, setCloudGroupState] = useState<{
    groupKey: string;
    stage: 'estimating' | 'confirm' | 'running';
    estUsd?: number;
    modelId?: string;
    privacyNote?: string;
  } | null>(null);
  const [studioToast, setStudioToast] = useState<string | null>(null);
  const [mobileFiltersOpen, setMobileFiltersOpen] = useState(false);
  const [mobileStudioMapOpen, setMobileStudioMapOpen] = useState(false);

  // GeoTagModal for fine-grained tagging of any untagged group
  const [modalGroup, setModalGroup] = useState<{
    groupKey?: string;
    assets: AssetSummary[];
    initialLat?: number | null;
    initialLon?: number | null;
    initialPlaceName?: string | null;
    recommendations?: GeoRecommendation[];
  } | null>(null);
  const [dateModalAssets, setDateModalAssets] = useState<AssetSummary[] | null>(null);

  // Load trips list for route overlay selector
  useEffect(() => {
    if (typeof apiClient.getCollections !== 'function') return;
    let cancelled = false;
    apiClient
      .getCollections('trip')
      .then((res) => {
        if (!cancelled) setTrips(res.items ?? []);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, []);

  // Load selected trip route points
  useEffect(() => {
    if (selectedTripId === null) {
      setRoutePoints([]);
      return;
    }
    let cancelled = false;
    apiClient
      .getTripRoute(selectedTripId)
      .then((res) => {
        if (cancelled) return;
        const pts: MapRoutePoint[] = (res.points ?? []).map((p) => ({
          lat: p.lat,
          lon: p.lon,
          label: p.place_label ?? undefined,
        }));
        setRoutePoints(pts);
        if (pts.length > 0) {
          const avgLat = pts.reduce((s, p) => s + p.lat, 0) / pts.length;
          const avgLon = pts.reduce((s, p) => s + p.lon, 0) / pts.length;
          setCenterLat(avgLat);
          setCenterLon(avgLon);
          setZoom(pts.length > 1 ? 8 : 11);
          setFlyToSeq((s) => s + 1);
        }
      })
      .catch(() => setRoutePoints([]));
    return () => {
      cancelled = true;
    };
  }, [selectedTripId]);

  // Debounced place search in Explore Map header
  useEffect(() => {
    const q = placeQuery.trim();
    if (q.length < 2) {
      setPlaceResults([]);
      setPlaceSearching(false);
      return;
    }
    if (searchTimerRef.current) window.clearTimeout(searchTimerRef.current);
    setPlaceSearching(true);
    searchTimerRef.current = window.setTimeout(() => {
      searchGeo(q, { limit: 7, online: !offlineMode, lat: centerLat, lon: centerLon })
        .then((res) => {
          setPlaceResults(res.items);
          setPlaceMenuOpen(true);
        })
        .catch(() => setPlaceResults([]))
        .finally(() => setPlaceSearching(false));
    }, 260);
    return () => {
      if (searchTimerRef.current) window.clearTimeout(searchTimerRef.current);
    };
  }, [placeQuery, offlineMode, centerLat, centerLon]);

  // Fetch map clusters when viewport / zoom / filters change
  const roundedZoom = Math.max(1, Math.min(18, Math.round(zoom)));
  const boundsKey = `${visibleBounds.min_lat.toFixed(2)},${visibleBounds.max_lat.toFixed(2)},${visibleBounds.min_lon.toFixed(2)},${visibleBounds.max_lon.toFixed(2)},${roundedZoom}`;

  useEffect(() => {
    if (mode !== 'explore') return;
    let cancelled = false;
    setLoading(true);
    setError(null);

    apiClient
      .getMapClusters({
        min_lat: Number(visibleBounds.min_lat.toFixed(4)),
        max_lat: Number(visibleBounds.max_lat.toFixed(4)),
        min_lon: Number(visibleBounds.min_lon.toFixed(4)),
        max_lon: Number(visibleBounds.max_lon.toFixed(4)),
        zoom: roundedZoom,
        library_id: libraryId,
        year_min: yearMin,
        year_max: yearMax,
      })
      .then((res) => {
        if (!cancelled) setClusterData(res);
      })
      .catch((err) => {
        if (!cancelled) {
          setClusterData(null);
          setError(`Could not load map pins: ${String(err)}`);
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [mode, boundsKey, libraryId, yearMin, yearMax, clusterRefreshSeq]);

  // Fetch untagged groups when in Needs GPS studio (also lightweight count fetch on mount)
  const loadUntaggedGroups = useCallback(
    async (offset = 0, append = false) => {
      setLoadingUntagged(true);
      try {
        const res = await getUntaggedGroups({
          library_id: libraryId,
          camera: untaggedCamera || null,
          year: untaggedYear,
          folder_query: untaggedFolder.trim() || null,
          show_ignored: showIgnored,
          window_hours: 6,
          clock_offset_minutes: clockOffsetMinutes,
          limit: 18,
          offset,
        });
        setUntaggedData((prev) =>
          append && prev
            ? {
                ...res,
                groups: [...prev.groups, ...res.groups],
              }
            : res,
        );
        if (!append && res.groups.length > 0) {
          const first = res.groups[0]!;
          setFocusedGroupKey(first.group_key);
          if (first.top_recommendation) {
            setStudioPin({
              lat: first.top_recommendation.lat,
              lon: first.top_recommendation.lon,
              label: first.top_recommendation.place_name || first.top_recommendation.display_path,
            });
            setStudioMapCenter({
              lat: first.top_recommendation.lat,
              lon: first.top_recommendation.lon,
              zoom: 13,
            });
            setStudioFlySeq((s) => s + 1);
          }
        }
      } catch {
        // ignore if geo endpoint unavailable in minimal test mocks
      } finally {
        setLoadingUntagged(false);
      }
    },
    [libraryId, untaggedCamera, untaggedYear, untaggedFolder, showIgnored, clockOffsetMinutes],
  );

  useEffect(() => {
    if (mode !== 'needs_gps') return;
    void loadUntaggedGroups(0, false);
  }, [mode, loadUntaggedGroups]);

  const handleBoundsChange = useCallback((b: MapBoundsChange) => {
    // Guard against degenerate zero-area bounds emitted in un-laid-out jsdom containers
    if (b.max_lat - b.min_lat > 1e-6 && b.max_lon - b.min_lon > 1e-6) {
      setVisibleBounds({
        min_lat: b.min_lat,
        max_lat: b.max_lat,
        min_lon: b.min_lon,
        max_lon: b.max_lon,
      });
    }
    setCenterLat(b.centerLat);
    setCenterLon(b.centerLon);
    setZoom(b.zoom);
  }, []);

  // Active scope driving the synchronized bottom Photo Filmstrip
  const filmstripScope = useMemo<{
    kind: 'cluster' | 'lasso' | 'viewport';
    label: string;
    bbox: string;
  }>(() => {
    if (activeClusterScope) {
      return {
        kind: 'cluster',
        label: activeClusterScope.label,
        bbox: activeClusterScope.bbox,
      };
    }
    if (selectedBbox) {
      return {
        kind: 'lasso',
        label: 'Selected Map Area',
        bbox: formatBboxQuery(selectedBbox),
      };
    }
    return {
      kind: 'viewport',
      label: 'Photos in Map View',
      bbox: formatBboxQuery(visibleBounds),
    };
  }, [activeClusterScope, selectedBbox, visibleBounds]);

  // Synchronize bottom Photo Filmstrip with current cluster / lasso / viewport
  useEffect(() => {
    if (mode !== 'explore') return;
    if (typeof apiClient.getAssets !== 'function') return;
    let cancelled = false;
    setFilmstripLoading(true);
    apiClient
      .getAssets({
        bbox: filmstripScope.bbox,
        library_id: libraryId,
        limit: 60,
      })
      .then((res) => {
        if (cancelled) return;
        const items = Array.isArray(res?.items) ? res.items : [];
        setFilmstripAssets(items);
        setFilmstripTotalCount(
          typeof res?.total_count === 'number' ? res.total_count : items.length,
        );
      })
      .catch(() => {
        if (cancelled) return;
        setFilmstripAssets([]);
        setFilmstripTotalCount(0);
      })
      .finally(() => {
        if (!cancelled) setFilmstripLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [mode, filmstripScope.bbox, libraryId, clusterRefreshSeq]);

  // Resolve hovered filmstrip photo -> highlighted cluster pin on Leaflet map
  const highlightedClusterId = useMemo<string | null>(() => {
    const clusters = clusterData?.clusters ?? [];
    if (hoveredFilmstripAssetId !== null) {
      const hoveredAsset = filmstripAssets.find((a) => a.id === hoveredFilmstripAssetId);
      if (hoveredAsset) {
        return findMatchingClusterIdForAsset(
          hoveredAsset,
          clusters,
          activeClusterScope?.id ?? null,
        );
      }
    }
    return activeClusterScope?.id ?? null;
  }, [hoveredFilmstripAssetId, filmstripAssets, clusterData?.clusters, activeClusterScope]);

  const handleClusterClick = useCallback(
    async (cluster: MapClusterOut) => {
      if (cluster.count === 1 && cluster.asset_id) {
        try {
          const detail = await apiClient.getAsset(cluster.asset_id);
          onOpenLoupeWithAssets([detail], 0);
        } catch {
          // fallback: zoom in
        }
        return;
      }

      if (zoom < 12) {
        const nextZ = Math.min(MAX_ZOOM, Math.max(zoom + 3, 6));
        setCenterLat(cluster.lat);
        setCenterLon(cluster.lon);
        setZoom(nextZ);
        setFlyToSeq((s) => s + 1);
        return;
      }

      // High-zoom cluster click -> synchronize bottom photo filmstrip to this cluster
      const delta = Math.max(0.015, 0.4 / Math.pow(2, Math.max(0, zoom - 8)));
      const hasBbox = Array.isArray(cluster.bbox) && cluster.bbox.length === 4;
      const bboxStr = formatBboxQuery({
        min_lat: hasBbox ? Math.min(cluster.bbox[0], cluster.lat - delta) : cluster.lat - delta,
        max_lat: hasBbox ? Math.max(cluster.bbox[1], cluster.lat + delta) : cluster.lat + delta,
        min_lon: hasBbox ? Math.min(cluster.bbox[2], cluster.lon - delta) : cluster.lon - delta,
        max_lon: hasBbox ? Math.max(cluster.bbox[3], cluster.lon + delta) : cluster.lon + delta,
      });
      setActiveClusterScope({
        id: cluster.id,
        label: cluster.place_label || `${cluster.count} photos`,
        bbox: bboxStr,
      });
      setFilmstripOpen(true);
    },
    [zoom, onOpenLoupeWithAssets],
  );

  const getLocalMapPoint = useCallback((clientX: number, clientY: number): { x: number; y: number } => {
    const mapRect = exploreMapHandleRef.current?.getContainerRect();
    const hostRect = mapHostRef.current?.getBoundingClientRect();
    const rect =
      mapRect && (mapRect.width > 0 || mapRect.height > 0)
        ? mapRect
        : hostRect;
    return {
      x: rect ? clientX - rect.left : clientX,
      y: rect ? clientY - rect.top : clientY,
    };
  }, []);

  const handleCanvasMouseDown = (e: React.MouseEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    if (!lassoMode && !e.shiftKey) return;
    const { x, y } = getLocalMapPoint(e.clientX, e.clientY);
    e.preventDefault();
    e.stopPropagation();
    setLassoDrag({ startX: x, startY: y, curX: x, curY: y });
    setSelectedBbox(null);
    setActiveClusterScope(null);
    setSmartNotice(null);
  };

  const handleCanvasMouseMove = (e: React.MouseEvent<HTMLDivElement>) => {
    if (!lassoDrag) return;
    const { x, y } = getLocalMapPoint(e.clientX, e.clientY);
    setLassoDrag((prev) => (prev ? { ...prev, curX: x, curY: y } : null));
  };

  const handleCanvasMouseUp = () => {
    if (!lassoDrag) return;
    const dx = Math.abs(lassoDrag.curX - lassoDrag.startX);
    const dy = Math.abs(lassoDrag.curY - lassoDrag.startY);
    if (dx >= 12 && dy >= 12) {
      const x1 = Math.min(lassoDrag.startX, lassoDrag.curX);
      const x2 = Math.max(lassoDrag.startX, lassoDrag.curX);
      const y1 = Math.min(lassoDrag.startY, lassoDrag.curY);
      const y2 = Math.max(lassoDrag.startY, lassoDrag.curY);
      const screenPolygon: Array<[number, number]> = [
        [x1, y1],
        [x2, y1],
        [x2, y2],
        [x1, y2],
      ];
      const hostRect = mapHostRef.current?.getBoundingClientRect() ?? null;
      const bbox = projectScreenPolygonToBbox(
        screenPolygon,
        exploreMapHandleRef.current,
        hostRect,
        visibleBounds,
      );
      if (bbox) {
        setSelectedBbox(bbox);
        setFilmstripOpen(true);
      }
    }
    setLassoDrag(null);
    setLassoMode(false);
  };

  const handleSaveSmartCollection = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedBbox || !smartName.trim()) return;
    setSavingSmart(true);
    try {
      await apiClient.createCollection({
        name: smartName.trim(),
        kind: 'smart',
        smart_query_json: {
          match: 'all',
          rules: [{ field: 'bbox', op: 'eq', value: formatBboxQuery(selectedBbox) }],
        },
      });
      setSmartNotice(`Saved smart collection "${smartName.trim()}"`);
      setSmartName('');
      onSavedSmartCollection?.();
    } catch (err) {
      setSmartNotice(`Could not save smart collection: ${String(err)}`);
    } finally {
      setSavingSmart(false);
    }
  };

  // Needs GPS Studio actions
  const focusedGroup: UntaggedGroup | null = useMemo(() => {
    if (!untaggedData?.groups.length) return null;
    return (
      untaggedData.groups.find((g) => g.group_key === focusedGroupKey) ??
      untaggedData.groups[0] ??
      null
    );
  }, [untaggedData, focusedGroupKey]);

  const handleFocusGroup = (g: UntaggedGroup) => {
    setFocusedGroupKey(g.group_key);
    if (g.top_recommendation) {
      setStudioPin({
        lat: g.top_recommendation.lat,
        lon: g.top_recommendation.lon,
        label: g.top_recommendation.place_name || g.top_recommendation.display_path,
      });
      setStudioMapCenter({
        lat: g.top_recommendation.lat,
        lon: g.top_recommendation.lon,
        zoom: 14,
      });
      setStudioFlySeq((s) => s + 1);
    } else {
      setStudioPin(null);
    }
  };

  const handleAcceptGroupRecommendation = async (
    g: UntaggedGroup,
    lat: number,
    lon: number,
    placeName?: string,
  ) => {
    if (applyingGroupKey) return;
    setApplyingGroupKey(g.group_key);
    setStudioToast(null);
    try {
      const res = await tagAssetsGeo({
        asset_ids: g.asset_ids,
        lat,
        lon,
        place_name: placeName ?? null,
        write_exif: studioWriteExif,
        raw_mode: studioRawMode,
        background: studioWriteExif,
      });
      if (res.tagged_count === 0 && res.failed_count > 0) {
        const firstErr = res.results.find((r) => r.error)?.error || 'EXIF write failed';
        setStudioToast(`Failed to tag group: ${firstErr}`);
        return;
      }
      const exifSuffix =
        (res.exif_queued_count ?? 0) > 0
          ? ` (saving ${res.exif_queued_count} EXIF in background…)`
          : res.exif_written_count > 0
            ? ` (${res.exif_written_count} EXIF written)`
            : '';
      setStudioToast(
        `Tagged ${res.tagged_count} ${res.tagged_count === 1 ? 'photo' : 'photos'} → ${res.display_path}` +
          exifSuffix +
          (res.failed_count > 0 ? ` · ${res.failed_count} failed` : ''),
      );
      setUntaggedData((prev) =>
        prev
          ? {
              ...prev,
              total_untagged_assets: Math.max(0, prev.total_untagged_assets - res.tagged_count),
              groups: prev.groups.filter((item) => item.group_key !== g.group_key),
            }
          : prev,
      );
      setClusterRefreshSeq((s) => s + 1);
      onAssetsGeoTagged?.(res);
    } catch (err) {
      setStudioToast(`Failed to tag group: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setApplyingGroupKey(null);
    }
  };

  const handleIgnoreOrRestoreGroup = async (g: UntaggedGroup, restore: boolean) => {
    setStudioToast(null);
    try {
      if (restore) {
        await unignoreUntaggedAssets(g.asset_ids);
        setStudioToast(
          `Restored ${g.photo_count} ${g.photo_count === 1 ? 'photo' : 'photos'} back to Needs GPS`,
        );
      } else {
        await ignoreUntaggedAssets(g.asset_ids);
        setStudioToast(
          `Ignored ${g.photo_count} ${g.photo_count === 1 ? 'photo' : 'photos'} (viewable anytime in Ignored)`,
        );
      }
      setUntaggedData((prev) =>
        prev
          ? {
              ...prev,
              total_untagged_assets: Math.max(0, prev.total_untagged_assets - g.photo_count),
              ignored_count: Math.max(
                0,
                (prev.ignored_count ?? 0) + (restore ? -g.photo_count : g.photo_count),
              ),
              groups: prev.groups.filter((item) => item.group_key !== g.group_key),
            }
          : prev,
      );
    } catch (err) {
      setStudioToast(`Action failed: ${err instanceof Error ? err.message : String(err)}`);
    }
  };

  const handleAskCloudForGroup = async (g: UntaggedGroup) => {
    setCloudGroupState({ groupKey: g.group_key, stage: 'estimating' });
    try {
      const est = await estimateCloudGeo(g.asset_ids.slice(0, 3));
      setCloudGroupState({
        groupKey: g.group_key,
        stage: 'confirm',
        estUsd: est.estimated_cost_usd,
        modelId: est.model_id,
        privacyNote: est.privacy_note,
      });
    } catch (err) {
      setCloudGroupState(null);
      setStudioToast(`Cloud estimate failed: ${err instanceof Error ? err.message : String(err)}`);
    }
  };

  const handleConfirmCloudForGroup = async (g: UntaggedGroup) => {
    setCloudGroupState({ groupKey: g.group_key, stage: 'running' });
    try {
      const res = await runCloudGeo(g.asset_ids.slice(0, 3), true);
      setCloudGroupState(null);
      if (res.recommendation) {
        const rec = res.recommendation;
        setUntaggedData((prev) =>
          prev
            ? {
                ...prev,
                groups: prev.groups.map((item) =>
                  item.group_key === g.group_key
                    ? {
                        ...item,
                        top_recommendation: rec,
                        recommendations: [
                          rec,
                          ...item.recommendations.filter((r) => !r.signals.includes('cloud_ai')),
                        ],
                      }
                    : item,
                ),
              }
            : prev,
        );
        setFocusedGroupKey(g.group_key);
        setStudioPin({ lat: rec.lat, lon: rec.lon, label: rec.place_name || rec.display_path });
        setStudioMapCenter({ lat: rec.lat, lon: rec.lon, zoom: 14 });
        setStudioFlySeq((s) => s + 1);
        setStudioToast(`Cloud AI found: ${rec.display_path} (${Math.round(rec.confidence * 100)}%)`);
      } else {
        setStudioToast(`Cloud AI could not locate this group: ${res.reasoning}`);
      }
    } catch (err) {
      setCloudGroupState(null);
      setStudioToast(`Cloud AI error: ${err instanceof Error ? err.message : String(err)}`);
    }
  };

  const buildGroupAssetSummaries = (g: UntaggedGroup): AssetSummary[] =>
    g.asset_ids.map((id, idx) => {
      const prev = g.previews[idx];
      return {
        id,
        library_id: g.library_id,
        rel_path: g.dir_path
          ? `${g.dir_path}/${prev?.filename ?? `photo_${id}.jpg`}`
          : (prev?.filename ?? `photo_${id}.jpg`),
        filename: prev?.filename ?? `photo_${id}.jpg`,
        media_type: 'photo',
        width: null,
        height: null,
        aspect_ratio: 1.5,
        captured_at: prev?.captured_at ?? g.first_captured_at,
        rating: 0,
        flag: 'none',
        has_live_photo: false,
        has_raw_pair: false,
        location_short: null,
        scene_summary: null,
        blurhash_or_color: null,
        micro_url: prev?.micro_url ?? `/media/proxy/${id}/micro_320`,
        grid_url: prev?.grid_url ?? `/media/proxy/${id}/grid_640`,
      };
    });

  const openGroupInLoupe = (g: UntaggedGroup, startIndex = 0) => {
    const list = buildGroupAssetSummaries(g);
    if (list.length === 0) return;
    onOpenLoupeWithAssets(list, Math.min(startIndex, list.length - 1));
  };

  const openEvidenceInLoupe = async (assetId: number) => {
    try {
      const detail = await apiClient.getAsset(assetId);
      onOpenLoupeWithAssets([detail], 0);
    } catch {
      // ignore if asset cannot be fetched
    }
  };

  const openGroupInGeoTagModal = (g: UntaggedGroup) => {
    setModalGroup({
      groupKey: g.group_key,
      assets: buildGroupAssetSummaries(g),
      initialLat: g.top_recommendation?.lat ?? studioPin?.lat ?? null,
      initialLon: g.top_recommendation?.lon ?? studioPin?.lon ?? null,
      initialPlaceName: g.top_recommendation?.place_name ?? studioPin?.label ?? null,
      recommendations: g.recommendations,
    });
  };

  const studioCandidatePins: MapCandidatePin[] = useMemo(() => {
    if (!focusedGroup) return [];
    return focusedGroup.recommendations.map((rec, idx) => ({
      id: `studio-rec-${idx}`,
      lat: rec.lat,
      lon: rec.lon,
      label: rec.place_name || rec.display_path,
      confidence: rec.confidence,
      active: idx === 0,
    }));
  }, [focusedGroup]);

  const activeLayerBadgeText = !showOnlineTiles
    ? '100% Offline Map'
    : layerStyle === 'dark'
      ? 'Dark Map'
      : layerStyle === 'streets'
        ? 'Streets Map'
        : layerStyle === 'satellite'
          ? 'Satellite'
          : layerStyle === 'terrain'
            ? 'Terrain'
            : '100% Offline Map';

  return (
    <div className="h-full flex flex-col bg-[var(--mm-bg)] text-[var(--mm-fg)]">
      {/* Top Map Studio Bar */}
      <header className="px-4 py-2.5 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] flex flex-wrap items-center justify-between gap-2 shrink-0">
        <div className="flex items-center gap-3 flex-wrap">
          <div className="flex items-center gap-2">
            <Globe className="w-4 h-4 text-[var(--mm-accent)]" />
            <h1 className="text-sm font-semibold">Photo Map</h1>
          </div>

          {/* Mode Switcher: Explore Map | Needs GPS */}
          <div
            className="flex items-center p-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
            role="tablist"
            aria-label="Map view mode"
          >
            <button
              type="button"
              role="tab"
              aria-selected={mode === 'explore'}
              data-testid="map-mode-explore"
              onClick={() => setMode('explore')}
              className={`inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium rounded transition-colors ${
                mode === 'explore'
                  ? 'bg-[var(--mm-accent)] text-[#0f111a]'
                  : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
              }`}
            >
              <Compass className="w-3.5 h-3.5" />
              <span>Explore Map</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={mode === 'needs_gps'}
              data-testid="map-mode-needs-gps"
              onClick={() => setMode('needs_gps')}
              className={`inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium rounded transition-colors ${
                mode === 'needs_gps'
                  ? 'bg-[var(--mm-accent)] text-[#0f111a]'
                  : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
              }`}
            >
              <Sparkles className="w-3.5 h-3.5" />
              <span>Needs GPS</span>
              {untaggedData && untaggedData.total_untagged_assets > 0 && (
                <span
                  className={`px-1.5 py-0.2 text-[10px] font-mono-tabular rounded-full ${
                    mode === 'needs_gps'
                      ? 'bg-[#0f111a]/20 text-[#0f111a]'
                      : 'bg-[var(--mm-warning)]/15 text-[var(--mm-warning)]'
                  }`}
                >
                  {untaggedData.total_untagged_assets.toLocaleString()}
                </span>
              )}
            </button>
          </div>

          {mode === 'explore' && clusterData && (
            <span className="text-xs font-mono-tabular text-[var(--mm-fg-muted)]">
              {clusterData.total_in_viewport.toLocaleString()} in view ·{' '}
              {clusterData.total_geotagged.toLocaleString()} with GPS
            </span>
          )}

          {/* Tile Mode Badge + 1-click Enable Online Maps */}
          <span
            data-testid="map-tile-mode-badge"
            className={`inline-flex items-center gap-1 px-2 py-0.5 text-[11px] font-medium border rounded-full ${
              showOnlineTiles
                ? 'border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)]'
                : 'border-[var(--mm-success)]/40 bg-[var(--mm-success)]/12 text-[var(--mm-success)]'
            }`}
          >
            {showOnlineTiles ? (
              <Layers className="w-3 h-3" />
            ) : (
              <WifiOff className="w-3 h-3" />
            )}
            <span>{activeLayerBadgeText}</span>
          </span>

          {!mapOnlineTiles && !offlineMode && onEnableOnlineTiles && (
            <button
              type="button"
              data-testid="map-enable-online-btn"
              onClick={onEnableOnlineTiles}
              className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/25 mm-radius"
            >
              <Globe className="w-3 h-3" />
              <span>Enable Online Map Layers</span>
            </button>
          )}
        </div>

        {/* Right Controls for Explore Mode */}
        {mode === 'explore' && (
          <div className="flex items-center gap-2 flex-wrap">
            {/* Place / Address / POI Search */}
            <div className="relative">
              <Search className="w-3.5 h-3.5 text-[var(--mm-fg-muted)] absolute left-2 top-1/2 -translate-y-1/2 pointer-events-none" />
              <input
                type="text"
                data-testid="map-place-search-input"
                value={placeQuery}
                onChange={(e) => setPlaceQuery(e.target.value)}
                onFocus={() => {
                  if (placeResults.length > 0) setPlaceMenuOpen(true);
                }}
                placeholder="Jump to place or address…"
                className="w-48 xl:w-60 pl-7 pr-6 py-1 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
              />
              {placeSearching && (
                <Loader2 className="w-3 h-3 animate-spin text-[var(--mm-accent)] absolute right-2 top-1/2 -translate-y-1/2" />
              )}
              {placeMenuOpen && placeResults.length > 0 && (
                <div className="absolute right-0 mt-1 w-72 max-h-64 overflow-y-auto border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-2xl mm-radius divide-y divide-[var(--mm-border)]/50 z-[500]">
                  {placeResults.map((item, idx) => (
                    <button
                      key={`${item.lat}-${item.lon}-${idx}`}
                      type="button"
                      onClick={() => {
                        setPlaceMenuOpen(false);
                        setPlaceQuery(item.short_name);
                        setCenterLat(item.lat);
                        setCenterLon(item.lon);
                        setZoom(14);
                        setFlyToSeq((s) => s + 1);
                        setFocusedPin({ lat: item.lat, lon: item.lon });
                      }}
                      className="w-full px-3 py-2 text-left hover:bg-[var(--mm-accent)]/12"
                    >
                      <div className="text-xs font-medium truncate">{item.short_name}</div>
                      {item.subtitle && (
                        <div className="text-[11px] text-[var(--mm-fg-muted)] truncate">
                          {item.subtitle}
                        </div>
                      )}
                    </button>
                  ))}
                </div>
              )}
            </div>

            {/* Trip Route Selector */}
            {trips.length > 0 && (
              <div className="inline-flex items-center gap-1">
                <Route className="w-3.5 h-3.5 text-[var(--mm-fg-muted)]" />
                <select
                  aria-label="Overlay trip route"
                  value={selectedTripId ?? ''}
                  onChange={(e) =>
                    setSelectedTripId(e.target.value ? Number(e.target.value) : null)
                  }
                  className="px-2 py-1 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius max-w-[140px]"
                >
                  <option value="">No Trip Route</option>
                  {trips.map((t) => (
                    <option key={t.id} value={t.id}>
                      {t.name}
                    </option>
                  ))}
                </select>
              </div>
            )}

            {/* Library Selector */}
            <select
              aria-label="Filter map by library"
              value={libraryId ?? ''}
              onChange={(e) => setLibraryId(e.target.value ? Number(e.target.value) : null)}
              className="px-2 py-1 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
            >
              <option value="">All Libraries</option>
              {libraries.map((lib) => (
                <option key={lib.id} value={lib.id}>
                  {lib.name}
                </option>
              ))}
            </select>

            <input
              type="number"
              aria-label="Map year from"
              placeholder="From"
              value={yearMin ?? ''}
              onChange={(e) => setYearMin(e.target.value ? Number(e.target.value) : null)}
              className="w-16 px-2 py-1 text-xs font-mono-tabular bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
            />
            <input
              type="number"
              aria-label="Map year to"
              placeholder="To"
              value={yearMax ?? ''}
              onChange={(e) => setYearMax(e.target.value ? Number(e.target.value) : null)}
              className="w-16 px-2 py-1 text-xs font-mono-tabular bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
            />

            <button
              type="button"
              onClick={() => setLassoMode((m) => !m)}
              className={`inline-flex items-center gap-1 px-2.5 py-1 text-xs border mm-radius transition-colors ${
                lassoMode
                  ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/20 text-[var(--mm-accent)]'
                  : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
              }`}
              title="Select area on map (or hold Shift + drag)"
            >
              <SquareDashedMousePointer className="w-3.5 h-3.5" />
              <span>Select Area</span>
            </button>
          </div>
        )}
      </header>

      {/* =================================================================== */}
      {/* MODE 1: EXPLORE MAP (Upgraded Leaflet Interactive Map + Filmstrip)  */}
      {/* =================================================================== */}
      {mode === 'explore' && (
        <div className="flex-1 min-h-0 flex flex-col overflow-hidden">
          <div
            ref={mapHostRef}
            data-testid="map-canvas"
            onMouseDownCapture={handleCanvasMouseDown}
            onMouseMove={handleCanvasMouseMove}
            onMouseUp={handleCanvasMouseUp}
            className={`flex-1 min-h-0 relative overflow-hidden ${lassoMode ? 'cursor-crosshair' : ''}`}
          >
            <LeafletMapCanvas
              centerLat={centerLat}
              centerLon={centerLon}
              zoom={zoom}
              layerStyle={layerStyle}
              allowOnlineTiles={showOnlineTiles}
              interactive={!lassoMode}
              clusters={clusterData?.clusters ?? []}
              onClusterClick={(cl) => void handleClusterClick(cl)}
              highlightedClusterId={highlightedClusterId}
              onClusterHover={(cl) => setHoveredMapClusterId(cl?.id ?? null)}
              mapHandleRef={exploreMapHandleRef}
              selectedPin={
                focusedPin ? { lat: focusedPin.lat, lon: focusedPin.lon } : null
              }
              routePoints={routePoints}
              onBoundsChange={handleBoundsChange}
              flyToSeq={flyToSeq}
              testId="explore-leaflet-map"
            />

            {/* Layer Switcher Pill */}
            <div className="absolute top-3 left-3 z-[400] flex items-center gap-0.5 p-0.5 bg-[#0f111a]/92 border border-[var(--mm-border)] mm-radius shadow-lg">
              {(
                [
                  { id: 'dark', label: 'Dark' },
                  { id: 'streets', label: 'Streets' },
                  { id: 'satellite', label: 'Satellite' },
                  { id: 'terrain', label: 'Terrain' },
                  { id: 'offline', label: 'Offline' },
                ] as const
              ).map((item) => {
                const disabled = item.id !== 'offline' && !showOnlineTiles;
                const active = (showOnlineTiles ? layerStyle : 'offline') === item.id;
                return (
                  <button
                    key={item.id}
                    type="button"
                    data-testid={`map-layer-${item.id}`}
                    disabled={disabled}
                    onClick={() => setLayerStyle(item.id)}
                    className={`px-2.5 py-1 text-[11px] font-medium rounded transition-colors ${
                      active
                        ? 'bg-[var(--mm-accent)] text-[#0f111a]'
                        : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] disabled:opacity-35'
                    }`}
                  >
                    {item.label}
                  </button>
                );
              })}
            </div>

            {/* Active Lasso Drag Rectangle */}
            {lassoDrag && (
              <div
                data-testid="map-lasso-rect"
                className="absolute z-[450] border-2 border-[var(--mm-accent)] bg-[var(--mm-accent)]/20 pointer-events-none"
                style={{
                  left: `${Math.min(lassoDrag.startX, lassoDrag.curX)}px`,
                  top: `${Math.min(lassoDrag.startY, lassoDrag.curY)}px`,
                  width: `${Math.abs(lassoDrag.curX - lassoDrag.startX)}px`,
                  height: `${Math.abs(lassoDrag.curY - lassoDrag.startY)}px`,
                }}
              />
            )}

            {/* Zoom & Reset Controls */}
            <div className="absolute bottom-4 right-4 z-[400] flex flex-col gap-1 bg-[var(--mm-bg-elevated)]/95 border border-[var(--mm-border)] p-1 mm-radius shadow-xl">
              <button
                type="button"
                aria-label="Zoom in"
                onClick={() => {
                  setZoom((z) => clamp(z + 1, MIN_ZOOM, MAX_ZOOM));
                  setFlyToSeq((s) => s + 1);
                }}
                className="p-1.5 hover:bg-[var(--mm-bg)] text-[var(--mm-fg)] rounded"
              >
                <Plus className="w-4 h-4" />
              </button>
              <div
                data-testid="map-zoom-level"
                className="text-[10px] font-mono-tabular text-center text-[var(--mm-fg-muted)] py-0.5"
              >
                z{Math.round(zoom)}
              </div>
              <button
                type="button"
                aria-label="Zoom out"
                onClick={() => {
                  setZoom((z) => clamp(z - 1, MIN_ZOOM, MAX_ZOOM));
                  setFlyToSeq((s) => s + 1);
                }}
                className="p-1.5 hover:bg-[var(--mm-bg)] text-[var(--mm-fg)] rounded"
              >
                <Minus className="w-4 h-4" />
              </button>
              <button
                type="button"
                aria-label="Reset map view"
                title="Reset World View"
                onClick={() => {
                  setCenterLat(25);
                  setCenterLon(-35);
                  setZoom(2);
                  setFocusedPin(null);
                  setSelectedBbox(null);
                  setActiveClusterScope(null);
                  setFlyToSeq((s) => s + 1);
                }}
                className="p-1.5 border-t border-[var(--mm-border)] hover:bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
              >
                <RotateCcw className="w-3.5 h-3.5" />
              </button>
            </div>

            {/* Selected Area Lasso Action Bar */}
            {selectedBbox && (
              <div
                data-testid="map-lasso-action-bar"
                className="absolute top-14 left-1/2 -translate-x-1/2 z-[460] flex flex-wrap items-center gap-2 px-3 py-2 bg-[var(--mm-bg-elevated)]/96 border border-[var(--mm-accent)] shadow-2xl mm-radius"
              >
                <span className="text-xs font-medium text-[var(--mm-accent)] inline-flex items-center gap-1">
                  <Crosshair className="w-3.5 h-3.5" />
                  Area Selected
                </span>
                <button
                  type="button"
                  onClick={() => onFilterByBbox(formatBboxQuery(selectedBbox))}
                  className="px-2.5 py-1 text-xs font-semibold bg-[var(--mm-accent)] text-[#0f111a] mm-radius hover:opacity-90"
                >
                  Show Photos in Area
                </button>
                <form
                  onSubmit={(e) => void handleSaveSmartCollection(e)}
                  className="inline-flex items-center gap-1.5"
                >
                  <input
                    type="text"
                    aria-label="Map area smart collection name"
                    value={smartName}
                    onChange={(e) => setSmartName(e.target.value)}
                    placeholder="Smart collection name…"
                    className="px-2 py-1 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius w-40"
                  />
                  <button
                    type="submit"
                    disabled={savingSmart || !smartName.trim()}
                    className="inline-flex items-center gap-1 px-2.5 py-1 text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] mm-radius disabled:opacity-45"
                  >
                    <BookmarkPlus className="w-3.5 h-3.5" />
                    <span>Save Area as Smart Collection</span>
                  </button>
                </form>
                {smartNotice && (
                  <span className="text-xs text-[var(--mm-success)]">{smartNotice}</span>
                )}
                <button
                  type="button"
                  aria-label="Clear selected area"
                  onClick={() => setSelectedBbox(null)}
                  className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                >
                  <X className="w-3.5 h-3.5" />
                </button>
              </div>
            )}

            {loading && !clusterData && (
              <div className="absolute top-14 left-3 z-[400] px-2.5 py-1 text-xs bg-[var(--mm-bg-elevated)]/90 border border-[var(--mm-border)] mm-radius inline-flex items-center gap-1.5">
                <Loader2 className="w-3.5 h-3.5 animate-spin text-[var(--mm-accent)]" />
                <span>Loading map pins…</span>
              </div>
            )}

            {error && (
              <div className="absolute top-14 left-3 z-[400] px-3 py-1.5 text-xs bg-[var(--mm-bg-elevated)] border border-[var(--mm-danger)] text-[var(--mm-danger)] mm-radius">
                {error}
              </div>
            )}
          </div>

          {/* Synchronized Bottom Photo Filmstrip */}
          <section
            data-testid="map-photo-filmstrip"
            aria-label="Map photo filmstrip"
            className="shrink-0 border-t border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] px-3 py-2 space-y-2"
          >
            <div
              data-testid={filmstripScope.kind === 'cluster' ? 'map-cluster-drawer' : undefined}
              className="flex items-center justify-between gap-2 flex-wrap"
            >
              <div className="flex items-center gap-2 text-xs min-w-0">
                {filmstripScope.kind === 'cluster' ? (
                  <MapPin className="w-3.5 h-3.5 text-[var(--mm-accent)] shrink-0" />
                ) : filmstripScope.kind === 'lasso' ? (
                  <Crosshair className="w-3.5 h-3.5 text-[var(--mm-accent)] shrink-0" />
                ) : (
                  <Images className="w-3.5 h-3.5 text-[var(--mm-accent)] shrink-0" />
                )}
                <span className="font-semibold truncate">{filmstripScope.label}</span>
                {filmstripScope.kind !== 'viewport' && (
                  <span
                    data-testid="map-filmstrip-selection-badge"
                    className="px-1.5 py-0.5 text-[10px] font-medium rounded-full border border-[var(--mm-accent)]/45 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]"
                  >
                    {filmstripScope.kind === 'lasso' ? 'Lasso Selection' : 'Cluster Selection'}
                  </span>
                )}
                <span
                  data-testid="map-filmstrip-count"
                  className="text-[11px] font-mono-tabular text-[var(--mm-fg-muted)]"
                >
                  {filmstripTotalCount > filmstripAssets.length
                    ? `Showing ${filmstripAssets.length} of ${filmstripTotalCount.toLocaleString()} photos`
                    : `${filmstripAssets.length.toLocaleString()} ${filmstripAssets.length === 1 ? 'photo' : 'photos'}`}
                </span>
              </div>

              <div className="flex items-center gap-1.5 shrink-0">
                {filmstripAssets.length > 0 && (
                  <button
                    type="button"
                    data-testid="map-filmstrip-open-timeline-btn"
                    onClick={() => onFilterByBbox(filmstripScope.bbox)}
                    className="px-2 py-0.5 text-[11px] border border-[var(--mm-accent)]/55 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/22 mm-radius transition-colors"
                  >
                    {filmstripScope.kind === 'viewport' ? 'Filter Timeline to View' : 'Open in Timeline'}
                  </button>
                )}
                {filmstripScope.kind === 'cluster' && (
                  <button
                    type="button"
                    aria-label="Close cluster strip"
                    onClick={() => setActiveClusterScope(null)}
                    className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
                  >
                    <X className="w-3 h-3" />
                    <span>All in View</span>
                  </button>
                )}
                {filmstripScope.kind === 'lasso' && (
                  <button
                    type="button"
                    aria-label="Clear lasso filmstrip selection"
                    onClick={() => setSelectedBbox(null)}
                    className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
                  >
                    <X className="w-3 h-3" />
                    <span>Clear Area</span>
                  </button>
                )}
                <button
                  type="button"
                  data-testid="map-filmstrip-toggle"
                  aria-expanded={filmstripOpen}
                  aria-label={filmstripOpen ? 'Collapse photo filmstrip' : 'Expand photo filmstrip'}
                  onClick={() => setFilmstripOpen((v) => !v)}
                  className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius"
                >
                  {filmstripOpen ? (
                    <ChevronDown className="w-3.5 h-3.5" />
                  ) : (
                    <ChevronUp className="w-3.5 h-3.5" />
                  )}
                </button>
              </div>
            </div>

            {filmstripOpen && (
              filmstripLoading && filmstripAssets.length === 0 ? (
                <div className="py-3 flex items-center justify-center gap-2 text-xs text-[var(--mm-fg-muted)]">
                  <Loader2 className="w-3.5 h-3.5 animate-spin text-[var(--mm-accent)]" />
                  <span>Loading photos in map area…</span>
                </div>
              ) : filmstripAssets.length === 0 ? (
                <div
                  data-testid="map-filmstrip-empty"
                  className="py-2 text-center text-[11px] text-[var(--mm-fg-muted)]"
                >
                  {filmstripScope.kind === 'lasso'
                    ? 'No geotagged photos inside this selected area.'
                    : 'Pan, zoom, or click a cluster pin to browse photos in this map view.'}
                </div>
              ) : (
                <div
                  data-testid="map-filmstrip-track"
                  className="flex items-center gap-2 overflow-x-auto pb-1"
                >
                  {filmstripAssets.map((asset, idx) => {
                    const matchedClusterId = findMatchingClusterIdForAsset(
                      asset,
                      clusterData?.clusters ?? [],
                      activeClusterScope?.id ?? null,
                    );
                    const isPinHovered =
                      hoveredMapClusterId !== null && matchedClusterId === hoveredMapClusterId;
                    const isSelfHovered = hoveredFilmstripAssetId === asset.id;
                    return (
                      <button
                        key={asset.id}
                        type="button"
                        data-testid={`map-filmstrip-item-${asset.id}`}
                        data-pin-hovered={isPinHovered ? 'true' : 'false'}
                        onMouseEnter={() => setHoveredFilmstripAssetId(asset.id)}
                        onMouseLeave={() =>
                          setHoveredFilmstripAssetId((cur) => (cur === asset.id ? null : cur))
                        }
                        onFocus={() => setHoveredFilmstripAssetId(asset.id)}
                        onBlur={() =>
                          setHoveredFilmstripAssetId((cur) => (cur === asset.id ? null : cur))
                        }
                        onClick={() => onOpenLoupeWithAssets(filmstripAssets, idx)}
                        className={`group relative shrink-0 w-20 h-16 rounded overflow-hidden border transition-all bg-black/35 focus:outline-none ${
                          isSelfHovered || isPinHovered
                            ? 'border-[var(--mm-success)] ring-2 ring-[var(--mm-success)]/65 scale-[1.03]'
                            : 'border-[var(--mm-border)] hover:border-[var(--mm-accent)]'
                        }`}
                        title={
                          asset.location_short
                            ? `${asset.filename} · ${asset.location_short}`
                            : asset.filename
                        }
                      >
                        <img
                          src={asset.micro_url ?? undefined}
                          alt={asset.filename}
                          loading="lazy"
                          decoding="async"
                          className="w-full h-full object-cover"
                        />
                        <span className="pointer-events-none absolute inset-x-0 bottom-0 px-1 py-0.5 text-[9px] truncate bg-gradient-to-t from-black/85 via-black/45 to-transparent text-white/95">
                          {asset.location_short || asset.filename}
                        </span>
                      </button>
                    );
                  })}
                </div>
              )
            )}
          </section>
        </div>
      )}

      {/* =================================================================== */}
      {/* MODE 2: NEEDS GPS STUDIO (AI Recommendations + Batch Map Tagging)   */}
      {/* =================================================================== */}
      {mode === 'needs_gps' && (
        <div
          data-testid="needs-gps-studio"
          className="flex-1 min-h-0 flex flex-col lg:grid lg:grid-cols-12 overflow-hidden"
        >
          {/* Left Panel: Filters + Untagged Event Groups + AI Recommendations */}
          <div className="flex-1 lg:col-span-7 flex flex-col min-h-0 lg:border-r border-[var(--mm-border)]">
            {/* Mobile Compact Bar: Toggle Filters, Ignored, and Preview Map so Groups get full height */}
            <div className="flex lg:hidden items-center justify-between gap-2 px-3 py-2 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/80 shrink-0">
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  onClick={() => setMobileFiltersOpen((v) => !v)}
                  className={`inline-flex items-center gap-1.5 px-2.5 py-1 text-xs border mm-radius transition-colors ${
                    mobileFiltersOpen || untaggedFolder || untaggedYear !== null || untaggedCamera
                      ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] font-medium'
                      : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg)]'
                  }`}
                >
                  <SlidersHorizontal className="w-3.5 h-3.5" />
                  <span>{mobileFiltersOpen ? 'Hide Filters' : 'Filters'}</span>
                </button>
                <button
                  type="button"
                  onClick={() => setShowIgnored((v) => !v)}
                  className={`inline-flex items-center gap-1 px-2 py-1 text-xs border mm-radius transition-colors ${
                    showIgnored
                      ? 'border-[var(--mm-warning)] bg-[var(--mm-warning)]/15 text-[var(--mm-warning)] font-medium'
                      : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)]'
                  }`}
                >
                  {showIgnored ? <Eye className="w-3.5 h-3.5" /> : <EyeOff className="w-3.5 h-3.5" />}
                  <span>
                    {showIgnored ? 'Ignored' : 'Ignored'}
                    {(untaggedData?.ignored_count ?? 0) > 0
                      ? ` (${(untaggedData?.ignored_count ?? 0).toLocaleString()})`
                      : ''}
                  </span>
                </button>
              </div>
              <button
                type="button"
                onClick={() => setMobileStudioMapOpen((v) => !v)}
                className={`inline-flex items-center gap-1.5 px-2.5 py-1 text-xs border mm-radius transition-colors ${
                  mobileStudioMapOpen
                    ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] font-medium'
                    : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg)]'
                }`}
              >
                <MapPin className="w-3.5 h-3.5" />
                <span>{mobileStudioMapOpen ? 'Hide Map' : 'Show Map'}</span>
              </button>
            </div>

            {/* Studio Filter & EXIF Controls Bar (always shown on lg+, collapsible on mobile) */}
            <div
              className={`${
                mobileFiltersOpen ? 'block' : 'hidden'
              } lg:block p-3 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/60 space-y-2.5 shrink-0`}
            >
              <div className="flex flex-wrap items-center gap-2">
                <div className="relative flex-1 min-w-[160px]">
                  <FolderOpen className="w-3.5 h-3.5 text-[var(--mm-fg-muted)] absolute left-2.5 top-1/2 -translate-y-1/2 pointer-events-none" />
                  <input
                    type="text"
                    data-testid="needs-gps-folder-filter"
                    value={untaggedFolder}
                    onChange={(e) => setUntaggedFolder(e.target.value)}
                    placeholder="Filter by folder name…"
                    className="w-full pl-8 pr-2.5 py-1 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                  />
                </div>

                <select
                  aria-label="Filter untagged photos by year"
                  value={untaggedYear ?? ''}
                  onChange={(e) =>
                    setUntaggedYear(e.target.value ? Number(e.target.value) : null)
                  }
                  className="px-2 py-1 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                >
                  <option value="">All Years</option>
                  {(untaggedData?.years ?? []).map((y) => (
                    <option key={y.year} value={y.year}>
                      {y.year} ({y.count.toLocaleString()})
                    </option>
                  ))}
                </select>

                <label className="inline-flex items-center gap-1 text-[11px] text-[var(--mm-fg-muted)]">
                  <Clock className="w-3.5 h-3.5" />
                  <span>Clock sync:</span>
                  <select
                    aria-label="Camera clock sync offset"
                    data-testid="needs-gps-clock-offset"
                    value={clockOffsetMinutes}
                    onChange={(e) => setClockOffsetMinutes(Number(e.target.value))}
                    className="px-1.5 py-1 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] text-[var(--mm-fg)] mm-radius"
                  >
                    <option value={-180}>-3h</option>
                    <option value={-120}>-2h</option>
                    <option value={-60}>-1h (DST)</option>
                    <option value={0}>Exact (0m)</option>
                    <option value={60}>+1h (DST)</option>
                    <option value={120}>+2h</option>
                    <option value={180}>+3h</option>
                  </select>
                </label>

                <button
                  type="button"
                  data-testid="needs-gps-toggle-ignored"
                  onClick={() => setShowIgnored((v) => !v)}
                  className={`inline-flex items-center gap-1 px-2 py-1 text-xs border mm-radius transition-colors ${
                    showIgnored
                      ? 'border-[var(--mm-warning)] bg-[var(--mm-warning)]/15 text-[var(--mm-warning)] font-medium'
                      : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                  }`}
                  title="Show or hide ignored untagged photo groups"
                >
                  {showIgnored ? <Eye className="w-3.5 h-3.5" /> : <EyeOff className="w-3.5 h-3.5" />}
                  <span>
                    {showIgnored ? 'Viewing Ignored' : 'Ignored'}
                    {(untaggedData?.ignored_count ?? 0) > 0
                      ? ` (${(untaggedData?.ignored_count ?? 0).toLocaleString()})`
                      : ''}
                  </span>
                </button>
              </div>

              {/* Camera Quick-Filter Pills (e.g. Sony cameras!) */}
              {untaggedData && untaggedData.cameras.length > 0 && (
                <div className="flex items-center gap-1.5 overflow-x-auto pb-0.5">
                  <Camera className="w-3.5 h-3.5 text-[var(--mm-fg-muted)] shrink-0" />
                  <button
                    type="button"
                    onClick={() => setUntaggedCamera('')}
                    className={`shrink-0 px-2 py-0.5 text-[11px] rounded-full border transition-colors ${
                      untaggedCamera === ''
                        ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/20 text-[var(--mm-accent)] font-medium'
                        : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                    }`}
                  >
                    All Cameras
                  </button>
                  {untaggedData.cameras.slice(0, 10).map((c) => (
                    <button
                      key={c.camera}
                      type="button"
                      data-testid={`needs-gps-cam-${c.camera}`}
                      onClick={() =>
                        setUntaggedCamera((prev) => (prev === c.camera ? '' : c.camera))
                      }
                      className={`shrink-0 px-2 py-0.5 text-[11px] rounded-full border transition-colors ${
                        untaggedCamera === c.camera
                          ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/20 text-[var(--mm-accent)] font-medium'
                          : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                      }`}
                    >
                      {c.camera}{' '}
                      <span className="font-mono-tabular opacity-75">
                        ({c.count.toLocaleString()})
                      </span>
                    </button>
                  ))}
                </div>
              )}

              {/* Global EXIF & RAW Write Controls for 1-click Accepts */}
              <div className="flex flex-wrap items-center justify-between gap-2 pt-1 border-t border-[var(--mm-border)]/60 text-[11px]">
                <label className="inline-flex items-center gap-1.5 cursor-pointer select-none">
                  <input
                    type="checkbox"
                    checked={studioWriteExif}
                    onChange={(e) => setStudioWriteExif(e.target.checked)}
                    className="accent-[var(--mm-accent)]"
                  />
                  <HardDrive className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                  <span>Write GPS to file EXIF</span>
                </label>

                {studioWriteExif && (
                  <div className="inline-flex items-center gap-2 text-[var(--mm-fg-muted)]">
                    <span>RAW files:</span>
                    <select
                      aria-label="RAW file EXIF mode"
                      value={studioRawMode}
                      onChange={(e) => setStudioRawMode(e.target.value as RawExifMode)}
                      className="px-1.5 py-0.5 text-[11px] bg-[var(--mm-bg)] border border-[var(--mm-border)] text-[var(--mm-fg)] mm-radius"
                    >
                      <option value="sidecar_xmp">XMP Sidecar (Recommended)</option>
                      <option value="in_place">Write In-Place into RAW</option>
                    </select>
                  </div>
                )}
              </div>
            </div>

            {studioToast && (
              <div className="px-3 pt-2 shrink-0">
                <div
                  role="status"
                  data-testid="needs-gps-toast"
                  className="px-2.5 py-1.5 text-xs border border-[var(--mm-success)]/50 bg-[var(--mm-success)]/12 text-[var(--mm-success)] mm-radius flex items-center justify-between gap-2"
                >
                  <span>{studioToast}</span>
                  <button
                    type="button"
                    onClick={() => setStudioToast(null)}
                    className="p-0.5 opacity-80 hover:opacity-100"
                  >
                    <X className="w-3.5 h-3.5" />
                  </button>
                </div>
              </div>
            )}

            {/* Untagged Event Groups List */}
            <div className="flex-1 overflow-y-auto p-3 space-y-3">
              {loadingUntagged && !untaggedData ? (
                <div className="py-12 flex flex-col items-center justify-center gap-2 text-xs text-[var(--mm-fg-muted)]">
                  <Loader2 className="w-5 h-5 animate-spin text-[var(--mm-accent)]" />
                  <span>Analyzing untagged photos for Phone Sync, Visual &amp; Folder clues…</span>
                </div>
              ) : !untaggedData || untaggedData.groups.length === 0 ? (
                <div className="py-12 text-center space-y-2">
                  <Check className="w-8 h-8 text-[var(--mm-success)] mx-auto" />
                  <div className="text-sm font-medium">No untagged photos match these filters</div>
                  <p className="text-xs text-[var(--mm-fg-muted)]">
                    Every matching photo already has GPS coordinates.
                  </p>
                </div>
              ) : (
                <>
                  {untaggedData.groups.map((g) => {
                    const isFocused = focusedGroup?.group_key === g.group_key;
                    const rec = g.top_recommendation;
                    const isBusy = applyingGroupKey === g.group_key;
                    const cloudHere =
                      cloudGroupState?.groupKey === g.group_key ? cloudGroupState : null;

                    return (
                      <article
                        key={g.group_key}
                        data-testid={`untagged-group-${g.capture_day}`}
                        onClick={() => handleFocusGroup(g)}
                        className={`p-3 border mm-radius transition-colors cursor-pointer space-y-2.5 ${
                          isFocused
                            ? 'border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] shadow-md'
                            : 'border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/60 hover:border-[var(--mm-accent)]/60'
                        }`}
                      >
                        <div className="flex items-start justify-between gap-2">
                          <div className="min-w-0">
                            <div className="flex items-center gap-2 flex-wrap">
                              <span className="text-xs font-semibold text-[var(--mm-fg)]">
                                {g.capture_day}
                              </span>
                              <button
                                type="button"
                                data-testid={`untagged-edit-date-${g.capture_day}`}
                                title="Edit capture date for this group"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  setDateModalAssets(buildGroupAssetSummaries(g));
                                }}
                                className="inline-flex items-center gap-0.5 px-1.5 py-0.5 text-[10px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-accent)] rounded transition-colors"
                              >
                                <Calendar className="w-2.5 h-2.5" />
                                <span>Fix Date</span>
                              </button>
                              <span className="text-xs text-[var(--mm-accent)] font-medium truncate">
                                {g.folder_name}
                              </span>
                              <span className="px-1.5 py-0.5 text-[10px] font-mono-tabular rounded bg-[var(--mm-bg)] border border-[var(--mm-border)] text-[var(--mm-fg-muted)]">
                                {g.camera_model}
                              </span>
                              {g.has_raw_files && (
                                <span className="px-1.5 py-0.5 text-[10px] font-mono-tabular rounded bg-[var(--mm-warning)]/15 text-[var(--mm-warning)] border border-[var(--mm-warning)]/40">
                                  RAW
                                </span>
                              )}
                            </div>
                          </div>
                          <span className="shrink-0 text-xs font-mono-tabular text-[var(--mm-fg-muted)]">
                            {g.photo_count} {g.photo_count === 1 ? 'photo' : 'photos'}
                          </span>
                        </div>

                        {/* Clickable Photo Previews Strip (opens full Loupe to inspect details) */}
                        <div className="flex items-center gap-1.5 overflow-x-auto pb-0.5">
                          {g.previews.map((p, pIdx) => (
                            <button
                              key={p.id}
                              type="button"
                              data-testid={`untagged-preview-${p.id}`}
                              title={`Click to view ${p.filename} full size`}
                              onClick={(e) => {
                                e.stopPropagation();
                                openGroupInLoupe(g, pIdx);
                              }}
                              className="group/thumb relative w-16 h-16 rounded overflow-hidden border border-[var(--mm-border)] hover:border-[var(--mm-accent)] shrink-0 bg-black/30 focus:outline-none focus:ring-1 focus:ring-[var(--mm-accent)]"
                            >
                              <img
                                src={p.micro_url}
                                alt={p.filename}
                                className="w-full h-full object-cover group-hover/thumb:scale-105 transition-transform"
                              />
                              <span className="absolute inset-0 bg-black/0 group-hover/thumb:bg-black/35 transition-colors flex items-center justify-center">
                                <ZoomIn className="w-4 h-4 text-white opacity-0 group-hover/thumb:opacity-100 transition-opacity drop-shadow" />
                              </span>
                            </button>
                          ))}
                          {g.photo_count > g.previews.length && (
                            <button
                              type="button"
                              title={`Browse all ${g.photo_count} photos in Loupe`}
                              onClick={(e) => {
                                e.stopPropagation();
                                openGroupInLoupe(g, g.previews.length);
                              }}
                              className="w-16 h-16 rounded border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] hover:bg-[var(--mm-accent)]/12 flex flex-col items-center justify-center text-[11px] font-mono-tabular text-[var(--mm-fg-muted)] hover:text-[var(--mm-accent)] shrink-0 transition-colors"
                            >
                              <span>+{g.photo_count - g.previews.length}</span>
                              <span className="text-[9px] font-sans">Inspect</span>
                            </button>
                          )}
                        </div>

                        {/* AI Recommendation Card */}
                        {rec ? (
                          <div className="p-2.5 border border-[var(--mm-success)]/40 bg-[var(--mm-success)]/8 mm-radius space-y-1.5">
                            <div className="flex items-start justify-between gap-2">
                              <div className="min-w-0">
                                <div className="text-xs font-semibold text-[var(--mm-fg)] flex items-center gap-1.5">
                                  <Sparkles className="w-3.5 h-3.5 text-[var(--mm-success)] shrink-0" />
                                  <span className="truncate">{rec.display_path}</span>
                                </div>
                                <div className="text-[11px] text-[var(--mm-fg-muted)] mt-0.5">
                                  {rec.reason}
                                </div>
                              </div>
                              <span className="shrink-0 px-1.5 py-0.5 text-[10px] font-mono-tabular font-semibold rounded-full bg-[var(--mm-success)]/20 text-[var(--mm-success)]">
                                {Math.round(rec.confidence * 100)}%
                              </span>
                            </div>
                            <div className="flex items-center justify-between gap-2 flex-wrap pt-0.5">
                              <div className="flex items-center gap-1 flex-wrap">
                                {rec.signals.map((sig) => (
                                  <span
                                    key={sig}
                                    className="px-1.5 py-0.5 text-[10px] rounded bg-[var(--mm-bg)] border border-[var(--mm-border)] text-[var(--mm-accent)]"
                                  >
                                    {formatSignalChip(sig)}
                                  </span>
                                ))}
                                {rec.evidence.slice(0, 3).map((ev) => (
                                  <button
                                    key={ev.asset_id}
                                    type="button"
                                    title={
                                      ev.camera
                                        ? `Inspect matched photo: ${ev.filename} (${ev.camera})`
                                        : `Inspect matched photo: ${ev.filename}`
                                    }
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      void openEvidenceInLoupe(ev.asset_id);
                                    }}
                                    className="w-8 h-8 rounded overflow-hidden border border-[var(--mm-success)]/50 hover:border-[var(--mm-accent)] shrink-0 transition-colors"
                                  >
                                    <img
                                      src={ev.micro_url}
                                      alt={ev.filename}
                                      className="w-full h-full object-cover"
                                    />
                                  </button>
                                ))}
                              </div>
                              <button
                                type="button"
                                data-testid={`untagged-accept-${g.capture_day}`}
                                disabled={isBusy}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  void handleAcceptGroupRecommendation(
                                    g,
                                    rec.lat,
                                    rec.lon,
                                    rec.place_name,
                                  );
                                }}
                                className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-semibold bg-[var(--mm-success)] text-[#0f111a] hover:opacity-90 mm-radius disabled:opacity-50"
                              >
                                {isBusy ? (
                                  <Loader2 className="w-3 h-3 animate-spin" />
                                ) : (
                                  <Check className="w-3 h-3" />
                                )}
                                <span>
                                  Accept for {g.photo_count}{' '}
                                  {g.photo_count === 1 ? 'Photo' : 'Photos'}
                                </span>
                              </button>
                            </div>
                          </div>
                        ) : (
                          <div className="text-[11px] text-[var(--mm-fg-muted)] italic">
                            No nearby phone GPS or visual match found — use Cloud AI or Pick on Map.
                          </div>
                        )}

                        {/* Inline Cloud AI Confirm Box */}
                        {cloudHere && cloudHere.stage === 'confirm' && (
                          <div
                            onClick={(e) => e.stopPropagation()}
                            className="p-2.5 border border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/10 mm-radius space-y-1.5 text-[11px]"
                          >
                            <div className="flex items-center justify-between font-semibold">
                              <span>Ask Cloud AI ({cloudHere.modelId})</span>
                              <span className="font-mono-tabular text-[var(--mm-accent)]">
                                ~${(cloudHere.estUsd ?? 0).toFixed(4)}
                              </span>
                            </div>
                            <p className="text-[var(--mm-fg-muted)]">{cloudHere.privacyNote}</p>
                            <div className="flex items-center justify-end gap-1.5">
                              <button
                                type="button"
                                onClick={() => setCloudGroupState(null)}
                                className="px-2 py-0.5 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius"
                              >
                                Cancel
                              </button>
                              <button
                                type="button"
                                onClick={() => void handleConfirmCloudForGroup(g)}
                                className="px-2.5 py-0.5 font-semibold bg-[var(--mm-accent)] text-[#0f111a] mm-radius"
                              >
                                Confirm &amp; Locate
                              </button>
                            </div>
                          </div>
                        )}

                        {/* Secondary Group Actions */}
                        <div className="flex items-center justify-between gap-2 pt-0.5 flex-wrap">
                          <button
                            type="button"
                            data-testid={`untagged-${showIgnored ? 'restore' : 'ignore'}-${g.capture_day}`}
                            onClick={(e) => {
                              e.stopPropagation();
                              void handleIgnoreOrRestoreGroup(g, showIgnored);
                            }}
                            title={
                              showIgnored
                                ? 'Restore this group back to Needs GPS'
                                : 'Ignore this group so it no longer appears in Needs GPS'
                            }
                            className="inline-flex items-center gap-1 px-2 py-1 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-warning)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-warning)] mm-radius transition-colors"
                          >
                            {showIgnored ? (
                              <>
                                <Eye className="w-3 h-3" />
                                <span>Restore</span>
                              </>
                            ) : (
                              <>
                                <EyeOff className="w-3 h-3" />
                                <span>Ignore</span>
                              </>
                            )}
                          </button>
                          <div className="flex items-center gap-2">
                            <button
                              type="button"
                              disabled={offlineMode || Boolean(cloudHere)}
                              onClick={(e) => {
                                e.stopPropagation();
                                void handleAskCloudForGroup(g);
                              }}
                              className="inline-flex items-center gap-1 px-2 py-1 text-[11px] border border-[var(--mm-accent)]/45 bg-[var(--mm-accent)]/10 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/20 mm-radius disabled:opacity-45"
                            >
                              {cloudHere?.stage === 'running' || cloudHere?.stage === 'estimating' ? (
                                <Loader2 className="w-3 h-3 animate-spin" />
                              ) : (
                                <Cloud className="w-3 h-3" />
                              )}
                              <span>Ask Cloud AI</span>
                            </button>
                            <button
                              type="button"
                              data-testid={`untagged-pick-map-${g.capture_day}`}
                              onClick={(e) => {
                                e.stopPropagation();
                                openGroupInGeoTagModal(g);
                              }}
                              className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius"
                            >
                              <MapPin className="w-3 h-3 text-[var(--mm-accent)]" />
                              <span>Pick on Map / Search…</span>
                            </button>
                          </div>
                        </div>
                      </article>
                    );
                  })}

                  {untaggedData.has_more && untaggedData.next_offset != null && (
                    <button
                      type="button"
                      disabled={loadingUntagged}
                      onClick={() => void loadUntaggedGroups(untaggedData.next_offset!, true)}
                      className="w-full py-2 text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] mm-radius"
                    >
                      {loadingUntagged ? 'Loading more…' : 'Load More Untagged Groups'}
                    </button>
                  )}
                </>
              )}
            </div>
          </div>

          {/* Right Panel: Live Preview & Quick-Drop Map for Focused Untagged Group */}
          <div
            className={`${
              mobileStudioMapOpen ? 'flex h-[240px] shrink-0' : 'hidden'
            } lg:flex lg:h-auto lg:col-span-5 flex-col lg:min-h-[320px] relative border-t lg:border-t-0 border-[var(--mm-border)]`}
          >
            <LeafletMapCanvas
              centerLat={studioMapCenter.lat}
              centerLon={studioMapCenter.lon}
              zoom={studioMapCenter.zoom}
              layerStyle={layerStyle}
              allowOnlineTiles={showOnlineTiles}
              selectedPin={studioPin}
              draggablePin={true}
              onPinChange={(lat, lon) => setStudioPin({ lat, lon })}
              candidatePins={studioCandidatePins}
              onCandidatePinClick={(pin) => {
                setStudioPin({ lat: pin.lat, lon: pin.lon, label: pin.label });
                setStudioMapCenter({ lat: pin.lat, lon: pin.lon, zoom: 14 });
                setStudioFlySeq((s) => s + 1);
              }}
              flyToSeq={studioFlySeq}
              testId="needs-gps-leaflet-map"
            />

            {/* Quick Apply Overlay for Custom Map Click */}
            {focusedGroup && studioPin && (
              <div className="absolute bottom-4 left-4 right-4 z-[450] p-3 bg-[var(--mm-bg-elevated)]/96 border border-[var(--mm-accent)] shadow-2xl mm-radius flex items-center justify-between gap-3">
                <div className="min-w-0">
                  <div className="text-xs font-semibold truncate">
                    {studioPin.label || `${studioPin.lat.toFixed(5)}, ${studioPin.lon.toFixed(5)}`}
                  </div>
                  <div className="text-[11px] text-[var(--mm-fg-muted)] truncate">
                    {focusedGroup.capture_day} · {focusedGroup.folder_name} ({focusedGroup.photo_count}{' '}
                    {focusedGroup.photo_count === 1 ? 'photo' : 'photos'})
                  </div>
                </div>
                <button
                  type="button"
                  disabled={applyingGroupKey === focusedGroup.group_key}
                  onClick={() =>
                    void handleAcceptGroupRecommendation(
                      focusedGroup,
                      studioPin.lat,
                      studioPin.lon,
                      studioPin.label,
                    )
                  }
                  className="shrink-0 inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold bg-[var(--mm-accent)] text-[#0f111a] hover:opacity-90 mm-radius disabled:opacity-50"
                >
                  {applyingGroupKey === focusedGroup.group_key ? (
                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  ) : (
                    <Check className="w-3.5 h-3.5" />
                  )}
                  <span>Tag Group Here</span>
                </button>
              </div>
            )}
          </div>
        </div>
      )}

      {/* GeoTagModal for fine-tuning any untagged group */}
      {modalGroup && (
        <GeoTagModal
          open={true}
          assets={modalGroup.assets}
          initialLat={modalGroup.initialLat}
          initialLon={modalGroup.initialLon}
          initialPlaceName={modalGroup.initialPlaceName}
          initialRecommendations={modalGroup.recommendations}
          offlineMode={offlineMode}
          mapOnlineTiles={mapOnlineTiles}
          onEnableOnlineTiles={onEnableOnlineTiles}
          onClose={() => setModalGroup(null)}
          onOptimisticSave={(payload) => {
            const taggedGroupKey = modalGroup.groupKey;
            const prevSnapshot = untaggedData;
            const assetIdSet = new Set(payload.assetIds);
            // 0ms optimistic removal so rapid-fire tagging never waits on HDD/SQLite/network
            setStudioToast(
              `Saving GPS for ${payload.assetIds.length} ${payload.assetIds.length === 1 ? 'photo' : 'photos'} → ${payload.displayLabel}…`,
            );
            setUntaggedData((prev) => {
              if (!prev) return prev;
              const nextGroups = prev.groups
                .filter((item) => !taggedGroupKey || item.group_key !== taggedGroupKey)
                .map((item) => {
                  const remIds = item.asset_ids.filter((id) => !assetIdSet.has(id));
                  if (remIds.length === item.asset_ids.length) return item;
                  return {
                    ...item,
                    asset_ids: remIds,
                    photo_count: remIds.length,
                    previews: item.previews.filter((p) => !assetIdSet.has(p.id)),
                  };
                })
                .filter((item) => item.asset_ids.length > 0);
              return {
                ...prev,
                total_untagged_assets: Math.max(
                  0,
                  prev.total_untagged_assets - payload.assetIds.length,
                ),
                groups: nextGroups,
              };
            });
            if (taggedGroupKey && focusedGroupKey === taggedGroupKey) {
              setFocusedGroupKey(null);
            }
            void tagAssetsGeo({
              asset_ids: payload.assetIds,
              lat: payload.lat,
              lon: payload.lon,
              place_name: payload.placeName,
              write_exif: payload.writeExif,
              raw_mode: payload.rawMode,
              background: payload.writeExif,
            })
              .then((res) => {
                if (res.tagged_count === 0 && res.failed_count > 0) {
                  if (prevSnapshot) setUntaggedData(prevSnapshot);
                  setStudioToast(
                    `Failed to tag GPS: ${res.results[0]?.error || 'EXIF write failed'}`,
                  );
                  return;
                }
                const exifSuffix =
                  (res.exif_queued_count ?? 0) > 0
                    ? ` (saving ${res.exif_queued_count} EXIF in background…)`
                    : res.exif_written_count > 0
                      ? ` (${res.exif_written_count} EXIF written)`
                      : '';
                setStudioToast(
                  `Tagged ${res.tagged_count} ${res.tagged_count === 1 ? 'photo' : 'photos'} → ${res.display_path}` +
                    exifSuffix,
                );
                setClusterRefreshSeq((s) => s + 1);
                onAssetsGeoTagged?.(res);
              })
              .catch((err) => {
                if (prevSnapshot) setUntaggedData(prevSnapshot);
                setStudioToast(
                  `Failed to save GPS: ${err instanceof Error ? err.message : String(err)}`,
                );
              });
          }}
          onTagged={(res) => {
            setStudioToast(
              `Tagged ${res.tagged_count} ${res.tagged_count === 1 ? 'photo' : 'photos'} → ${res.display_path}`,
            );
            setClusterRefreshSeq((s) => s + 1);
            onAssetsGeoTagged?.(res);
          }}
        />
      )}
      {/* EditDateModal for fixing wrong/stripped capture dates on an untagged group */}
      {dateModalAssets && (
        <EditDateModal
          open={true}
          assets={dateModalAssets}
          onClose={() => setDateModalAssets(null)}
          onUpdated={(res) => {
            setStudioToast(
              `Updated date on ${res.updated_count} ${res.updated_count === 1 ? 'photo' : 'photos'} → ${res.captured_at.slice(0, 10)}` +
                (res.exif_written_count > 0 ? ' (EXIF written)' : ''),
            );
            void loadUntaggedGroups(0, false);
          }}
        />
      )}
    </div>
  );
}
