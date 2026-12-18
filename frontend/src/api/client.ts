import type {
  AssetDetail,
  AssetListResponse,
  AssetPatchRequest,
  AssetQueryParams,
  BootstrapResponse,
  GeoNamesStatusResponse,
  Library,
  LocalAiProbeResponse,
  PipelineStatusResponse,
  SecretStatus,
  SettingsPatchResponse,
  SettingsResponse,
  ThemeResponse,
  TimelineBucketsResponse,
} from './types';

export const CSRF_HEADER = 'X-Mirrormere-CSRF';

const MUTATING_METHODS = new Set(['POST', 'PATCH', 'PUT', 'DELETE']);

export class ApiError extends Error {
  readonly status: number;
  readonly detail: unknown;

  constructor(status: number, message: string, detail?: unknown) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.detail = detail;
  }
}

let cachedCsrfToken: string | null = null;

export function setCsrfToken(token: string | null): void {
  cachedCsrfToken = token;
}

export function getCsrfToken(): string | null {
  return cachedCsrfToken;
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const method = (init.method ?? 'GET').toUpperCase();
  const headers = new Headers(init.headers);

  if (!headers.has('Accept')) {
    headers.set('Accept', 'application/json');
  }

  if (init.body !== undefined && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }

  if (MUTATING_METHODS.has(method) && cachedCsrfToken) {
    headers.set(CSRF_HEADER, cachedCsrfToken);
  }

  const response = await fetch(path, {
    ...init,
    method,
    headers,
    credentials: 'same-origin',
  });

  if (!response.ok) {
    let detail: unknown = null;
    let message = `HTTP ${response.status}`;
    try {
      const text = await response.text();
      if (text) {
        try {
          detail = JSON.parse(text);
          if (typeof detail === 'object' && detail !== null && 'detail' in detail) {
            const d = (detail as { detail: unknown }).detail;
            message = typeof d === 'string' ? d : JSON.stringify(d);
          } else {
            message = text;
          }
        } catch {
          message = text;
        }
      }
    } catch {
      // ignore body read errors
    }
    throw new ApiError(response.status, message, detail);
  }

  if (response.status === 204) {
    return undefined as T;
  }

  const contentType = response.headers.get('content-type') ?? '';
  if (contentType.includes('application/json')) {
    return (await response.json()) as T;
  }

  const text = await response.text();
  if (!text) return undefined as T;
  try {
    return JSON.parse(text) as T;
  } catch {
    return text as unknown as T;
  }
}

function buildQuery(params: Record<string, string | number | boolean | null | undefined>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== '') {
      search.set(key, String(value));
    }
  }
  const qs = search.toString();
  return qs ? `?${qs}` : '';
}

export const apiClient = {
  async getBootstrap(): Promise<BootstrapResponse> {
    const data = await request<BootstrapResponse>('/api/bootstrap');
    if (data.csrf_token) {
      setCsrfToken(data.csrf_token);
    }
    return data;
  },

  async getAssets(params: AssetQueryParams = {}): Promise<AssetListResponse> {
    const qs = buildQuery({
      cursor: params.cursor,
      limit: params.limit ?? 120,
      library_id: params.library_id,
      media_type: params.media_type,
      min_rating: params.min_rating,
      flag: params.flag,
      country: params.country,
      region: params.region,
      city: params.city,
      q: params.q,
      year: params.year,
      month: params.month,
    });
    return request<AssetListResponse>(`/api/assets${qs}`);
  },

  async getTimelineBuckets(params: { library_id?: number | null } = {}): Promise<TimelineBucketsResponse> {
    const qs = buildQuery({ library_id: params.library_id });
    return request<TimelineBucketsResponse>(`/api/assets/timeline-buckets${qs}`);
  },

  async getAsset(id: number): Promise<AssetDetail> {
    return request<AssetDetail>(`/api/assets/${encodeURIComponent(String(id))}`);
  },

  async patchAsset(id: number, patch: AssetPatchRequest): Promise<AssetDetail> {
    return request<AssetDetail>(`/api/assets/${encodeURIComponent(String(id))}`, {
      method: 'PATCH',
      body: JSON.stringify(patch),
    });
  },

  async getLibraries(): Promise<Library[]> {
    const data = await request<Library[] | { libraries: Library[] }>('/api/libraries');
    return Array.isArray(data) ? data : data.libraries;
  },

  async createLibrary(payload: { name: string; root_path: string }): Promise<Library> {
    return request<Library>('/api/libraries', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  async deleteLibrary(id: number): Promise<void> {
    await request<void>(`/api/libraries/${encodeURIComponent(String(id))}`, {
      method: 'DELETE',
    });
  },

  async scanLibrary(id: number): Promise<{ status?: string; queued?: number }> {
    return request<{ status?: string; queued?: number }>(
      `/api/libraries/${encodeURIComponent(String(id))}/scan`,
      { method: 'POST' },
    );
  },

  async getPipelineStatus(): Promise<PipelineStatusResponse> {
    return request<PipelineStatusResponse>('/api/pipeline/status');
  },

  async pauseLane(lane: string): Promise<PipelineStatusResponse | void> {
    return request<PipelineStatusResponse | void>(
      `/api/pipeline/lanes/${encodeURIComponent(lane)}/pause`,
      { method: 'POST' },
    );
  },

  async resumeLane(lane: string): Promise<PipelineStatusResponse | void> {
    return request<PipelineStatusResponse | void>(
      `/api/pipeline/lanes/${encodeURIComponent(lane)}/resume`,
      { method: 'POST' },
    );
  },

  async pauseAllLanes(): Promise<PipelineStatusResponse | void> {
    return request<PipelineStatusResponse | void>('/api/pipeline/pause-all', {
      method: 'POST',
    });
  },

  async resumeAllLanes(): Promise<PipelineStatusResponse | void> {
    return request<PipelineStatusResponse | void>('/api/pipeline/resume-all', {
      method: 'POST',
    });
  },

  async retagAssetVlm(assetId: number): Promise<{ status?: string; job_id?: number }> {
    return request<{ status?: string; job_id?: number }>(
      `/api/pipeline/vlm/retag/${encodeURIComponent(String(assetId))}`,
      { method: 'POST' },
    );
  },

  async getSettings(): Promise<SettingsResponse> {
    return request<SettingsResponse>('/api/settings');
  },

  async patchSettings(updates: Record<string, string>): Promise<SettingsPatchResponse> {
    return request<SettingsPatchResponse>('/api/settings', {
      method: 'PATCH',
      body: JSON.stringify({ updates }),
    });
  },

  async setGeminiApiKey(apiKey: string): Promise<SecretStatus> {
    return request<SecretStatus>('/api/settings/secrets/gemini-api-key', {
      method: 'PUT',
      body: JSON.stringify({ api_key: apiKey }),
    });
  },

  async deleteGeminiApiKey(): Promise<SecretStatus> {
    return request<SecretStatus>('/api/settings/secrets/gemini-api-key', {
      method: 'DELETE',
    });
  },

  async probeLocalAi(baseUrl?: string): Promise<LocalAiProbeResponse> {
    return request<LocalAiProbeResponse>('/api/settings/local-ai/probe', {
      method: 'POST',
      body: JSON.stringify(baseUrl ? { base_url: baseUrl } : {}),
    });
  },

  async getGeoNamesStatus(): Promise<GeoNamesStatusResponse> {
    return request<GeoNamesStatusResponse>('/api/settings/geonames/status');
  },

  async getTheme(): Promise<ThemeResponse> {
    return request<ThemeResponse>('/api/theme');
  },
};
