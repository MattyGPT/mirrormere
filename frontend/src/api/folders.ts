import { ApiError } from './client';
import type { AssetSummary } from './types';

export type FolderSort = 'newest' | 'oldest' | 'filename';

export interface FolderNode {
  path: string;
  name: string;
  direct_count: number;
  total_count: number;
  cover_asset_id: number | null;
  children: FolderNode[];
}

export interface LibraryFolderRoot {
  library_id: number;
  library_name: string;
  root_path: string;
  direct_count: number;
  total_count: number;
  cover_asset_id: number | null;
  children: FolderNode[];
}

export interface FolderTreeResponse {
  libraries: LibraryFolderRoot[];
}

export interface FolderAssetsResponse {
  items: AssetSummary[];
  total: number;
  has_more: boolean;
  next_offset: number | null;
}

export interface FolderAssetsQueryParams {
  library_id: number;
  folder_path?: string;
  include_subfolders?: boolean;
  sort?: FolderSort;
  limit?: number;
  offset?: number;
}

export function folderCoverUrl(coverAssetId: number): string {
  return `/media/proxy/${encodeURIComponent(String(coverAssetId))}/micro_320`;
}

async function folderRequest<T>(path: string, signal?: AbortSignal): Promise<T> {
  const response = await fetch(path, {
    method: 'GET',
    headers: { Accept: 'application/json' },
    credentials: 'same-origin',
    signal,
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
    throw new ApiError(response.status, message, detail);
  }

  return (await response.json()) as T;
}

export async function getFolderTree(signal?: AbortSignal): Promise<FolderTreeResponse> {
  return folderRequest<FolderTreeResponse>('/api/folders/tree', signal);
}

export async function getFolderAssets(
  params: FolderAssetsQueryParams,
  signal?: AbortSignal,
): Promise<FolderAssetsResponse> {
  const search = new URLSearchParams();
  search.set('library_id', String(params.library_id));
  if (params.folder_path !== undefined && params.folder_path !== '') {
    search.set('folder_path', params.folder_path);
  }
  if (params.include_subfolders !== undefined) {
    search.set('include_subfolders', String(params.include_subfolders));
  }
  if (params.sort !== undefined) {
    search.set('sort', params.sort);
  }
  if (params.limit !== undefined) {
    search.set('limit', String(params.limit));
  }
  if (params.offset !== undefined && params.offset > 0) {
    search.set('offset', String(params.offset));
  }
  return folderRequest<FolderAssetsResponse>(`/api/folders/assets?${search.toString()}`, signal);
}

export const foldersApi = {
  getFolderTree,
  getFolderAssets,
  folderCoverUrl,
};
