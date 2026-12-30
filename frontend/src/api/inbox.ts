import { ApiError, CSRF_HEADER, getCsrfToken, setCsrfToken } from './client';
import type { AssetSummary, BootstrapResponse } from './types';

export type LibraryRole = 'main' | 'inbox';

export interface InboxLibrary {
  id: number;
  name: string;
  root_path: string;
  role: LibraryRole;
  asset_count: number;
  indexed_count: number;
}

export interface InboxLibrariesResponse {
  inbox_libraries: InboxLibrary[];
  main_libraries: InboxLibrary[];
}

export interface UpsertInboxLibraryRequest {
  root_path?: string;
  name?: string;
  library_id?: number;
  role?: LibraryRole;
  auto_scan?: boolean;
}

export interface InboxIndexedSummary {
  total: number;
  thumbs_done: number;
  exif_done: number;
  faces_done: number;
  vlm_done: number;
  duplicates_in_main: number;
}

export interface InboxDuplicateMatch {
  asset_id: number;
  rel_path: string;
  match_type: string;
}

export interface InboxItem {
  asset: AssetSummary;
  library_id: number;
  rel_path: string;
  people_names: string[];
  location_label: string | null;
  vlm_tags: string[];
  has_edits: boolean;
  has_variants: boolean;
  duplicate_in_main: InboxDuplicateMatch | null;
}

export interface InboxEventGroup {
  group_id: string;
  title: string;
  date_label: string;
  location_label: string | null;
  people_names: string[];
  item_count: number;
  items: InboxItem[];
}

export interface InboxItemsResponse {
  inbox_libraries: InboxLibrary[];
  main_libraries: InboxLibrary[];
  total_items: number;
  ignored_count?: number;
  indexed_summary: InboxIndexedSummary;
  groups: InboxEventGroup[];
  has_more: boolean;
  next_offset: number | null;
}

export interface InboxItemsQueryParams {
  library_id?: number | null;
  limit?: number;
  offset?: number;
  show_ignored?: boolean;
}

export interface InboxIgnoreRequest {
  asset_ids?: number[];
  ignore_all?: boolean;
  library_id?: number | null;
}

export interface InboxIgnoreResponse {
  count: number;
  ignored_count: number;
}

export interface FolderSuggestionAlternative {
  folder: string;
  is_new_folder: boolean;
  confidence: number;
  reason: string;
}

export interface FolderSuggestion {
  asset_id: number;
  suggested_folder: string;
  is_new_folder: boolean;
  confidence: number;
  reason: string;
  alternatives: FolderSuggestionAlternative[];
}

export interface SuggestFoldersRequest {
  asset_ids: number[];
  target_library_id?: number | null;
}

export interface SuggestFoldersResponse {
  target_library_id: number;
  existing_folders: string[];
  suggestions: FolderSuggestion[];
}

export interface FileInboxItemRequest {
  asset_id: number;
  target_library_id: number;
  target_folder: string;
  normalize_filename?: boolean;
}

export interface FileInboxRequest {
  items: FileInboxItemRequest[];
  normalize_filenames?: boolean;
}

export interface FileInboxResultItem {
  asset_id: number;
  status: 'moved' | 'failed';
  target_rel_path: string | null;
  error: string | null;
}

export interface FileInboxResponse {
  moved_count: number;
  failed_count: number;
  results: FileInboxResultItem[];
}

export interface TrashInboxRequest {
  asset_ids: number[];
  confirm: boolean;
}

export interface TrashInboxResultItem {
  asset_id: number;
  status: 'trashed' | 'failed';
  trash_path: string | null;
  error: string | null;
}

export interface TrashInboxResponse {
  trashed_count: number;
  failed_count: number;
  results: TrashInboxResultItem[];
}

