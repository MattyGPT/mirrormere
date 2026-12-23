import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  BookmarkPlus,
  Compass,
  Crosshair,
  Globe,
  Layers,
  MapPin,
  Minus,
  Plus,
  RotateCcw,
  SquareDashedMousePointer,
  WifiOff,
  X,
} from 'lucide-react';
import { apiClient } from '../api/client';
import type {
  AssetSummary,
  Library,
  MapClusterOut,
  MapClustersResponse,
} from '../api/types';

export interface MapFocusTarget {
  lat: number;
  lon: number;
  assetId?: number;
}

export interface MapViewProps {
  libraries: Library[];
  offlineMode: boolean;
  mapOnlineTiles: boolean;
  onFilterByBbox: (bbox: string) => void;
  onOpenLoupeWithAssets: (assets: AssetSummary[], index: number) => void;
  onSavedSmartCollection?: () => void;
  initialFocus?: MapFocusTarget | null;
  onConsumedInitialFocus?: () => void;
}

interface ViewportSize {
  width: number;
  height: number;
}

interface GeoBbox {
  min_lat: number;
  max_lat: number;
  min_lon: number;
  max_lon: number;
}

// Simplified offline world landmass polygons [lon, lat][] for dark vector base map (zero network!)
const WORLD_POLYGONS: Array<Array<[number, number]>> = [
  // North America
  [
    [-168, 66], [-160, 70], [-140, 70], [-125, 70], [-110, 68], [-95, 68],
    [-82, 64], [-78, 53], [-64, 58], [-55, 52], [-60, 45], [-70, 42],
    [-75, 35], [-81, 25], [-83, 30], [-90, 29], [-97, 26], [-96, 19],
    [-88, 21], [-83, 15], [-78, 9], [-84, 10], [-92, 15], [-105, 20],
    [-110, 24], [-117, 32], [-124, 40], [-125, 49], [-135, 57], [-150, 61],
    [-162, 58], [-168, 66],
  ],
  // Greenland
  [
    [-52, 60], [-42, 60], [-32, 68], [-20, 74], [-22, 81], [-45, 82],
    [-62, 78], [-58, 70], [-52, 60],
  ],
  // South America
  [
    [-78, 9], [-72, 11], [-62, 10], [-50, 1], [-35, -6], [-38, -14],
    [-41, -22], [-48, -28], [-54, -35], [-64, -42], [-68, -54], [-74, -52],
    [-73, -40], [-71, -30], [-70, -18], [-81, -5], [-79, 2], [-78, 9],
  ],
  // Europe
  [
    [-9, 37], [-9, 43], [-2, 43], [-4, 48], [2, 51], [8, 54], [10, 58],
    [5, 61], [15, 69], [28, 71], [40, 66], [42, 58], [38, 47], [29, 41],
    [24, 38], [16, 40], [12, 44], [6, 43], [0, 39], [-5, 36], [-9, 37],
  ],
  // UK & Ireland
  [
    [-6, 50], [1, 51], [1, 55], [-3, 58], [-6, 57], [-5, 53], [-6, 50],
  ],
  // Iceland
  [
    [-24, 64], [-14, 64], [-14, 66], [-23, 66], [-24, 64],
  ],
  // Africa
  [
    [-17, 15], [-16, 22], [-10, 31], [-5, 35], [10, 37], [12, 33], [24, 32],
    [32, 31], [38, 22], [43, 12], [51, 11], [42, 0], [40, -10], [35, -24],
    [28, -33], [18, -34], [15, -24], [12, -12], [9, -2], [9, 4], [2, 6],
    [-8, 5], [-15, 11], [-17, 15],
  ],
  // Madagascar
  [
    [44, -25], [47, -25], [50, -14], [48, -12], [44, -18], [44, -25],
  ],
  // Asia
  [
    [29, 41], [40, 42], [44, 38], [48, 30], [58, 23], [67, 25], [73, 18],
    [77, 8], [82, 16], [89, 22], [97, 16], [101, 2], [104, 10], [109, 13],
    [108, 21], [121, 24], [122, 31], [120, 38], [128, 35], [130, 42],
    [140, 50], [142, 58], [160, 62], [174, 66], [165, 70], [135, 72],
    [105, 74], [78, 72], [58, 69], [42, 66], [42, 56], [48, 46], [38, 46],
    [29, 41],
  ],
  // Japan
  [
    [130, 31], [133, 33], [139, 35], [141, 41], [145, 44], [141, 45],
    [139, 39], [135, 35], [130, 33], [130, 31],
  ],
  // Indonesia / Borneo / Sumatra
  [
    [96, 5], [105, -6], [116, -8], [119, -5], [118, 4], [110, 1], [102, 0], [96, 5],
  ],
  // Australia
  [
    [114, -22], [122, -17], [131, -12], [136, -12], [142, -11], [146, -19],
    [153, -27], [150, -37], [141, -38], [135, -35], [128, -32], [115, -34],
    [113, -26], [114, -22],
  ],
  // New Zealand
  [
    [167, -46], [171, -44], [174, -41], [178, -37], [174, -35], [172, -40],
    [168, -44], [167, -46],
  ],
];

