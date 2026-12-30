import { getCsrfToken } from './client';

export type RawExifMode = 'sidecar_xmp' | 'in_place';

export interface GeoSearchItem {
  display_name: string;
  short_name: string;
  subtitle: string;
  lat: number;
  lon: number;
  country_code: string | null;
  country_name: string | null;
  admin1_name: string | null;
  city_name: string | null;
  landmark_name: string | null;
  category: string | null;
  source: string;
}

export interface GeoSearchResponse {
  query: string;
  online_used: boolean;
  items: GeoSearchItem[];
}

export interface GeoReverseResponse {
  lat: number;
  lon: number;
  country_code: string | null;
  country_name: string | null;
  admin1_name: string | null;
  city_name: string | null;
  neighborhood_or_landmark: string | null;
  display_path: string;
  place_name: string;
  source: string;
}

export interface RecentLocation {
  label: string;
  display_path: string;
  lat: number;
  lon: number;
  country_code: string | null;
  city_name: string | null;
  used_at: string | null;
}

export interface GeoTagRequest {
  asset_ids: number[];
  lat: number;
  lon: number;
  altitude?: number | null;
  place_name?: string | null;
  write_exif?: boolean;
  raw_mode?: RawExifMode;
  background?: boolean;
}

export interface GeoTagResponse {
  tagged_count: number;
  exif_written_count: number;
  exif_queued_count?: number;
  sidecar_written_count: number;
  failed_count: number;
  display_path: string;
  lat: number;
  lon: number;
  results: Array<{
    asset_id: number;
    status: 'tagged' | 'failed';
    exif_written: boolean;
    wrote_sidecar: boolean;
    target_path?: string | null;
    error?: string | null;
  }>;
}

export interface GeoClearRequest {
  asset_ids: number[];
  write_exif?: boolean;
  raw_mode?: RawExifMode;
}

export interface GeoClearResponse {
  cleared_count: number;
  failed_count: number;
}

export interface GeoEvidence {
  asset_id: number;
  filename: string;
  micro_url: string;
  camera: string | null;
  delta_minutes: number | null;
  similarity: number | null;
}

export interface GeoRecommendation {
  lat: number;
  lon: number;
  place_name: string;
  display_path: string;
  confidence: number;
  signals: string[];
  reason: string;
  clues: string[];
  evidence: GeoEvidence[];
}

export interface UntaggedPreview {
  id: number;
  filename: string;
  captured_at: string;
  micro_url: string;
  grid_url: string;
}

export interface UntaggedGroup {
  group_key: string;
  capture_day: string;
  library_id: number;
  dir_path: string;
  folder_name: string;
  camera_model: string;
  photo_count: number;
  has_raw_files: boolean;
  first_captured_at: string;
  last_captured_at: string;
  asset_ids: number[];
  previews: UntaggedPreview[];
  top_recommendation: GeoRecommendation | null;
  recommendations: GeoRecommendation[];
}

export interface UntaggedGroupsResponse {
  total_untagged_assets: number;
  ignored_count?: number;
  groups: UntaggedGroup[];
  has_more: boolean;
  next_offset: number | null;
  cameras: Array<{ camera: string; count: number }>;
  years: Array<{ year: number; count: number }>;
}

export interface CloudGeoEstimateResponse {
  provider: string;
  model_id: string;
  sample_asset_ids: number[];
  image_count: number;
  max_long_edge_px: number;
  estimated_cost_usd: number;
  offline_mode: boolean;
  privacy_note: string;
}

export interface CloudGeoRecommendResponse {
  found: boolean;
  provider: string;
  model_id: string;
  estimated_cost_usd: number;
  latency_ms: number;
  reasoning: string;
  clues: string[];
  recommendation: GeoRecommendation | null;
}

