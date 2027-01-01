import { ApiError, CSRF_HEADER, getCsrfToken, setCsrfToken } from './client';
import type { BootstrapResponse } from './types';

export type ShareSizePreset = 'original' | '4k' | '2k' | 'compact';
export type ShareOutputFormat = 'jpeg' | 'png' | 'webp';
export type ShareExportMode = 'zip_download' | 'folder' | 'google_photos_handoff';
export type ShareLinkStatus = 'active' | 'revoked' | 'expired';
export type ShareGalleryTheme = 'obsidian' | 'paper' | 'cinema';
export type ShareEdgeSyncStatus = 'local' | 'bundled' | 'synced' | 'error';
export type SharePublishProvider = 'encrypted_gallery' | 'self_hosted_static' | 's3_r2';
export type ShareDestinationProvider = SharePublishProvider | 'tailscale_lan' | 'oci_edge';

export interface ShareClipboardRequest {
  asset_id: number;
  strip_metadata: boolean;
  bake_edits: boolean;
  size_preset: ShareSizePreset;
}

export interface ShareClipboardResponse {
  copied: boolean;
  method: string;
  byte_size: number;
  filename: string;
  message: string;
}

export interface ShareExportRequest {
  asset_ids: number[];
  mode: ShareExportMode;
  output_dir?: string | null;
  album_name?: string;
  strip_metadata: boolean;
  bake_edits: boolean;
  size_preset: ShareSizePreset;
  output_format?: ShareOutputFormat;
}

export interface ShareExportFolderResponse {
  exported_count: number;
  output_dir: string;
  files: string[];
  total_bytes: number;
  handoff_url: string | null;
}

export interface ShareZipDownloadResult {
  blob: Blob;
  filename: string;
  byte_size: number;
}

export interface ShareRevealResponse {
  opened: boolean;
  path: string;
}

export interface CreateShareLinkRequest {
  title: string;
  asset_ids: number[];
  strip_metadata: boolean;
  bake_edits: boolean;
  size_preset: ShareSizePreset;
  allow_download: boolean;
  allow_favorites?: boolean;
  password?: string | null;
  expires_in_hours?: number | null;
  slug?: string | null;
  description?: string | null;
  theme?: ShareGalleryTheme;
  cover_asset_id?: number | null;
  publish_to_edge?: boolean;
}

export interface ShareLink {
  id: number;
  token: string;
  slug?: string | null;
  title: string;
  description?: string | null;
  theme?: ShareGalleryTheme | string;
  provider: string;
  status: ShareLinkStatus;
  share_url: string;
  asset_count: number;
  cover_asset_id: number | null;
  strip_metadata: boolean;
  bake_edits: boolean;
  size_preset: ShareSizePreset | string;
  allow_download: boolean;
  allow_favorites?: boolean;
  has_password: boolean;
  expires_at: string | null;
  view_count: number;
  favorite_count?: number;
  edge_status?: ShareEdgeSyncStatus | string;
  edge_synced_at?: string | null;
  edge_error?: string | null;
  bundle_version?: string | null;
  created_at: string;
  revoked_at: string | null;
}

export interface ShareEdgeStatus {
  public_origin: string;
  oci_configured: boolean;
  oci_host: string | null;
  oci_shares_dir: string;
}

export interface ShareLinkFavoriteItem {
  asset_id: number;
  filename: string;
  stem: string;
  captured_at_utc: string;
  count: number;
  visitors: string[];
}

export interface ShareLinkFavoritesResponse {
  link_id: number;
  total_favorites: number;
  items: ShareLinkFavoriteItem[];
}

export interface ShareLinksResponse {
  links: ShareLink[];
}

export interface ShareDestination {
  id: number;
  name: string;
  provider: ShareDestinationProvider;
  config: Record<string, unknown>;
  is_default?: boolean;
  created_at: string;
  updated_at?: string;
}

export interface ShareDestinationsResponse {
  destinations: ShareDestination[];
}

export interface CreateShareDestinationRequest {
  name: string;
  provider: SharePublishProvider;
  config: Record<string, unknown>;
}

export interface SharePublishRequest {
  provider: SharePublishProvider;
  title: string;
  asset_ids: number[];
  destination_id?: number | null;
  output_dir?: string | null;
  password?: string | null;
  strip_metadata: boolean;
  bake_edits: boolean;
  size_preset: ShareSizePreset;
}

