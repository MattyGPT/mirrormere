import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Activity,
  ArrowDownRight,
  ArrowLeft,
  ArrowUpRight,
  BarChart3,
  Bot,
  ChevronRight,
  Clock,
  Download,
  ExternalLink,
  Eye,
  FileSpreadsheet,
  Globe,
  Heart,
  Layers,
  Link2,
  MessageSquare,
  Monitor,
  RefreshCw,
  Settings2,
  ShieldCheck,
  Smartphone,
  Sparkles,
  Trash2,
  Users,
  X,
} from 'lucide-react';
import {
  type AnalyticsOverviewResponse,
  type AnalyticsRange,
  type AnalyticsSurface,
  type AnalyticsTimeseriesPoint,
  getAnalyticsExportCsvUrl,
  getAnalyticsOverview,
  getSingleShareAnalytics,
  pruneAnalytics,
  purgeAnalyticsEvents,
  updateAnalyticsSettings,
} from '../api/analytics';

export interface AnalyticsViewProps {
  initialSurface?: AnalyticsSurface;
  initialShareLinkId?: number | null;
  onBack?: () => void;
  onOpenShares?: () => void;
}

const RANGE_OPTIONS: { id: AnalyticsRange; label: string }[] = [
  { id: '24h', label: '24h' },
  { id: '7d', label: '7d' },
  { id: '30d', label: '30d' },
  { id: '90d', label: '90d' },
  { id: 'all', label: 'All' },
];

const SURFACE_TABS: { id: AnalyticsSurface; label: string }[] = [
  { id: 'all', label: 'All Traffic' },
  { id: 'share', label: 'Share Galleries' },
  { id: 'about', label: 'About & Public' },
  { id: 'app', label: 'Mirrormere App' },
  { id: 'mobile', label: 'Android' },
];

function formatNumber(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 10_000) return `${(n / 1_000).toFixed(1)}k`;
  return n.toLocaleString();
}

function formatDuration(ms: number | null | undefined): string {
  if (!ms || ms <= 0) return '—';
  const totalSec = Math.round(ms / 1000);
  if (totalSec < 60) return `${totalSec}s`;
  const mins = Math.floor(totalSec / 60);
  const secs = totalSec % 60;
  return secs > 0 ? `${mins}m ${secs}s` : `${mins}m`;
}

function formatBucketLabel(bucket: string, granularity: 'hour' | 'day'): string {
  if (granularity === 'hour') {
    const d = new Date(bucket);
    if (!Number.isNaN(d.getTime())) {
      return d.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
    }
    return bucket.slice(11, 16);
  }
  const d = new Date(`${bucket}T12:00:00Z`);
  if (!Number.isNaN(d.getTime())) {
    return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
  }
  return bucket;
}

function formatRelativeTime(iso: string | null | undefined): string {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const diffSec = Math.max(0, Math.floor((Date.now() - d.getTime()) / 1000));
  if (diffSec < 60) return `${diffSec}s ago`;
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`;
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`;
  return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
}

function countryBadge(code: string): string {
  if (code === 'LOCAL') return '⌂';
  if (code === 'LAN') return '⇄';
  if (code === 'UNK' || code.length !== 2) return '🌐';
  const upper = code.toUpperCase();
  const base = 127397;
  return String.fromCodePoint(upper.charCodeAt(0) + base, upper.charCodeAt(1) + base);
}

function DeltaPill({ delta }: { delta: number | null }) {
  if (delta === null || Number.isNaN(delta)) return null;
  const positive = delta > 0;
  const negative = delta < 0;
  return (
    <span
      className={`inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded-full text-[10px] font-mono-tabular font-semibold ${
        positive
          ? 'bg-[var(--mm-success)]/15 text-[var(--mm-success)]'
          : negative
            ? 'bg-[var(--mm-danger)]/15 text-[var(--mm-danger)]'
            : 'bg-[var(--mm-bg)] text-[var(--mm-fg-muted)]'
      }`}
      title="Change compared to equal previous period"
    >
      {positive ? (
        <ArrowUpRight className="w-3 h-3" />
      ) : negative ? (
        <ArrowDownRight className="w-3 h-3" />
      ) : null}
      <span>
        {positive ? '+' : ''}
        {delta.toFixed(1)}%
      </span>
    </span>
  );
}