async function geoRequest<T>(path: string, init: RequestInit = {}): Promise<T> {
  const method = (init.method ?? 'GET').toUpperCase();
  const headers = new Headers(init.headers);
  if (!headers.has('Accept')) headers.set('Accept', 'application/json');
  if (init.body !== undefined && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }
  const csrf = getCsrfToken();
  if (method !== 'GET' && method !== 'HEAD' && csrf) {
    headers.set('X-Mirrormere-CSRF', csrf);
  }
  const res = await fetch(path, { ...init, method, headers, credentials: 'same-origin' });
  if (!res.ok) {
    let msg = `HTTP ${res.status}`;
    try {
      const body = (await res.json()) as { detail?: string };
      if (body?.detail) msg = body.detail;
    } catch {
      // ignore
    }
    throw new Error(msg);
  }
  return (await res.json()) as T;
}

export async function searchGeo(
  q: string,
  opts?: { limit?: number; online?: boolean; lat?: number; lon?: number },
): Promise<GeoSearchResponse> {
  const params = new URLSearchParams({ q });
  if (opts?.limit != null) params.set('limit', String(opts.limit));
  if (opts?.online != null) params.set('online', String(opts.online));
  if (opts?.lat != null) params.set('lat', String(opts.lat));
  if (opts?.lon != null) params.set('lon', String(opts.lon));
  return geoRequest<GeoSearchResponse>(`/api/geo/search?${params.toString()}`);
}

export async function reverseGeo(
  lat: number,
  lon: number,
  online = true,
): Promise<GeoReverseResponse> {
  const params = new URLSearchParams({
    lat: lat.toFixed(6),
    lon: lon.toFixed(6),
    online: String(online),
  });
  return geoRequest<GeoReverseResponse>(`/api/geo/reverse?${params.toString()}`);
}

export async function getRecentLocations(): Promise<RecentLocation[]> {
  const res = await geoRequest<{ items: RecentLocation[] }>('/api/geo/recent');
  return res.items ?? [];
}

