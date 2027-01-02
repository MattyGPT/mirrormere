import { useEffect, useMemo, useState } from 'react';
import {
  Camera,
  ChevronLeft,
  ChevronRight,
  ExternalLink,
  MapPin,
  Pause,
  Play,
  Route,
} from 'lucide-react';
import type { AssetSummary, TripRoutePoint } from '../api/types';

export interface TripRouteMapProps {
  points: TripRoutePoint[];
  tripAssets?: AssetSummary[];
  onSelectPoint?: (point: TripRoutePoint) => void;
  onSelectAsset?: (assetId: number) => void;
}

interface TimelineStop {
  asset_id: number;
  lat: number;
  lon: number;
  captured_at: string | null;
  place_label: string | null;
  micro_url: string;
  filename?: string;
  interpolated: boolean;
  sourcePoint?: TripRoutePoint;
}

const WIDTH = 680;
const HEIGHT = 210;
const PAD_X = 48;
const PAD_Y = 32;

function parseTimeMs(iso: string | null | undefined): number | null {
  if (!iso) return null;
  const t = Date.parse(iso);
  return Number.isNaN(t) ? null : t;
}

function formatStopTime(iso: string | null | undefined): string {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 16);
  return d.toLocaleString('en-US', {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    timeZone: 'UTC',
  });
}

