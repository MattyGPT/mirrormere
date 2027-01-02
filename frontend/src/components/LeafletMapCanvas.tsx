import { type MutableRefObject, useEffect, useRef, useState } from 'react';
import L from 'leaflet';
import 'leaflet/dist/leaflet.css';
import type { MapClusterOut } from '../api/types';

export type MapLayerStyle = 'dark' | 'streets' | 'satellite' | 'terrain' | 'offline';

export interface MapBoundsChange {
  min_lat: number;
  max_lat: number;
  min_lon: number;
  max_lon: number;
  zoom: number;
  centerLat: number;
  centerLon: number;
}

export interface MapCandidatePin {
  id: string;
  lat: number;
  lon: number;
  label: string;
  confidence?: number;
  active?: boolean;
}

export interface MapRoutePoint {
  lat: number;
  lon: number;
  label?: string;
}

export interface DeclutteredCluster extends MapClusterOut {
  mergedCount: number;
  mergedIds: string[];
  mergedClusters: MapClusterOut[];
}

export interface LeafletMapCanvasHandle {
  containerPointToLatLng: (x: number, y: number) => { lat: number; lon: number } | null;
  latLngToContainerPoint: (lat: number, lon: number) => { x: number; y: number } | null;
  projectScreenPolygon: (points: Array<[number, number]>) => Array<[number, number]>;
  getContainerRect: () => DOMRect | null;
  getZoom: () => number | null;
  getMap: () => L.Map | null;
}

export interface LeafletMapCanvasProps {
  centerLat: number;
  centerLon: number;
  zoom: number;
  layerStyle: MapLayerStyle;
  allowOnlineTiles: boolean;
  interactive?: boolean;
  compact?: boolean;
  clusters?: MapClusterOut[];
  onClusterClick?: (cluster: MapClusterOut) => void;
  highlightedClusterId?: string | null;
  onClusterHover?: (cluster: MapClusterOut | null) => void;
  declutterMinDistancePx?: number;
  mapHandleRef?: MutableRefObject<LeafletMapCanvasHandle | null>;
  selectedPin?: { lat: number; lon: number; label?: string } | null;
  draggablePin?: boolean;
  onPinChange?: (lat: number, lon: number) => void;
  candidatePins?: MapCandidatePin[];
  onCandidatePinClick?: (pin: MapCandidatePin) => void;
  routePoints?: MapRoutePoint[];
  onBoundsChange?: (bounds: MapBoundsChange) => void;
  flyToSeq?: number;
  className?: string;
  testId?: string;
}

const MAX_WEB_MERCATOR_LAT = 85.05112878;
const DEFAULT_DECLUTTER_MIN_DISTANCE_PX = 54;

/** Convert geographic latitude (degrees) to Web Mercator (EPSG:3857) Y coordinate (radians). */
export function mercatorYFromLat(lat: number): number {
  const clamped = Math.max(-MAX_WEB_MERCATOR_LAT, Math.min(MAX_WEB_MERCATOR_LAT, lat));
  const rad = (clamped * Math.PI) / 180;
  return Math.log(Math.tan(Math.PI / 4 + rad / 2));
}

/** Convert Web Mercator (EPSG:3857) Y coordinate (radians) back to geographic latitude (degrees). */
export function latFromMercatorY(y: number): number {
  return ((2 * Math.atan(Math.exp(y)) - Math.PI / 2) * 180) / Math.PI;
}

/**
 * Fallback Web Mercator projection from viewport container pixels to [lat, lon]
 * used ONLY when no live Leaflet map instance is available (e.g. offline/jsdom mocks).
 */
export function projectViewportPointMercator(
  px: number,
  py: number,
  width: number,
  height: number,
  bounds: { min_lat: number; max_lat: number; min_lon: number; max_lon: number },
): { lat: number; lon: number } {
  const safeW = width > 10 ? width : 1000;
  const safeH = height > 10 ? height : 600;
  const fracX = Math.max(0, Math.min(1, px / safeW));
  const fracY = Math.max(0, Math.min(1, py / safeH));
  const lon = bounds.min_lon + fracX * (bounds.max_lon - bounds.min_lon);
  const yMax = mercatorYFromLat(bounds.max_lat);
  const yMin = mercatorYFromLat(bounds.min_lat);
  const mercY = yMax - fracY * (yMax - yMin);
  const lat = latFromMercatorY(mercY);
  return {
    lat: Math.max(-85, Math.min(85, lat)),
    lon: Math.max(-180, Math.min(180, lon)),
  };
}

