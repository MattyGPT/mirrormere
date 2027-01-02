import type {
  ActiveCloudJobOut,
  AllSuggestionsResponse,
  AskRequest,
  AskResponse,
  AssetDetail,
  AssetEditsResponse,
  AssetIdsResponse,
  AssetLensOpticsOut,
  AssetListResponse,
  AssetMaskOut,
  AssetOcrResponse,
  AssetPatchRequest,
  AssetQueryParams,
  BackupResultOut,
  BatchAssetPatchRequest,
  BatchAssetPatchResponse,
  BookExportRequest,
  BookExportResult,
  BootstrapResponse,
  BrowseDirectoryResponse,
  BurstGroupDetail,
  CloudApprovalOut,
  CloudApprovalResultResponse,
  CreateDirectoryResponse,
  CloudApproveRequest,
  CloudEstimateRequest,
  CloudEstimateResponse,
  CloudModelsRefreshRequest,
  CloudModelsRefreshResponse,
  CloudProvider,
  CloudSpendSummaryResponse,
  CloudUntaggedCountResponse,
  ClusterIgnoreResponse,
  ClusterNameResponse,
  ClusterUnignoreResponse,
  CollectionCreateRequest,
  CollectionListResponse,
  CollectionOut,
  CollectionUpdateRequest,
  CommitEditsRequest,
  CommitEditsResponse,
  ConfirmAllGlobalSuggestionsResponse,
  ConfirmAllSuggestionsResponse,
  AutoDevelopRequest,
  AutoDevelopResponse,
  CleanupCategory,
  CleanupItemsResponse,
  CleanupMutationResponse,
  CleanupSummaryResponse,
  DarkroomBriefingResponse,
  DeadLetterBulkActionResponse,
  DeadLetterListResponse,
  BatchDeleteAssetsRequest,
  BatchDeleteAssetsResponse,
  BatchDeletePreviewRequest,
  BatchDeletePreviewResponse,
  DeleteAssetRequest,
  DeleteAssetResponse,
  DuplicateFilterType,
  DuplicateGroupListResponse,
  DuplicateListResponse,
  DuplicatePickBestRequest,
  DuplicatePickBestResponse,
  DuplicateResolveAction,
  DuplicateResolveResponse,
  EditProposalOut,
  EditStackOut,
  EntityType,
  EntityTypeFilter,
  FaceDetectionOut,
  FaceMutationResponse,
  GeminiKeyTestResponse,
  GeoNamesStatusResponse,
  IgnoredClustersResponse,
  Library,
  LocalAiProbeResponse,
  LutInfoOut,
  LutListResponse,
  MapClustersQueryParams,
  MapClustersResponse,
  MaskType,
  OnThisDayResponse,
  ParametricRecipe,
  PeopleOverviewResponse,
  PersonDetailOut,
  PersonMergeResponse,
  PersonSplitResponse,
  PersonSummaryOut,
  PetDetectResponse,
  PhotoBookCreateRequest,
  PhotoBookDetailOut,
  PhotoBookListResponse,
  PhotoBookUpdateRequest,
  PickDirectoryRequest,
  PickDirectoryResponse,
  PipelineStatusResponse,
  RejectGlobalSuggestionsResponse,
  RejectSuggestionsResponse,
  RenderVersionRequest,
  RenderVersionResponse,
  RestoreOriginalResponse,
  SearchFacetsResponse,
  SearchQueryParams,
  SearchResponse,
  SecretStatus,
  SettingsExportPayload,
  SettingsImportResult,
  SettingsPatchResponse,
  SuggestionsSortOrder,
  SettingsResponse,
  SimilarPhotosResponse,
  SlotAssignRequest,
  SpreadCreateRequest,
  SpreadUpdateRequest,
  StaticGalleryExportRequest,
  StaticGalleryExportResponse,
  TastePredictRequest,
  TastePredictResponse,
  TasteProfileResponse,
  ThemeResponse,
  TimelineBucketsResponse,
  TripDetectResponse,
  TripRouteResponse,
  UndoFaceActionResponse,
  VerifyHealthOut,
  VideoAnalyzeResponse,
  VideoTranscribeResponse,
  XmpExportRequest,
  XmpExportResult,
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
let csrfRefreshInFlight: Promise<string | null> | null = null;

export function setCsrfToken(token: string | null): void {
  cachedCsrfToken = token;
}

export function getCsrfToken(): string | null {
  return cachedCsrfToken;
}

function isCsrfForbidden(status: number, message: string, detail: unknown): boolean {
  if (status !== 403) return false;
  let detailText = '';
  if (typeof detail === 'string') {
    detailText = detail;
  } else if (typeof detail === 'object' && detail !== null && 'detail' in detail) {
    const inner = (detail as { detail: unknown }).detail;
    detailText = typeof inner === 'string' ? inner : JSON.stringify(inner);
  }
  const combined = `${message} ${detailText}`.toLowerCase();
  if (combined.includes('offline_mode') || combined.includes('offline mode')) {
    return false;
  }
  return combined.includes('csrf');
}

async function refreshCsrfToken(): Promise<string | null> {
  if (csrfRefreshInFlight) {
    return csrfRefreshInFlight;
  }
  csrfRefreshInFlight = (async () => {
    try {
      const response = await fetch('/api/bootstrap', {
        method: 'GET',
        headers: { Accept: 'application/json' },
        credentials: 'same-origin',
      });
      if (!response.ok) return null;
      const data = (await response.json()) as Partial<BootstrapResponse>;
      if (typeof data.csrf_token === 'string' && data.csrf_token.trim().length > 0) {
        cachedCsrfToken = data.csrf_token;
        return cachedCsrfToken;
      }
      return null;
    } catch {
      return null;
    } finally {
      csrfRefreshInFlight = null;
    }
  })();
  return csrfRefreshInFlight;
}

export async function apiRequest<T>(
  path: string,
  init: RequestInit = {},
  isRetry = false,
): Promise<T> {
  return request<T>(path, init, isRetry);
}

async function request<T>(path: string, init: RequestInit = {}, isRetry = false): Promise<T> {
  const method = (init.method ?? 'GET').toUpperCase();
  const headers = new Headers(init.headers);

  if (!headers.has('Accept')) {
    headers.set('Accept', 'application/json');
  }

  if (
    init.body !== undefined &&
    !(init.body instanceof FormData) &&
    !headers.has('Content-Type')
  ) {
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

    if (!isRetry && MUTATING_METHODS.has(method) && isCsrfForbidden(response.status, message, detail)) {
      const refreshed = await refreshCsrfToken();
      if (refreshed) {
        return request<T>(path, init, true);
      }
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
      collapse_bursts: params.collapse_bursts,
      person_ids:
        params.person_ids && params.person_ids.length > 0
          ? params.person_ids.join(',')
          : undefined,
      min_aesthetic: params.min_aesthetic,
      exclude_blinks: params.exclude_blinks ? true : undefined,
      exclude_clutter: params.exclude_clutter ? true : undefined,
      bbox: params.bbox,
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

  async deleteAsset(id: number, payload: DeleteAssetRequest): Promise<DeleteAssetResponse> {
    return request<DeleteAssetResponse>(`/api/assets/${encodeURIComponent(String(id))}/delete`, {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  async previewBatchDelete(
    payload: BatchDeletePreviewRequest,
  ): Promise<BatchDeletePreviewResponse> {
    return request<BatchDeletePreviewResponse>('/api/assets/batch-delete/preview', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  async batchDeleteAssets(
    payload: BatchDeleteAssetsRequest,
  ): Promise<BatchDeleteAssetsResponse> {
    return request<BatchDeleteAssetsResponse>('/api/assets/batch-delete', {
      method: 'POST',
      body: JSON.stringify(payload),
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

  async setOpenAiCompatApiKey(apiKey: string): Promise<SecretStatus> {
    return request<SecretStatus>('/api/settings/secrets/openai-compat-api-key', {
      method: 'PUT',
      body: JSON.stringify({ api_key: apiKey }),
    });
  },

  async deleteOpenAiCompatApiKey(): Promise<SecretStatus> {
    return request<SecretStatus>('/api/settings/secrets/openai-compat-api-key', {
      method: 'DELETE',
    });
  },

  async testOpenAiCompatApiKey(baseUrl?: string): Promise<GeminiKeyTestResponse> {
    return request<GeminiKeyTestResponse>('/api/settings/secrets/openai-compat-api-key/test', {
      method: 'POST',
      body: JSON.stringify(baseUrl ? { base_url: baseUrl } : {}),
    });
  },

  async setAnthropicApiKey(apiKey: string): Promise<SecretStatus> {
    return request<SecretStatus>('/api/settings/secrets/anthropic-api-key', {
      method: 'PUT',
      body: JSON.stringify({ api_key: apiKey }),
    });
  },

  async deleteAnthropicApiKey(): Promise<SecretStatus> {
    return request<SecretStatus>('/api/settings/secrets/anthropic-api-key', {
      method: 'DELETE',
    });
  },

  async testAnthropicApiKey(): Promise<GeminiKeyTestResponse> {
    return request<GeminiKeyTestResponse>('/api/settings/secrets/anthropic-api-key/test', {
      method: 'POST',
      body: JSON.stringify({}),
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

  // --------------------------------------------------------------------------
  // Milestone 2: Hybrid Search, Bursts, Duplicates, Collections, Trips, Memories
  // --------------------------------------------------------------------------

  async search(params: SearchQueryParams = {}): Promise<SearchResponse> {
    const qs = buildQuery({
      q: params.q,
      mode: params.mode ?? 'hybrid',
      year_min: params.year_min,
      year_max: params.year_max,
      camera: params.camera,
      lens: params.lens,
      country: params.country,
      region: params.region,
      city: params.city,
      min_rating: params.min_rating,
      flag: params.flag,
      media_type: params.media_type,
      quality_sharpness: params.quality_sharpness,
      quality_exposure: params.quality_exposure,
      quality_framing: params.quality_framing,
      tag: params.tag,
      library_id: params.library_id,
      person_ids:
        params.person_ids && params.person_ids.length > 0
          ? params.person_ids.join(',')
          : undefined,
      min_aesthetic: params.min_aesthetic,
      exclude_blinks: params.exclude_blinks ? true : undefined,
      exclude_clutter: params.exclude_clutter ? true : undefined,
      bbox: params.bbox,
      limit: params.limit ?? 120,
      cursor: params.cursor,
    });
    return request<SearchResponse>(`/api/search${qs}`);
  },

  async getSearchFacets(libraryId?: number | null): Promise<SearchFacetsResponse> {
    const qs = buildQuery({ library_id: libraryId });
    return request<SearchFacetsResponse>(`/api/search/facets${qs}`);
  },

  async getBurstGroup(burstGroupId: number): Promise<BurstGroupDetail> {
    return request<BurstGroupDetail>(
      `/api/bursts/${encodeURIComponent(String(burstGroupId))}`,
    );
  },

  async pickBurstWinner(burstGroupId: number, assetId: number): Promise<BurstGroupDetail> {
    return request<BurstGroupDetail>(
      `/api/bursts/${encodeURIComponent(String(burstGroupId))}/pick`,
      {
        method: 'POST',
        body: JSON.stringify({ asset_id: assetId }),
      },
    );
  },

  async recomputeBursts(
    params: { sync?: boolean; library_id?: number | null } = {},
  ): Promise<{ status: 'queued' | 'completed'; job_id?: number; summary?: Record<string, unknown> }> {
    const qs = buildQuery({
      sync: params.sync ? 'true' : undefined,
      library_id: params.library_id,
    });
    return request<{
      status: 'queued' | 'completed';
      job_id?: number;
      summary?: Record<string, unknown>;
    }>(`/api/bursts/recompute${qs}`, { method: 'POST' });
  },

  async getDuplicates(
    params: { type?: DuplicateFilterType; limit?: number; offset?: number } = {},
  ): Promise<DuplicateListResponse> {
    const qs = buildQuery({
      type: params.type ?? 'all',
      limit: params.limit ?? 50,
      offset: params.offset ?? 0,
    });
    return request<DuplicateListResponse>(`/api/duplicates${qs}`);
  },

  async getDuplicateGroups(
    params: {
      type?: DuplicateFilterType;
      include_resolved?: boolean;
      limit?: number;
      offset?: number;
    } = {},
  ): Promise<DuplicateGroupListResponse> {
    const qs = buildQuery({
      type: params.type ?? 'all',
      include_resolved: params.include_resolved ? 'true' : undefined,
      limit: params.limit ?? 30,
      offset: params.offset ?? 0,
    });
    return request<DuplicateGroupListResponse>(`/api/duplicates/groups${qs}`);
  },

  async pickBestInDuplicateGroup(
    payload: DuplicatePickBestRequest,
  ): Promise<DuplicatePickBestResponse> {
    return request<DuplicatePickBestResponse>('/api/duplicates/groups/pick-best', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  async resolveDuplicate(
    pairId: number,
    action: DuplicateResolveAction,
  ): Promise<DuplicateResolveResponse> {
    return request<DuplicateResolveResponse>(
      `/api/duplicates/${encodeURIComponent(String(pairId))}/resolve`,
      {
        method: 'POST',
        body: JSON.stringify({ action }),
      },
    );
  },

  async getCollections(kind?: 'manual' | 'smart' | 'trip'): Promise<CollectionListResponse> {
    const qs = buildQuery({ kind });
    return request<CollectionListResponse>(`/api/collections${qs}`);
  },

  async createCollection(payload: CollectionCreateRequest): Promise<CollectionOut> {
    return request<CollectionOut>('/api/collections', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  async updateCollection(id: number, payload: CollectionUpdateRequest): Promise<CollectionOut> {
    return request<CollectionOut>(`/api/collections/${encodeURIComponent(String(id))}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    });
  },

  async deleteCollection(id: number): Promise<void> {
    await request<void>(`/api/collections/${encodeURIComponent(String(id))}`, {
      method: 'DELETE',
    });
  },

  async getCollectionAssets(
    id: number,
    params: { cursor?: string | null; limit?: number } = {},
  ): Promise<AssetListResponse> {
    const qs = buildQuery({
      cursor: params.cursor,
      limit: params.limit ?? 120,
    });
    return request<AssetListResponse>(
      `/api/collections/${encodeURIComponent(String(id))}/assets${qs}`,
    );
  },

  async addCollectionItems(id: number, assetIds: number[]): Promise<void> {
    await request<void>(`/api/collections/${encodeURIComponent(String(id))}/items`, {
      method: 'POST',
      body: JSON.stringify({ asset_ids: assetIds }),
    });
  },

  async removeCollectionItem(id: number, assetId: number): Promise<void> {
    await request<void>(
      `/api/collections/${encodeURIComponent(String(id))}/items/${encodeURIComponent(String(assetId))}`,
      { method: 'DELETE' },
    );
  },

  async reorderCollectionItem(
    id: number,
    payload: { asset_id: number; before_asset_id?: number | null; after_asset_id?: number | null },
  ): Promise<void> {
    await request<void>(`/api/collections/${encodeURIComponent(String(id))}/reorder`, {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  async detectTrips(): Promise<TripDetectResponse> {
    return request<TripDetectResponse>('/api/trips/detect', {
      method: 'POST',
    });
  },

  async getOnThisDay(params: { month?: number; day?: number } = {}): Promise<OnThisDayResponse> {
    const qs = buildQuery({
      month: params.month,
      day: params.day,
    });
    return request<OnThisDayResponse>(`/api/memories/on-this-day${qs}`);
  },

  async dismissMemory(memoryKey: string): Promise<{ ok: boolean }> {
    return request<{ ok: boolean }>('/api/memories/dismiss', {
      method: 'POST',
      body: JSON.stringify({ memory_key: memoryKey }),
    });
  },

  async undismissMemory(memoryKey: string): Promise<{ ok: boolean; removed?: boolean }> {
    return request<{ ok: boolean; removed?: boolean }>('/api/memories/on-this-day/undismiss', {
      method: 'POST',
      body: JSON.stringify({ memory_key: memoryKey }),
    });
  },

  // --------------------------------------------------------------------------
  // Milestone 3: Deterministic People & Face Management
  // --------------------------------------------------------------------------

  async getPeople(entityType?: EntityTypeFilter): Promise<PeopleOverviewResponse> {
    const qs = buildQuery({ entity_type: entityType });
    return request<PeopleOverviewResponse>(`/api/people${qs}`);
  },

  async getPerson(personId: number): Promise<PersonDetailOut> {
    return request<PersonDetailOut>(`/api/people/${encodeURIComponent(String(personId))}`);
  },

  async getPersonAssets(
    personId: number,
    params: { cursor?: string | null; limit?: number } = {},
  ): Promise<AssetListResponse> {
    const qs = buildQuery({
      cursor: params.cursor,
      limit: params.limit ?? 120,
    });
    return request<AssetListResponse>(
      `/api/people/${encodeURIComponent(String(personId))}/assets${qs}`,
    );
  },

  async updatePerson(
    personId: number,
    patch: { name?: string; is_favorite?: boolean; cover_face_id?: number },
  ): Promise<PersonSummaryOut> {
    return request<PersonSummaryOut>(`/api/people/${encodeURIComponent(String(personId))}`, {
      method: 'PATCH',
      body: JSON.stringify(patch),
    });
  },

  async mergePeople(payload: {
    source_person_ids: number[];
    target_person_id: number;
  }): Promise<PersonMergeResponse> {
    return request<PersonMergeResponse>('/api/people/merge', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  async splitPerson(
    personId: number,
    payload: {
      face_ids: number[];
      new_person_name?: string;
      add_negative_constraint?: boolean;
    },
  ): Promise<PersonSplitResponse> {
    return request<PersonSplitResponse>(
      `/api/people/${encodeURIComponent(String(personId))}/split`,
      {
        method: 'POST',
        body: JSON.stringify(payload),
      },
    );
  },

  async pinPersonExemplar(
    personId: number,
    payload: { face_id: number; set_as_cover?: boolean },
  ): Promise<PersonDetailOut> {
    return request<PersonDetailOut>(
      `/api/people/${encodeURIComponent(String(personId))}/prototypes/pin`,
      {
        method: 'POST',
        body: JSON.stringify(payload),
      },
    );
  },

  async getAllSuggestions(
    options: {
      entityType?: EntityTypeFilter;
      personId?: number | null;
      sort?: SuggestionsSortOrder;
      limit?: number;
      offset?: number;
    } = {},
  ): Promise<AllSuggestionsResponse> {
    const params = new URLSearchParams();
    if (options.entityType && options.entityType !== 'all') {
      params.set('entity_type', options.entityType);
    }
    if (options.personId !== undefined && options.personId !== null) {
      params.set('person_id', String(options.personId));
    }
    if (options.sort) {
      params.set('sort', options.sort);
    }
    if (options.limit !== undefined) {
      params.set('limit', String(options.limit));
    }
    if (options.offset !== undefined) {
      params.set('offset', String(options.offset));
    }
    const qs = params.toString() ? `?${params.toString()}` : '';
    return request<AllSuggestionsResponse>(`/api/people/suggestions${qs}`);
  },

  async confirmGlobalSuggestions(
    faceIds: number[],
  ): Promise<ConfirmAllGlobalSuggestionsResponse> {
    return request<ConfirmAllGlobalSuggestionsResponse>('/api/people/suggestions/confirm', {
      method: 'POST',
      body: JSON.stringify({ face_ids: faceIds }),
    });
  },

  async rejectGlobalSuggestions(
    faceIds: number[],
  ): Promise<RejectGlobalSuggestionsResponse> {
    return request<RejectGlobalSuggestionsResponse>('/api/people/suggestions/reject', {
      method: 'POST',
      body: JSON.stringify({ face_ids: faceIds }),
    });
  },

  async confirmAllSuggestions(
    entityType: EntityTypeFilter = 'all',
  ): Promise<ConfirmAllGlobalSuggestionsResponse> {
    return request<ConfirmAllGlobalSuggestionsResponse>('/api/people/suggestions/confirm-all', {
      method: 'POST',
      body: JSON.stringify({ entity_type: entityType }),
    });
  },

  async confirmAllPersonSuggestions(personId: number): Promise<ConfirmAllSuggestionsResponse> {
    return request<ConfirmAllSuggestionsResponse>(
      `/api/people/${encodeURIComponent(String(personId))}/suggestions/confirm-all`,
      { method: 'POST' },
    );
  },

  async confirmPersonSuggestions(
    personId: number,
    faceIds?: number[],
  ): Promise<ConfirmAllSuggestionsResponse> {
    return request<ConfirmAllSuggestionsResponse>(
      `/api/people/${encodeURIComponent(String(personId))}/suggestions/confirm`,
      {
        method: 'POST',
        body: JSON.stringify(faceIds !== undefined ? { face_ids: faceIds } : {}),
      },
    );
  },

  async rejectPersonSuggestions(
    personId: number,
    faceIds?: number[],
  ): Promise<RejectSuggestionsResponse> {
    return request<RejectSuggestionsResponse>(
      `/api/people/${encodeURIComponent(String(personId))}/suggestions/reject`,
      {
        method: 'POST',
        body: JSON.stringify(faceIds !== undefined ? { face_ids: faceIds } : {}),
      },
    );
  },

  async undoFaceAction(batchUuid?: string): Promise<UndoFaceActionResponse> {
    return request<UndoFaceActionResponse>('/api/people/undo', {
      method: 'POST',
      body: JSON.stringify(batchUuid ? { batch_uuid: batchUuid } : {}),
    });
  },

  async nameCluster(
    clusterId: number,
    payload: {
      name?: string;
      person_id?: number;
      entity_type?: EntityType;
      sample_face_ids?: number[];
    },
  ): Promise<ClusterNameResponse> {
    return request<ClusterNameResponse>(
      `/api/people/clusters/${encodeURIComponent(String(clusterId))}/name`,
      {
        method: 'POST',
        body: JSON.stringify(payload),
      },
    );
  },

  async ignoreCluster(
    clusterId: number,
    payload?: { sample_face_ids?: number[] },
  ): Promise<ClusterIgnoreResponse> {
    const hasSamples = Boolean(payload?.sample_face_ids && payload.sample_face_ids.length > 0);
    return request<ClusterIgnoreResponse>(
      `/api/people/clusters/${encodeURIComponent(String(clusterId))}/ignore`,
      {
        method: 'POST',
        ...(hasSamples ? { body: JSON.stringify(payload) } : {}),
      },
    );
  },

  async getIgnoredClusters(
    params: { entityType?: EntityTypeFilter; limit?: number; offset?: number } = {},
  ): Promise<IgnoredClustersResponse> {
    const qs = buildQuery({
      entity_type: params.entityType,
      limit: params.limit ?? 24,
      offset: params.offset ?? 0,
    });
    return request<IgnoredClustersResponse>(`/api/people/clusters/ignored${qs}`);
  },

  async unignoreCluster(
    clusterId: number,
    payload?: { sample_face_ids?: number[] },
  ): Promise<ClusterUnignoreResponse> {
    const hasSamples = Boolean(payload?.sample_face_ids && payload.sample_face_ids.length > 0);
    return request<ClusterUnignoreResponse>(
      `/api/people/clusters/${encodeURIComponent(String(clusterId))}/unignore`,
      {
        method: 'POST',
        ...(hasSamples ? { body: JSON.stringify(payload) } : {}),
      },
    );
  },

  async getAssetFaces(assetId: number): Promise<{ faces: FaceDetectionOut[] }> {
    return request<{ faces: FaceDetectionOut[] }>(
      `/api/assets/${encodeURIComponent(String(assetId))}/faces`,
    );
  },

  async assignFace(
    faceId: number,
    payload: { person_id?: number; new_person_name?: string },
  ): Promise<FaceMutationResponse> {
    return request<FaceMutationResponse>(
      `/api/faces/${encodeURIComponent(String(faceId))}/assign`,
      {
        method: 'POST',
        body: JSON.stringify(payload),
      },
    );
  },

  async confirmFace(faceId: number): Promise<FaceMutationResponse> {
    return request<FaceMutationResponse>(
      `/api/faces/${encodeURIComponent(String(faceId))}/confirm`,
      { method: 'POST' },
    );
  },

  async rejectFace(
    faceId: number,
    payload?: { person_id?: number },
  ): Promise<FaceMutationResponse> {
    return request<FaceMutationResponse>(
      `/api/faces/${encodeURIComponent(String(faceId))}/reject`,
      {
        method: 'POST',
        body: JSON.stringify(payload ?? {}),
      },
    );
  },

  async ignoreFace(faceId: number): Promise<FaceMutationResponse> {
    return request<FaceMutationResponse>(
      `/api/faces/${encodeURIComponent(String(faceId))}/ignore`,
      { method: 'POST' },
    );
  },

  async reclusterFaces(): Promise<{ status: 'queued' | 'completed'; job_id?: number }> {
    return request<{ status: 'queued' | 'completed'; job_id?: number }>('/api/people/recluster', {
      method: 'POST',
    });
  },

  // --------------------------------------------------------------------------
  // Milestone 4: Parametric Edits, XMP Export & Opt-In Cloud Frontier
  // --------------------------------------------------------------------------

  async getAssetEdits(assetId: number): Promise<AssetEditsResponse> {
    return request<AssetEditsResponse>(
      `/api/assets/${encodeURIComponent(String(assetId))}/edits`,
    );
  },

  async getAssetCloudJobs(assetId: number): Promise<ActiveCloudJobOut[]> {
    return request<ActiveCloudJobOut[]>(
      `/api/assets/${encodeURIComponent(String(assetId))}/cloud-jobs`,
    );
  },

  async renderAssetVersion(
    assetId: number,
    payload: RenderVersionRequest,
  ): Promise<RenderVersionResponse> {
    return request<RenderVersionResponse>(
      `/api/assets/${encodeURIComponent(String(assetId))}/render-version`,
      {
        method: 'POST',
        body: JSON.stringify(payload),
      },
    );
  },

  async commitAssetEdits(
    assetId: number,
    payload: CommitEditsRequest,
  ): Promise<CommitEditsResponse> {
    return request<CommitEditsResponse>(
      `/api/assets/${encodeURIComponent(String(assetId))}/commit-edits`,
      {
        method: 'POST',
        body: JSON.stringify(payload),
      },
    );
  },

  async restoreAssetOriginal(assetId: number): Promise<RestoreOriginalResponse> {
    return request<RestoreOriginalResponse>(
      `/api/assets/${encodeURIComponent(String(assetId))}/restore-original`,
      { method: 'POST' },
    );
  },

  getVariantDownloadUrl(variantId: number): string {
    return `/api/variants/${encodeURIComponent(String(variantId))}/download`;
  },

  async saveAssetEdits(
    assetId: number,
    payload: { recipe: ParametricRecipe; note?: string },
  ): Promise<EditStackOut> {
    return request<EditStackOut>(`/api/assets/${encodeURIComponent(String(assetId))}/edits`, {
      method: 'PUT',
      body: JSON.stringify(payload),
    });
  },

  async revertAssetEdits(
    assetId: number,
    version?: number | null,
  ): Promise<{ active_stack: EditStackOut | null }> {
    return request<{ active_stack: EditStackOut | null }>(
      `/api/assets/${encodeURIComponent(String(assetId))}/edits/revert`,
      {
        method: 'POST',
        body: JSON.stringify(version !== undefined ? { version } : {}),
      },
    );
  },

  async acceptEditProposal(
    proposalId: number,
  ): Promise<{ proposal: EditProposalOut; active_stack?: EditStackOut | null }> {
    return request<{ proposal: EditProposalOut; active_stack?: EditStackOut | null }>(
      `/api/edits/proposals/${encodeURIComponent(String(proposalId))}/accept`,
      { method: 'POST' },
    );
  },

  async rejectEditProposal(proposalId: number): Promise<{ proposal: EditProposalOut }> {
    return request<{ proposal: EditProposalOut }>(
      `/api/edits/proposals/${encodeURIComponent(String(proposalId))}/reject`,
      { method: 'POST' },
    );
  },

  async exportXmp(payload: XmpExportRequest): Promise<XmpExportResult> {
    return request<XmpExportResult>('/api/xmp/export', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  async estimateCloud(payload: CloudEstimateRequest): Promise<CloudEstimateResponse> {
    return request<CloudEstimateResponse>('/api/cloud/estimate', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  async approveCloud(payload: CloudApproveRequest): Promise<CloudApprovalOut> {
    return request<CloudApprovalOut>('/api/cloud/approve', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  async getCloudApprovalResult(approvalId: number): Promise<CloudApprovalResultResponse> {
    return request<CloudApprovalResultResponse>(
      `/api/cloud/approvals/${encodeURIComponent(String(approvalId))}/result`,
    );
  },

  async getCloudLedger(limit = 50): Promise<CloudSpendSummaryResponse> {
    const qs = buildQuery({ limit });
    return request<CloudSpendSummaryResponse>(`/api/cloud/ledger${qs}`);
  },

  async refreshCloudModels(
    payload?: CloudModelsRefreshRequest,
  ): Promise<CloudModelsRefreshResponse> {
    return request<CloudModelsRefreshResponse>('/api/cloud/models/refresh', {
      method: 'POST',
      body: payload ? JSON.stringify(payload) : undefined,
    });
  },

  async listCloudModels(
    provider?: CloudProvider,
    baseUrl?: string,
  ): Promise<CloudModelsRefreshResponse> {
    return this.refreshCloudModels({
      provider,
      base_url: baseUrl,
    });
  },

  async getCloudUntaggedCount(
    params: { year_filter?: number | null; collection_id?: number | null } = {},
  ): Promise<CloudUntaggedCountResponse> {
    const qs = buildQuery({
      year_filter: params.year_filter,
      collection_id: params.collection_id,
    });
    return request<CloudUntaggedCountResponse>(`/api/cloud/untagged-count${qs}`);
  },

  async testGeminiApiKey(): Promise<GeminiKeyTestResponse> {
    return request<GeminiKeyTestResponse>('/api/settings/secrets/gemini-api-key/test', {
      method: 'POST',
    });
  },

  async updateLibrary(
    id: number,
    patch: { allow_in_place_xmp?: boolean; is_inbox?: boolean; settle_seconds?: number },
  ): Promise<Library> {
    return request<Library>(`/api/libraries/${encodeURIComponent(String(id))}`, {
      method: 'PATCH',
      body: JSON.stringify(patch),
    });
  },

  // --------------------------------------------------------------------------
  // Milestone 5: Photo Books, Dead-Letter, Online Backup & Settings Transfer
  // --------------------------------------------------------------------------

  async getBooks(): Promise<PhotoBookListResponse> {
    return request<PhotoBookListResponse>('/api/books');
  },

  async createBook(payload: PhotoBookCreateRequest): Promise<PhotoBookDetailOut> {
    return request<PhotoBookDetailOut>('/api/books', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  async getBook(bookId: number): Promise<PhotoBookDetailOut> {
    return request<PhotoBookDetailOut>(`/api/books/${encodeURIComponent(String(bookId))}`);
  },

  async updateBook(bookId: number, payload: PhotoBookUpdateRequest): Promise<PhotoBookDetailOut> {
    return request<PhotoBookDetailOut>(`/api/books/${encodeURIComponent(String(bookId))}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    });
  },

  async deleteBook(bookId: number): Promise<{ deleted: boolean }> {
    return request<{ deleted: boolean }>(`/api/books/${encodeURIComponent(String(bookId))}`, {
      method: 'DELETE',
    });
  },

  async addBookSpread(bookId: number, payload: SpreadCreateRequest): Promise<PhotoBookDetailOut> {
    return request<PhotoBookDetailOut>(
      `/api/books/${encodeURIComponent(String(bookId))}/spreads`,
      {
        method: 'POST',
        body: JSON.stringify(payload),
      },
    );
  },

  async updateBookSpread(
    bookId: number,
    spreadId: number,
    payload: SpreadUpdateRequest,
  ): Promise<PhotoBookDetailOut> {
    return request<PhotoBookDetailOut>(
      `/api/books/${encodeURIComponent(String(bookId))}/spreads/${encodeURIComponent(String(spreadId))}`,
      {
        method: 'PATCH',
        body: JSON.stringify(payload),
      },
    );
  },

  async deleteBookSpread(bookId: number, spreadId: number): Promise<PhotoBookDetailOut> {
    return request<PhotoBookDetailOut>(
      `/api/books/${encodeURIComponent(String(bookId))}/spreads/${encodeURIComponent(String(spreadId))}`,
      { method: 'DELETE' },
    );
  },

  async reorderBookSpreads(bookId: number, spreadIds: number[]): Promise<PhotoBookDetailOut> {
    return request<PhotoBookDetailOut>(
      `/api/books/${encodeURIComponent(String(bookId))}/spreads/reorder`,
      {
        method: 'POST',
        body: JSON.stringify({ spread_ids: spreadIds }),
      },
    );
  },

  async assignBookSlot(
    bookId: number,
    spreadId: number,
    payload: SlotAssignRequest,
  ): Promise<PhotoBookDetailOut> {
    return request<PhotoBookDetailOut>(
      `/api/books/${encodeURIComponent(String(bookId))}/spreads/${encodeURIComponent(String(spreadId))}/slots`,
      {
        method: 'PUT',
        body: JSON.stringify(payload),
      },
    );
  },

  async exportBook(bookId: number, payload: BookExportRequest): Promise<BookExportResult> {
    return request<BookExportResult>(
      `/api/books/${encodeURIComponent(String(bookId))}/export`,
      {
        method: 'POST',
        body: JSON.stringify(payload),
      },
    );
  },

  async getDeadLetterJobs(limit = 50): Promise<DeadLetterListResponse> {
    const qs = buildQuery({ limit });
    return request<DeadLetterListResponse>(`/api/pipeline/dead-letter${qs}`);
  },

  async retryJob(jobId: number): Promise<{ ok: boolean }> {
    return request<{ ok: boolean }>(
      `/api/pipeline/jobs/${encodeURIComponent(String(jobId))}/retry`,
      { method: 'POST' },
    );
  },

  async cancelJob(jobId: number): Promise<{ ok: boolean }> {
    return request<{ ok: boolean }>(
      `/api/pipeline/jobs/${encodeURIComponent(String(jobId))}/cancel`,
      { method: 'POST' },
    );
  },

  async retryAllDeadLetterJobs(): Promise<DeadLetterBulkActionResponse> {
    return request<DeadLetterBulkActionResponse>('/api/pipeline/dead-letter/retry-all', {
      method: 'POST',
    });
  },

  async dismissAllDeadLetterJobs(): Promise<DeadLetterBulkActionResponse> {
    return request<DeadLetterBulkActionResponse>('/api/pipeline/dead-letter/dismiss-all', {
      method: 'POST',
    });
  },

  async clearExpiredCloudJobs(): Promise<{
    ok: boolean;
    expired_approvals: number;
    cancelled_jobs: number;
  }> {
    return request<{ ok: boolean; expired_approvals: number; cancelled_jobs: number }>(
      '/api/pipeline/cloud/clear-expired',
      { method: 'POST' },
    );
  },

  async createOnlineBackup(): Promise<BackupResultOut> {
    return request<BackupResultOut>('/api/ops/backup', { method: 'POST' });
  },

  async verifyCatalogHealth(): Promise<VerifyHealthOut> {
    return request<VerifyHealthOut>('/api/ops/verify', { method: 'POST' });
  },

  async exportSettings(): Promise<SettingsExportPayload> {
    return request<SettingsExportPayload>('/api/settings/export');
  },

  async importSettings(settings: Record<string, string>): Promise<SettingsImportResult> {
    return request<SettingsImportResult>('/api/settings/import', {
      method: 'POST',
      body: JSON.stringify({ settings }),
    });
  },

  // --------------------------------------------------------------------------
  // Filesystem Folder Picker (Native File Manager + In-App Directory Browser)
  // --------------------------------------------------------------------------

  async pickDirectory(payload: PickDirectoryRequest = {}): Promise<PickDirectoryResponse> {
    return request<PickDirectoryResponse>('/api/fs/pick-directory', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  async browseDirectory(path?: string, showHidden = false): Promise<BrowseDirectoryResponse> {
    const qs = buildQuery({
      path: path && path.trim() ? path : undefined,
      show_hidden: showHidden,
    });
    return request<BrowseDirectoryResponse>(`/api/fs/browse${qs}`);
  },

  async createDirectory(parentPath: string, name: string): Promise<CreateDirectoryResponse> {
    return request<CreateDirectoryResponse>('/api/fs/mkdir', {
      method: 'POST',
      body: JSON.stringify({ parent_path: parentPath, name }),
    });
  },

  // --------------------------------------------------------------------------
  // Sprint 2A: Visual Similarity, Offline Map, Trip Routes & On-Demand OCR
  // --------------------------------------------------------------------------

  async getSimilarAssets(
    assetId: number,
    params: { limit?: number; exclude_same_day?: boolean } = {},
  ): Promise<SimilarPhotosResponse> {
    const qs = buildQuery({
      limit: params.limit ?? 50,
      exclude_same_day: params.exclude_same_day ?? false,
    });
    return request<SimilarPhotosResponse>(
      `/api/assets/${encodeURIComponent(String(assetId))}/similar${qs}`,
    );
  },

  async getMapClusters(params: MapClustersQueryParams = {}): Promise<MapClustersResponse> {
    const qs = buildQuery({
      min_lat: params.min_lat,
      max_lat: params.max_lat,
      min_lon: params.min_lon,
      max_lon: params.max_lon,
      zoom: params.zoom ?? 4,
      library_id: params.library_id,
      year_min: params.year_min,
      year_max: params.year_max,
    });
    return request<MapClustersResponse>(`/api/map/clusters${qs}`);
  },

  async getTripRoute(collectionId: number): Promise<TripRouteResponse> {
    return request<TripRouteResponse>(
      `/api/trips/${encodeURIComponent(String(collectionId))}/route`,
    );
  },

  async getAssetOcr(assetId: number): Promise<AssetOcrResponse> {
    return request<AssetOcrResponse>(
      `/api/assets/${encodeURIComponent(String(assetId))}/ocr`,
    );
  },

  async scanAssetOcr(assetId: number): Promise<AssetOcrResponse> {
    return request<AssetOcrResponse>(
      `/api/assets/${encodeURIComponent(String(assetId))}/ocr`,
      { method: 'POST' },
    );
  },

  // --------------------------------------------------------------------------
  // Sprint 2B: Video Intelligence, Film LUTs, AI Masking & Ask Mirrormere
  // --------------------------------------------------------------------------

  async analyzeVideo(assetId: number): Promise<VideoAnalyzeResponse> {
    return request<VideoAnalyzeResponse>(
      `/api/assets/${encodeURIComponent(String(assetId))}/video/analyze`,
      { method: 'POST' },
    );
  },

  async transcribeVideo(assetId: number): Promise<VideoTranscribeResponse> {
    return request<VideoTranscribeResponse>(
      `/api/assets/${encodeURIComponent(String(assetId))}/video/transcribe`,
      { method: 'POST' },
    );
  },

  async getLuts(): Promise<LutListResponse> {
    return request<LutListResponse>('/api/luts');
  },

  async uploadLut(
    payload: File | { name: string; cube_text: string },
  ): Promise<LutInfoOut> {
    if (typeof File !== 'undefined' && payload instanceof File) {
      const form = new FormData();
      form.append('file', payload);
      form.append('name', payload.name.replace(/\.cube$/i, ''));
      return request<LutInfoOut>('/api/luts/upload', {
        method: 'POST',
        body: form,
      });
    }
    return request<LutInfoOut>('/api/luts/upload', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  async generateAssetMask(assetId: number, maskType: MaskType): Promise<AssetMaskOut> {
    return request<AssetMaskOut>(
      `/api/assets/${encodeURIComponent(String(assetId))}/masks/${encodeURIComponent(maskType)}`,
      { method: 'POST' },
    );
  },

  async askMirrormere(payload: AskRequest): Promise<AskResponse> {
    return request<AskResponse>('/api/ask', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  // --------------------------------------------------------------------------
  // Sprint 2C: Darkroom Briefing, Personal Taste, Pets & Static Web Gallery
  // --------------------------------------------------------------------------

  async getDarkroomBriefing(): Promise<DarkroomBriefingResponse> {
    return request<DarkroomBriefingResponse>('/api/briefing');
  },

  async getTasteProfile(): Promise<TasteProfileResponse> {
    return request<TasteProfileResponse>('/api/taste/profile');
  },

  async predictTasteEdit(
    assetId: number,
    payload: TastePredictRequest = {},
  ): Promise<TastePredictResponse> {
    return request<TastePredictResponse>(
      `/api/assets/${encodeURIComponent(String(assetId))}/taste/predict`,
      {
        method: 'POST',
        body: JSON.stringify(payload),
      },
    );
  },

  async autoDevelopAsset(
    assetId: number,
    payload: AutoDevelopRequest = {},
  ): Promise<AutoDevelopResponse> {
    return request<AutoDevelopResponse>(
      `/api/assets/${encodeURIComponent(String(assetId))}/auto-develop`,
      {
        method: 'POST',
        body: JSON.stringify(payload),
      },
    );
  },

  async getAssetLensOptics(assetId: number): Promise<AssetLensOpticsOut> {
    return request<AssetLensOpticsOut>(
      `/api/assets/${encodeURIComponent(String(assetId))}/lens-optics`,
    );
  },

  async getCleanupSummary(): Promise<CleanupSummaryResponse> {
    return request<CleanupSummaryResponse>('/api/cleanup/summary');
  },

  async getCleanupItems(params: {
    category: CleanupCategory;
    limit?: number;
    offset?: number;
  }): Promise<CleanupItemsResponse> {
    const qs = new URLSearchParams({ category: params.category });
    if (params.limit !== undefined) qs.set('limit', String(params.limit));
    if (params.offset !== undefined) qs.set('offset', String(params.offset));
    return request<CleanupItemsResponse>(`/api/cleanup/items?${qs.toString()}`);
  },

  async keepCleanupItems(assetIds: number[]): Promise<CleanupMutationResponse> {
    return request<CleanupMutationResponse>('/api/cleanup/keep', {
      method: 'POST',
      body: JSON.stringify({ asset_ids: assetIds }),
    });
  },

  async reviewCleanupAgain(assetIds?: number[]): Promise<CleanupMutationResponse> {
    return request<CleanupMutationResponse>('/api/cleanup/review-again', {
      method: 'POST',
      body: JSON.stringify(assetIds ? { asset_ids: assetIds } : {}),
    });
  },

  async reportViewerActivity(active: boolean, ttlSeconds = 30): Promise<void> {
    await request<{ ok: boolean }>(
      `/api/pipeline/viewer-activity?active=${active ? 'true' : 'false'}&ttl_seconds=${ttlSeconds}`,
      { method: 'POST' },
    );
  },

  async detectAssetPets(assetId: number): Promise<PetDetectResponse> {
    return request<PetDetectResponse>(
      `/api/assets/${encodeURIComponent(String(assetId))}/pets/detect`,
      { method: 'POST' },
    );
  },

  async exportStaticGallery(
    collectionId: number,
    payload: StaticGalleryExportRequest = {},
  ): Promise<StaticGalleryExportResponse> {
    return request<StaticGalleryExportResponse>(
      `/api/collections/${encodeURIComponent(String(collectionId))}/export-gallery`,
      {
        method: 'POST',
        body: JSON.stringify(payload),
      },
    );
  },

  async getAssetIds(
    params: AssetQueryParams & {
      folder_path?: string | null;
      include_subfolders?: boolean;
      collection_id?: number | null;
      include_hidden?: boolean;
    } = {},
  ): Promise<AssetIdsResponse> {
    const qs = buildQuery({
      limit: params.limit ?? 10000,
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
      include_hidden: params.include_hidden ? true : undefined,
      collapse_bursts: params.collapse_bursts ? true : undefined,
      person_ids: params.person_ids?.length ? params.person_ids.join(',') : undefined,
      min_aesthetic: params.min_aesthetic,
      exclude_blinks: params.exclude_blinks ? true : undefined,
      exclude_clutter: params.exclude_clutter ? true : undefined,
      bbox: params.bbox,
      folder_path: params.folder_path ?? undefined,
      include_subfolders: params.include_subfolders,
      collection_id: params.collection_id,
    });
    return request<AssetIdsResponse>(`/api/assets/ids${qs}`);
  },

  async batchPatchAssets(payload: BatchAssetPatchRequest): Promise<BatchAssetPatchResponse> {
    return request<BatchAssetPatchResponse>('/api/assets/batch', {
      method: 'PATCH',
      body: JSON.stringify(payload),
    });
  },
};