export interface SharePublishResponse {
  provider: string;
  published_count: number;
  output_dir: string | null;
  url: string | null;
  message: string;
}

const MUTATING_METHODS = new Set(['POST', 'PATCH', 'PUT', 'DELETE']);

export function shareProxyThumbUrl(assetId: number): string {
  return `/media/proxy/${encodeURIComponent(String(assetId))}/micro_320`;
}

export function resolveShareUrl(shareUrl: string): string {
  const trimmed = shareUrl.trim();
  if (!trimmed) return '';
  if (/^https?:\/\//i.test(trimmed)) return trimmed;
  if (typeof window !== 'undefined' && window.location?.origin) {
    const prefix = trimmed.startsWith('/') ? '' : '/';
    return `${window.location.origin}${prefix}${trimmed}`;
  }
  return trimmed;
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

async function shareFetch(
  path: string,
  init: RequestInit = {},
  isRetry = false,
): Promise<Response> {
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

    if (!isRetry && MUTATING_METHODS.has(method) && isCsrfForbidden(response.status, message, detail)) {
      const refreshed = await refreshCsrfToken();
      if (refreshed) {
        return shareFetch(path, init, true);
      }
    }

    throw new ApiError(response.status, message, detail);
  }

  return response;
}

async function shareJsonRequest<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await shareFetch(path, init);
  if (response.status === 204) {
    return undefined as T;
  }
  return (await response.json()) as T;
}

function parseFilenameFromDisposition(header: string | null, fallback: string): string {
  if (!header) return fallback;
  const utf8Match = /filename\*=UTF-8''([^;\s]+)/i.exec(header);
  if (utf8Match?.[1]) {
    try {
      return decodeURIComponent(utf8Match[1]);
    } catch {
      return utf8Match[1];
    }
  }
  const quotedMatch = /filename="([^"]+)"/i.exec(header);
  if (quotedMatch?.[1]) {
    return quotedMatch[1];
  }
  const plainMatch = /filename=([^;\s]+)/i.exec(header);
  if (plainMatch?.[1]) {
    return plainMatch[1];
  }
  return fallback;
}

export function triggerBrowserDownload(blob: Blob, filename: string): void {
  if (typeof document === 'undefined' || typeof URL === 'undefined') return;
  if (typeof URL.createObjectURL !== 'function') return;
  const objectUrl = URL.createObjectURL(blob);
  try {
    const anchor = document.createElement('a');
    anchor.href = objectUrl;
    anchor.download = filename;
    anchor.style.display = 'none';
    document.body.appendChild(anchor);
    anchor.click();
    document.body.removeChild(anchor);
  } finally {
    if (typeof URL.revokeObjectURL === 'function') {
      URL.revokeObjectURL(objectUrl);
    }
  }
}

