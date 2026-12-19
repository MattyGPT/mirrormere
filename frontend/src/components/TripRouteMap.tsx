import { useMemo } from 'react';
import { MapPin, Route } from 'lucide-react';
import type { TripRoutePoint } from '../api/types';

interface TripRouteMapProps {
  points: TripRoutePoint[];
  onSelectPoint?: (point: TripRoutePoint) => void;
}

const WIDTH = 680;
const HEIGHT = 210;
const PAD_X = 48;
const PAD_Y = 32;

export function TripRouteMap({ points, onSelectPoint }: TripRouteMapProps) {
  const projected = useMemo(() => {
    if (points.length === 0) return [];
    let minLat = Infinity;
    let maxLat = -Infinity;
    let minLon = Infinity;
    let maxLon = -Infinity;
    for (const p of points) {
      if (p.lat < minLat) minLat = p.lat;
      if (p.lat > maxLat) maxLat = p.lat;
      if (p.lon < minLon) minLon = p.lon;
      if (p.lon > maxLon) maxLon = p.lon;
    }
    const latSpan = Math.max(0.02, maxLat - minLat);
    const lonSpan = Math.max(0.02, maxLon - minLon);
    const innerW = WIDTH - PAD_X * 2;
    const innerH = HEIGHT - PAD_Y * 2;

    return points.map((p, idx) => {
      const x =
        points.length === 1
          ? WIDTH / 2
          : PAD_X + ((p.lon - minLon) / lonSpan) * innerW;
      const y =
        points.length === 1
          ? HEIGHT / 2
          : PAD_Y + (1 - (p.lat - minLat) / latSpan) * innerH;
      return { point: p, idx, x, y };
    });
  }, [points]);

  if (points.length === 0) return null;

  const polylineStr = projected.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(' ');

  // Unique named stops for legend chips
  const uniqueStops: Array<{ label: string; point: TripRoutePoint }> = [];
  const seenLabels = new Set<string>();
  for (const pt of points) {
    const label = pt.place_label?.trim();
    if (label && !seenLabels.has(label)) {
      seenLabels.add(label);
      uniqueStops.push({ label, point: pt });
    }
  }

  return (
    <section
      data-testid="trip-route-map"
      className="border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 mm-radius overflow-hidden"
    >
      <div className="px-3.5 py-2 border-b border-[var(--mm-border)]/70 flex items-center justify-between gap-2 text-xs">
        <div className="flex items-center gap-1.5 font-semibold">
          <Route className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
          <span>Trip Route Map</span>
        </div>
        <span className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]">
          {points.length} {points.length === 1 ? 'stop' : 'stops'} · Offline route
        </span>
      </div>

      <div className="relative bg-[#0c0e14]">
        <svg
          viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
          className="w-full h-44 sm:h-52 block"
          role="img"
          aria-label={`Trip route with ${points.length} stops`}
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

          {/* Chronological Polyline */}
          {projected.length >= 2 && (
            <polyline
              data-testid="trip-route-polyline"
              points={polylineStr}
              fill="none"
              stroke="var(--mm-accent)"
              strokeWidth={2.5}
              strokeLinecap="round"
              strokeLinejoin="round"
              strokeOpacity={0.9}
            />
          )}

          {/* Stop Markers */}
          {projected.map(({ point, idx, x, y }) => {
            const isStart = idx === 0;
            const isEnd = idx === projected.length - 1;
            return (
              <g
                key={`${point.asset_id}-${idx}`}
                data-testid={`trip-route-stop-${point.asset_id}`}
                onClick={() => onSelectPoint?.(point)}
                className="cursor-pointer"
              >
                <circle
                  cx={x}
                  cy={y}
                  r={isStart || isEnd ? 8 : 6}
                  fill={
                    isStart
                      ? 'var(--mm-success)'
                      : isEnd
                        ? 'var(--mm-warning)'
                        : 'var(--mm-accent)'
                  }
                  stroke="#0c0e14"
                  strokeWidth={2}
                />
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
                {point.place_label && (
                  <text
                    x={x}
                    y={y - 12}
                    textAnchor="middle"
                    fill="var(--mm-fg)"
                    fontSize={10}
                    fontWeight={500}
                  >
                    {point.place_label}
                  </text>
                )}
              </g>
            );
          })}
        </svg>
      </div>

      {/* Stop Legend Chips */}
      {uniqueStops.length > 0 && (
        <div className="px-3 py-2 border-t border-[var(--mm-border)]/70 flex flex-wrap items-center gap-1.5 text-[11px]">
          {uniqueStops.map((stop, idx) => (
            <button
              key={`${stop.label}-${idx}`}
              type="button"
              onClick={() => onSelectPoint?.(stop.point)}
              className="inline-flex items-center gap-1 px-2 py-0.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] rounded transition-colors"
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