function mergeClusterBboxes(
  a: MapClusterOut,
  b: MapClusterOut,
): [number, number, number, number] {
  const aBbox: [number, number, number, number] =
    Array.isArray(a.bbox) && a.bbox.length === 4 ? a.bbox : [a.lat, a.lat, a.lon, a.lon];
  const bBbox: [number, number, number, number] =
    Array.isArray(b.bbox) && b.bbox.length === 4 ? b.bbox : [b.lat, b.lat, b.lon, b.lon];
  return [
    Math.min(aBbox[0], bBbox[0], a.lat, b.lat),
    Math.max(aBbox[1], bBbox[1], a.lat, b.lat),
    Math.min(aBbox[2], bBbox[2], a.lon, b.lon),
    Math.max(aBbox[3], bBbox[3], a.lon, b.lon),
  ];
}

/**
 * Screen-space decluttering for cluster pins at the given Web Mercator zoom.
 * Tightly overlapping pins within `minDistancePx` pixels are cleanly merged into the
 * highest-count anchor pin so badges never stack unreadably on top of each other.
 */
export function declutterClusters(
  clusters: MapClusterOut[],
  zoom: number,
  minDistancePx: number = DEFAULT_DECLUTTER_MIN_DISTANCE_PX,
): DeclutteredCluster[] {
  if (clusters.length === 0) return [];
  if (minDistancePx <= 0 || clusters.length === 1) {
    return clusters.map((c) => ({
      ...c,
      bbox:
        Array.isArray(c.bbox) && c.bbox.length === 4
          ? ([...c.bbox] as [number, number, number, number])
          : [c.lat, c.lat, c.lon, c.lon],
      mergedCount: 1,
      mergedIds: [c.id],
      mergedClusters: [c],
    }));
  }

  const safeZoom = Number.isFinite(zoom) ? zoom : 2;
  const ordered = [...clusters].sort((a, b) => {
    if (b.count !== a.count) return b.count - a.count;
    return String(a.id).localeCompare(String(b.id));
  });

  const placed: Array<{ item: DeclutteredCluster; px: number; py: number }> = [];

  for (const cl of ordered) {
    const pt = L.CRS.EPSG3857.latLngToPoint(L.latLng(cl.lat, cl.lon), safeZoom);
    let nearest: { item: DeclutteredCluster; px: number; py: number } | null = null;
    let nearestDist = Infinity;

    for (const candidate of placed) {
      const dist = Math.hypot(pt.x - candidate.px, pt.y - candidate.py);
      if (dist < minDistancePx && dist < nearestDist) {
        nearest = candidate;
        nearestDist = dist;
      }
    }

    if (nearest) {
      const target = nearest.item;
      target.count += cl.count;
      target.is_cluster = true;
      target.asset_id = null;
      target.bbox = mergeClusterBboxes(target, cl);
      target.mergedCount += 1;
      target.mergedIds.push(cl.id);
      target.mergedClusters.push(cl);
      if (!target.cover_micro_url && cl.cover_micro_url) {
        target.cover_micro_url = cl.cover_micro_url;
      }
      if (!target.place_label && cl.place_label) {
        target.place_label = cl.place_label;
      }
    } else {
      placed.push({
        item: {
          ...cl,
          bbox:
            Array.isArray(cl.bbox) && cl.bbox.length === 4
              ? ([...cl.bbox] as [number, number, number, number])
              : [cl.lat, cl.lat, cl.lon, cl.lon],
          mergedCount: 1,
          mergedIds: [cl.id],
          mergedClusters: [cl],
        },
        px: pt.x,
        py: pt.y,
      });
    }
  }

  return placed.map((p) => p.item);
}

interface TileConfig {
  url: string;
  labelUrl?: string;
  attribution: string;
  maxZoom: number;
  maxNativeZoom: number;
}