export function MiniSparkline({
  values,
  width = 76,
  height = 22,
}: {
  values: number[];
  width?: number;
  height?: number;
}) {
  const safe = values.length > 0 ? values : [0, 0];
  const maxVal = Math.max(1, ...safe);
  const padX = 2;
  const padY = 2;
  const innerW = width - padX * 2;
  const innerH = height - padY * 2;
  const stepX = safe.length > 1 ? innerW / (safe.length - 1) : innerW;

  const pts = safe.map((v, i) => {
    const x = padX + i * stepX;
    const y = padY + innerH - (v / maxVal) * innerH;
    return [x, y] as const;
  });
  const linePath = pts.map(([x, y], i) => `${i === 0 ? 'M' : 'L'}${x.toFixed(1)},${y.toFixed(1)}`).join(' ');
  const areaPath = `${linePath} L${(padX + innerW).toFixed(1)},${(padY + innerH).toFixed(1)} L${padX.toFixed(1)},${(padY + innerH).toFixed(1)} Z`;
  const hasActivity = safe.some((v) => v > 0);

  return (
    <svg
      width={width}
      height={height}
      viewBox={`0 0 ${width} ${height}`}
      className="shrink-0 overflow-visible"
      role="img"
      aria-label="14-day views trend"
    >
      <title>14-day views trend</title>
      <path
        d={areaPath}
        fill="var(--mm-accent)"
        fillOpacity={hasActivity ? 0.18 : 0.05}
      />
      <path
        d={linePath}
        fill="none"
        stroke="var(--mm-accent)"
        strokeOpacity={hasActivity ? 0.95 : 0.3}
        strokeWidth="1.5"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

function AnalyticsTimeChart({
  data,
  granularity,
  mode,
}: {
  data: AnalyticsTimeseriesPoint[];
  granularity: 'hour' | 'day';
  mode: 'traffic' | 'surface';
}) {
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);
  const width = 820;
  const height = 220;
  const padL = 38;
  const padR = 14;
  const padT = 14;
  const padB = 28;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;

  const maxY = useMemo(() => {
    if (data.length === 0) return 4;
    const rawMax = Math.max(
      1,
      ...data.map((d) =>
        mode === 'surface'
          ? d.share_views + d.about_views + d.app_views
          : Math.max(d.views, d.unique_visitors, d.downloads),
      ),
    );
    return Math.ceil(rawMax * 1.15);
  }, [data, mode]);

  const yTicks = useMemo(() => {
    return [0, Math.round(maxY * 0.33), Math.round(maxY * 0.66), maxY];
  }, [maxY]);

  if (data.length === 0) {
    return (
      <div className="h-[220px] flex items-center justify-center text-xs text-[var(--mm-fg-muted)]">
        No activity recorded in this time window yet.
      </div>
    );
  }

  const slotW = plotW / Math.max(1, data.length);
  const barW = Math.max(3, Math.min(22, slotW * 0.56));
  const xCenter = (i: number) => padL + slotW * i + slotW / 2;
  const yCoord = (v: number) => padT + plotH - (v / maxY) * plotH;

  const viewsPath = data
    .map((d, i) => `${i === 0 ? 'M' : 'L'}${xCenter(i).toFixed(1)},${yCoord(d.views).toFixed(1)}`)
    .join(' ');
  const viewsArea = `${viewsPath} L${xCenter(data.length - 1).toFixed(1)},${(padT + plotH).toFixed(1)} L${xCenter(0).toFixed(1)},${(padT + plotH).toFixed(1)} Z`;

  const xLabelStep = Math.max(1, Math.ceil(data.length / 7));
  const hovered = hoverIdx !== null ? data[hoverIdx] : null;

  return (
    <div className="relative select-none" data-testid="analytics-timeseries-chart">
      <svg
        viewBox={`0 0 ${width} ${height}`}
        className="w-full h-[220px] block"
        role="img"
        aria-label="Traffic over time chart"
        onMouseLeave={() => setHoverIdx(null)}
      >
        <title>Traffic over time chart</title>
        <defs>
          <linearGradient id="mmAnalyticsViewsGrad" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="var(--mm-accent)" stopOpacity="0.34" />
            <stop offset="100%" stopColor="var(--mm-accent)" stopOpacity="0.02" />
          </linearGradient>
        </defs>

        {/* Horizontal gridlines + Y labels */}
        {yTicks.map((tick, idx) => {
          const y = yCoord(tick);
          return (
            <g key={`${tick}-${idx}`}>
              <line
                x1={padL}
                x2={width - padR}
                y1={y}
                y2={y}
                stroke="var(--mm-border)"
                strokeOpacity="0.55"
                strokeDasharray={tick === 0 ? undefined : '3 3'}
              />
              <text
                x={padL - 6}
                y={y + 3}
                textAnchor="end"
                fill="var(--mm-fg-muted)"
                fontSize="10"
                className="font-mono-tabular"
              >
                {tick}
              </text>
            </g>
          );
        })}

        {mode === 'traffic' ? (
          <>
            {/* Views area & curve */}
            <path d={viewsArea} fill="url(#mmAnalyticsViewsGrad)" />
            <path
              d={viewsPath}
              fill="none"
              stroke="var(--mm-accent)"
              strokeWidth="2"
              strokeLinejoin="round"
              strokeLinecap="round"
            />
            {/* Unique visitor bars */}
            {data.map((d, i) => {
              const bh = Math.max(0, (d.unique_visitors / maxY) * plotH);
              const x = xCenter(i) - barW / 2;
              const y = padT + plotH - bh;
              return (
                <rect
                  key={d.bucket}
                  x={x}
                  y={y}
                  width={barW}
                  height={bh}
                  rx="2"
                  fill="var(--mm-success)"
                  fillOpacity={hoverIdx === i ? 0.9 : 0.55}
                />
              );
            })}
          </>
        ) : (
          /* Stacked by surface: Shares (accent) + About (warning) + App (success) */
          data.map((d, i) => {
            const x = xCenter(i) - barW / 2;
            const shareH = (d.share_views / maxY) * plotH;
            const aboutH = (d.about_views / maxY) * plotH;
            const appH = (d.app_views / maxY) * plotH;
            const yShare = padT + plotH - shareH;
            const yAbout = yShare - aboutH;
            const yApp = yAbout - appH;
            return (
              <g key={d.bucket} opacity={hoverIdx === null || hoverIdx === i ? 1 : 0.55}>
                {shareH > 0 && (
                  <rect x={x} y={yShare} width={barW} height={shareH} fill="var(--mm-accent)" />
                )}
                {aboutH > 0 && (
                  <rect x={x} y={yAbout} width={barW} height={aboutH} fill="var(--mm-warning)" />
                )}
                {appH > 0 && (
                  <rect x={x} y={yApp} width={barW} height={appH} fill="var(--mm-success)" />
                )}
              </g>
            );
          })
        )}

        {/* Hover vertical crosshair */}
        {hoverIdx !== null && (
          <line
            x1={xCenter(hoverIdx)}
            x2={xCenter(hoverIdx)}
            y1={padT}
            y2={padT + plotH}
            stroke="var(--mm-fg-muted)"
            strokeDasharray="2 2"
            strokeOpacity="0.65"
          />
        )}

        {/* X axis labels */}
        {data.map((d, i) => {
          if (i % xLabelStep !== 0 && i !== data.length - 1) return null;
          return (
            <text
              key={`lbl-${d.bucket}`}
              x={xCenter(i)}
              y={height - 7}
              textAnchor="middle"
              fill="var(--mm-fg-muted)"
              fontSize="10"
              className="font-mono-tabular"
            >
              {formatBucketLabel(d.bucket, granularity)}
            </text>
          );
        })}

        {/* Invisible hover hit targets */}
        {data.map((d, i) => (
          <rect
            key={`hit-${d.bucket}`}
            x={padL + slotW * i}
            y={padT}
            width={slotW}
            height={plotH}
            fill="transparent"
            onMouseEnter={() => setHoverIdx(i)}
          />
        ))}
      </svg>

      {/* Hover Tooltip */}
      {hovered && hoverIdx !== null && (
        <div
          className="pointer-events-none absolute top-2 z-10 px-2.5 py-1.5 rounded border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/95 shadow-lg text-[11px] font-mono-tabular space-y-0.5"
          style={{
            left: hoverIdx > data.length * 0.65 ? undefined : `${Math.min(72, (hoverIdx / data.length) * 100 + 4)}%`,
            right: hoverIdx > data.length * 0.65 ? `${Math.min(72, ((data.length - hoverIdx) / data.length) * 100 + 4)}%` : undefined,
          }}
        >
          <div className="font-semibold text-[var(--mm-fg)]">
            {formatBucketLabel(hovered.bucket, granularity)}
          </div>
          {mode === 'traffic' ? (
            <>
              <div className="flex items-center justify-between gap-4 text-[var(--mm-accent)]">
                <span>Views</span>
                <span>{hovered.views.toLocaleString()}</span>
              </div>
              <div className="flex items-center justify-between gap-4 text-[var(--mm-success)]">
                <span>Visitors</span>
                <span>{hovered.unique_visitors.toLocaleString()}</span>
              </div>
              {hovered.downloads > 0 && (
                <div className="flex items-center justify-between gap-4 text-[var(--mm-warning)]">
                  <span>Downloads</span>
                  <span>{hovered.downloads.toLocaleString()}</span>
                </div>
              )}
            </>
          ) : (
            <>
              <div className="flex items-center justify-between gap-4 text-[var(--mm-accent)]">
                <span>Shares</span>
                <span>{hovered.share_views.toLocaleString()}</span>
              </div>
              <div className="flex items-center justify-between gap-4 text-[var(--mm-warning)]">
                <span>About</span>
                <span>{hovered.about_views.toLocaleString()}</span>
              </div>
              <div className="flex items-center justify-between gap-4 text-[var(--mm-success)]">
                <span>App</span>
                <span>{hovered.app_views.toLocaleString()}</span>
              </div>
            </>
          )}
        </div>
      )}
    </div>
  );
}

function RankedBarList({
  items,
  emptyText,
}: {
  items: { key: string; label: string; sub?: string; value: number; pct: number; prefix?: string }[];
  emptyText: string;
}) {
  if (items.length === 0) {
    return <div className="py-6 text-center text-xs text-[var(--mm-fg-muted)]">{emptyText}</div>;
  }
  return (
    <div className="space-y-1.5">
      {items.map((item) => (
        <div key={item.key} className="relative overflow-hidden rounded px-2.5 py-1.5 text-xs">
          <div
            className="absolute inset-y-0 left-0 bg-[var(--mm-accent)]/12 rounded transition-all"
            style={{ width: `${Math.max(3, Math.min(100, item.pct))}%` }}
            aria-hidden="true"
          />
          <div className="relative flex items-center justify-between gap-2">
            <div className="min-w-0 flex items-center gap-1.5 truncate">
              {item.prefix && <span className="shrink-0">{item.prefix}</span>}
              <span className="truncate font-medium text-[var(--mm-fg)]" title={item.label}>
                {item.label}
              </span>
              {item.sub && (
                <span className="text-[10px] text-[var(--mm-fg-muted)] shrink-0">{item.sub}</span>
              )}
            </div>
            <div className="flex items-center gap-2 shrink-0 font-mono-tabular">
              <span className="font-semibold text-[var(--mm-fg)]">
                {item.value.toLocaleString()}
              </span>
              <span className="w-10 text-right text-[10px] text-[var(--mm-fg-muted)]">
                {item.pct.toFixed(0)}%
              </span>
            </div>
          </div>
        </div>
      ))}
    </div>
  );
}

export function ShareAnalyticsDrawer({
  linkId,
  linkTitle,
  onClose,
  onOpenFullAnalytics,
}: {
  linkId: number;
  linkTitle: string;
  onClose: () => void;
  onOpenFullAnalytics?: (shareLinkId: number) => void;
}) {
  const [range, setRange] = useState<AnalyticsRange>('30d');
  const [includeOwner, setIncludeOwner] = useState(false);
  const [data, setData] = useState<AnalyticsOverviewResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(
    async (signal?: AbortSignal) => {
      setLoading(true);
      setError(null);
      try {
        const res = await getSingleShareAnalytics(
          linkId,
          { range, include_owner: includeOwner },
          signal,
        );
        setData(res);
      } catch (err) {
        if (signal?.aborted) return;
        setError(`Could not load share analytics: ${String(err)}`);
      } finally {
        if (!signal?.aborted) setLoading(false);
      }
    },
    [linkId, range, includeOwner],
  );

  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal);
    return () => controller.abort();
  }, [load]);

  const summary = data?.summary;

  return (
    <div
      data-testid={`share-analytics-drawer-${linkId}`}
      className="pt-3 border-t border-[var(--mm-border)] space-y-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <BarChart3 className="w-4 h-4 text-[var(--mm-accent)]" />
          <span className="text-xs font-semibold text-[var(--mm-fg)]">
            Analytics · {linkTitle}
          </span>
          {summary && summary.active_now > 0 && (
            <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-full text-[10px] bg-[var(--mm-success)]/15 text-[var(--mm-success)] font-mono-tabular">
              <span className="w-1.5 h-1.5 rounded-full bg-[var(--mm-success)] animate-pulse" />
              {summary.active_now} live
            </span>
          )}
        </div>
        <div className="flex items-center gap-1.5 flex-wrap">
          <div className="flex items-center rounded border border-[var(--mm-border)] bg-[var(--mm-bg)] p-0.5 text-[11px]">
            {RANGE_OPTIONS.map((opt) => (
              <button
                key={opt.id}
                type="button"
                onClick={() => setRange(opt.id)}
                className={`px-2 py-0.5 rounded-sm transition-colors ${
                  range === opt.id
                    ? 'bg-[var(--mm-accent)] text-[#11121a] font-semibold'
                    : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                }`}
              >
                {opt.label}
              </button>
            ))}
          </div>
          <button
            type="button"
            onClick={() => setIncludeOwner((v) => !v)}
            className={`px-2 py-1 text-[11px] rounded border transition-colors ${
              includeOwner
                ? 'border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)]'
                : 'border-[var(--mm-border)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
            }`}
          >
            {includeOwner ? 'Owner Included' : 'Guests Only'}
          </button>
          <a
            href={getAnalyticsExportCsvUrl({
              range,
              surface: 'share',
              share_link_id: linkId,
              include_owner: includeOwner,
            })}
            className="inline-flex items-center gap-1 px-2 py-1 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] rounded text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
          >
            <FileSpreadsheet className="w-3 h-3" />
            <span>CSV</span>
          </a>
          {onOpenFullAnalytics && (
            <button
              type="button"
              onClick={() => onOpenFullAnalytics(linkId)}
              className="inline-flex items-center gap-1 px-2 py-1 text-[11px] border border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/10 text-[var(--mm-accent)] rounded hover:bg-[var(--mm-accent)]/20"
            >
              <span>Full View</span>
              <ExternalLink className="w-3 h-3" />
            </button>
          )}
          <button
            type="button"
            aria-label="Close analytics drawer"
            onClick={onClose}
            className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>

      {error && (
        <div className="p-2 rounded border border-[var(--mm-danger)]/50 bg-[var(--mm-danger)]/10 text-xs text-[var(--mm-danger)]">
          {error}
        </div>
      )}

      {loading && !data ? (
        <div className="py-6 text-center text-xs text-[var(--mm-fg-muted)]">
          Loading share analytics…
        </div>
      ) : data && summary ? (
        <div className="space-y-3">
          {/* Compact KPI row */}
          <div className="grid grid-cols-2 sm:grid-cols-5 gap-2">
            <div className="p-2.5 rounded border border-[var(--mm-border)] bg-[var(--mm-bg)]/80">
              <div className="text-[10px] uppercase tracking-wider text-[var(--mm-fg-muted)]">
                Views
              </div>
              <div className="mt-0.5 flex items-baseline justify-between gap-1">
                <span className="text-base font-bold font-mono-tabular text-[var(--mm-fg)]">
                  {formatNumber(summary.views)}
                </span>
                <DeltaPill delta={summary.views_delta_pct} />
              </div>
            </div>
            <div className="p-2.5 rounded border border-[var(--mm-border)] bg-[var(--mm-bg)]/80">
              <div className="text-[10px] uppercase tracking-wider text-[var(--mm-fg-muted)]">
                Unique Visitors
              </div>
              <div className="mt-0.5 flex items-baseline justify-between gap-1">
                <span className="text-base font-bold font-mono-tabular text-[var(--mm-fg)]">
                  {formatNumber(summary.unique_visitors)}
                </span>
                <DeltaPill delta={summary.visitors_delta_pct} />
              </div>
            </div>
            <div className="p-2.5 rounded border border-[var(--mm-border)] bg-[var(--mm-bg)]/80">
              <div className="text-[10px] uppercase tracking-wider text-[var(--mm-fg-muted)]">
                Downloads
              </div>
              <div className="mt-0.5 flex items-baseline justify-between gap-1">
                <span className="text-base font-bold font-mono-tabular text-[var(--mm-fg)]">
                  {formatNumber(summary.downloads)}
                </span>
                <span className="text-[10px] text-[var(--mm-fg-muted)] font-mono-tabular">
                  {summary.zip_downloads} zip · {summary.photo_downloads} pic
                </span>
              </div>
            </div>
            <div className="p-2.5 rounded border border-[var(--mm-border)] bg-[var(--mm-bg)]/80">
              <div className="text-[10px] uppercase tracking-wider text-[var(--mm-fg-muted)]">
                Lightbox Opens
              </div>
              <div className="mt-0.5 flex items-baseline justify-between gap-1">
                <span className="text-base font-bold font-mono-tabular text-[var(--mm-fg)]">
                  {formatNumber(summary.lightbox_opens)}
                </span>
                <span className="text-[10px] text-[var(--mm-fg-muted)] font-mono-tabular">
                  {summary.favorites} ♥ · {summary.notes} notes
                </span>
              </div>
            </div>
            <div className="p-2.5 rounded border border-[var(--mm-border)] bg-[var(--mm-bg)]/80">
              <div className="text-[10px] uppercase tracking-wider text-[var(--mm-fg-muted)]">
                Avg Time
              </div>
              <div className="mt-0.5 flex items-baseline justify-between gap-1">
                <span className="text-base font-bold font-mono-tabular text-[var(--mm-fg)]">
                  {formatDuration(summary.avg_duration_ms)}
                </span>
                <span className="text-[10px] text-[var(--mm-fg-muted)] font-mono-tabular">
                  {summary.bot_hits} bots
                </span>
              </div>
            </div>
          </div>

          {/* Chart */}
          <div className="p-3 rounded border border-[var(--mm-border)] bg-[var(--mm-bg)]/65">
            <AnalyticsTimeChart
              data={data.timeseries}
              granularity={data.granularity}
              mode="traffic"
            />
          </div>

          {/* Breakdowns */}
          <div className="grid grid-cols-1 md:grid-cols-3 gap-2.5">
            <div className="p-2.5 rounded border border-[var(--mm-border)] bg-[var(--mm-bg)]/65 space-y-1.5">
              <div className="text-[10px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                Referrers
              </div>
              <RankedBarList
                emptyText="No referrers yet"
                items={data.referrers.slice(0, 6).map((r) => ({
                  key: r.referrer,
                  label: r.referrer,
                  value: r.views,
                  pct: r.share_pct,
                }))}
              />
            </div>
            <div className="p-2.5 rounded border border-[var(--mm-border)] bg-[var(--mm-bg)]/65 space-y-1.5">
              <div className="text-[10px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                Countries &amp; Networks
              </div>
              <RankedBarList
                emptyText="No locations yet"
                items={data.countries.slice(0, 6).map((c) => ({
                  key: c.country_code,
                  prefix: countryBadge(c.country_code),
                  label: c.label,
                  value: c.unique_visitors,
                  pct: c.share_pct,
                }))}
              />
            </div>
            <div className="p-2.5 rounded border border-[var(--mm-border)] bg-[var(--mm-bg)]/65 space-y-1.5">
              <div className="text-[10px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                Devices &amp; Browsers
              </div>
              <RankedBarList
                emptyText="No device data yet"
                items={data.devices.browsers.slice(0, 6).map((b) => ({
                  key: b.label,
                  label: b.label,
                  value: b.unique_visitors,
                  pct: b.share_pct,
                }))}
              />
            </div>
          </div>

          {/* Top photos inside this share */}
          {data.top_photos.length > 0 && (
            <div className="space-y-1.5">
              <div className="text-[10px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                Most Viewed &amp; Downloaded Photos
              </div>
              <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
                {data.top_photos.slice(0, 8).map((p) => (
                  <div
                    key={p.asset_id}
                    className="flex items-center gap-2 p-1.5 rounded border border-[var(--mm-border)] bg-[var(--mm-bg)]/80"
                  >
                    <img
                      src={p.thumb_url}
                      alt={p.filename}
                      loading="lazy"
                      className="w-10 h-10 object-cover rounded shrink-0"
                    />
                    <div className="min-w-0 flex-1">
                      <div className="text-[11px] font-medium text-[var(--mm-fg)] truncate">
                        {p.filename}
                      </div>
                      <div className="text-[10px] text-[var(--mm-fg-muted)] font-mono-tabular">
                        {p.lightbox_opens} views · {p.downloads} dl · {p.favorites} ♥
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      ) : null}
    </div>
  );
}

export function AnalyticsView({
  initialSurface = 'all',
  initialShareLinkId = null,
  onBack,
  onOpenShares,
}: AnalyticsViewProps) {
  const [range, setRange] = useState<AnalyticsRange>('30d');
  const [surface, setSurface] = useState<AnalyticsSurface>(
    initialShareLinkId != null ? 'share' : initialSurface,
  );
  const [selectedShareId, setSelectedShareId] = useState<number | null>(initialShareLinkId);
  const [includeOwner, setIncludeOwner] = useState<boolean | undefined>(undefined);
  const [includeBots, setIncludeBots] = useState(false);
  const [chartMode, setChartMode] = useState<'traffic' | 'surface'>('traffic');
  const [deviceTab, setDeviceTab] = useState<'device_types' | 'browsers' | 'operating_systems'>(
    'device_types',
  );
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [confirmPurge, setConfirmPurge] = useState(false);
  const [busyMaintenance, setBusyMaintenance] = useState(false);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);

  const [data, setData] = useState<AnalyticsOverviewResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (initialShareLinkId != null) {
      setSelectedShareId(initialShareLinkId);
      setSurface('share');
    }
  }, [initialShareLinkId]);

  const loadAnalytics = useCallback(
    async (signal?: AbortSignal) => {
      setLoading(true);
      setError(null);
      try {
        const res = await getAnalyticsOverview(
          {
            range,
            surface: selectedShareId != null ? 'share' : surface,
            include_owner: includeOwner,
            include_bots: includeBots,
            share_link_id: selectedShareId,
          },
          signal,
        );
        setData(res);
      } catch (err) {
        if (signal?.aborted) return;
        setError(`Could not load analytics: ${String(err)}`);
      } finally {
        if (!signal?.aborted) setLoading(false);
      }
    },
    [range, surface, selectedShareId, includeOwner, includeBots],
  );

  useEffect(() => {
    const controller = new AbortController();
    void loadAnalytics(controller.signal);
    return () => controller.abort();
  }, [loadAnalytics]);

  const effectiveIncludeOwner = includeOwner ?? data?.include_owner ?? false;
  const summary = data?.summary;

  const handleToggleEnabled = async () => {
    if (!data) return;
    setBusyMaintenance(true);
    try {
      await updateAnalyticsSettings({ enabled: !data.settings.enabled });
      setStatusMsg(
        !data.settings.enabled ? 'First-party analytics enabled.' : 'First-party analytics paused.',
      );
      await loadAnalytics();
    } finally {
      setBusyMaintenance(false);
    }
  };

  const handleRetentionChange = async (days: number) => {
    setBusyMaintenance(true);
    try {
      await updateAnalyticsSettings({ retention_days: days });
      setStatusMsg(`Raw event retention updated to ${days} days (daily rollups are kept forever).`);
      await loadAnalytics();
    } finally {
      setBusyMaintenance(false);
    }
  };

  const handlePruneNow = async () => {
    setBusyMaintenance(true);
    try {
      const res = await pruneAnalytics();
      setStatusMsg(
        `Compacted ${res.rollups_upserted} daily rollups and pruned ${res.raw_events_pruned} expired raw events.`,
      );
      await loadAnalytics();
    } finally {
      setBusyMaintenance(false);
    }
  };

  const handlePurgeAll = async () => {
    setBusyMaintenance(true);
    try {
      const res = await purgeAnalyticsEvents();
      setConfirmPurge(false);
      setSettingsOpen(false);
      setStatusMsg(
        `Cleared ${res.raw_events_deleted.toLocaleString()} events and ${res.rollups_deleted.toLocaleString()} rollups.`,
      );
      await loadAnalytics();
    } finally {
      setBusyMaintenance(false);
    }
  };

  return (
    <div
      data-testid="analytics-view"
      className="flex-1 min-h-0 flex flex-col bg-[var(--mm-bg)] text-[var(--mm-fg)] overflow-hidden"
    >
      {/* Top Header */}
      <header className="shrink-0 px-6 py-4 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/85 flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3 min-w-0">
          {onBack && (
            <button
              type="button"
              onClick={onBack}
              aria-label="Back to Photos"
              className="p-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] mm-radius text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
            >
              <ArrowLeft className="w-4 h-4" />
            </button>
          )}
          <div className="w-9 h-9 rounded-lg border border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/14 flex items-center justify-center shrink-0">
            <BarChart3 className="w-5 h-5 text-[var(--mm-accent)]" />
          </div>
          <div className="min-w-0">
            <div className="flex items-center gap-2 flex-wrap">
              <h1 className="text-base font-semibold tracking-tight text-[var(--mm-fg)]">
                Analytics &amp; Usage
              </h1>
              {summary && (
                <span
                  data-testid="analytics-live-badge"
                  className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-[11px] font-mono-tabular border border-[var(--mm-success)]/40 bg-[var(--mm-success)]/12 text-[var(--mm-success)]"
                  title="Unique human visitors active in the last 5 minutes"
                >
                  <span
                    className={`w-1.5 h-1.5 rounded-full bg-[var(--mm-success)] ${
                      summary.active_now > 0 ? 'animate-pulse' : 'opacity-40'
                    }`}
                  />
                  <span>{summary.active_now} active now</span>
                </span>
              )}
              {data && !data.settings.enabled && (
                <span className="px-2 py-0.5 rounded-full text-[10px] font-semibold border border-[var(--mm-warning)]/50 bg-[var(--mm-warning)]/15 text-[var(--mm-warning)]">
                  Paused
                </span>
              )}
            </div>
            <p className="text-xs text-[var(--mm-fg-muted)] truncate">
              Privacy-first, cookie-less telemetry across Share Galleries, About page, and Mirrormere
              App.
            </p>
          </div>
        </div>

        {/* Right Controls */}
        <div className="flex items-center gap-2 flex-wrap">
          {/* Date Range */}
          <div
            className="flex items-center rounded border border-[var(--mm-border)] bg-[var(--mm-bg)] p-0.5 text-xs"
            role="group"
            aria-label="Date range"
          >
            {RANGE_OPTIONS.map((opt) => (
              <button
                key={opt.id}
                type="button"
                data-testid={`analytics-range-${opt.id}`}
                onClick={() => setRange(opt.id)}
                className={`px-2.5 py-1 rounded-sm transition-colors ${
                  range === opt.id
                    ? 'bg-[var(--mm-accent)] text-[#11121a] font-semibold'
                    : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                }`}
              >
                {opt.label}
              </button>
            ))}
          </div>

          {/* Owner filter */}
          <button
            type="button"
            data-testid="analytics-owner-toggle"
            onClick={() => setIncludeOwner(!effectiveIncludeOwner)}
            title="Toggle whether your own logged-in visits to /about and /s/* share pages count toward public metrics"
            className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 text-xs border mm-radius transition-colors ${
              effectiveIncludeOwner
                ? 'border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)]'
                : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
            }`}
          >
            <ShieldCheck className="w-3.5 h-3.5" />
            <span>{effectiveIncludeOwner ? 'My Visits Included' : 'Hide My Public Visits'}</span>
          </button>

          {/* Bots toggle */}
          <button
            type="button"
            data-testid="analytics-bots-toggle"
            onClick={() => setIncludeBots((v) => !v)}
            title="Include detected crawlers and link-preview bots"
            className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 text-xs border mm-radius transition-colors ${
              includeBots
                ? 'border-[var(--mm-warning)]/60 bg-[var(--mm-warning)]/12 text-[var(--mm-warning)]'
                : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
            }`}
          >
            <Bot className="w-3.5 h-3.5" />
            <span>Bots{summary ? ` (${summary.bot_hits})` : ''}</span>
          </button>

          {/* CSV Export */}
          <a
            href={getAnalyticsExportCsvUrl({
              range,
              surface: selectedShareId != null ? 'share' : surface,
              include_owner: effectiveIncludeOwner,
              include_bots: includeBots,
              share_link_id: selectedShareId,
            })}
            data-testid="analytics-export-csv"
            className="inline-flex items-center gap-1.5 px-2.5 py-1.5 text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
          >
            <FileSpreadsheet className="w-3.5 h-3.5" />
            <span>CSV</span>
          </a>

          {/* Settings popover toggle */}
          <button
            type="button"
            data-testid="analytics-settings-btn"
            onClick={() => setSettingsOpen((v) => !v)}
            className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 text-xs border mm-radius transition-colors ${
              settingsOpen
                ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/14 text-[var(--mm-accent)]'
                : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
            }`}
          >
            <Settings2 className="w-3.5 h-3.5" />
            <span>Retention</span>
          </button>

          <button
            type="button"
            onClick={() => void loadAnalytics()}
            disabled={loading}
            aria-label="Refresh analytics"
            data-testid="analytics-refresh-btn"
            className="inline-flex items-center gap-1.5 px-2.5 py-1.5 text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] disabled:opacity-50 mm-radius"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
          </button>
        </div>
      </header>

      {/* Surface Scope Sub-Nav */}
      <div className="shrink-0 px-6 py-2.5 border-b border-[var(--mm-border)]/75 bg-[var(--mm-bg-elevated)]/40 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 flex-wrap">
          {SURFACE_TABS.map((tab) => {
            const active = selectedShareId === null && surface === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                data-testid={`analytics-surface-${tab.id}`}
                onClick={() => {
                  setSelectedShareId(null);
                  setSurface(tab.id);
                }}
                className={`px-3 py-1 text-xs rounded-full border transition-colors ${
                  active
                    ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/18 text-[var(--mm-accent)] font-semibold'
                    : 'border-transparent text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:bg-[var(--mm-bg-elevated)]'
                }`}
              >
                {tab.label}
              </button>
            );
          })}

          {selectedShareId !== null && (
            <span
              data-testid="analytics-selected-share-chip"
              className="inline-flex items-center gap-1.5 px-3 py-1 text-xs rounded-full border border-[var(--mm-accent)] bg-[var(--mm-accent)]/18 text-[var(--mm-accent)] font-semibold"
            >
              <Link2 className="w-3.5 h-3.5" />
              <span>{data?.selected_share?.title || `Share #${selectedShareId}`}</span>
              <button
                type="button"
                aria-label="Clear share filter"
                onClick={() => setSelectedShareId(null)}
                className="hover:opacity-75"
              >
                <X className="w-3.5 h-3.5" />
              </button>
            </span>
          )}
        </div>

        {onOpenShares && (
          <button
            type="button"
            onClick={onOpenShares}
            className="inline-flex items-center gap-1 text-xs text-[var(--mm-accent)] hover:underline"
          >
            <Link2 className="w-3.5 h-3.5" />
            <span>Manage Shared Links</span>
          </button>
        )}
      </div>

      {/* Scrollable Body */}
      <div className="flex-1 overflow-y-auto px-6 py-5 space-y-5">
        {statusMsg && (
          <div className="p-3 rounded border border-[var(--mm-success)]/45 bg-[var(--mm-success)]/12 text-xs text-[var(--mm-success)] flex items-center justify-between gap-2">
            <span>{statusMsg}</span>
            <button type="button" onClick={() => setStatusMsg(null)} className="hover:opacity-75">
              <X className="w-3.5 h-3.5" />
            </button>
          </div>
        )}

        {error && (
          <div
            role="alert"
            className="p-3 rounded border border-[var(--mm-danger)]/50 bg-[var(--mm-danger)]/12 text-xs text-[var(--mm-danger)] flex items-center justify-between gap-2"
          >
            <span>{error}</span>
            <button
              type="button"
              onClick={() => void loadAnalytics()}
              className="px-2.5 py-1 border border-[var(--mm-danger)]/50 rounded hover:bg-[var(--mm-danger)]/15"
            >
              Retry
            </button>
          </div>
        )}

        {/* Privacy & Retention Settings Panel */}
        {settingsOpen && data && (
          <section
            data-testid="analytics-settings-panel"
            className="p-4 rounded border border-[var(--mm-accent)]/40 bg-[var(--mm-bg-elevated)]/85 space-y-3"
          >
            <div className="flex items-center justify-between">
              <div className="text-xs font-semibold text-[var(--mm-fg)] flex items-center gap-2">
                <ShieldCheck className="w-4 h-4 text-[var(--mm-accent)]" />
                <span>Privacy, Retention &amp; Maintenance</span>
              </div>
              <button
                type="button"
                onClick={() => setSettingsOpen(false)}
                className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <p className="text-xs text-[var(--mm-fg-muted)]">
              Zero cookies and zero raw IPs are stored. Visitor hashes use a server-only daily
              rotating HMAC salt so guests cannot be tracked across days. Raw events older than your
              retention window automatically compact into permanent daily rollups.
            </p>
            <div className="flex flex-wrap items-center gap-3 text-xs">
              <button
                type="button"
                disabled={busyMaintenance}
                onClick={() => void handleToggleEnabled()}
                className={`px-3 py-1.5 rounded border font-medium ${
                  data.settings.enabled
                    ? 'border-[var(--mm-success)]/50 bg-[var(--mm-success)]/12 text-[var(--mm-success)]'
                    : 'border-[var(--mm-warning)]/50 bg-[var(--mm-warning)]/12 text-[var(--mm-warning)]'
                }`}
              >
                {data.settings.enabled ? 'Tracking Active (Pause)' : 'Tracking Paused (Resume)'}
              </button>

              <div className="flex items-center gap-1.5">
                <span className="text-[var(--mm-fg-muted)]">Raw Retention:</span>
                {[30, 90, 180, 365].map((days) => (
                  <button
                    key={days}
                    type="button"
                    disabled={busyMaintenance}
                    onClick={() => void handleRetentionChange(days)}
                    className={`px-2 py-1 rounded border font-mono-tabular ${
                      data.settings.retention_days === days
                        ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/18 text-[var(--mm-accent)] font-semibold'
                        : 'border-[var(--mm-border)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                    }`}
                  >
                    {days}d
                  </button>
                ))}
              </div>

              <button
                type="button"
                disabled={busyMaintenance}
                onClick={() => void handlePruneNow()}
                className="px-3 py-1.5 rounded border border-[var(--mm-border)] hover:border-[var(--mm-accent)] text-[var(--mm-fg)]"
              >
                Compact &amp; Prune Now
              </button>

              {!confirmPurge ? (
                <button
                  type="button"
                  disabled={busyMaintenance}
                  onClick={() => setConfirmPurge(true)}
                  className="inline-flex items-center gap-1 px-3 py-1.5 rounded border border-[var(--mm-danger)]/45 bg-[var(--mm-danger)]/10 text-[var(--mm-danger)] hover:bg-[var(--mm-danger)]/20"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                  <span>Reset History</span>
                </button>
              ) : (
                <div className="inline-flex items-center gap-1.5 p-1 rounded border border-[var(--mm-danger)]/60 bg-[var(--mm-danger)]/12">
                  <button
                    type="button"
                    disabled={busyMaintenance}
                    onClick={() => void handlePurgeAll()}
                    className="px-2.5 py-1 rounded bg-[var(--mm-danger)] text-[#11121a] font-semibold"
                  >
                    Confirm Clear All
                  </button>
                  <button
                    type="button"
                    onClick={() => setConfirmPurge(false)}
                    className="px-2 py-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                  >
                    Cancel
                  </button>
                </div>
              )}
            </div>
          </section>
        )}

        {loading && !data ? (
          <div className="py-20 text-center text-xs text-[var(--mm-fg-muted)] font-mono-tabular">
            Loading first-party analytics…
          </div>
        ) : data && summary ? (
          <>
            {/* 5-Card KPI Strip */}
            <section
              data-testid="analytics-kpi-strip"
              className="grid grid-cols-2 lg:grid-cols-5 gap-3"
            >
              <div className="p-4 rounded-lg border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 space-y-1.5">
                <div className="flex items-center justify-between text-[11px] uppercase tracking-wider text-[var(--mm-fg-muted)]">
                  <span>Views</span>
                  <Eye className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                </div>
                <div className="flex items-baseline justify-between gap-2">
                  <span
                    data-testid="kpi-views"
                    className="text-2xl font-bold font-mono-tabular text-[var(--mm-fg)]"
                  >
                    {formatNumber(summary.views)}
                  </span>
                  <DeltaPill delta={summary.views_delta_pct} />
                </div>
                <div className="text-[11px] text-[var(--mm-fg-muted)] font-mono-tabular">
                  {summary.total_events.toLocaleString()} total events
                </div>
              </div>

              <div className="p-4 rounded-lg border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 space-y-1.5">
                <div className="flex items-center justify-between text-[11px] uppercase tracking-wider text-[var(--mm-fg-muted)]">
                  <span>Unique Visitors</span>
                  <Users className="w-3.5 h-3.5 text-[var(--mm-success)]" />
                </div>
                <div className="flex items-baseline justify-between gap-2">
                  <span
                    data-testid="kpi-visitors"
                    className="text-2xl font-bold font-mono-tabular text-[var(--mm-fg)]"
                  >
                    {formatNumber(summary.unique_visitors)}
                  </span>
                  <DeltaPill delta={summary.visitors_delta_pct} />
                </div>
                <div className="text-[11px] text-[var(--mm-fg-muted)] font-mono-tabular">
                  {summary.sessions.toLocaleString()} sessions ({summary.views_per_session}/sess)
                </div>
              </div>

              <div className="p-4 rounded-lg border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 space-y-1.5">
                <div className="flex items-center justify-between text-[11px] uppercase tracking-wider text-[var(--mm-fg-muted)]">
                  <span>Downloads</span>
                  <Download className="w-3.5 h-3.5 text-[var(--mm-warning)]" />
                </div>
                <div className="flex items-baseline justify-between gap-2">
                  <span
                    data-testid="kpi-downloads"
                    className="text-2xl font-bold font-mono-tabular text-[var(--mm-fg)]"
                  >
                    {formatNumber(summary.downloads)}
                  </span>
                  <DeltaPill delta={summary.downloads_delta_pct} />
                </div>
                <div className="text-[11px] text-[var(--mm-fg-muted)] font-mono-tabular">
                  {summary.zip_downloads} ZIP · {summary.photo_downloads} single photos
                </div>
              </div>

              <div className="p-4 rounded-lg border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 space-y-1.5">
                <div className="flex items-center justify-between text-[11px] uppercase tracking-wider text-[var(--mm-fg-muted)]">
                  <span>Avg Dwell Time</span>
                  <Clock className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                </div>
                <div className="flex items-baseline justify-between gap-2">
                  <span className="text-2xl font-bold font-mono-tabular text-[var(--mm-fg)]">
                    {formatDuration(summary.avg_duration_ms)}
                  </span>
                  <span className="text-[11px] font-mono-tabular text-[var(--mm-fg-muted)]">
                    {summary.bounce_rate_pct.toFixed(0)}% bounce
                  </span>
                </div>
                <div className="text-[11px] text-[var(--mm-fg-muted)] font-mono-tabular">
                  {summary.lightbox_opens.toLocaleString()} lightbox opens
                </div>
              </div>

              <div className="p-4 rounded-lg border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 space-y-1.5">
                <div className="flex items-center justify-between text-[11px] uppercase tracking-wider text-[var(--mm-fg-muted)]">
                  <span>Proofing &amp; Signal</span>
                  <Heart className="w-3.5 h-3.5 text-[var(--mm-danger)]" />
                </div>
                <div className="flex items-baseline justify-between gap-2">
                  <span className="text-2xl font-bold font-mono-tabular text-[var(--mm-fg)]">
                    {formatNumber(summary.favorites + summary.notes)}
                  </span>
                  <span className="text-[11px] font-mono-tabular text-[var(--mm-fg-muted)]">
                    {summary.favorites} ♥ · {summary.notes} notes
                  </span>
                </div>
                <div className="text-[11px] text-[var(--mm-fg-muted)] font-mono-tabular">
                  {summary.bot_hits.toLocaleString()} bot hits filtered
                  {summary.api_errors > 0 ? ` · ${summary.api_errors} 5xx` : ''}
                </div>
              </div>
            </section>

            {/* Primary Time-Series Chart */}
            <section className="p-4 rounded-lg border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-3 text-xs">
                  <span className="font-semibold text-[var(--mm-fg)]">
                    Traffic Over Time ({data.granularity === 'hour' ? 'Hourly' : 'Daily'})
                  </span>
                  {chartMode === 'traffic' ? (
                    <div className="flex items-center gap-3 text-[11px] text-[var(--mm-fg-muted)]">
                      <span className="inline-flex items-center gap-1">
                        <span className="w-2.5 h-0.5 bg-[var(--mm-accent)] inline-block" />
                        Views
                      </span>
                      <span className="inline-flex items-center gap-1">
                        <span className="w-2 h-2 rounded-xs bg-[var(--mm-success)]/70 inline-block" />
                        Unique Visitors
                      </span>
                    </div>
                  ) : (
                    <div className="flex items-center gap-3 text-[11px] text-[var(--mm-fg-muted)]">
                      <span className="inline-flex items-center gap-1">
                        <span className="w-2 h-2 rounded-xs bg-[var(--mm-accent)] inline-block" />
                        Shares
                      </span>
                      <span className="inline-flex items-center gap-1">
                        <span className="w-2 h-2 rounded-xs bg-[var(--mm-warning)] inline-block" />
                        About
                      </span>
                      <span className="inline-flex items-center gap-1">
                        <span className="w-2 h-2 rounded-xs bg-[var(--mm-success)] inline-block" />
                        App
                      </span>
                    </div>
                  )}
                </div>

                {selectedShareId === null && surface === 'all' && (
                  <div className="flex items-center rounded border border-[var(--mm-border)] bg-[var(--mm-bg)] p-0.5 text-[11px]">
                    <button
                      type="button"
                      onClick={() => setChartMode('traffic')}
                      className={`px-2 py-0.5 rounded-sm ${
                        chartMode === 'traffic'
                          ? 'bg-[var(--mm-accent)] text-[#11121a] font-semibold'
                          : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                      }`}
                    >
                      Views &amp; Visitors
                    </button>
                    <button
                      type="button"
                      onClick={() => setChartMode('surface')}
                      className={`px-2 py-0.5 rounded-sm ${
                        chartMode === 'surface'
                          ? 'bg-[var(--mm-accent)] text-[#11121a] font-semibold'
                          : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                      }`}
                    >
                      By Surface
                    </button>
                  </div>
                )}
              </div>

              <AnalyticsTimeChart
                data={data.timeseries}
                granularity={data.granularity}
                mode={selectedShareId === null && surface === 'all' ? chartMode : 'traffic'}
              />

              {/* Surface summary bar when viewing All Traffic */}
              {selectedShareId === null && surface === 'all' && data.surfaces.length > 0 && (
                <div className="pt-2 border-t border-[var(--mm-border)]/60 flex flex-wrap items-center gap-4 text-xs">
                  {data.surfaces.map((s) => (
                    <button
                      key={s.surface}
                      type="button"
                      onClick={() => setSurface(s.surface as AnalyticsSurface)}
                      className="inline-flex items-center gap-2 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                    >
                      <Layers className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                      <span className="font-medium text-[var(--mm-fg)]">{s.label}</span>
                      <span className="font-mono-tabular">
                        {s.views.toLocaleString()} views · {s.unique_visitors} visitors ({s.share_pct}%)
                      </span>
                    </button>
                  ))}
                </div>
              )}
            </section>

            {/* Share Galleries Leaderboard (clickable drill-down!) */}
            {(surface === 'all' || surface === 'share') &&
              selectedShareId === null &&
              data.top_shares.length > 0 && (
                <section
                  data-testid="analytics-top-shares"
                  className="p-4 rounded-lg border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 space-y-3"
                >
                  <div className="flex items-center justify-between">
                    <div className="flex items-center gap-2 text-xs font-semibold text-[var(--mm-fg)]">
                      <Link2 className="w-4 h-4 text-[var(--mm-accent)]" />
                      <span>Share Galleries Performance</span>
                    </div>
                    <span className="text-[11px] text-[var(--mm-fg-muted)]">
                      Click any gallery to inspect top photos, referrers &amp; downloads
                    </span>
                  </div>

                  <div className="overflow-x-auto">
                    <table className="w-full text-xs border-collapse">
                      <thead>
                        <tr className="border-b border-[var(--mm-border)] text-[10px] uppercase tracking-wider text-[var(--mm-fg-muted)]">
                          <th className="text-left py-2 pr-3 font-medium">Gallery</th>
                          <th className="text-right py-2 px-2 font-medium">14d Trend</th>
                          <th className="text-right py-2 px-2 font-medium">Views ({range})</th>
                          <th className="text-right py-2 px-2 font-medium">Lifetime</th>
                          <th className="text-right py-2 px-2 font-medium">Visitors</th>
                          <th className="text-right py-2 px-2 font-medium">Downloads</th>
                          <th className="text-right py-2 px-2 font-medium">Lightbox</th>
                          <th className="text-right py-2 px-2 font-medium">♥ / Notes</th>
                          <th className="text-right py-2 pl-2 font-medium">Last Active</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-[var(--mm-border)]/50">
                        {data.top_shares.map((s) => (
                          <tr
                            key={s.share_link_id}
                            data-testid={`analytics-share-row-${s.share_link_id}`}
                            onClick={() => {
                              setSelectedShareId(s.share_link_id);
                              setSurface('share');
                            }}
                            className="hover:bg-[var(--mm-accent)]/8 cursor-pointer transition-colors"
                          >
                            <td className="py-2 pr-3">
                              <div className="flex items-center gap-2 min-w-0">
                                <span className="font-medium text-[var(--mm-fg)] truncate max-w-[240px]">
                                  {s.title}
                                </span>
                                {s.status === 'revoked' && (
                                  <span className="px-1.5 py-0.5 rounded text-[9px] uppercase border border-[var(--mm-danger)]/40 text-[var(--mm-danger)]">
                                    Revoked
                                  </span>
                                )}
                                <ChevronRight className="w-3.5 h-3.5 text-[var(--mm-fg-muted)] shrink-0" />
                              </div>
                              <div className="text-[10px] font-mono-tabular text-[var(--mm-fg-muted)]">
                                /s/{s.token}
                              </div>
                            </td>
                            <td className="py-2 px-2 text-right">
                              <div className="inline-flex justify-end">
                                <MiniSparkline values={s.sparkline_14d} />
                              </div>
                            </td>
                            <td className="py-2 px-2 text-right font-mono-tabular font-semibold text-[var(--mm-fg)]">
                              {s.views.toLocaleString()}
                            </td>
                            <td className="py-2 px-2 text-right font-mono-tabular text-[var(--mm-fg-muted)]">
                              {s.lifetime_views.toLocaleString()}
                            </td>
                            <td className="py-2 px-2 text-right font-mono-tabular text-[var(--mm-success)]">
                              {s.unique_visitors.toLocaleString()}
                            </td>
                            <td className="py-2 px-2 text-right font-mono-tabular">
                              {s.total_downloads > 0 ? (
                                <span className="text-[var(--mm-warning)] font-semibold">
                                  {s.total_downloads}
                                  <span className="text-[10px] font-normal text-[var(--mm-fg-muted)] ml-1">
                                    ({s.zip_downloads}z/{s.photo_downloads}p)
                                  </span>
                                </span>
                              ) : (
                                <span className="text-[var(--mm-fg-muted)]">0</span>
                              )}
                            </td>
                            <td className="py-2 px-2 text-right font-mono-tabular text-[var(--mm-fg-muted)]">
                              {s.lightbox_opens.toLocaleString()}
                            </td>
                            <td className="py-2 px-2 text-right font-mono-tabular text-[var(--mm-fg-muted)]">
                              {s.favorites} / {s.notes}
                            </td>
                            <td className="py-2 pl-2 text-right font-mono-tabular text-[var(--mm-fg-muted)]">
                              {formatRelativeTime(s.last_viewed_at)}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </section>
              )}

            {/* Top Photos Grid (when viewing shares or a specific share!) */}
            {data.top_photos.length > 0 && (
              <section
                data-testid="analytics-top-photos"
                className="p-4 rounded-lg border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 space-y-3"
              >
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-2 text-xs font-semibold text-[var(--mm-fg)]">
                    <Sparkles className="w-4 h-4 text-[var(--mm-accent)]" />
                    <span>Most Viewed, Downloaded &amp; Hearted Photos</span>
                  </div>
                  <span className="text-[11px] text-[var(--mm-fg-muted)]">
                    Ranked by downloads, favorites &amp; lightbox opens
                  </span>
                </div>
                <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 gap-2.5">
                  {data.top_photos.slice(0, 12).map((p) => (
                    <div
                      key={p.asset_id}
                      className="flex items-center gap-2.5 p-2 rounded border border-[var(--mm-border)] bg-[var(--mm-bg)]/80"
                    >
                      <img
                        src={p.thumb_url}
                        alt={p.filename}
                        loading="lazy"
                        className="w-12 h-12 object-cover rounded shrink-0 border border-[var(--mm-border)]"
                      />
                      <div className="min-w-0 flex-1 space-y-0.5">
                        <div className="text-xs font-medium text-[var(--mm-fg)] truncate">
                          {p.filename}
                        </div>
                        {p.share_title && selectedShareId === null && (
                          <div className="text-[10px] text-[var(--mm-accent)] truncate">
                            {p.share_title}
                          </div>
                        )}
                        <div className="text-[10px] font-mono-tabular text-[var(--mm-fg-muted)]">
                          {p.lightbox_opens} views · {p.downloads} dl · {p.favorites} ♥
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              </section>
            )}

            {/* Umami-Style Breakdown Cards Grid */}
            <section className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4">
              {/* Top Pages / Views */}
              <div className="p-4 rounded-lg border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 space-y-2.5">
                <div className="flex items-center justify-between text-xs font-semibold text-[var(--mm-fg)]">
                  <span>Top Pages &amp; App Views</span>
                  <span className="text-[10px] font-normal text-[var(--mm-fg-muted)]">Views</span>
                </div>
                <RankedBarList
                  emptyText="No page views yet"
                  items={data.top_pages.map((p) => ({
                    key: `${p.surface}:${p.path}`,
                    label: p.label,
                    sub: p.avg_duration_ms > 0 ? formatDuration(p.avg_duration_ms) : undefined,
                    value: p.views,
                    pct: p.share_pct,
                  }))}
                />
              </div>

              {/* Referrers */}
              <div className="p-4 rounded-lg border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 space-y-2.5">
                <div className="flex items-center justify-between text-xs font-semibold text-[var(--mm-fg)]">
                  <span>Referrers &amp; Sources</span>
                  <span className="text-[10px] font-normal text-[var(--mm-fg-muted)]">Views</span>
                </div>
                <RankedBarList
                  emptyText="No referrer data yet"
                  items={data.referrers.map((r) => ({
                    key: r.referrer,
                    label: r.referrer,
                    sub: `${r.unique_visitors}u`,
                    value: r.views,
                    pct: r.share_pct,
                  }))}
                />
              </div>

              {/* Countries & Networks */}
              <div className="p-4 rounded-lg border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 space-y-2.5">
                <div className="flex items-center justify-between text-xs font-semibold text-[var(--mm-fg)]">
                  <span className="inline-flex items-center gap-1.5">
                    <Globe className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                    <span>Countries &amp; Networks</span>
                  </span>
                  <span className="text-[10px] font-normal text-[var(--mm-fg-muted)]">Visitors</span>
                </div>
                <RankedBarList
                  emptyText="No location data yet"
                  items={data.countries.map((c) => ({
                    key: c.country_code,
                    prefix: countryBadge(c.country_code),
                    label: c.label,
                    sub: `${c.views}v`,
                    value: c.unique_visitors,
                    pct: c.share_pct,
                  }))}
                />
              </div>

              {/* Devices / Browsers / OS */}
              <div className="p-4 rounded-lg border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 space-y-2.5">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5 text-xs font-semibold text-[var(--mm-fg)]">
                    <Monitor className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                    <span>Environment</span>
                  </div>
                  <div className="flex items-center rounded border border-[var(--mm-border)] bg-[var(--mm-bg)] p-0.5 text-[10px]">
                    {(
                      [
                        ['device_types', 'Devices'],
                        ['browsers', 'Browsers'],
                        ['operating_systems', 'OS'],
                      ] as const
                    ).map(([id, lbl]) => (
                      <button
                        key={id}
                        type="button"
                        onClick={() => setDeviceTab(id)}
                        className={`px-2 py-0.5 rounded-sm ${
                          deviceTab === id
                            ? 'bg-[var(--mm-accent)] text-[#11121a] font-semibold'
                            : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                        }`}
                      >
                        {lbl}
                      </button>
                    ))}
                  </div>
                </div>
                <RankedBarList
                  emptyText="No client data yet"
                  items={data.devices[deviceTab].map((d) => ({
                    key: d.label,
                    label: d.label.charAt(0).toUpperCase() + d.label.slice(1),
                    value: d.unique_visitors,
                    pct: d.share_pct,
                  }))}
                />
              </div>

              {/* Feature & Interaction Events */}
              <div className="p-4 rounded-lg border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 space-y-2.5">
                <div className="flex items-center justify-between text-xs font-semibold text-[var(--mm-fg)]">
                  <span className="inline-flex items-center gap-1.5">
                    <Activity className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                    <span>Actions &amp; Features</span>
                  </span>
                  <span className="text-[10px] font-normal text-[var(--mm-fg-muted)]">Count</span>
                </div>
                {data.features.length === 0 ? (
                  <div className="py-6 text-center text-xs text-[var(--mm-fg-muted)]">
                    No feature interactions recorded yet
                  </div>
                ) : (
                  <RankedBarList
                    emptyText=""
                    items={(() => {
                      const total = data.features.reduce((acc, f) => acc + f.count, 0) || 1;
                      return data.features.slice(0, 10).map((f) => ({
                        key: f.event_type,
                        label: f.label,
                        value: f.count,
                        pct: (f.count / total) * 100,
                      }));
                    })()}
                  />
                )}
              </div>

              {/* Household / App Clients */}
              <div className="p-4 rounded-lg border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 space-y-2.5">
                <div className="flex items-center justify-between text-xs font-semibold text-[var(--mm-fg)]">
                  <span className="inline-flex items-center gap-1.5">
                    <Smartphone className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                    <span>App Users &amp; Clients</span>
                  </span>
                  <span className="text-[10px] font-normal text-[var(--mm-fg-muted)]">Events</span>
                </div>
                {data.actors.length === 0 ? (
                  <div className="py-6 text-center text-xs text-[var(--mm-fg-muted)]">
                    No authenticated app sessions in this scope
                  </div>
                ) : (
                  <div className="space-y-1.5">
                    {data.actors.map((a) => (
                      <div
                        key={`${a.actor}:${a.client_kind}`}
                        className="flex items-center justify-between gap-2 px-2.5 py-1.5 rounded border border-[var(--mm-border)]/60 bg-[var(--mm-bg)]/60 text-xs"
                      >
                        <div className="min-w-0">
                          <div className="font-medium text-[var(--mm-fg)] truncate">
                            {a.actor}{' '}
                            <span className="text-[10px] px-1.5 py-0.5 rounded bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] text-[var(--mm-fg-muted)] uppercase">
                              {a.client_kind}
                            </span>
                          </div>
                          <div className="text-[10px] text-[var(--mm-fg-muted)]">
                            Last seen {formatRelativeTime(a.last_seen_at)}
                          </div>
                        </div>
                        <div className="text-right font-mono-tabular">
                          <div className="font-semibold text-[var(--mm-fg)]">
                            {a.events.toLocaleString()}
                          </div>
                          <div className="text-[10px] text-[var(--mm-fg-muted)]">
                            {a.views} views
                          </div>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </section>

            {/* Recent Activity Log */}
            <section
              data-testid="analytics-recent-events"
              className="p-4 rounded-lg border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 space-y-3"
            >
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2 text-xs font-semibold text-[var(--mm-fg)]">
                  <MessageSquare className="w-4 h-4 text-[var(--mm-accent)]" />
                  <span>Recent Activity</span>
                </div>
                <span className="text-[11px] text-[var(--mm-fg-muted)] font-mono-tabular">
                  Latest {data.recent_events.length} events (zero IP / cookie data)
                </span>
              </div>

              {data.recent_events.length === 0 ? (
                <div className="py-8 text-center text-xs text-[var(--mm-fg-muted)]">
                  No recent events recorded yet. Open a share gallery, visit /about, or browse
                  Mirrormere to see live telemetry stream in.
                </div>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-xs border-collapse">
                    <thead>
                      <tr className="border-b border-[var(--mm-border)] text-[10px] uppercase tracking-wider text-[var(--mm-fg-muted)]">
                        <th className="text-left py-2 pr-3 font-medium">When</th>
                        <th className="text-left py-2 px-2 font-medium">Surface</th>
                        <th className="text-left py-2 px-2 font-medium">Event</th>
                        <th className="text-left py-2 px-2 font-medium">Target</th>
                        <th className="text-left py-2 px-2 font-medium">Source</th>
                        <th className="text-left py-2 px-2 font-medium">Location</th>
                        <th className="text-left py-2 pl-2 font-medium">Client</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-[var(--mm-border)]/45">
                      {data.recent_events.map((ev) => (
                        <tr key={ev.id} className="hover:bg-[var(--mm-bg)]/50">
                          <td className="py-1.5 pr-3 font-mono-tabular text-[11px] text-[var(--mm-fg-muted)] whitespace-nowrap">
                            {formatRelativeTime(ev.occurred_at)}
                          </td>
                          <td className="py-1.5 px-2 whitespace-nowrap">
                            <span
                              className={`px-1.5 py-0.5 rounded text-[10px] font-semibold uppercase ${
                                ev.surface === 'share'
                                  ? 'bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                                  : ev.surface === 'about'
                                    ? 'bg-[var(--mm-warning)]/15 text-[var(--mm-warning)]'
                                    : 'bg-[var(--mm-success)]/15 text-[var(--mm-success)]'
                              }`}
                            >
                              {ev.surface}
                            </span>
                          </td>
                          <td className="py-1.5 px-2 whitespace-nowrap text-[var(--mm-fg)]">
                            {ev.event_label}
                            {ev.duration_ms ? (
                              <span className="ml-1.5 text-[10px] font-mono-tabular text-[var(--mm-fg-muted)]">
                                ({formatDuration(ev.duration_ms)})
                              </span>
                            ) : null}
                          </td>
                          <td className="py-1.5 px-2 max-w-[220px] truncate text-[var(--mm-fg)]">
                            {ev.target_label}
                            {ev.asset_filename ? (
                              <span className="ml-1 text-[10px] text-[var(--mm-fg-muted)]">
                                · {ev.asset_filename}
                              </span>
                            ) : null}
                          </td>
                          <td className="py-1.5 px-2 text-[var(--mm-fg-muted)] truncate max-w-[130px]">
                            {ev.actor_username ? `@${ev.actor_username}` : ev.referrer}
                          </td>
                          <td className="py-1.5 px-2 whitespace-nowrap text-[var(--mm-fg-muted)]">
                            {countryBadge(ev.country_code)} {ev.region || ev.country_label}
                          </td>
                          <td className="py-1.5 pl-2 whitespace-nowrap text-[var(--mm-fg-muted)]">
                            {ev.browser} · {ev.os}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>
          </>
        ) : null}
      </div>
    </div>
  );
}
