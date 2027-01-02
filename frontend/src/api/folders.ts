import { apiRequest } from './client';
import type { AssetFlag, AssetSummary } from './types';

export type FolderSort = 'newest' | 'oldest' | 'filename';
export type FolderMatchReason = 'exact' | 'tokens' | 'fuzzy' | 'semantic' | 'hybrid';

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
  rejected_count?: number;
  has_more: boolean;
  next_offset: number | null;
}

export interface FolderAssetsQueryParams {
  library_id: number;
  folder_path?: string;
  include_subfolders?: boolean;
  sort?: FolderSort;
  flag?: AssetFlag;
  limit?: number;
  offset?: number;
}

export interface FolderSearchHit {
  library_id: number;
  library_name: string;
  folder_path: string;
  leaf_name: string;
  asset_count: number;
  direct_count: number;
  cover_asset_id: number | null;
  cover_url: string | null;
  score: number;
  match_reason: FolderMatchReason;
}

export interface FolderSearchResponse {
  query: string;
  items: FolderSearchHit[];
  total: number;
  used_semantic: boolean;
}

export interface MoveAssetsRequest {
  asset_ids: number[];
  target_library_id: number;
  target_folder_path: string;
  create_folder?: boolean;
  move_companions?: boolean;
}

export interface MovedAssetRecord {
  asset_id: number;
  old_library_id: number;
  old_rel_path: string;
  old_dir_path: string;
  old_filename: string;
  new_library_id: number;
  new_rel_path: string;
  new_dir_path: string;
  new_filename: string;
  is_companion: boolean;
  companion_of_asset_id: number | null;
  moved_sidecars: Array<Record<string, string>>;
  used_cross_fs_copy: boolean;
}

export interface MoveAssetError {
  asset_id: number;
  error: string;
}

export interface MoveUndoEntry {
  asset_id: number;
  old_library_id: number;
  old_dir_path: string;
  old_rel_path: string;
  old_filename: string;
}

export interface MoveAssetsResponse {
  moved_count: number;
  skipped_count: number;
  failed_count: number;
  target_library_id: number;
  target_folder_path: string;
  moved: MovedAssetRecord[];
  errors: MoveAssetError[];
  undo: MoveUndoEntry[];
}

export function folderCoverUrl(coverAssetId: number): string {
  return `/media/proxy/${encodeURIComponent(String(coverAssetId))}/micro_320`;
}

export async function getFolderTree(signal?: AbortSignal): Promise<FolderTreeResponse> {
  return apiRequest<FolderTreeResponse>('/api/folders/tree', { method: 'GET', signal });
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
  if (params.flag !== undefined) {
    search.set('flag', params.flag);
  }
  if (params.limit !== undefined) {
    search.set('limit', String(params.limit));
  }
  if (params.offset !== undefined && params.offset > 0) {
    search.set('offset', String(params.offset));
  }
  return apiRequest<FolderAssetsResponse>(`/api/folders/assets?${search.toString()}`, {
    method: 'GET',
    signal,
  });
}

export async function searchFolders(
  query: string,
  options: { libraryId?: number | null; limit?: number; signal?: AbortSignal } = {},
): Promise<FolderSearchResponse> {
  const search = new URLSearchParams();
  search.set('q', query);
  if (options.libraryId != null) {
    search.set('library_id', String(options.libraryId));
  }
  if (options.limit != null) {
    search.set('limit', String(options.limit));
  }
  return apiRequest<FolderSearchResponse>(`/api/folders/search?${search.toString()}`, {
    method: 'GET',
    signal: options.signal,
  });
}

export async function moveAssetsToFolder(
  payload: MoveAssetsRequest,
): Promise<MoveAssetsResponse> {
  return apiRequest<MoveAssetsResponse>('/api/folders/move-assets', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export const foldersApi = {
  getFolderTree,
  getFolderAssets,
  searchFolders,
  moveAssetsToFolder,
  folderCoverUrl,
};