export function TripRouteMap({
  points,
  tripAssets,
  onSelectPoint,
  onSelectAsset,
}: TripRouteMapProps) {
  const [activeStopIdx, setActiveStopIdx] = useState(0);
  const [isPlaying, setIsPlaying] = useState(false);

  // Merge GPS route points with non-GPS mirrorless trip assets interpolated along the route timeline
  const timelineStops = useMemo<TimelineStop[]>(() => {
    if (points.length === 0) return [];

    const gpsAssetIds = new Set(points.map((p) => p.asset_id));
    const timedGps = points
      .map((p) => ({ point: p, ms: parseTimeMs(p.captured_at) }))
      .filter((x): x is { point: TripRoutePoint; ms: number } => x.ms !== null)
      .sort((a, b) => a.ms - b.ms);

    const stops: TimelineStop[] = points.map((p) => ({
      asset_id: p.asset_id,
      lat: p.lat,
      lon: p.lon,
      captured_at: p.captured_at,
      place_label: p.place_label,
      micro_url: p.micro_url,
      interpolated: false,
      sourcePoint: p,
    }));

    if (tripAssets && tripAssets.length > 0 && timedGps.length > 0) {
      for (const asset of tripAssets) {
        if (gpsAssetIds.has(asset.id)) continue;
        const ms = parseTimeMs(asset.captured_at);
        if (ms === null) continue;

        let lat: number;
        let lon: number;
        let placeLabel: string | null = asset.location_short ?? null;

        if (ms <= timedGps[0]!.ms) {
          lat = timedGps[0]!.point.lat;
          lon = timedGps[0]!.point.lon;
          placeLabel = placeLabel || timedGps[0]!.point.place_label;
        } else if (ms >= timedGps[timedGps.length - 1]!.ms) {
          const last = timedGps[timedGps.length - 1]!.point;
          lat = last.lat;
          lon = last.lon;
          placeLabel = placeLabel || last.place_label;
        } else {
          let hi = timedGps.findIndex((x) => x.ms >= ms);
          if (hi <= 0) hi = 1;
          const prev = timedGps[hi - 1]!;
          const next = timedGps[hi]!;
          const span = Math.max(1, next.ms - prev.ms);
          const frac = (ms - prev.ms) / span;
          lat = prev.point.lat + frac * (next.point.lat - prev.point.lat);
          lon = prev.point.lon + frac * (next.point.lon - prev.point.lon);
          placeLabel =
            placeLabel ||
            (frac < 0.5 ? prev.point.place_label : next.point.place_label) ||
            prev.point.place_label;
        }

        stops.push({
          asset_id: asset.id,
          lat: Number(lat.toFixed(6)),
          lon: Number(lon.toFixed(6)),
          captured_at: asset.captured_at,
          place_label: placeLabel,
          micro_url: asset.micro_url || asset.grid_url || `/media/proxy/${asset.id}/micro_320`,
          filename: asset.filename,
          interpolated: true,
        });
      }

      stops.sort((a, b) => {
        const ta = parseTimeMs(a.captured_at) ?? 0;
        const tb = parseTimeMs(b.captured_at) ?? 0;
        if (ta !== tb) return ta - tb;
        return a.asset_id - b.asset_id;
      });
    }

    return stops;
  }, [points, tripAssets]);

  const interpolatedCount = useMemo(
    () => timelineStops.filter((s) => s.interpolated).length,
    [timelineStops],
  );

  // Reset active stop when route changes
  useEffect(() => {
    setActiveStopIdx(0);
    setIsPlaying(false);
  }, [points.length]);

  // Animated playback timer
  useEffect(() => {
    if (!isPlaying || timelineStops.length <= 1) return;
    const id = window.setInterval(() => {
      setActiveStopIdx((prev) => {
        if (prev + 1 >= timelineStops.length) {
          setIsPlaying(false);
          return prev;
        }
        return prev + 1;
      });
    }, 1300);
    return () => window.clearInterval(id);
  }, [isPlaying, timelineStops.length]);

  const projected = useMemo(() => {
    if (timelineStops.length === 0) return [];
    let minLat = Infinity;
    let maxLat = -Infinity;
    let minLon = Infinity;
    let maxLon = -Infinity;
    for (const p of timelineStops) {
      if (p.lat < minLat) minLat = p.lat;
      if (p.lat > maxLat) maxLat = p.lat;
      if (p.lon < minLon) minLon = p.lon;
      if (p.lon > maxLon) maxLon = p.lon;
    }
    const latSpan = Math.max(0.02, maxLat - minLat);
    const lonSpan = Math.max(0.02, maxLon - minLon);
    const innerW = WIDTH - PAD_X * 2;
    const innerH = HEIGHT - PAD_Y * 2;

    return timelineStops.map((p, idx) => {
      const x =
        timelineStops.length === 1
          ? WIDTH / 2
          : PAD_X + ((p.lon - minLon) / lonSpan) * innerW;
      const y =
        timelineStops.length === 1
          ? HEIGHT / 2
          : PAD_Y + (1 - (p.lat - minLat) / latSpan) * innerH;
      return { stop: p, idx, x, y };
    });
  }, [timelineStops]);

  if (points.length === 0 || projected.length === 0) return null;

  const safeActiveIdx = Math.max(0, Math.min(activeStopIdx, projected.length - 1));
  const activeProjected = projected[safeActiveIdx]!;
  const activeStop = activeProjected.stop;

  const polylineStr = projected.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(' ');
  const progressPolylineStr = projected
    .slice(0, safeActiveIdx + 1)
    .map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`)
    .join(' ');

  // Unique named stops for legend chips
  const uniqueStops: Array<{ label: string; stopIdx: number; stop: TimelineStop }> = [];
  const seenLabels = new Set<string>();
  for (let i = 0; i < timelineStops.length; i += 1) {
    const pt = timelineStops[i]!;
    const label = pt.place_label?.trim();
    if (label && !seenLabels.has(label)) {
      seenLabels.add(label);
      uniqueStops.push({ label, stopIdx: i, stop: pt });
    }
  }

  const handleOpenStop = (stop: TimelineStop) => {
    if (stop.sourcePoint && onSelectPoint) {
      onSelectPoint(stop.sourcePoint);
    } else if (onSelectAsset) {
      onSelectAsset(stop.asset_id);
    } else if (onSelectPoint) {
      onSelectPoint({
        asset_id: stop.asset_id,
        lat: stop.lat,
        lon: stop.lon,
        captured_at: stop.captured_at,
        place_label: stop.place_label,
        micro_url: stop.micro_url,
      });
    }
  };

  return (
    <section
      data-testid="trip-route-map"
      className="border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 mm-radius overflow-hidden"
    >
      <div className="px-3.5 py-2 border-b border-[var(--mm-border)]/70 flex flex-wrap items-center justify-between gap-2 text-xs">
        <div className="flex items-center gap-1.5 font-semibold">
          <Route className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
          <span>Trip Route Map</span>
          {interpolatedCount > 0 && (
            <span
              data-testid="trip-route-interpolated-badge"
              className="inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] font-mono-tabular border border-amber-400/45 bg-amber-500/12 text-amber-300 rounded"
            >
              <Camera className="w-2.5 h-2.5" />
              <span>+{interpolatedCount} mirrorless interpolated</span>
            </span>
          )}
        </div>
        <span className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]">
          {timelineStops.length} {timelineStops.length === 1 ? 'stop' : 'stops'} · Offline route
        </span>
      </div>

      <div className="relative bg-[#0c0e14]">
        <svg
          viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
          className="w-full h-44 sm:h-52 block"
          role="img"
          aria-label={`Trip route with ${timelineStops.length} stops`}
        >
          {/* Subtle Graticule */}
          {[0.25, 0.5, 0.75].map((f) => (
            <line
              key={`h-${f}`}
              x1={0}
              y1={HEIGHT * f}
              x2={WIDTH}
              y2={HEIGHT * f}
              stroke="var(--mm-border)"
              strokeOpacity={0.25}
              strokeDasharray="3 3"
            />
          ))}
          {[0.2, 0.4, 0.6, 0.8].map((f) => (
            <line
              key={`v-${f}`}
              x1={WIDTH * f}
              y1={0}
              x2={WIDTH * f}
              y2={HEIGHT}
              stroke="var(--mm-border)"
              strokeOpacity={0.25}
              strokeDasharray="3 3"
            />
          ))}

          {/* Full Chronological Polyline */}
          {projected.length >= 2 && (
            <polyline
              data-testid="trip-route-polyline"
              points={polylineStr}
              fill="none"
              stroke="var(--mm-accent)"
              strokeWidth={2}
              strokeLinecap="round"
              strokeLinejoin="round"
              strokeOpacity={0.35}
            />
          )}

          {/* Animated Progress Polyline up to Active Stop */}
          {safeActiveIdx >= 1 && (
            <polyline
              data-testid="trip-route-progress-polyline"
              points={progressPolylineStr}
              fill="none"
              stroke="var(--mm-accent)"
              strokeWidth={3}
              strokeLinecap="round"
              strokeLinejoin="round"
              strokeOpacity={0.95}
            />
          )}

          {/* Stop Markers */}
          {projected.map(({ stop, idx, x, y }) => {
            const isStart = idx === 0;
            const isEnd = idx === projected.length - 1;
            const isActive = idx === safeActiveIdx;
            return (
              <g
                key={`${stop.asset_id}-${idx}`}
                data-testid={`trip-route-stop-${stop.asset_id}`}
                data-active={isActive ? 'true' : 'false'}
                data-interpolated={stop.interpolated ? 'true' : 'false'}
                onClick={() => {
                  setActiveStopIdx(idx);
                  handleOpenStop(stop);
                }}
                className="cursor-pointer"
              >
                {isActive && (
                  <circle
                    cx={x}
                    cy={y}
                    r={13}
                    fill="none"
                    stroke="var(--mm-accent)"
                    strokeWidth={2}
                    strokeOpacity={0.85}
                  />
                )}
                {stop.interpolated ? (
                  <polygon
                    points={`${x},${y - 7} ${x + 7},${y} ${x},${y + 7} ${x - 7},${y}`}
                    fill={isActive ? '#fbbf24' : '#f59e0b'}
                    stroke="#0c0e14"
                    strokeWidth={2}
                  />
                ) : (
                  <circle
                    cx={x}
                    cy={y}
                    r={isActive ? 9 : isStart || isEnd ? 8 : 6}
                    fill={
                      isStart
                        ? 'var(--mm-success)'
                        : isEnd
                          ? 'var(--mm-warning)'
                          : 'var(--mm-accent)'
                    }
                    stroke={isActive ? '#ffffff' : '#0c0e14'}
                    strokeWidth={2}
                  />
                )}
                <text
                  x={x}
                  y={y + 3}
                  textAnchor="middle"
                  fill="#11121a"
                  fontSize={8}
                  fontWeight={700}
                  fontFamily="monospace"
                >
                  {idx + 1}
                </text>
                {stop.place_label && (isActive || !stop.interpolated) && (
                  <text
                    x={x}
                    y={y - 13}
                    textAnchor="middle"
                    fill={isActive ? '#ffffff' : 'var(--mm-fg)'}
                    fontSize={isActive ? 11 : 10}
                    fontWeight={isActive ? 700 : 500}
                  >
                    {stop.place_label}
                  </text>
                )}
              </g>
            );
          })}
        </svg>
      </div>

      {/* Animated Multi-Stop Playback Controls + Active Stop Photo Preview */}
      <div className="px-3.5 py-2.5 border-t border-[var(--mm-border)]/70 bg-[var(--mm-bg)]/70 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div className="flex items-center gap-2 flex-1 min-w-0">
          <button
            type="button"
            data-testid="trip-route-play-btn"
            aria-label={isPlaying ? 'Pause route playback' : 'Play route playback'}
            disabled={timelineStops.length <= 1}
            onClick={() => {
              if (!isPlaying && safeActiveIdx >= timelineStops.length - 1) {
                setActiveStopIdx(0);
              }
              setIsPlaying((p) => !p);
            }}
            className="inline-flex items-center justify-center gap-1 h-7 px-2.5 text-[11px] font-semibold bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-40 mm-radius shrink-0"
          >
            {isPlaying ? <Pause className="w-3 h-3" /> : <Play className="w-3 h-3" />}
            <span>{isPlaying ? 'Pause' : 'Play Route'}</span>
          </button>

          <button
            type="button"
            data-testid="trip-route-prev-btn"
            aria-label="Previous stop"
            disabled={safeActiveIdx <= 0}
            onClick={() => {
              setIsPlaying(false);
              setActiveStopIdx((i) => Math.max(0, i - 1));
            }}
            className="h-7 w-7 inline-flex items-center justify-center border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] disabled:opacity-35 mm-radius shrink-0"
          >
            <ChevronLeft className="w-3.5 h-3.5" />
          </button>
          <button
            type="button"
            data-testid="trip-route-next-btn"
            aria-label="Next stop"
            disabled={safeActiveIdx >= timelineStops.length - 1}
            onClick={() => {
              setIsPlaying(false);
              setActiveStopIdx((i) => Math.min(timelineStops.length - 1, i + 1));
            }}
            className="h-7 w-7 inline-flex items-center justify-center border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] disabled:opacity-35 mm-radius shrink-0"
          >
            <ChevronRight className="w-3.5 h-3.5" />
          </button>

          <input
            type="range"
            min={0}
            max={Math.max(0, timelineStops.length - 1)}
            step={1}
            value={safeActiveIdx}
            aria-label="Trip route timeline scrubber"
            data-testid="trip-route-scrubber"
            onChange={(e) => {
              setIsPlaying(false);
              setActiveStopIdx(Number(e.target.value));
            }}
            className="flex-1 min-w-[80px] accent-[var(--mm-accent)]"
          />

          <span
            data-testid="trip-route-stop-counter"
            className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)] shrink-0"
          >
            Stop {safeActiveIdx + 1} / {timelineStops.length}
          </span>
        </div>

        {/* Active Stop Photo Preview Card */}
        <div
          data-testid="trip-route-active-preview"
          className="flex items-center gap-2.5 p-1.5 pr-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] mm-radius shrink-0 max-w-full sm:max-w-[290px]"
        >
          <img
            src={activeStop.micro_url}
            alt={activeStop.place_label || activeStop.filename || `Stop ${safeActiveIdx + 1}`}
            className="w-11 h-9 object-cover rounded bg-black/50 shrink-0"
          />
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-1.5">
              <span className="text-[11px] font-semibold truncate">
                {activeStop.place_label ||
                  activeStop.filename ||
                  `${activeStop.lat.toFixed(3)}, ${activeStop.lon.toFixed(3)}`}
              </span>
              {activeStop.interpolated && (
                <span className="px-1 py-0.2 text-[9px] font-medium bg-amber-500/20 text-amber-300 border border-amber-400/40 rounded shrink-0">
                  Interpolated
                </span>
              )}
            </div>
            <div className="text-[10px] font-mono-tabular text-[var(--mm-fg-muted)] truncate">
              {formatStopTime(activeStop.captured_at)} · {activeStop.lat.toFixed(3)},{' '}
              {activeStop.lon.toFixed(3)}
            </div>
          </div>
          <button
            type="button"
            data-testid="trip-route-open-active-btn"
            onClick={() => handleOpenStop(activeStop)}
            title="Open stop photo in Loupe"
            className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-accent)] shrink-0"
          >
            <ExternalLink className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>

      {/* Stop Legend Chips */}
      {uniqueStops.length > 0 && (
        <div className="px-3 py-2 border-t border-[var(--mm-border)]/70 flex flex-wrap items-center gap-1.5 text-[11px]">
          {uniqueStops.map((stop, idx) => (
            <button
              key={`${stop.label}-${idx}`}
              type="button"
              onClick={() => {
                setIsPlaying(false);
                setActiveStopIdx(stop.stopIdx);
                handleOpenStop(stop.stop);
              }}
              className={`inline-flex items-center gap-1 px-2 py-0.5 border rounded transition-colors ${
                activeStop.place_label === stop.label
                  ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                  : 'border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)]'
              }`}
            >
              <MapPin className="w-3 h-3 text-[var(--mm-accent)]" />
              <span>{stop.label}</span>
            </button>
          ))}
        </div>
      )}
    </section>
  );
}