const TILE_LAYERS: Record<Exclude<MapLayerStyle, 'offline'>, TileConfig> = {
  dark: {
    url: '/api/geo/tiles/dark/{z}/{x}/{y}',
    labelUrl: '/api/geo/tiles/dark_labels/{z}/{x}/{y}',
    attribution: 'Tiles &copy; Esri &mdash; Dark Gray Canvas',
    maxZoom: 19,
    maxNativeZoom: 16,
  },
  streets: {
    url: '/api/geo/tiles/streets/{z}/{x}/{y}',
    attribution: 'Tiles &copy; Esri &mdash; World Street Map',
    maxZoom: 19,
    maxNativeZoom: 18,
  },
  satellite: {
    url: '/api/geo/tiles/satellite/{z}/{x}/{y}',
    labelUrl: '/api/geo/tiles/satellite_labels/{z}/{x}/{y}',
    attribution: 'Tiles &copy; Esri &mdash; World Imagery',
    maxZoom: 19,
    maxNativeZoom: 18,
  },
  terrain: {
    url: '/api/geo/tiles/terrain/{z}/{x}/{y}',
    attribution: 'Tiles &copy; Esri &mdash; World Topo',
    maxZoom: 19,
    maxNativeZoom: 18,
  },
};

// Detailed offline world vector landmass GeoJSON-style polygons [lat, lon] for zero-network fallback
const OFFLINE_LANDMASS_RINGS: Array<Array<[number, number]>> = [
  // North America
  [
    [66, -168], [70, -160], [70, -140], [70, -125], [68, -110], [68, -95],
    [64, -82], [53, -78], [58, -64], [52, -55], [45, -60], [42, -70],
    [35, -75], [25, -81], [30, -83], [29, -90], [26, -97], [19, -96],
    [21, -88], [15, -83], [9, -78], [10, -84], [15, -92], [20, -105],
    [24, -110], [32, -117], [40, -124], [49, -125], [57, -135], [61, -150],
    [58, -162], [66, -168],
  ],
  // Greenland
  [[60, -52], [60, -42], [68, -32], [74, -20], [81, -22], [82, -45], [78, -62], [70, -58], [60, -52]],
  // South America
  [
    [9, -78], [11, -72], [10, -62], [1, -50], [-6, -35], [-14, -38],
    [-22, -41], [-28, -48], [-35, -54], [-42, -64], [-54, -68], [-52, -74],
    [-40, -73], [-30, -71], [-18, -70], [-5, -81], [2, -79], [9, -78],
  ],
  // Europe
  [
    [37, -9], [43, -9], [43, -2], [48, -4], [51, 2], [54, 8], [58, 10],
    [61, 5], [69, 15], [71, 28], [66, 40], [58, 42], [47, 38], [41, 29],
    [38, 24], [40, 16], [44, 12], [43, 6], [39, 0], [36, -5], [37, -9],
  ],
  // UK & Ireland
  [[50, -6], [51, 1], [55, 1], [58, -3], [57, -6], [53, -5], [50, -6]],
  // Africa
  [
    [15, -17], [22, -16], [31, -10], [35, -5], [37, 10], [33, 12], [32, 24],
    [31, 32], [22, 38], [12, 43], [11, 51], [0, 42], [-10, 40], [-24, 35],
    [-33, 28], [-34, 18], [-24, 15], [-12, 12], [-2, 9], [4, 9], [6, 2],
    [5, -8], [11, -15], [15, -17],
  ],
  // Asia
  [
    [41, 29], [42, 40], [38, 44], [30, 48], [23, 58], [25, 67], [18, 73],
    [8, 77], [16, 82], [22, 89], [16, 97], [2, 101], [10, 104], [13, 109],
    [21, 108], [24, 121], [31, 122], [38, 120], [35, 128], [42, 130],
    [50, 140], [58, 142], [62, 160], [66, 174], [70, 165], [72, 135],
    [74, 105], [72, 78], [69, 58], [66, 42], [56, 42], [46, 48], [46, 38], [41, 29],
  ],
  // Japan
  [[31, 130], [33, 133], [35, 139], [41, 141], [44, 145], [45, 141], [39, 139], [35, 135], [33, 130], [31, 130]],
  // Australia
  [
    [-22, 114], [-17, 122], [-12, 131], [-12, 136], [-11, 142], [-19, 146],
    [-27, 153], [-37, 150], [-38, 141], [-35, 135], [-32, 128], [-34, 115], [-26, 113], [-22, 114],
  ],
  // New Zealand
  [[-46, 167], [-44, 171], [-41, 174], [-37, 178], [-35, 174], [-40, 172], [-44, 168], [-46, 167]],
];