const MIN_ZOOM = 1;
const MAX_ZOOM = 15;
const MAX_MERCATOR_LAT = 85;

function clamp(val: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, val));
}

function lonToNormX(lon: number): number {
  return (lon + 180) / 360;
}

function latToNormY(lat: number): number {
  const clamped = clamp(lat, -MAX_MERCATOR_LAT, MAX_MERCATOR_LAT);
  const rad = (clamped * Math.PI) / 180;
  return (1 - Math.log(Math.tan(rad) + 1 / Math.cos(rad)) / Math.PI) / 2;
}

function normXToLon(nx: number): number {
  return clamp(nx * 360 - 180, -180, 180);
}

function normYToLat(ny: number): number {
  const clamped = clamp(ny, 0.0005, 0.9995);
  const rad = Math.atan(Math.sinh(Math.PI * (1 - 2 * clamped)));
  return clamp((rad * 180) / Math.PI, -MAX_MERCATOR_LAT, MAX_MERCATOR_LAT);
}

function formatCoord(val: number, posHem: string, negHem: string): string {
  return `${Math.abs(val).toFixed(2)}°${val >= 0 ? posHem : negHem}`;
}

export function formatBboxQuery(bbox: GeoBbox): string {
  return [
    bbox.min_lat.toFixed(4),
    bbox.max_lat.toFixed(4),
    bbox.min_lon.toFixed(4),
    bbox.max_lon.toFixed(4),
  ].join(',');
}