export async function copyAssetToClipboard(
  payload: ShareClipboardRequest,
): Promise<ShareClipboardResponse> {
  return shareJsonRequest<ShareClipboardResponse>('/api/share/clipboard', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function exportShareFolder(
  payload: Omit<ShareExportRequest, 'mode'> & { mode: 'folder' | 'google_photos_handoff' },
): Promise<ShareExportFolderResponse> {
  return shareJsonRequest<ShareExportFolderResponse>('/api/share/export', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export interface ShareExportFileRequest {
  asset_id: number;
  strip_metadata: boolean;
  bake_edits: boolean;
  size_preset: ShareSizePreset;
  output_format: ShareOutputFormat;
}

export interface ShareRenderedFileResult {
  blob: Blob;
  filename: string;
  mime_type: string;
  byte_size: number;
}

export async function fetchRenderedShareFile(
  payload: ShareExportFileRequest,
): Promise<ShareRenderedFileResult> {
  const response = await shareFetch('/api/share/export-file', {
    method: 'POST',
    headers: {
      Accept: 'image/*, application/octet-stream, application/json',
    },
    body: JSON.stringify(payload),
  });
  const blob = await response.blob();
  const headerName = response.headers.get('x-mirrormere-filename');
  const fallbackExt = payload.output_format === 'png' ? 'png' : payload.output_format === 'webp' ? 'webp' : 'jpg';
  const filename =
    (headerName && headerName.trim()) ||
    parseFilenameFromDisposition(
      response.headers.get('content-disposition'),
      `photo_${payload.asset_id}.${fallbackExt}`,
    );
  return {
    blob,
    filename,
    mime_type: response.headers.get('content-type') || blob.type || 'application/octet-stream',
    byte_size: blob.size,
  };
}

export async function downloadShareZip(
  payload: Omit<ShareExportRequest, 'mode'>,
  autoDownload = true,
): Promise<ShareZipDownloadResult> {
  const response = await shareFetch('/api/share/export', {
    method: 'POST',
    headers: {
      Accept: 'application/zip, application/octet-stream, application/json',
    },
    body: JSON.stringify({
      ...payload,
      mode: 'zip_download' satisfies ShareExportMode,
    }),
  });
  const blob = await response.blob();
  const safeBase = (payload.album_name?.trim() || 'mirrormere-share')
    .replace(/[^a-zA-Z0-9._-]+/g, '_')
    .replace(/^_+|_+$/g, '');
  const fallbackName = `${safeBase || 'mirrormere-share'}.zip`;
  const filename = parseFilenameFromDisposition(
    response.headers.get('content-disposition'),
    fallbackName,
  );
  if (autoDownload) {
    triggerBrowserDownload(blob, filename);
  }
  return {
    blob,
    filename,
    byte_size: blob.size,
  };
}

export async function revealInFileManager(path: string): Promise<ShareRevealResponse> {
  return shareJsonRequest<ShareRevealResponse>('/api/share/reveal', {
    method: 'POST',
    body: JSON.stringify({ path }),
  });
}

export async function createShareLink(payload: CreateShareLinkRequest): Promise<ShareLink> {
  return shareJsonRequest<ShareLink>('/api/share/links', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function listShareLinks(signal?: AbortSignal): Promise<ShareLinksResponse> {
  return shareJsonRequest<ShareLinksResponse>('/api/share/links', {
    method: 'GET',
    signal,
  });
}

export async function revokeShareLink(linkId: number): Promise<ShareLink> {
  return shareJsonRequest<ShareLink>(`/api/share/links/${encodeURIComponent(String(linkId))}`, {
    method: 'DELETE',
  });
}

export async function getShareEdgeStatus(signal?: AbortSignal): Promise<ShareEdgeStatus> {
  return shareJsonRequest<ShareEdgeStatus>('/api/share/edge-status', {
    method: 'GET',
    signal,
  });
}

export async function syncShareLinkEdge(linkId: number): Promise<ShareLink> {
  return shareJsonRequest<ShareLink>(
    `/api/share/links/${encodeURIComponent(String(linkId))}/sync-edge`,
    {
      method: 'POST',
    },
  );
}

export async function getShareLinkFavorites(
  linkId: number,
  signal?: AbortSignal,
): Promise<ShareLinkFavoritesResponse> {
  return shareJsonRequest<ShareLinkFavoritesResponse>(
    `/api/share/links/${encodeURIComponent(String(linkId))}/favorites`,
    {
      method: 'GET',
      signal,
    },
  );
}

export async function listShareDestinations(
  signal?: AbortSignal,
): Promise<ShareDestinationsResponse> {
  return shareJsonRequest<ShareDestinationsResponse>('/api/share/destinations', {
    method: 'GET',
    signal,
  });
}

export async function createShareDestination(
  payload: CreateShareDestinationRequest,
): Promise<ShareDestination> {
  return shareJsonRequest<ShareDestination>('/api/share/destinations', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function deleteShareDestination(destId: number): Promise<{ deleted: boolean }> {
  return shareJsonRequest<{ deleted: boolean }>(
    `/api/share/destinations/${encodeURIComponent(String(destId))}`,
    {
      method: 'DELETE',
    },
  );
}

export async function publishShare(payload: SharePublishRequest): Promise<SharePublishResponse> {
  return shareJsonRequest<SharePublishResponse>('/api/share/publish', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export const sharingApi = {
  copyAssetToClipboard,
  exportShareFolder,
  downloadShareZip,
  revealInFileManager,
  createShareLink,
  listShareLinks,
  revokeShareLink,
  getShareEdgeStatus,
  syncShareLinkEdge,
  getShareLinkFavorites,
  listShareDestinations,
  createShareDestination,
  deleteShareDestination,
  publishShare,
  shareProxyThumbUrl,
  resolveShareUrl,
  triggerBrowserDownload,
};