function escapeHtml(text: string | null | undefined): string {
  return String(text ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function buildClusterIcon(cluster: DeclutteredCluster, highlighted = false): L.DivIcon {
  const count = cluster.count;
  const size = count >= 1000 ? 56 : count >= 100 ? 50 : count > 1 ? 44 : 38;
  const clusterId = escapeHtml(
    (cluster as unknown as { id?: string; cluster_id?: string }).id ??
      (cluster as unknown as { cluster_id?: string }).cluster_id ??
      `${cluster.lat}_${cluster.lon}`,
  );

  // Build concise label; if distinct named clusters merged, add "+N" suffix and full tooltip
  const distinctLabels = Array.from(
    new Set(
      cluster.mergedClusters
        .map((c) => c.place_label?.trim())
        .filter((lbl): lbl is string => Boolean(lbl)),
    ),
  );
  const rawLabel =
    distinctLabels.length > 1
      ? `${distinctLabels[0]} +${distinctLabels.length - 1}`
      : (cluster.place_label ?? '');
  const label = rawLabel ? escapeHtml(rawLabel) : '';
  const tooltip =
    distinctLabels.length > 1
      ? escapeHtml(`${distinctLabels.join(', ')} (${count} photos)`)
      : escapeHtml(rawLabel ? `${rawLabel} (${count})` : `${count} photos`);

  const thumb = cluster.cover_micro_url
    ? `<img src="${escapeHtml(cluster.cover_micro_url)}" alt="" style="width:100%;height:100%;object-fit:cover;border-radius:9999px;display:block;" />`
    : `<div style="width:100%;height:100%;border-radius:9999px;background:#24283b;"></div>`;
  const badgeBg = highlighted ? '#9ece6a' : '#7aa2f7';
  const badge =
    count > 1
      ? `<span style="position:absolute;top:-5px;right:-7px;min-width:20px;height:18px;padding:0 5px;border-radius:9999px;background:${badgeBg};color:#0f111a;font-size:10px;font-weight:700;display:flex;align-items:center;justify-content:center;border:1.5px solid #0f111a;font-family:ui-monospace,monospace;">${count >= 1000 ? `${(count / 1000).toFixed(1)}k` : count}</span>`
      : '';
  const borderColor = highlighted ? '#9ece6a' : '#7aa2f7';
  const ringShadow = highlighted
    ? '0 0 0 6px rgba(158,206,106,0.45), 0 6px 20px rgba(0,0,0,0.75)'
    : '0 4px 14px rgba(0,0,0,0.55)';
  const scaleTransform = highlighted ? 'translate(-50%,-50%) scale(1.14)' : 'translate(-50%,-50%)';
  const captionBorder = highlighted ? 'rgba(158,206,106,0.85)' : 'rgba(122,162,247,0.35)';
  const caption = label
    ? `<div style="margin-top:3px;max-width:136px;padding:1px 6px;border-radius:9999px;background:rgba(15,17,26,0.92);border:1px solid ${captionBorder};color:${highlighted ? '#ffffff' : '#e2e8f0'};font-size:10px;font-weight:${highlighted ? 600 : 500};white-space:nowrap;overflow:hidden;text-overflow:ellipsis;text-align:center;">${label}</div>`
    : '';

  return L.divIcon({
    className: 'mm-leaflet-cluster-icon',
    html: `<button type="button" data-testid="map-cluster-${clusterId}" data-highlighted="${highlighted ? 'true' : 'false'}" data-decluttered-count="${cluster.mergedCount}" data-merged-ids="${escapeHtml(cluster.mergedIds.join(','))}" title="${tooltip}" style="display:flex;flex-direction:column;align-items:center;transform:${scaleTransform};transition:transform 120ms ease;cursor:pointer;background:transparent;border:none;padding:0;">
      <div style="position:relative;width:${size}px;height:${size}px;border-radius:9999px;border:2.5px solid ${borderColor};box-shadow:${ringShadow};background:#151722;">
        ${thumb}
        ${badge}
      </div>
      ${caption}
    </button>`,
    iconSize: [0, 0],
    iconAnchor: [0, 0],
  });
}

function buildSelectedPinIcon(label?: string): L.DivIcon {
  const caption = label
    ? `<div style="margin-top:4px;max-width:180px;padding:2px 8px;border-radius:9999px;background:rgba(15,17,26,0.92);border:1px solid #7aa2f7;color:#ffffff;font-size:11px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;box-shadow:0 2px 10px rgba(0,0,0,0.5);">${escapeHtml(label)}</div>`
    : '';
  return L.divIcon({
    className: 'mm-leaflet-pin-icon',
    html: `<div data-testid="map-focused-pin" style="display:flex;flex-direction:column;align-items:center;transform:translate(-50%,-50%);">
      <div style="position:relative;width:24px;height:24px;border-radius:9999px;background:#7aa2f7;border:3px solid #0f111a;box-shadow:0 0 0 6px rgba(122,162,247,0.28), 0 4px 12px rgba(0,0,0,0.6);"></div>
      ${caption}
    </div>`,
    iconSize: [0, 0],
    iconAnchor: [0, 0],
  });
}

function buildCandidatePinIcon(pin: MapCandidatePin): L.DivIcon {
  const pct = pin.confidence != null ? `${Math.round(pin.confidence * 100)}%` : '';
  const color = pin.active ? '#9ece6a' : '#e0af68';
  return L.divIcon({
    className: 'mm-leaflet-candidate-icon',
    html: `<div style="display:flex;flex-direction:column;align-items:center;transform:translate(-50%,-50%);cursor:pointer;">
      <div style="width:18px;height:18px;border-radius:9999px;background:${color};border:2.5px solid #0f111a;box-shadow:0 0 0 5px ${pin.active ? 'rgba(158,206,106,0.32)' : 'rgba(224,175,104,0.25)'},0 3px 10px rgba(0,0,0,0.55);"></div>
      <div style="margin-top:3px;max-width:160px;padding:1px 7px;border-radius:9999px;background:rgba(15,17,26,0.92);border:1px solid ${color};color:${color};font-size:10px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${escapeHtml(pin.label)}${pct ? ` · ${pct}` : ''}</div>
    </div>`,
    iconSize: [0, 0],
    iconAnchor: [0, 0],
  });
}

export function LeafletMapCanvas({
  centerLat,
  centerLon,
  zoom,
  layerStyle,
  allowOnlineTiles,
  interactive = true,
  compact = false,
  clusters = [],
  onClusterClick,
  highlightedClusterId = null,
  onClusterHover,
  declutterMinDistancePx = DEFAULT_DECLUTTER_MIN_DISTANCE_PX,
  mapHandleRef,
  selectedPin = null,
  draggablePin = false,
  onPinChange,
  candidatePins = [],
  onCandidatePinClick,
  routePoints = [],
  onBoundsChange,
  flyToSeq = 0,
  className = '',
  testId = 'leaflet-map-canvas',
}: LeafletMapCanvasProps) {
  const hostRef = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<L.Map | null>(null);
  const tileLayerRef = useRef<L.TileLayer | null>(null);
  const labelLayerRef = useRef<L.TileLayer | null>(null);
  const offlineGroupRef = useRef<L.LayerGroup | null>(null);
  const clusterGroupRef = useRef<L.LayerGroup | null>(null);
  const clusterMarkersRef = useRef<Array<{ marker: L.Marker; cluster: DeclutteredCluster }>>([]);
  const candidateGroupRef = useRef<L.LayerGroup | null>(null);
  const routeGroupRef = useRef<L.LayerGroup | null>(null);
  const selectedMarkerRef = useRef<L.Marker | null>(null);
  const [liveZoom, setLiveZoom] = useState<number>(zoom);

  const onPinChangeRef = useRef(onPinChange);
  onPinChangeRef.current = onPinChange;
  const onBoundsChangeRef = useRef(onBoundsChange);
  onBoundsChangeRef.current = onBoundsChange;
  const onClusterClickRef = useRef(onClusterClick);
  onClusterClickRef.current = onClusterClick;
  const onClusterHoverRef = useRef(onClusterHover);
  onClusterHoverRef.current = onClusterHover;
  const onCandidatePinClickRef = useRef(onCandidatePinClick);
  onCandidatePinClickRef.current = onCandidatePinClick;
  const highlightedClusterIdRef = useRef(highlightedClusterId);
  highlightedClusterIdRef.current = highlightedClusterId;
  const mapHandleRefObj = useRef(mapHandleRef);
  mapHandleRefObj.current = mapHandleRef;

  const lastFlySeqRef = useRef(flyToSeq);

  // Initialize Leaflet map once
  useEffect(() => {
    const el = hostRef.current;
    if (!el) return;

    let map: L.Map;
    try {
      map = L.map(el, {
        center: [centerLat, centerLon],
        zoom,
        zoomControl: false,
        attributionControl: !compact,
        dragging: interactive,
        scrollWheelZoom: interactive,
        doubleClickZoom: interactive,
        boxZoom: false,
        keyboard: false,
        worldCopyJump: true,
        minZoom: 2,
        maxZoom: 18,
      });
    } catch {
      return;
    }

    mapRef.current = map;
    setLiveZoom(map.getZoom());

    const containerPointToLatLng = (x: number, y: number): { lat: number; lon: number } | null => {
      if (typeof map.containerPointToLatLng !== 'function') return null;
      try {
        const ll = map.containerPointToLatLng(L.point(x, y));
        if (!ll || !Number.isFinite(ll.lat) || !Number.isFinite(ll.lng)) return null;
        return {
          lat: Math.max(-85, Math.min(85, ll.lat)),
          lon: Math.max(-180, Math.min(180, ll.lng)),
        };
      } catch {
        return null;
      }
    };

    const handle: LeafletMapCanvasHandle = {
      containerPointToLatLng,
      latLngToContainerPoint: (lat: number, lon: number) => {
        if (typeof map.latLngToContainerPoint !== 'function') return null;
        try {
          const pt = map.latLngToContainerPoint(L.latLng(lat, lon));
          if (!pt || !Number.isFinite(pt.x) || !Number.isFinite(pt.y)) return null;
          return { x: pt.x, y: pt.y };
        } catch {
          return null;
        }
      },
      projectScreenPolygon: (points: Array<[number, number]>) => {
        const projected: Array<[number, number]> = [];
        for (const [x, y] of points) {
          const geo = containerPointToLatLng(x, y);
          if (geo) projected.push([geo.lat, geo.lon]);
        }
        return projected;
      },
      getContainerRect: () => {
        try {
          return map.getContainer().getBoundingClientRect();
        } catch {
          return hostRef.current?.getBoundingClientRect() ?? null;
        }
      },
      getZoom: () => {
        try {
          return map.getZoom();
        } catch {
          return null;
        }
      },
      getMap: () => map,
    };

    if (mapHandleRefObj.current) {
      mapHandleRefObj.current.current = handle;
    }

    offlineGroupRef.current = L.layerGroup().addTo(map);
    routeGroupRef.current = L.layerGroup().addTo(map);
    clusterGroupRef.current = L.layerGroup().addTo(map);
    candidateGroupRef.current = L.layerGroup().addTo(map);

    const emitBounds = () => {
      const z = map.getZoom();
      setLiveZoom(z);
      const cb = onBoundsChangeRef.current;
      if (!cb) return;
      const b = map.getBounds();
      const c = map.getCenter();
      cb({
        min_lat: Math.max(-85, Math.min(85, b.getSouth())),
        max_lat: Math.max(-85, Math.min(85, b.getNorth())),
        min_lon: Math.max(-180, Math.min(180, b.getWest())),
        max_lon: Math.max(-180, Math.min(180, b.getEast())),
        zoom: Math.round(z),
        centerLat: c.lat,
        centerLon: c.lng,
      });
    };

    map.on('moveend zoomend', emitBounds);
    map.on('click', (ev: L.LeafletMouseEvent) => {
      if (onPinChangeRef.current) {
        onPinChangeRef.current(
          Number(ev.latlng.lat.toFixed(6)),
          Number(ev.latlng.lng.toFixed(6)),
        );
      }
    });

    // Trigger initial bounds emit after layout settles
    const initTimer = window.setTimeout(() => {
      try {
        map.invalidateSize(false);
        emitBounds();
      } catch {
        // ignore in jsdom
      }
    }, 60);

    let ro: ResizeObserver | null = null;
    if (typeof ResizeObserver !== 'undefined') {
      ro = new ResizeObserver(() => {
        try {
          map.invalidateSize(false);
        } catch {
          // ignore
        }
      });
      ro.observe(el);
    }

    return () => {
      window.clearTimeout(initTimer);
      ro?.disconnect();
      if (mapHandleRefObj.current) {
        mapHandleRefObj.current.current = null;
      }
      clusterMarkersRef.current = [];
      map.remove();
      mapRef.current = null;
      tileLayerRef.current = null;
      labelLayerRef.current = null;
      offlineGroupRef.current = null;
      clusterGroupRef.current = null;
      candidateGroupRef.current = null;
      routeGroupRef.current = null;
      selectedMarkerRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Sync interactive dragging/zoom handlers when lassoMode toggles
  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;
    try {
      if (interactive) {
        map.dragging?.enable();
        map.scrollWheelZoom?.enable();
        map.doubleClickZoom?.enable();
      } else {
        map.dragging?.disable();
        map.scrollWheelZoom?.disable();
        map.doubleClickZoom?.disable();
      }
    } catch {
      // ignore in minimal mocks
    }
  }, [interactive]);

  // Sync base layer (local-cached Esri basemaps vs offline vector polygons)
  useEffect(() => {
    const map = mapRef.current;
    const offlineGroup = offlineGroupRef.current;
    if (!map || !offlineGroup) return;

    if (tileLayerRef.current) {
      map.removeLayer(tileLayerRef.current);
      tileLayerRef.current = null;
    }
    if (labelLayerRef.current) {
      map.removeLayer(labelLayerRef.current);
      labelLayerRef.current = null;
    }
    offlineGroup.clearLayers();

    const effectiveStyle: MapLayerStyle =
      allowOnlineTiles && layerStyle !== 'offline' ? layerStyle : 'offline';

    const tilePane = map.getPane('tilePane');
    if (tilePane) {
      tilePane.style.filter = '';
    }

    if (effectiveStyle === 'offline') {
      for (const ring of OFFLINE_LANDMASS_RINGS) {
        L.polygon(ring, {
          color: '#3b4a6b',
          weight: 1.2,
          fillColor: '#1c2438',
          fillOpacity: 1,
          interactive: false,
        }).addTo(offlineGroup);
      }
      return;
    }

    const cfg = TILE_LAYERS[effectiveStyle];
    const layer = L.tileLayer(cfg.url, {
      attribution: cfg.attribution,
      maxZoom: cfg.maxZoom,
      maxNativeZoom: cfg.maxNativeZoom,
    });
    layer.addTo(map);
    tileLayerRef.current = layer;

    if (cfg.labelUrl) {
      const labels = L.tileLayer(cfg.labelUrl, {
        maxZoom: cfg.maxZoom,
        maxNativeZoom: cfg.maxNativeZoom,
        opacity: 0.9,
      });
      labels.addTo(map);
      labelLayerRef.current = labels;
    }
  }, [layerStyle, allowOnlineTiles]);

  // Programmatic fly/recenter when flyToSeq increments or in compact mini-map mode
  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;
    if (compact) {
      map.setView([centerLat, centerLon], zoom, { animate: false });
      setLiveZoom(zoom);
      return;
    }
    if (flyToSeq !== lastFlySeqRef.current) {
      lastFlySeqRef.current = flyToSeq;
      map.setView([centerLat, centerLon], zoom, { animate: true, duration: 0.45 });
      setLiveZoom(zoom);
    }
  }, [centerLat, centerLon, zoom, flyToSeq, compact]);

  // Render screen-space decluttered photo clusters
  useEffect(() => {
    const group = clusterGroupRef.current;
    if (!group) return;
    group.clearLayers();
    clusterMarkersRef.current = [];
    const effectiveZoom = mapRef.current ? mapRef.current.getZoom() : liveZoom;
    const decluttered = declutterClusters(clusters, effectiveZoom, declutterMinDistancePx);
    const activeHighlight = highlightedClusterIdRef.current;

    for (const cl of decluttered) {
      const isHighlighted =
        activeHighlight !== null &&
        (cl.id === activeHighlight || cl.mergedIds.includes(activeHighlight));
      const marker = L.marker([cl.lat, cl.lon], {
        icon: buildClusterIcon(cl, isHighlighted),
        zIndexOffset: isHighlighted ? 950 : Math.min(500, cl.count),
      });
      marker.on('click', (ev) => {
        L.DomEvent.stopPropagation(ev);
        onClusterClickRef.current?.(cl);
      });
      marker.on('mouseover', () => {
        onClusterHoverRef.current?.(cl);
      });
      marker.on('mouseout', () => {
        onClusterHoverRef.current?.(null);
      });
      marker.addTo(group);
      clusterMarkersRef.current.push({ marker, cluster: cl });
    }
  }, [clusters, liveZoom, declutterMinDistancePx]);

  // Lightweight in-place highlight update when hovering filmstrip photos
  useEffect(() => {
    for (const { marker, cluster } of clusterMarkersRef.current) {
      const isHighlighted =
        highlightedClusterId !== null &&
        (cluster.id === highlightedClusterId || cluster.mergedIds.includes(highlightedClusterId));
      marker.setIcon(buildClusterIcon(cluster, isHighlighted));
      marker.setZIndexOffset(isHighlighted ? 950 : Math.min(500, cluster.count));
    }
  }, [highlightedClusterId]);

  // Render selected/draggable pin
  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;
    if (selectedMarkerRef.current) {
      map.removeLayer(selectedMarkerRef.current);
      selectedMarkerRef.current = null;
    }
    if (!selectedPin) return;

    const marker = L.marker([selectedPin.lat, selectedPin.lon], {
      icon: buildSelectedPinIcon(selectedPin.label),
      draggable: draggablePin,
      zIndexOffset: 1000,
    });
    if (draggablePin) {
      marker.on('dragend', () => {
        const pos = marker.getLatLng();
        onPinChangeRef.current?.(Number(pos.lat.toFixed(6)), Number(pos.lng.toFixed(6)));
      });
    }
    marker.addTo(map);
    selectedMarkerRef.current = marker;
  }, [selectedPin, draggablePin]);

  // Render AI candidate pins
  useEffect(() => {
    const group = candidateGroupRef.current;
    if (!group) return;
    group.clearLayers();
    for (const pin of candidatePins) {
      const marker = L.marker([pin.lat, pin.lon], {
        icon: buildCandidatePinIcon(pin),
        zIndexOffset: pin.active ? 900 : 750,
      });
      marker.on('click', (ev) => {
        L.DomEvent.stopPropagation(ev);
        onCandidatePinClickRef.current?.(pin);
      });
      marker.addTo(group);
    }
  }, [candidatePins]);

  // Render optional Trip Route polyline
  useEffect(() => {
    const group = routeGroupRef.current;
    if (!group) return;
    group.clearLayers();
    if (routePoints.length < 2) return;
    const latLngs: Array<[number, number]> = routePoints.map((p) => [p.lat, p.lon]);
    L.polyline(latLngs, {
      color: '#7aa2f7',
      weight: 3,
      opacity: 0.85,
      dashArray: '6 6',
    }).addTo(group);
    for (const pt of routePoints) {
      L.circleMarker([pt.lat, pt.lon], {
        radius: 4,
        color: '#0f111a',
        weight: 1.5,
        fillColor: '#7aa2f7',
        fillOpacity: 1,
      }).addTo(group);
    }
  }, [routePoints]);

  return (
    <div
      ref={hostRef}
      data-testid={testId}
      className={`w-full h-full bg-[#0e1320] ${className}`}
      style={{ zIndex: 1 }}
    />
  );
}