export async function tagAssetsGeo(payload: GeoTagRequest): Promise<GeoTagResponse> {
  return geoRequest<GeoTagResponse>('/api/geo/tag', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function clearAssetsGeo(payload: GeoClearRequest): Promise<GeoClearResponse> {
  return geoRequest<GeoClearResponse>('/api/geo/clear', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function getGeoRecommendations(payload: {
  asset_ids: number[];
  window_hours?: number;
  clock_offset_minutes?: number;
  include_visual?: boolean;
}): Promise<GeoRecommendation[]> {
  const res = await geoRequest<{ recommendations: GeoRecommendation[] }>('/api/geo/recommendations', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
  return res.recommendations ?? [];
}

export async function getUntaggedGroups(params?: {
  library_id?: number | null;
  camera?: string | null;
  year?: number | null;
  folder_query?: string | null;
  show_ignored?: boolean;
  window_hours?: number;
  clock_offset_minutes?: number;
  limit?: number;
  offset?: number;
}): Promise<UntaggedGroupsResponse> {
  const sp = new URLSearchParams();
  if (params?.library_id != null) sp.set('library_id', String(params.library_id));
  if (params?.camera) sp.set('camera', params.camera);
  if (params?.year != null) sp.set('year', String(params.year));
  if (params?.folder_query) sp.set('folder_query', params.folder_query);
  if (params?.show_ignored) sp.set('show_ignored', 'true');
  if (params?.window_hours != null) sp.set('window_hours', String(params.window_hours));
  if (params?.clock_offset_minutes != null) {
    sp.set('clock_offset_minutes', String(params.clock_offset_minutes));
  }
  if (params?.limit != null) sp.set('limit', String(params.limit));
  if (params?.offset != null) sp.set('offset', String(params.offset));
  const qs = sp.toString();
  return geoRequest<UntaggedGroupsResponse>(`/api/geo/untagged-groups${qs ? `?${qs}` : ''}`);
}

export async function estimateCloudGeo(assetIds: number[]): Promise<CloudGeoEstimateResponse> {
  return geoRequest<CloudGeoEstimateResponse>('/api/geo/cloud-estimate', {
    method: 'POST',
    body: JSON.stringify({ asset_ids: assetIds }),
  });
}

export async function runCloudGeo(
  assetIds: number[],
  confirm = true,
): Promise<CloudGeoRecommendResponse> {
  return geoRequest<CloudGeoRecommendResponse>('/api/geo/cloud-recommend', {
    method: 'POST',
    body: JSON.stringify({ asset_ids: assetIds, confirm }),
  });
}

export interface DateSuggestion {
  captured_at: string;
  label: string;
  source: string;
  count: number;
}

export interface DateSuggestionsResponse {
  suggestions: DateSuggestion[];
  folder_year: number | null;
}

export type DateShiftUnit = 'years' | 'months' | 'days' | 'hours' | 'minutes';
export type DatePrecision = 'year' | 'month' | 'day' | 'time';

export interface UpdateCaptureDateRequest {
  asset_ids: number[];
  captured_at?: string;
  mode?: 'set' | 'shift';
  shift_amount?: number;
  shift_unit?: DateShiftUnit;
  preserve_time?: boolean;
  precision?: DatePrecision;
  write_exif?: boolean;
  raw_mode?: RawExifMode;
  sync_file_mtime?: boolean;
  background?: boolean;
}

export interface UpdateCaptureDateResponse {
  updated_count: number;
  exif_written_count: number;
  exif_queued_count?: number;
  failed_count: number;
  captured_at: string;
  results: Array<{
    asset_id: number;
    status: 'updated' | 'failed';
    exif_written: boolean;
    error?: string | null;
  }>;
}

export async function getDateSuggestions(assetIds: number[]): Promise<DateSuggestionsResponse> {
  return geoRequest<DateSuggestionsResponse>('/api/geo/date-suggestions', {
    method: 'POST',
    body: JSON.stringify({ asset_ids: assetIds }),
  });
}

export async function updateAssetsCaptureDate(
  payload: UpdateCaptureDateRequest,
): Promise<UpdateCaptureDateResponse> {
  return geoRequest<UpdateCaptureDateResponse>('/api/geo/date', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export interface SavedPlace {
  id: string;
  name: string;
  address: string | null;
  lat: number;
  lon: number;
  radius_m: number;
  is_home: boolean;
  display_path: string;
}

export interface UpsertSavedPlaceRequest {
  id?: string | null;
  name: string;
  address?: string | null;
  lat: number;
  lon: number;
  radius_m?: number;
  is_home?: boolean;
  apply_to_existing?: boolean;
}

export interface UpsertSavedPlaceResponse {
  place: SavedPlace;
  items: SavedPlace[];
  relabeled_count: number;
}

export async function getSavedPlaces(): Promise<SavedPlace[]> {
  const res = await geoRequest<{ items: SavedPlace[] }>('/api/geo/saved-places');
  return res.items ?? [];
}

export async function saveSavedPlace(
  payload: UpsertSavedPlaceRequest,
): Promise<UpsertSavedPlaceResponse> {
  return geoRequest<UpsertSavedPlaceResponse>('/api/geo/saved-places', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function deleteSavedPlace(placeId: string): Promise<SavedPlace[]> {
  const res = await geoRequest<{ items: SavedPlace[] }>(
    `/api/geo/saved-places/${encodeURIComponent(placeId)}`,
    { method: 'DELETE' },
  );
  return res.items ?? [];
}

export async function ignoreUntaggedAssets(assetIds: number[]): Promise<{ count: number }> {
  return geoRequest<{ count: number }>('/api/geo/ignore', {
    method: 'POST',
    body: JSON.stringify({ asset_ids: assetIds }),
  });
}

export async function unignoreUntaggedAssets(assetIds: number[]): Promise<{ count: number }> {
  return geoRequest<{ count: number }>('/api/geo/unignore', {
    method: 'POST',
    body: JSON.stringify({ asset_ids: assetIds }),
  });
}

export interface ExifQueueStatus {
  active: boolean;
  total: number;
  done: number;
  failed: number;
  remaining: number;
  label: string;
  last_error: string | null;
}

export async function getExifQueueStatus(): Promise<ExifQueueStatus> {
  return geoRequest<ExifQueueStatus>('/api/geo/exif-queue');
}