export function MapView({
  libraries,
  offlineMode,
  mapOnlineTiles,
  onFilterByBbox,
  onOpenLoupeWithAssets,
  onSavedSmartCollection,
  initialFocus = null,
  onConsumedInitialFocus,
}: MapViewProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [viewport, setViewport] = useState<ViewportSize>({ width: 1000, height: 600 });

  // Camera state
  const [centerLat, setCenterLat] = useState<number>(() =>
    initialFocus ? clamp(initialFocus.lat, -MAX_MERCATOR_LAT, MAX_MERCATOR_LAT) : 20,
  );
  const [centerLon, setCenterLon] = useState<number>(() =>
    initialFocus ? clamp(initialFocus.lon, -180, 180) : 0,
  );
  const [zoom, setZoom] = useState<number>(() => (initialFocus ? 11 : 2));
  const [focusedPin, setFocusedPin] = useState<MapFocusTarget | null>(initialFocus);
  const consumedFocusRef = useRef<MapFocusTarget | null>(null);

  useEffect(() => {
    if (!initialFocus || consumedFocusRef.current === initialFocus) return;
    consumedFocusRef.current = initialFocus;
    setCenterLat(clamp(initialFocus.lat, -MAX_MERCATOR_LAT, MAX_MERCATOR_LAT));
    setCenterLon(clamp(initialFocus.lon, -180, 180));
    setZoom(11);
    setFocusedPin(initialFocus);
    onConsumedInitialFocus?.();
  }, [initialFocus, onConsumedInitialFocus]);

  // Filters
  const [libraryId, setLibraryId] = useState<number | null>(null);
  const [yearMin, setYearMin] = useState<number | null>(null);
  const [yearMax, setYearMax] = useState<number | null>(null);

  // Data
  const [clusterData, setClusterData] = useState<MapClustersResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  // Pan & Lasso interaction state
  const [lassoMode, setLassoMode] = useState<boolean>(false);
  const [panState, setPanState] = useState<{
    startX: number;
    startY: number;
    origLat: number;
    origLon: number;
  } | null>(null);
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

  // Measure canvas size
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const measure = () => {
      const rect = el.getBoundingClientRect();
      if (rect.width > 50 && rect.height > 50) {
        setViewport({ width: rect.width, height: rect.height });
      }
    };
    measure();
    if (typeof ResizeObserver !== 'undefined') {
      const ro = new ResizeObserver(measure);
      ro.observe(el);
      return () => ro.disconnect();
    }
    return undefined;
  }, []);

  const worldSize = 256 * Math.pow(2, zoom);

  const latLonToPx = useCallback(
    (lat: number, lon: number): { x: number; y: number } => {
      const cx = lonToNormX(centerLon);
      const cy = latToNormY(centerLat);
      return {
        x: viewport.width / 2 + (lonToNormX(lon) - cx) * worldSize,
        y: viewport.height / 2 + (latToNormY(lat) - cy) * worldSize,
      };
    },
    [centerLat, centerLon, viewport.width, viewport.height, worldSize],
  );

  const pxToLatLon = useCallback(
    (px: number, py: number): { lat: number; lon: number } => {
      const cx = lonToNormX(centerLon);
      const cy = latToNormY(centerLat);
      const nx = cx + (px - viewport.width / 2) / worldSize;
      const ny = cy + (py - viewport.height / 2) / worldSize;
      return {
        lat: normYToLat(ny),
        lon: normXToLon(nx),
      };
    },
    [centerLat, centerLon, viewport.width, viewport.height, worldSize],
  );

  const visibleBounds = useMemo<GeoBbox>(() => {
    const tl = pxToLatLon(0, 0);
    const br = pxToLatLon(viewport.width, viewport.height);
    return {
      min_lat: clamp(Math.min(tl.lat, br.lat), -85, 85),
      max_lat: clamp(Math.max(tl.lat, br.lat), -85, 85),
      min_lon: clamp(Math.min(tl.lon, br.lon), -180, 180),
      max_lon: clamp(Math.max(tl.lon, br.lon), -180, 180),
    };
  }, [pxToLatLon, viewport.width, viewport.height]);

  // Fetch map clusters when viewport / zoom / filters change
  const roundedZoom = Math.max(1, Math.min(16, Math.round(zoom)));
  const boundsKey = `${visibleBounds.min_lat.toFixed(2)},${visibleBounds.max_lat.toFixed(2)},${visibleBounds.min_lon.toFixed(2)},${visibleBounds.max_lon.toFixed(2)},${roundedZoom}`;

  useEffect(() => {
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
  }, [boundsKey, libraryId, yearMin, yearMax]);

  // Precompute offline continent SVG paths for current viewport
  const continentPaths = useMemo(() => {
    return WORLD_POLYGONS.map((ring) => {
      const pts = ring.map(([lon, lat]) => {
        const { x, y } = latLonToPx(lat, lon);
        return `${x.toFixed(1)},${y.toFixed(1)}`;
      });
      return `M ${pts.join(' L ')} Z`;
    });
  }, [latLonToPx]);

  // Graticule grid lines
  const graticule = useMemo(() => {
    const step = zoom >= 6 ? 10 : zoom >= 4 ? 15 : 30;
    const latLines: Array<{ lat: number; y: number }> = [];
    for (let lat = -60; lat <= 75; lat += step) {
      const { y } = latLonToPx(lat, centerLon);
      if (y >= -20 && y <= viewport.height + 20) {
        latLines.push({ lat, y });
      }
    }
    const lonLines: Array<{ lon: number; x: number }> = [];
    for (let lon = -180; lon <= 180; lon += step) {
      const { x } = latLonToPx(centerLat, lon);
      if (x >= -20 && x <= viewport.width + 20) {
        lonLines.push({ lon, x });
      }
    }
    return { latLines, lonLines };
  }, [zoom, latLonToPx, centerLat, centerLon, viewport.width, viewport.height]);

  // Optional online tile layer ONLY when opt-in mapOnlineTiles is true AND offlineMode is false
  const showOnlineTiles = mapOnlineTiles && !offlineMode;
  const onlineTiles = useMemo(() => {
    if (!showOnlineTiles) return [];
    const tileZ = Math.max(1, Math.min(15, Math.round(zoom)));
    const n = Math.pow(2, tileZ);
    const tilePx = worldSize / n;
    const minTileX = Math.max(0, Math.floor(lonToNormX(visibleBounds.min_lon) * n));
    const maxTileX = Math.min(n - 1, Math.floor(lonToNormX(visibleBounds.max_lon) * n));
    const minTileY = Math.max(0, Math.floor(latToNormY(visibleBounds.max_lat) * n));
    const maxTileY = Math.min(n - 1, Math.floor(latToNormY(visibleBounds.min_lat) * n));

    const tiles: Array<{ key: string; url: string; left: number; top: number; size: number }> = [];
    const cx = lonToNormX(centerLon);
    const cy = latToNormY(centerLat);

    for (let tx = minTileX; tx <= maxTileX; tx++) {
      for (let ty = minTileY; ty <= maxTileY; ty++) {
        if (tiles.length >= 64) break;
        const left = viewport.width / 2 + (tx / n - cx) * worldSize;
        const top = viewport.height / 2 + (ty / n - cy) * worldSize;
        tiles.push({
          key: `${tileZ}-${tx}-${ty}`,
          url: `https://tile.openstreetmap.org/${tileZ}/${tx}/${ty}.png`,
          left,
          top,
          size: tilePx + 0.5,
        });
      }
    }
    return tiles;
  }, [
    showOnlineTiles,
    zoom,
    worldSize,
    visibleBounds,
    centerLat,
    centerLon,
    viewport.width,
    viewport.height,
  ]);

  const getRelativePos = (e: React.MouseEvent): { x: number; y: number } => {
    const el = containerRef.current;
    if (!el) return { x: e.clientX, y: e.clientY };
    const rect = el.getBoundingClientRect();
    const left = rect.width > 0 ? rect.left : 0;
    const top = rect.height > 0 ? rect.top : 0;
    return { x: e.clientX - left, y: e.clientY - top };
  };

  const handleMouseDown = (e: React.MouseEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    // Ignore clicks starting on buttons/controls inside overlay
    if ((e.target as HTMLElement).closest('button, input, select, form')) return;

    const pos = getRelativePos(e);
    if (e.shiftKey || lassoMode) {
      e.preventDefault();
      setLassoDrag({ startX: pos.x, startY: pos.y, curX: pos.x, curY: pos.y });
      setSmartNotice(null);
    } else {
      setPanState({
        startX: pos.x,
        startY: pos.y,
        origLat: centerLat,
        origLon: centerLon,
      });
    }
  };

  const handleMouseMove = (e: React.MouseEvent<HTMLDivElement>) => {
    if (lassoDrag) {
      const pos = getRelativePos(e);
      setLassoDrag((prev) => (prev ? { ...prev, curX: pos.x, curY: pos.y } : null));
      return;
    }
    if (panState) {
      const pos = getRelativePos(e);
      const dx = pos.x - panState.startX;
      const dy = pos.y - panState.startY;
      const nextNx = lonToNormX(panState.origLon) - dx / worldSize;
      const nextNy = latToNormY(panState.origLat) - dy / worldSize;
      setCenterLon(normXToLon(nextNx));
      setCenterLat(normYToLat(nextNy));
    }
  };

  const finishInteraction = () => {
    if (lassoDrag) {
      const minX = Math.min(lassoDrag.startX, lassoDrag.curX);
      const maxX = Math.max(lassoDrag.startX, lassoDrag.curX);
      const minY = Math.min(lassoDrag.startY, lassoDrag.curY);
      const maxY = Math.max(lassoDrag.startY, lassoDrag.curY);
      setLassoDrag(null);
      if (maxX - minX >= 6 || maxY - minY >= 6) {
        const tl = pxToLatLon(minX, minY);
        const br = pxToLatLon(maxX, maxY);
        setSelectedBbox({
          min_lat: Math.min(tl.lat, br.lat),
          max_lat: Math.max(tl.lat, br.lat),
          min_lon: Math.min(tl.lon, br.lon),
          max_lon: Math.max(tl.lon, br.lon),
        });
        setSavingSmart(false);
        setSmartNotice(null);
        setLassoMode(false);
      }
    }
    if (panState) {
      setPanState(null);
    }
  };

  const handleWheel = (e: React.WheelEvent<HTMLDivElement>) => {
    e.preventDefault();
    const delta = e.deltaY < 0 ? 0.75 : -0.75;
    setZoom((z) => clamp(Number((z + delta).toFixed(2)), MIN_ZOOM, MAX_ZOOM));
  };

  const handleClusterClick = async (cluster: MapClusterOut) => {
    if (!cluster.is_cluster && cluster.asset_id !== null) {
      try {
        const detail = await apiClient.getAsset(cluster.asset_id);
        onOpenLoupeWithAssets([detail], 0);
      } catch {
        // Fallback to filtering by tight bbox around pin
        const pad = 0.05;
        onFilterByBbox(
          formatBboxQuery({
            min_lat: cluster.lat - pad,
            max_lat: cluster.lat + pad,
            min_lon: cluster.lon - pad,
            max_lon: cluster.lon + pad,
          }),
        );
      }
      return;
    }

    // Zoom into cluster (or filter if already at max zoom)
    if (zoom >= 13) {
      const [bMinLat, bMaxLat, bMinLon, bMaxLon] = cluster.bbox;
      onFilterByBbox(
        formatBboxQuery({
          min_lat: bMinLat,
          max_lat: bMaxLat,
          min_lon: bMinLon,
          max_lon: bMaxLon,
        }),
      );
      return;
    }

    setCenterLat(cluster.lat);
    setCenterLon(cluster.lon);
    setZoom((z) => clamp(Math.round(z + 2.5), MIN_ZOOM, MAX_ZOOM));
  };

  const handleSaveAreaSmartCollection = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedBbox || !smartName.trim()) return;
    const name = smartName.trim();
    const bboxStr = formatBboxQuery(selectedBbox);
    await apiClient.createCollection({
      name,
      kind: 'smart',
      smart_query_json: {
        match: 'all',
        rules: [{ field: 'bbox', op: 'eq', value: bboxStr }],
      },
    });
    setSmartName('');
    setSavingSmart(false);
    setSmartNotice(`Saved smart collection "${name}"`);
    onSavedSmartCollection?.();
  };

  const handleResetView = () => {
    setCenterLat(20);
    setCenterLon(0);
    setZoom(2);
    setSelectedBbox(null);
    setFocusedPin(null);
  };

  const clusters = clusterData?.clusters ?? [];

  // Compute screen box for active selectedBbox
  const selectedBoxRect = useMemo(() => {
    if (!selectedBbox) return null;
    const tl = latLonToPx(selectedBbox.max_lat, selectedBbox.min_lon);
    const br = latLonToPx(selectedBbox.min_lat, selectedBbox.max_lon);
    return {
      left: Math.min(tl.x, br.x),
      top: Math.min(tl.y, br.y),
      width: Math.max(4, Math.abs(br.x - tl.x)),
      height: Math.max(4, Math.abs(br.y - tl.y)),
    };
  }, [selectedBbox, latLonToPx]);

  return (
    <div
      className="flex flex-col h-full w-full bg-[var(--mm-bg)] text-[var(--mm-fg)] select-none"
      data-testid="map-view"
    >
      {/* Top Toolbar */}
      <header className="shrink-0 min-h-11 px-4 py-1.5 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/75 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2.5">
          <Globe className="w-4 h-4 text-[var(--mm-accent)]" />
          <h1 className="text-sm font-semibold">Photo Map</h1>
          {clusterData && (
            <span
              data-testid="map-geotagged-count"
              className="font-mono-tabular text-xs text-[var(--mm-fg-muted)]"
            >
              {clusterData.total_in_viewport.toLocaleString()} in view ·{' '}
              {clusterData.total_geotagged.toLocaleString()} with GPS
            </span>
          )}
          <span
            data-testid="map-tile-mode-badge"
            className={`inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] font-medium rounded border ${
              showOnlineTiles
                ? 'border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)]'
                : 'border-[var(--mm-success)]/40 bg-[var(--mm-success)]/12 text-[var(--mm-success)]'
            }`}
          >
            {showOnlineTiles ? (
              <>
                <Layers className="w-2.5 h-2.5" />
                <span>Online Tiles</span>
              </>
            ) : (
              <>
                <WifiOff className="w-2.5 h-2.5" />
                <span>100% Offline Map</span>
              </>
            )}
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-2 text-xs">
          {/* Library Filter */}
          {libraries.length > 0 && (
            <select
              aria-label="Filter map by library"
              value={libraryId ?? ''}
              onChange={(e) => setLibraryId(e.target.value ? Number(e.target.value) : null)}
              className="h-7 px-2 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
            >
              <option value="">All Libraries</option>
              {libraries.map((lib) => (
                <option key={lib.id} value={lib.id}>
                  {lib.name}
                </option>
              ))}
            </select>
          )}

          {/* Year Range */}
          <div className="flex items-center gap-1">
            <input
              type="number"
              aria-label="Map Year From"
              placeholder="From"
              value={yearMin ?? ''}
              onChange={(e) => setYearMin(e.target.value ? Number(e.target.value) : null)}
              className="w-16 h-7 px-1.5 font-mono-tabular text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
            />
            <span className="text-[var(--mm-fg-muted)]">–</span>
            <input
              type="number"
              aria-label="Map Year To"
              placeholder="To"
              value={yearMax ?? ''}
              onChange={(e) => setYearMax(e.target.value ? Number(e.target.value) : null)}
              className="w-16 h-7 px-1.5 font-mono-tabular text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
            />
          </div>

          {/* Draw Area (Lasso) Toggle */}
          <button
            type="button"
            aria-pressed={lassoMode}
            onClick={() => setLassoMode((v) => !v)}
            title="Hold Shift and drag on the map, or click here to draw a selection box"
            className={`inline-flex items-center gap-1.5 px-2.5 h-7 text-xs font-medium border mm-radius transition-colors ${
              lassoMode
                ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/20 text-[var(--mm-accent)]'
                : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:border-[var(--mm-accent)]/60'
            }`}
          >
            <SquareDashedMousePointer className="w-3.5 h-3.5" />
            <span>Select Area (Shift+Drag)</span>
          </button>
        </div>
      </header>

      {/* Selected Lasso Action Banner */}
      {selectedBbox && (
        <div
          data-testid="map-lasso-action-bar"
          className="shrink-0 px-4 py-2 border-b border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/10 flex flex-wrap items-center justify-between gap-2 text-xs"
        >
          <div className="flex items-center gap-2 font-mono-tabular text-[11px]">
            <Crosshair className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
            <span className="font-sans font-medium text-[var(--mm-fg)]">Selected Area:</span>
            <span className="text-[var(--mm-fg-muted)]">
              {formatCoord(selectedBbox.min_lat, 'N', 'S')} –{' '}
              {formatCoord(selectedBbox.max_lat, 'N', 'S')},{' '}
              {formatCoord(selectedBbox.min_lon, 'E', 'W')} –{' '}
              {formatCoord(selectedBbox.max_lon, 'E', 'W')}
            </span>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => onFilterByBbox(formatBboxQuery(selectedBbox))}
              className="inline-flex items-center gap-1.5 px-3 py-1 text-xs font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 mm-radius"
            >
              <MapPin className="w-3.5 h-3.5" />
              <span>Show Photos in Area</span>
            </button>

            <button
              type="button"
              onClick={() => setSavingSmart((s) => !s)}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] mm-radius"
            >
              <BookmarkPlus className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
              <span>Save Area as Smart Collection</span>
            </button>

            <button
              type="button"
              onClick={() => {
                setSelectedBbox(null);
                setSavingSmart(false);
                setSmartNotice(null);
              }}
              aria-label="Clear selected map area"
              className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          </div>

          {savingSmart && (
            <form
              onSubmit={(e) => void handleSaveAreaSmartCollection(e)}
              className="w-full flex items-center gap-2 pt-2 mt-1 border-t border-[var(--mm-border)]/60"
            >
              <input
                type="text"
                value={smartName}
                onChange={(e) => setSmartName(e.target.value)}
                placeholder="Smart collection name (e.g. Kyoto Temple District)…"
                aria-label="Map area smart collection name"
                className="flex-1 h-7 px-2.5 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
              />
              <button
                type="submit"
                disabled={!smartName.trim()}
                className="px-3 h-7 text-xs font-medium bg-[var(--mm-accent)] text-[#11121a] disabled:opacity-40 mm-radius"
              >
                Save Collection
              </button>
            </form>
          )}

          {smartNotice && (
            <div className="w-full text-[11px] text-[var(--mm-success)]">{smartNotice}</div>
          )}
        </div>
      )}

      {/* Interactive Map Canvas */}
      <div
        ref={containerRef}
        data-testid="map-canvas"
        onMouseDown={handleMouseDown}
        onMouseMove={handleMouseMove}
        onMouseUp={finishInteraction}
        onMouseLeave={finishInteraction}
        onWheel={handleWheel}
        className={`flex-1 relative overflow-hidden bg-[#0c0e14] ${
          lassoMode ? 'cursor-crosshair' : panState ? 'cursor-grabbing' : 'cursor-grab'
        }`}
      >
        {/* Optional Opt-In Online Tile Layer (Strictly off by default and blocked in Offline Mode) */}
        {showOnlineTiles && (
          <div className="absolute inset-0 pointer-events-none opacity-65">
            {onlineTiles.map((t) => (
              <img
                key={t.key}
                src={t.url}
                alt=""
                draggable={false}
                style={{
                  position: 'absolute',
                  left: `${t.left}px`,
                  top: `${t.top}px`,
                  width: `${t.size}px`,
                  height: `${t.size}px`,
                }}
              />
            ))}
          </div>
        )}

        {/* Pure Offline Vector Graticule + Continent Coastlines SVG */}
        <svg
          width="100%"
          height="100%"
          viewBox={`0 0 ${viewport.width} ${viewport.height}`}
          className="absolute inset-0 w-full h-full pointer-events-none"
          aria-hidden="true"
        >
          {/* Graticule Grid */}
          {graticule.latLines.map((line) => (
            <g key={`lat-${line.lat}`}>
              <line
                x1={0}
                y1={line.y}
                x2={viewport.width}
                y2={line.y}
                stroke="var(--mm-border)"
                strokeOpacity={line.lat === 0 ? 0.5 : 0.25}
                strokeDasharray={line.lat === 0 ? '4 4' : undefined}
                strokeWidth={1}
              />
              <text
                x={8}
                y={line.y - 4}
                fill="var(--mm-fg-muted)"
                fillOpacity={0.55}
                fontSize={10}
                fontFamily="monospace"
              >
                {line.lat === 0 ? '0°' : `${Math.abs(line.lat)}°${line.lat > 0 ? 'N' : 'S'}`}
              </text>
            </g>
          ))}
          {graticule.lonLines.map((line) => (
            <g key={`lon-${line.lon}`}>
              <line
                x1={line.x}
                y1={0}
                x2={line.x}
                y2={viewport.height}
                stroke="var(--mm-border)"
                strokeOpacity={line.lon === 0 ? 0.45 : 0.22}
                strokeWidth={1}
              />
              <text
                x={line.x + 4}
                y={viewport.height - 8}
                fill="var(--mm-fg-muted)"
                fillOpacity={0.55}
                fontSize={10}
                fontFamily="monospace"
              >
                {line.lon === 0 ? '0°' : `${Math.abs(line.lon)}°${line.lon > 0 ? 'E' : 'W'}`}
              </text>
            </g>
          ))}

          {/* Offline Vector Continents */}
          {!showOnlineTiles &&
            continentPaths.map((d, idx) => (
              <path
                key={idx}
                d={d}
                fill="var(--mm-bg-elevated)"
                fillOpacity={0.85}
                stroke="var(--mm-border)"
                strokeOpacity={0.9}
                strokeWidth={1.2}
                strokeLinejoin="round"
              />
            ))}
        </svg>

        {/* Active Lasso Drag Preview Rectangle */}
        {lassoDrag && (
          <div
            data-testid="map-lasso-rect"
            style={{
              left: `${Math.min(lassoDrag.startX, lassoDrag.curX)}px`,
              top: `${Math.min(lassoDrag.startY, lassoDrag.curY)}px`,
              width: `${Math.abs(lassoDrag.curX - lassoDrag.startX)}px`,
              height: `${Math.abs(lassoDrag.curY - lassoDrag.startY)}px`,
            }}
            className="absolute z-20 border-2 border-dashed border-[var(--mm-accent)] bg-[var(--mm-accent)]/18 pointer-events-none"
          />
        )}

        {/* Persisted Selected Geographic Area Box */}
        {selectedBoxRect && !lassoDrag && (
          <div
            data-testid="map-selected-area-box"
            style={{
              left: `${selectedBoxRect.left}px`,
              top: `${selectedBoxRect.top}px`,
              width: `${selectedBoxRect.width}px`,
              height: `${selectedBoxRect.height}px`,
            }}
            className="absolute z-10 border-2 border-[var(--mm-accent)] bg-[var(--mm-accent)]/14 pointer-events-none"
          />
        )}

        {/* Thumbnail-Circle Cluster & Pin Markers */}
        <div className="absolute inset-0 pointer-events-none">
          {focusedPin && (() => {
            const { x, y } = latLonToPx(focusedPin.lat, focusedPin.lon);
            if (x < -40 || x > viewport.width + 40 || y < -40 || y > viewport.height + 40) {
              return null;
            }
            return (
              <div
                data-testid="map-focused-pin"
                style={{
                  left: `${x}px`,
                  top: `${y}px`,
                  transform: 'translate(-50%, -50%)',
                }}
                className="absolute z-15 pointer-events-none flex items-center justify-center"
              >
                <span className="w-10 h-10 rounded-full border-2 border-[var(--mm-accent)] bg-[var(--mm-accent)]/20 animate-ping absolute" />
                <span className="w-3.5 h-3.5 rounded-full border-2 border-white bg-[var(--mm-accent)] shadow-lg" />
              </div>
            );
          })()}
          {clusters.map((cluster) => {
            const { x, y } = latLonToPx(cluster.lat, cluster.lon);
            if (x < -80 || x > viewport.width + 80 || y < -80 || y > viewport.height + 80) {
              return null;
            }
            const sizePx = cluster.is_cluster
              ? Math.min(60, 40 + Math.min(20, Math.floor(Math.log10(Math.max(1, cluster.count)) * 8)))
              : 38;

            return (
              <button
                key={cluster.id}
                type="button"
                data-testid={`map-cluster-${cluster.id}`}
                onClick={() => void handleClusterClick(cluster)}
                style={{
                  left: `${x}px`,
                  top: `${y}px`,
                  transform: 'translate(-50%, -50%)',
                }}
                title={
                  cluster.place_label
                    ? `${cluster.place_label} (${cluster.count} ${cluster.count === 1 ? 'photo' : 'photos'})`
                    : `${cluster.count} ${cluster.count === 1 ? 'photo' : 'photos'}`
                }
                className="group absolute pointer-events-auto flex flex-col items-center focus:outline-none z-10 hover:z-20"
              >
                <div
                  style={{ width: `${sizePx}px`, height: `${sizePx}px` }}
                  className="relative rounded-full overflow-hidden border-2 border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] shadow-lg transition-transform duration-150 group-hover:scale-110"
                >
                  {cluster.cover_micro_url ? (
                    <img
                      src={cluster.cover_micro_url}
                      alt={cluster.place_label ?? 'Photo cluster'}
                      className="w-full h-full object-cover"
                    />
                  ) : (
                    <div className="w-full h-full flex items-center justify-center text-[var(--mm-accent)]">
                      <MapPin className="w-4 h-4" />
                    </div>
                  )}
                </div>

                {/* Count Badge */}
                {cluster.count > 1 && (
                  <span className="absolute -top-1.5 -right-1.5 min-w-5 px-1.5 py-0.5 text-[10px] font-mono-tabular font-bold rounded-full bg-[var(--mm-accent)] text-[#11121a] shadow">
                    {cluster.count.toLocaleString()}
                  </span>
                )}

                {/* Place Name Pill */}
                {cluster.place_label && (
                  <span className="mt-1 px-1.5 py-0.5 text-[10px] font-medium bg-black/80 text-white border border-white/15 rounded whitespace-nowrap max-w-[140px] truncate shadow">
                    {cluster.place_label}
                  </span>
                )}
              </button>
            );
          })}
        </div>

        {/* Empty / Error / Loading Overlay Notices */}
        {error && (
          <div className="absolute top-3 left-1/2 -translate-x-1/2 z-30 px-3 py-1.5 text-xs border border-[var(--mm-danger)]/50 bg-[var(--mm-bg-elevated)] text-[var(--mm-danger)] mm-radius shadow-lg">
            {error}
          </div>
        )}

        {!loading && !error && clusterData && clusterData.total_geotagged === 0 && (
          <div className="absolute inset-0 flex items-center justify-center pointer-events-none p-4">
            <div className="max-w-sm p-5 border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/95 mm-radius text-center space-y-2 shadow-xl">
              <Compass className="w-6 h-6 text-[var(--mm-accent)] mx-auto" />
              <p className="text-sm font-medium">No geotagged photos yet</p>
              <p className="text-xs text-[var(--mm-fg-muted)]">
                Photos with GPS coordinates will automatically appear here on your offline world
                map.
              </p>
            </div>
          </div>
        )}

        {/* Bottom-Right Zoom & Reset Controls */}
        <div className="absolute bottom-4 right-4 z-20 flex flex-col gap-1 bg-[var(--mm-bg-elevated)]/95 border border-[var(--mm-border)] p-1 mm-radius shadow-xl">
          <button
            type="button"
            onClick={() => setZoom((z) => clamp(Math.round(z + 1), MIN_ZOOM, MAX_ZOOM))}
            aria-label="Zoom in"
            title="Zoom in"
            className="w-7 h-7 flex items-center justify-center hover:bg-[var(--mm-bg)] text-[var(--mm-fg)] rounded"
          >
            <Plus className="w-4 h-4" />
          </button>
          <div
            data-testid="map-zoom-level"
            className="text-[10px] font-mono-tabular text-center text-[var(--mm-fg-muted)] py-0.5 border-y border-[var(--mm-border)]/60"
          >
            z{roundedZoom}
          </div>
          <button
            type="button"
            onClick={() => setZoom((z) => clamp(Math.round(z - 1), MIN_ZOOM, MAX_ZOOM))}
            aria-label="Zoom out"
            title="Zoom out"
            className="w-7 h-7 flex items-center justify-center hover:bg-[var(--mm-bg)] text-[var(--mm-fg)] rounded"
          >
            <Minus className="w-4 h-4" />
          </button>
          <button
            type="button"
            onClick={handleResetView}
            aria-label="Reset map view"
            title="Reset world view"
            className="w-7 h-7 flex items-center justify-center hover:bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] rounded border-t border-[var(--mm-border)]/60 mt-0.5 pt-0.5"
          >
            <RotateCcw className="w-3.5 h-3.5" />
          </button>
        </div>

        {/* Bottom-Left Tip */}
        <div className="absolute bottom-4 left-4 z-10 px-2.5 py-1 text-[10px] bg-[var(--mm-bg-elevated)]/90 border border-[var(--mm-border)]/80 text-[var(--mm-fg-muted)] mm-radius pointer-events-none">
          Drag to pan · Scroll to zoom · Hold <kbd className="font-mono-tabular text-[var(--mm-fg)]">Shift</kbd> + drag to select an area
        </div>
      </div>
    </div>
  );
}
