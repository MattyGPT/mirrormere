import { ApiError, CSRF_HEADER, getCsrfToken } from './client';

export type AnalyticsRange = '24h' | '7d' | '30d' | '90d' | 'all';
export type AnalyticsSurface = 'all' | 'share' | 'about' | 'app' | 'mobile';

export interface AnalyticsSettings {
  enabled: boolean;
  retention_days: number;
  exclude_owner_default: boolean;
}

export interface AnalyticsSummary {
  views: number;
  total_events: number;
  unique_visitors: number;
  sessions: number;
  downloads: number;
  zip_downloads: number;
  photo_downloads: number;
  lightbox_opens: number;
  favorites: number;
  notes: number;
  api_errors: number;
  avg_duration_ms: number;
  views_per_session: number;
  bounce_rate_pct: number;
  active_now: number;
  bot_hits: number;
  views_delta_pct: number | null;
  visitors_delta_pct: number | null;
  downloads_delta_pct: number | null;
  sessions_delta_pct: number | null;
}

export interface AnalyticsTimeseriesPoint {
  bucket: string;
  views: number;
  unique_visitors: number;
  downloads: number;
  app_views: number;
  about_views: number;
  share_views: number;
}

export interface AnalyticsSurfaceItem {
  surface: string;
  label: string;
  views: number;
  events: number;
  unique_visitors: number;
  share_pct: number;
}

export interface ShareAnalyticsSummaryItem {
  share_link_id: number;
  token?: string;
  title?: string;
  status?: string;
  lifetime_views: number;
  views: number;
  unique_visitors: number;
  zip_downloads: number;
  photo_downloads: number;
  total_downloads: number;
  lightbox_opens: number;
  favorites: number;
  notes: number;
  last_viewed_at: string | null;
  sparkline_14d: number[];
}

export interface AnalyticsPageItem {
  path: string;
  surface: string;
  label: string;
  views: number;
  unique_visitors: number;
  avg_duration_ms: number;
  share_pct: number;
}

export interface AnalyticsReferrerItem {
  referrer: string;
  views: number;
  unique_visitors: number;
  share_pct: number;
}

export interface AnalyticsCountryItem {
  country_code: string;
  label: string;
  views: number;
  unique_visitors: number;
  share_pct: number;
}

export interface AnalyticsDimItem {
  label: string;
  views: number;
  unique_visitors: number;
  share_pct: number;
}

export interface AnalyticsFeatureItem {
  event_type: string;
  label: string;
  count: number;
  unique_visitors: number;
}

export interface AnalyticsActorItem {
  actor: string;
  client_kind: string;
  events: number;
  views: number;
  last_seen_at: string | null;
}

export interface AnalyticsTopPhotoItem {
  asset_id: number;
  filename: string;
  share_token: string | null;
  share_title: string | null;
  thumb_url: string;
  lightbox_opens: number;
  downloads: number;
  favorites: number;
  unique_visitors: number;
}

export interface AnalyticsRecentEvent {
  id: number;
  occurred_at: string;
  surface: string;
  event_type: string;
  event_label: string;
  path: string;
  target_label: string;
  share_link_id: number | null;
  share_token: string | null;
  asset_id: number | null;
  asset_filename: string | null;
  actor_username: string | null;
  is_owner: boolean;
  client_kind: string;
  is_bot: boolean;
  referrer: string;
  country_code: string;
  country_label: string;
  region: string | null;
  device_type: string;
  browser: string;
  os: string;
  duration_ms: number | null;
  status_code: number | null;
  meta: Record<string, unknown> | null;
}

export interface AnalyticsOverviewResponse {
  range: AnalyticsRange;
  surface: AnalyticsSurface;
  granularity: 'hour' | 'day';
  include_owner: boolean;
  include_bots: boolean;
  share_link_id: number | null;
  selected_share: ShareAnalyticsSummaryItem | null;
  settings: AnalyticsSettings;
  summary: AnalyticsSummary;
  timeseries: AnalyticsTimeseriesPoint[];
  surfaces: AnalyticsSurfaceItem[];
  top_shares: ShareAnalyticsSummaryItem[];
  top_pages: AnalyticsPageItem[];
  referrers: AnalyticsReferrerItem[];
  countries: AnalyticsCountryItem[];
  devices: {
    device_types: AnalyticsDimItem[];
    browsers: AnalyticsDimItem[];
    operating_systems: AnalyticsDimItem[];
  };
  features: AnalyticsFeatureItem[];
  actors: AnalyticsActorItem[];
  top_photos: AnalyticsTopPhotoItem[];
  recent_events: AnalyticsRecentEvent[];
}

export interface SharesAnalyticsSummaryResponse {
  range: AnalyticsRange;
  include_owner: boolean;
  shares: Record<string, ShareAnalyticsSummaryItem>;
}

export interface AnalyticsQueryParams {
  range?: AnalyticsRange;
  surface?: AnalyticsSurface;
  include_owner?: boolean;
  include_bots?: boolean;
  share_link_id?: number | null;
}