const MUTATING_METHODS = new Set(['POST', 'PATCH', 'PUT', 'DELETE']);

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
  try {
    const response = await fetch('/api/bootstrap', {
      method: 'GET',
      headers: { Accept: 'application/json' },
      credentials: 'same-origin',
    });
    if (!response.ok) return null;
    const data = (await response.json()) as Partial<BootstrapResponse>;
    if (typeof data.csrf_token === 'string' && data.csrf_token.trim().length > 0) {
      setCsrfToken(data.csrf_token);
      return data.csrf_token;
    }
    return null;
  } catch {
    return null;
  }
}

async function inboxRequest<T>(
  path: string,
  init: RequestInit = {},
  isRetry = false,
): Promise<T> {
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

  const csrfToken = getCsrfToken();
  if (MUTATING_METHODS.has(method) && csrfToken) {
    headers.set(CSRF_HEADER, csrfToken);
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
            const inner = (detail as { detail: unknown }).detail;
            message = typeof inner === 'string' ? inner : JSON.stringify(inner);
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

    if (
      !isRetry &&
      MUTATING_METHODS.has(method) &&
      isCsrfForbidden(response.status, message, detail)
    ) {
      const refreshed = await refreshCsrfToken();
      if (refreshed) {
        return inboxRequest<T>(path, init, true);
      }
    }

    throw new ApiError(response.status, message, detail);
  }

  if (response.status === 204) {
    return undefined as T;
  }

  return (await response.json()) as T;
}

export function inboxThumbUrl(
  asset: AssetSummary,
  size: 'grid_640' | 'micro_320' = 'grid_640',
): string {
  if (size === 'grid_640' && asset.grid_url) {
    return asset.grid_url;
  }
  if (size === 'micro_320' && asset.micro_url) {
    return asset.micro_url;
  }
  return `/media/proxy/${encodeURIComponent(String(asset.id))}/${size}`;
}

export async function getInboxLibraries(signal?: AbortSignal): Promise<InboxLibrariesResponse> {
  return inboxRequest<InboxLibrariesResponse>('/api/inbox/libraries', {
    method: 'GET',
    signal,
  });
}

export async function upsertInboxLibrary(
  payload: UpsertInboxLibraryRequest,
): Promise<InboxLibrary> {
  return inboxRequest<InboxLibrary>('/api/inbox/libraries', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function getInboxItems(
  params: InboxItemsQueryParams = {},
  signal?: AbortSignal,
): Promise<InboxItemsResponse> {
  const search = new URLSearchParams();
  if (params.library_id !== undefined && params.library_id !== null) {
    search.set('library_id', String(params.library_id));
  }
  search.set('limit', String(params.limit ?? 120));
  search.set('offset', String(params.offset ?? 0));
  if (params.show_ignored) {
    search.set('show_ignored', 'true');
  }
  return inboxRequest<InboxItemsResponse>(`/api/inbox/items?${search.toString()}`, {
    method: 'GET',
    signal,
  });
}

export async function suggestInboxFolders(
  payload: SuggestFoldersRequest,
): Promise<SuggestFoldersResponse> {
  return inboxRequest<SuggestFoldersResponse>('/api/inbox/suggest-folders', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function fileInboxItems(payload: FileInboxRequest): Promise<FileInboxResponse> {
  return inboxRequest<FileInboxResponse>('/api/inbox/file', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function trashInboxItems(payload: TrashInboxRequest): Promise<TrashInboxResponse> {
  return inboxRequest<TrashInboxResponse>('/api/inbox/trash', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function ignoreInboxItems(
  payload: InboxIgnoreRequest,
): Promise<InboxIgnoreResponse> {
  return inboxRequest<InboxIgnoreResponse>('/api/inbox/ignore', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function unignoreInboxItems(
  payload: InboxIgnoreRequest,
): Promise<InboxIgnoreResponse> {
  return inboxRequest<InboxIgnoreResponse>('/api/inbox/unignore', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export const inboxApi = {
  getInboxLibraries,
  upsertInboxLibrary,
  getInboxItems,
  suggestInboxFolders,
  fileInboxItems,
  trashInboxItems,
  ignoreInboxItems,
  unignoreInboxItems,
  inboxThumbUrl,
};
