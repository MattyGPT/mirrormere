export type MediaType = 'photo' | 'video' | 'live_photo_motion' | 'animated';
export type AssetFlag = 'none' | 'pick' | 'reject';
export type LocationSource = 'gps' | 'exif_gps' | 'vlm' | 'vlm_inferred' | 'manual' | 'user_override' | string;

export interface ThemeTokens {
  bg: string;
  bg_elevated: string;
  fg: string;
  fg_muted: string;
  accent: string;
  border: string;
  danger: string;
  warning: string;
  success: string;
  radius_px: number;
}

export interface ThemeResponse {
  source: string;
  tokens: ThemeTokens;
}

export interface Library {
  id: number;
  name: string;
  root_path: string;
  is_available?: boolean;
  is_read_only?: boolean;
  asset_count?: number;
  last_scan_at?: string | null;
  created_at?: string;
}

export interface BootstrapResponse {
  app_name: string;
  version: string;
  csrf_token: string;
  theme: ThemeResponse;
  settings_version: number;
  libraries: Library[];
  offline_mode: boolean;
}

export interface AssetSummary {
  id: number;
  library_id: number;
  rel_path: string;
  filename: string;
  media_type: MediaType;
  width: number | null;
  height: number | null;
  aspect_ratio: number | null;
  captured_at: string | null;
  rating: number;
  flag: AssetFlag;
  has_live_photo: boolean;
  has_raw_pair: boolean;
  location_short: string | null;
  scene_summary: string | null;
  blurhash_or_color: string | null;
  micro_url: string | null;
  grid_url: string | null;
  duration_sec?: number | null;
}

export interface AssetListResponse {
  items: AssetSummary[];
  next_cursor: string | null;
  total_count: number;
}

export interface AssetQueryParams {
  cursor?: string | null;
  limit?: number;
  library_id?: number | null;
  media_type?: MediaType | null;
  min_rating?: number | null;
  flag?: AssetFlag | null;
  country?: string | null;
  region?: string | null;
  city?: string | null;
  q?: string | null;
  year?: number | null;
  month?: number | null;
}

export interface TimelineBucket {
  year: number;
  month: number;
  count: number;
}

export interface TimelineBucketsResponse {
  buckets: TimelineBucket[];
}

export interface AssetMetadata {
  camera_make: string | null;
  camera_model: string | null;
  lens_model: string | null;
  focal_length_mm: number | null;
  aperture: number | null;
  shutter_speed: string | null;
  iso: number | null;
  gps_lat: number | null;
  gps_lon: number | null;
}

export interface AssetLocation {
  country: string | null;
  region: string | null;
  city: string | null;
  locality: string | null;
  source: LocationSource | null;
}

export interface AssetVlmAnnotation {
  model_id: string | null;
  scene_summary: string | null;
  tags: string[];
  subjects: string[];
  objects: string[];
  setting: string | null;
  lighting: string | null;
  mood: string[];
  quality_sharpness: string | null;
  quality_exposure: string | null;
  quality_framing: string | null;
  aesthetic_tier: number | null;
  is_screenshot_or_doc: boolean;
  ocr_text: string | null;
}

export interface AssetPairInfo {
  id?: number;
  pair_type?: string;
  asset_id?: number;
  partner_asset_id?: number;
  filename?: string;
  rel_path?: string;
}

export interface AssetDetail extends AssetSummary {
  loupe_url: string | null;
  original_url: string | null;
  live_video_url: string | null;
  byte_size: number | null;
  metadata: AssetMetadata | null;
  location: AssetLocation | null;
  vlm: AssetVlmAnnotation | null;
  pairs: AssetPairInfo[];
  user_caption: string | null;
}

export interface AssetPatchRequest {
  rating?: number;
  flag?: AssetFlag;
  is_hidden?: boolean;
  user_caption?: string;
}

export type LaneName =
  | 'ui_urgent'
  | 'ingest_fast'
  | 'thumbs'
  | 'face_cpu'
  | 'vlm_local'
  | 'cloud_optin';

export type LaneState =
  | 'running'
  | 'paused_user'
  | 'paused_circuit_breaker'
  | 'paused_offline'
  | 'paused'
  | string;

export interface PipelineLaneStatus {
  lane: LaneName | string;
  state: LaneState;
  concurrency_limit: number;
  circuit_state: 'closed' | 'open' | 'half_open' | string;
  queued: number;
  running: number;
  failed: number;
}

export interface PipelineCounts {
  queued: number;
  running: number;
  succeeded: number;
  failed: number;
  dead_letter: number;
}

export interface LlamaStatus {
  reachable: boolean;
  base_url: string;
  loaded_models: string[];
  active_model: string | null;
}

export interface PipelineStatusResponse {
  lanes: PipelineLaneStatus[];
  counts: PipelineCounts;
  llama_status: LlamaStatus;
  offline_mode: boolean;
}

export interface SecretStatus {
  configured: boolean;
  hint: string | null;
}

export interface HardwareProfile {
  cpu_cores: number;
  ram_gib: number;
  gpu_name: string | null;
  vram_mib: number | null;
  disk_free_gib: number;
}

export interface SettingsResponse {
  settings_version: number;
  settings: Record<string, string>;
  secrets: {
    gemini_api_key: SecretStatus;
  };
  hardware_profile: HardwareProfile;
}

export interface SettingsPatchResponse {
  settings_version: number;
  settings: Record<string, string>;
}

export interface LocalAiModelInfo {
  id: string;
  loaded: boolean;
  is_vision: boolean;
}

export interface LocalAiProbeResponse {
  reachable: boolean;
  models: LocalAiModelInfo[];
  error?: string | null;
}

export interface GeoNamesStatusResponse {
  installed: boolean;
  path: string | null;
  place_count: number;
  has_landmarks: boolean;
}

export type SseEventName =
  | 'theme_updated'
  | 'pipeline_progress'
  | 'asset_updated'
  | 'scan_progress'
  | 'settings_updated';