function buildAnalyticsQs(params: AnalyticsQueryParams): string {
  const qs = new URLSearchParams();
  if (params.range) qs.set('range', params.range);
  if (params.surface) qs.set('surface', params.surface);
  if (params.include_owner !== undefined) qs.set('include_owner', String(params.include_owner));
  if (params.include_bots !== undefined) qs.set('include_bots', String(params.include_bots));
  if (params.share_link_id != null) qs.set('share_link_id', String(params.share_link_id));
  const encoded = qs.toString();
  return encoded ? `?${encoded}` : '';
}

async function analyticsFetch<T>(
  path: string,
  options: {
    method?: 'GET' | 'POST' | 'PATCH' | 'DELETE';
    body?: unknown;
    signal?: AbortSignal;
  } = {},
): Promise<T> {
  const method = options.method ?? 'GET';
  const headers: Record<string, string> = {};
  if (options.body !== undefined) {
    headers['Content-Type'] = 'application/json';
  }
  if (method !== 'GET') {
    const csrf = getCsrfToken();
    if (csrf) {
      headers[CSRF_HEADER] = csrf;
    }
  }
  const resp = await fetch(path, {
    method,
    credentials: 'same-origin',
    headers,
    body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
    signal: options.signal,
  });
  if (!resp.ok) {
    let detail = resp.statusText || `HTTP ${resp.status}`;
    try {
      const errBody = (await resp.json()) as { detail?: unknown };
      if (typeof errBody?.detail === 'string') {
        detail = errBody.detail;
      }
    } catch {
      // ignore non-json error bodies
    }
    throw new ApiError(resp.status, detail);
  }
  return (await resp.json()) as T;
}

export function getAnalyticsOverview(
  params: AnalyticsQueryParams = {},
  signal?: AbortSignal,
): Promise<AnalyticsOverviewResponse> {
  return analyticsFetch<AnalyticsOverviewResponse>(
    `/api/analytics/overview${buildAnalyticsQs(params)}`,
    { signal },
  );
}

export function getSharesAnalyticsSummary(
  params: { range?: AnalyticsRange; include_owner?: boolean } = {},
  signal?: AbortSignal,
): Promise<SharesAnalyticsSummaryResponse> {
  return analyticsFetch<SharesAnalyticsSummaryResponse>(
    `/api/analytics/shares/summary${buildAnalyticsQs(params)}`,
    { signal },
  );
}

export function getSingleShareAnalytics(
  linkId: number,
  params: { range?: AnalyticsRange; include_owner?: boolean; include_bots?: boolean } = {},
  signal?: AbortSignal,
): Promise<AnalyticsOverviewResponse> {
  return analyticsFetch<AnalyticsOverviewResponse>(
    `/api/analytics/shares/${linkId}${buildAnalyticsQs(params)}`,
    { signal },
  );
}

export function getAnalyticsExportCsvUrl(params: AnalyticsQueryParams = {}): string {
  return `/api/analytics/export.csv${buildAnalyticsQs(params)}`;
}

export function updateAnalyticsSettings(
  patch: Partial<AnalyticsSettings>,
): Promise<AnalyticsSettings> {
  return analyticsFetch<AnalyticsSettings>('/api/analytics/settings', {
    method: 'PATCH',
    body: patch,
  });
}

export function pruneAnalytics(): Promise<{
  rollups_upserted: number;
  raw_events_pruned: number;
  retention_days: number;
}> {
  return analyticsFetch('/api/analytics/prune', { method: 'POST', body: {} });
}

export function purgeAnalyticsEvents(): Promise<{
  raw_events_deleted: number;
  rollups_deleted: number;
}> {
  return analyticsFetch('/api/analytics/events?confirm=true', { method: 'DELETE' });
}

export interface TrackAppEventPayload {
  event_type: string;
  path: string;
  surface?: 'app' | 'mobile';
  duration_ms?: number;
  asset_id?: number;
  share_link_id?: number;
  meta?: Record<string, unknown>;
}

function detectViewportBucket(): 'mobile' | 'tablet' | 'desktop' | '4k+' {
  if (typeof window === 'undefined') return 'desktop';
  const w = window.innerWidth || 0;
  if (w >= 2560) return '4k+';
  if (w >= 1024) return 'desktop';
  if (w >= 640) return 'tablet';
  return 'mobile';
}

/**
 * Fire-and-forget first-party SPA telemetry event. Never throws or blocks user actions.
 */
export function trackAppEvent(payload: TrackAppEventPayload, keepalive = false): void {
  if (typeof fetch !== 'function') return;
  const csrf = getCsrfToken();
  if (!csrf) return;
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    [CSRF_HEADER]: csrf,
  };
  void fetch('/api/analytics/event', {
    method: 'POST',
    credentials: 'same-origin',
    keepalive,
    headers,
    body: JSON.stringify({
      ...payload,
      screen_bucket: detectViewportBucket(),
    }),
  }).catch(() => {
    // Ignore transient offline / standby / network errors
  });
}
