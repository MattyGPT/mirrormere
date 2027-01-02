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
  allow_in_place_xmp?: boolean;
  is_inbox?: boolean;
  role?: 'main' | 'inbox';
  settle_seconds?: number;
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
  is_remote?: boolean;
  read_only?: boolean;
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
  duration_ms?: number | null;
  file_size?: number | null;
  byte_size?: number | null;
  burst_group_id?: number | null;
  burst_count?: number;
  sharpness_score?: number | null;
  aesthetic_score?: number | null;
  is_clutter_candidate?: boolean;
  has_blinking_face?: boolean;
  video_sprite_url?: string | null;
  video_sprite_meta?: VideoSpriteMeta | null;
  matched_timestamp_sec?: number | null;
  date_precision?: 'year' | 'month' | 'day' | 'time';
  date_source?: string | null;
  date_conflict_year?: number | null;
  quality_issue?: 'too_dark' | 'too_bright' | 'blurry' | 'low_contrast' | null;
  cleanup_dismissed?: boolean;
  edit_proxy_rev?: number;
  video_proxy_url?: string | null;
  has_motion_photo?: boolean;
  motion_video_url?: string | null;
}

export interface AssetIdsResponse {
  asset_ids: number[];
  total_count: number;
  truncated: boolean;
}

export interface BatchAssetPatchRequest {
  asset_ids: number[];
  rating?: number;
  flag?: AssetFlag;
}

export interface BatchAssetPatchResponse {
  updated_ids: number[];
  updated_count: number;
  rating: number | null;
  flag: AssetFlag | null;
}

export interface AssetListResponse {
  items: AssetSummary[];
  next_cursor: string | null;
  total_count: number;
  rejected_count?: number | null;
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
  collapse_bursts?: boolean;
  person_ids?: number[] | null;
  min_aesthetic?: number | null;
  exclude_blinks?: boolean;
  exclude_clutter?: boolean;
  bbox?: string | null;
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
  faces?: FaceDetectionOut[];
  active_edit_stack?: EditStackOut | null;
  variants?: AssetVariantOut[];
  edit_proposals?: EditProposalOut[];
  ocr_full_text?: string | null;
  ocr_blocks?: OcrBlockOut[];
  video_intelligence?: VideoIntelligenceOut | null;
  available_masks?: AssetMaskOut[];
  burst_group?: BurstGroupOut | null;
}

export interface AssetPatchRequest {
  rating?: number;
  flag?: AssetFlag;
  is_hidden?: boolean;
  user_caption?: string;
}

export type DeleteAssetMode = 'trash' | 'permanent';

export interface DeleteAssetRequest {
  confirm: boolean;
  mode?: DeleteAssetMode;
  include_paired_files?: boolean;
}

export interface DeleteAssetResponse {
  asset_id: number;
  deleted_asset_ids: number[];
  mode: DeleteAssetMode;
  deleted_paths: string[];
  trash_paths: string[];
  already_missing: boolean;
}

export interface BatchDeletePreviewRequest {
  asset_ids?: number[];
  rejected_only?: boolean;
  library_id?: number | null;
  folder_path?: string | null;
  include_subfolders?: boolean;
  year?: number | null;
  month?: number | null;
  q?: string | null;
  include_paired_files?: boolean;
  include_sidecars?: boolean;
}

export interface BatchDeletePreviewResponse {
  asset_ids: number[];
  total_assets: number;
  raw_count: number;
  rejected_count?: number;
  rejected_asset_ids?: number[];
  companion_count: number;
  sidecar_count: number;
  total_bytes: number;
  sample_filenames: string[];
}

export interface BatchDeleteAssetsRequest extends BatchDeletePreviewRequest {
  confirm: boolean;
  mode?: DeleteAssetMode;
}

export interface BatchDeleteFailedItem {
  asset_id: number;
  filename: string;
  error: string;
}

export interface BatchDeleteAssetsResponse {
  deleted_count: number;
  deleted_asset_ids: number[];
  failed_count: number;
  failed: BatchDeleteFailedItem[];
  mode: DeleteAssetMode;
  freed_bytes: number;
  deleted_sidecars_count: number;
  already_missing_count: number;
  trash_paths: string[];
}

export type LaneName =
  | 'ui_urgent'
  | 'ingest_fast'
  | 'thumbs'
  | 'face_cpu'
  | 'visual_embed_cpu'
  | 'ocr_cpu'
  | 'audio_cpu'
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
  expired_queued?: number;
  cloud_covered_queued?: number;
  running: number;
  succeeded?: number;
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

export type ThermalState = 'normal' | 'warm' | 'throttled';

export interface ThermalStatusOut {
  guard_enabled: boolean;
  state: ThermalState;
  cpu_temp_c: number | null;
  gpu_temp_c: number | null;
  nvme_temp_c: number | null;
  max_compute_temp_c: number | null;
  max_cpu_gpu_c: number;
  resume_cpu_gpu_c: number;
  max_nvme_c: number;
  resume_nvme_c: number;
  vlm_cooldown_seconds: number;
  effective_vlm_cooldown_seconds: number;
  paused_lanes: string[];
  reason: string | null;
  captured_at: string | null;
}

export interface PipelineStatusResponse {
  lanes: PipelineLaneStatus[];
  counts: PipelineCounts;
  llama_status: LlamaStatus;
  offline_mode: boolean;
  system_health?: SystemHealthOut | null;
  thermal_status?: ThermalStatusOut | null;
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
    openai_compat_api_key?: SecretStatus;
    anthropic_api_key?: SecretStatus;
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
  | 'asset_deleted'
  | 'exif_write_progress'
  | 'people_updated'
  | 'scan_progress'
  | 'settings_updated';

// ============================================================================
// Milestone 2: Hybrid Search, Bursts, Duplicates, Collections, Trips, Memories
// ============================================================================

export type SearchMode = 'hybrid' | 'keyword' | 'semantic';

export interface SearchQueryParams {
  q?: string;
  mode?: SearchMode;
  year_min?: number | null;
  year_max?: number | null;
  camera?: string | null;
  lens?: string | null;
  country?: string | null;
  region?: string | null;
  city?: string | null;
  min_rating?: number | null;
  flag?: AssetFlag | null;
  media_type?: MediaType | null;
  quality_sharpness?: string | null;
  quality_exposure?: string | null;
  quality_framing?: string | null;
  tag?: string | null;
  library_id?: number | null;
  person_ids?: number[] | null;
  min_aesthetic?: number | null;
  exclude_blinks?: boolean;
  exclude_clutter?: boolean;
  bbox?: string | null;
  limit?: number;
  cursor?: string | null;
}

export interface SearchResultItem extends AssetSummary {
  score?: number;
  keyword_rank?: number | null;
  semantic_rank?: number | null;
  visual_rank?: number | null;
  snippet?: string | null;
}

export interface SearchResponse {
  items: SearchResultItem[];
  total_count: number;
  mode: SearchMode;
  query_ms: number;
  next_cursor: string | null;
}

export interface SearchFacetPerson {
  id: number;
  name: string;
  asset_count: number;
}

export interface SearchFacetsResponse {
  cameras: string[];
  lenses: string[];
  countries: string[];
  regions: string[];
  cities: string[];
  tags: string[];
  years: number[];
  media_types: string[];
  people?: SearchFacetPerson[];
}

export interface BurstGroupOut {
  id: number;
  best_asset_id: number | null;
  frame_count: number;
  captured_start_utc: string | null;
  captured_end_utc: string | null;
  cover_micro_url?: string | null;
  selection_source?: string | null;
  gemini_rationale?: string | null;
}

export interface BurstFrameItem extends AssetSummary {
  sharpness_score?: number | null;
  is_best: boolean;
}

export interface BurstGroupDetail {
  group: BurstGroupOut;
  frames: BurstFrameItem[];
}

export type DuplicatePairType = 'exact_duplicate' | 'near_duplicate';
export type DuplicateFilterType = 'all' | 'exact' | 'near';
export type DuplicateResolveAction = 'hide_secondary' | 'ignore_pair' | 'keep_both';

export interface DuplicatePairOut {
  pair_id: number;
  pair_type: DuplicatePairType;
  distance?: number | null;
  primary_asset: AssetSummary;
  secondary_asset: AssetSummary;
  status: string;
}

export interface DuplicateListResponse {
  items: DuplicatePairOut[];
  total_count: number;
}

export interface DuplicateResolveResponse {
  pair_id: number;
  status: string;
}

export type DuplicateGroupType = 'exact' | 'near' | 'mixed';

export interface DuplicateGroupMemberOut extends AssetSummary {
  face_count: number;
  is_recommended: boolean;
  recommended_reason: string | null;
}

export interface DuplicateGroupOut {
  group_key: string;
  group_type: DuplicateGroupType;
  min_distance: number | null;
  recommended_best_id: number;
  members: DuplicateGroupMemberOut[];
  pair_ids: number[];
  existing_synthesized_variants: AssetVariantOut[];
}

export interface DuplicateGroupListResponse {
  items: DuplicateGroupOut[];
  total_count: number;
}

export interface DuplicatePickBestRequest {
  asset_ids: number[];
  best_asset_id: number;
  hide_others?: boolean;
  mark_pick?: boolean;
}

export interface DuplicatePickBestResponse {
  best_asset_id: number;
  hidden_asset_ids: number[];
  resolved_pair_count: number;
}

export type SmartRuleField =
  | 'rating'
  | 'flag'
  | 'media_type'
  | 'country'
  | 'region'
  | 'city'
  | 'camera_model'
  | 'lens_model'
  | 'year'
  | 'tag'
  | 'quality_sharpness'
  | 'quality_exposure'
  | 'quality_framing'
  | 'has_vlm'
  | 'person'
  | 'text'
  | 'bbox'
  | 'aesthetic_score'
  | 'exclude_blinks'
  | 'exclude_clutter';

export type SmartRuleOp = 'eq' | 'neq' | 'gte' | 'lte' | 'contains' | 'in';

export interface SmartRule {
  field: SmartRuleField;
  op: SmartRuleOp;
  value: string | number | boolean | string[];
}

export interface SmartQueryAst {
  match: 'all' | 'any';
  rules: SmartRule[];
}

export type CollectionKind = 'manual' | 'smart' | 'trip' | 'ai_curated';

export interface CollectionOut {
  id: number;
  name: string;
  description: string | null;
  kind: CollectionKind;
  smart_query_json?: SmartQueryAst | string | null;
  asset_count: number;
  cover_urls: string[];
  trip_start_utc?: string | null;
  trip_end_utc?: string | null;
  trip_location_label?: string | null;
  updated_at: string;
}

export interface CollectionListResponse {
  items: CollectionOut[];
}

export interface CollectionCreateRequest {
  name: string;
  description?: string;
  kind: 'manual' | 'smart';
  smart_query_json?: SmartQueryAst;
}

export interface CollectionUpdateRequest {
  name?: string;
  description?: string;
  smart_query_json?: SmartQueryAst;
}

export interface TripDetectResponse {
  detected_count: number;
  trips: CollectionOut[];
}

export interface OnThisDayYearGroup {
  year: number;
  years_ago: number;
  memory_key: string;
  assets: AssetSummary[];
  total_count: number;
}

export interface OnThisDayResponse {
  month: number;
  day: number;
  groups: OnThisDayYearGroup[];
}

// ============================================================================
// Milestone 3: Deterministic People & Face Management
// ============================================================================

export type FaceAssignmentState =
  | 'user_confirmed'
  | 'confirmed'
  | 'auto_assigned'
  | 'auto_suggested'
  | 'unassigned'
  | 'user_rejected'
  | 'ignored_non_face'
  | string;

export type EntityType = 'person' | 'pet';
export type EntityTypeFilter = 'all' | 'person' | 'pet';

export interface FaceDetectionOut {
  id: number;
  asset_id: number;
  bbox_x: number;
  bbox_y: number;
  bbox_w: number;
  bbox_h: number;
  det_score: number;
  quality_score: number | null;
  cluster_eligible: boolean;
  assignment_state: FaceAssignmentState;
  person_id: number | null;
  person_name: string | null;
  suggested_person_id: number | null;
  suggested_person_name: string | null;
  suggestion_confidence: number | null;
  cluster_id: number | null;
  crop_url: string | null;
  is_exemplar: boolean;
  entity_type?: EntityType;
  ear_min?: number | null;
  eye_sharpness?: number | null;
  smile_score?: number | null;
  is_blinking?: boolean;
}

export interface PersonPrototypeOut {
  id?: number;
  person_id?: number;
  prototype_type?: string;
  source_face_id?: number | null;
  sample_count?: number;
  face_count?: number;
  era_year_start?: number | null;
  era_year_end?: number | null;
  crop_url?: string | null;
  updated_at?: string | null;
}

export interface PersonSummaryOut {
  id: number;
  name: string;
  face_count: number;
  asset_count: number;
  suggestion_count: number;
  cover_face_id: number | null;
  cover_crop_url: string | null;
  is_favorite: boolean;
  entity_type?: EntityType;
  created_at: string;
}

export interface PersonDetailOut extends PersonSummaryOut {
  prototypes: PersonPrototypeOut[];
  suggestions: FaceDetectionOut[];
  recent_faces: FaceDetectionOut[];
}

export interface FaceClusterOut {
  id: number;
  face_count: number;
  representative_face_id?: number | null;
  sample_faces: FaceDetectionOut[];
  suggested_person_id: number | null;
  suggested_person_name: string | null;
  suggestion_confidence: number | null;
  entity_type?: EntityType;
}

export interface PeopleStats {
  total_faces: number;
  assigned_faces: number;
  suggested_faces: number;
  unnamed_clusters: number;
  named_people: number;
  ignored_clusters?: number;
}

export interface PeopleOverviewResponse {
  people: PersonSummaryOut[];
  clusters: FaceClusterOut[];
  ignored_cluster_count?: number;
  latest_undo_batch_uuid: string | null;
  stats: PeopleStats;
}

export interface IgnoredClustersResponse {
  clusters: FaceClusterOut[];
  total_count: number;
  limit: number;
  offset: number;
}

export type SuggestionsSortOrder = 'confidence_desc' | 'confidence_asc' | 'person';

export interface SuggestionPersonSummaryOut {
  person_id: number;
  name: string;
  entity_type?: EntityType;
  cover_face_id: number | null;
  cover_crop_url: string | null;
  suggestion_count: number;
}

export interface AllSuggestionsResponse {
  suggestions: FaceDetectionOut[];
  people: SuggestionPersonSummaryOut[];
  total_count: number;
  global_total_count: number;
  limit: number;
  offset: number;
}

export interface PersonMergeResponse {
  target_person: PersonSummaryOut;
  batch_uuid: string;
}

export interface PersonSplitResponse {
  new_person?: PersonSummaryOut | null;
  batch_uuid: string;
}

export interface ConfirmAllSuggestionsResponse {
  confirmed_count: number;
  confirmed_face_ids?: number[];
  batch_uuid: string | null;
  person?: PersonSummaryOut | null;
}

export interface ConfirmAllGlobalSuggestionsResponse {
  confirmed_count: number;
  confirmed_face_ids?: number[];
  affected_people_count: number;
  affected_person_ids: number[];
  batch_uuid: string | null;
  updated_people?: PersonSummaryOut[];
}

export interface RejectGlobalSuggestionsResponse {
  rejected_count: number;
  rejected_face_ids?: number[];
  affected_people_count: number;
  affected_person_ids: number[];
  batch_uuid: string | null;
  updated_people?: PersonSummaryOut[];
}

export interface RejectSuggestionsResponse {
  rejected_count: number;
  rejected_face_ids?: number[];
  batch_uuid: string | null;
  person?: PersonSummaryOut | null;
}

export interface UndoFaceActionResponse {
  undone_batch_uuid: string;
  action_type: string;
  affected_faces: number;
  affected_people: number;
}

export interface ClusterNameResponse {
  person: PersonSummaryOut;
  batch_uuid: string;
  cluster_id?: number;
  resolved_cluster_id?: number | null;
}

export interface ClusterIgnoreResponse {
  batch_uuid: string;
  cluster_id?: number;
  resolved_cluster_id?: number | null;
}

export interface ClusterUnignoreResponse {
  cluster?: FaceClusterOut | null;
  batch_uuid: string;
  cluster_id?: number;
  resolved_cluster_id?: number | null;
  restored_faces?: number;
}

export interface FaceMutationResponse {
  face: FaceDetectionOut;
  batch_uuid: string;
}

// ============================================================================
// Milestone 4: Dual-Track Edits, XMP Interop & Opt-In Cloud Frontier
// ============================================================================

export interface ToneCurveParametric {
  highlights: number;
  lights: number;
  darks: number;
  shadows: number;
  rgb_points?: Array<[number, number]>;
  r_points?: Array<[number, number]>;
  g_points?: Array<[number, number]>;
  b_points?: Array<[number, number]>;
}

export interface HslChannelAdjustment {
  hue: number;
  saturation: number;
  luminance: number;
}

export interface HslAdjustments {
  red: HslChannelAdjustment;
  orange: HslChannelAdjustment;
  yellow: HslChannelAdjustment;
  green: HslChannelAdjustment;
  aqua: HslChannelAdjustment;
  blue: HslChannelAdjustment;
  purple: HslChannelAdjustment;
  magenta: HslChannelAdjustment;
}

export interface ColorWheelGrade {
  hue: number;
  saturation: number;
  luminance: number;
}

export interface ColorGradingWheels {
  shadows: ColorWheelGrade;
  midtones: ColorWheelGrade;
  highlights: ColorWheelGrade;
  blending: number;
  balance: number;
}

export interface SpotHealStroke {
  x: number;
  y: number;
  radius: number;
  mode: 'heal' | 'clone';
  source_x?: number | null;
  source_y?: number | null;
  feather?: number;
  opacity?: number;
}

export interface ParametricRecipe {
  crop_x: number;
  crop_y: number;
  crop_w: number;
  crop_h: number;
  aspect_ratio?: string | null;
  straighten_deg: number;
  rotation_90: 0 | 90 | 180 | 270;
  flip_h: boolean;
  flip_v: boolean;
  exposure_ev: number;
  contrast: number;
  highlights: number;
  shadows: number;
  whites: number;
  blacks: number;
  temperature_k: number | null;
  temp_shift: number;
  tint: number;
  vibrance: number;
  saturation: number;
  clarity?: number;
  lut_id?: string | null;
  lut_strength?: number;
  masks?: LocalMaskAdjustment[];
  // V5 Extended 32-bit Linear Darkroom controls
  tone_curve?: ToneCurveParametric | null;
  hsl_adjustments?: HslAdjustments | null;
  color_grading?: ColorGradingWheels | null;
  dehaze?: number;
  texture?: number;
  sharpen_amount?: number;
  sharpen_radius?: number;
  sharpen_detail?: number;
  sharpen_masking?: number;
  defringe?: number;
  vignette_amount?: number;
  vignette_midpoint?: number;
  vignette_feather?: number;
  grain_amount?: number;
  grain_size?: number;
  grain_roughness?: number;
  spot_heals?: SpotHealStroke[];
  denoise_ai_model?: string | null;
  denoise_ai_amount?: number;
  // DxO-inspired Smart Lighting, ClearView Plus & Calibrated Lens Optics / Sharpness
  smart_lighting?: number;
  clearview_plus?: number;
  lens_correction?: boolean;
  lens_distortion?: number;
  lens_vignetting?: number;
  lens_ca?: boolean;
  lens_sharpness?: number;
}

export const DEFAULT_PARAMETRIC_RECIPE: ParametricRecipe = {
  crop_x: 0,
  crop_y: 0,
  crop_w: 1,
  crop_h: 1,
  aspect_ratio: null,
  straighten_deg: 0,
  rotation_90: 0,
  flip_h: false,
  flip_v: false,
  exposure_ev: 0,
  contrast: 0,
  highlights: 0,
  shadows: 0,
  whites: 0,
  blacks: 0,
  temperature_k: null,
  temp_shift: 0,
  tint: 0,
  vibrance: 0,
  saturation: 0,
  clarity: 0,
  lut_id: null,
  lut_strength: 1,
  masks: [],
  tone_curve: null,
  hsl_adjustments: null,
  color_grading: null,
  dehaze: 0,
  texture: 0,
  sharpen_amount: 0,
  sharpen_radius: 1.0,
  sharpen_detail: 25,
  sharpen_masking: 20,
  defringe: 0,
  vignette_amount: 0,
  vignette_midpoint: 50,
  vignette_feather: 50,
  grain_amount: 0,
  grain_size: 25,
  grain_roughness: 50,
  spot_heals: [],
  denoise_ai_model: null,
  denoise_ai_amount: 0,
  smart_lighting: 0,
  clearview_plus: 0,
  lens_correction: false,
  lens_distortion: 100,
  lens_vignetting: 100,
  lens_ca: true,
  lens_sharpness: 0,
};

export interface EditStackOut {
  id: number;
  asset_id: number;
  version: number;
  recipe: ParametricRecipe;
  source: string;
  base_proposal_id?: number | null;
  note?: string | null;
  shadow_xmp_rel_path?: string | null;
  last_exported_xmp_at?: string | null;
  is_active: boolean;
  created_at: string;
}

export interface EditProposalOut {
  id: number;
  asset_id: number;
  track: 'parametric' | 'generative_cleanup' | string;
  source?: string | null;
  title?: string | null;
  status: 'proposed' | 'accepted' | 'rejected' | string;
  model_id?: string | null;
  rationale?: string | null;
  recipe?: ParametricRecipe | null;
  cleanup_instruction?: string | null;
  target_bbox?: Record<string, number> | number[] | null;
  created_at: string;
}

export interface AssetVariantOut {
  id: number;
  asset_id: number;
  variant_type: string;
  model_id?: string | null;
  prompt_text?: string | null;
  instruction_prompt?: string | null;
  proposal_id?: number | null;
  source_asset_ids?: number[];
  reference_face_ids?: number[];
  is_ai_generated?: boolean;
  format?: string | null;
  width?: number | null;
  height?: number | null;
  byte_size?: number | null;
  is_active: boolean;
  variant_url: string;
  created_at: string;
}

export interface ActiveCloudJobOut {
  job_id: number;
  job_type: string;
  status: string;
  provider: CloudProvider | string;
  model_id?: string | null;
  instruction_prompt?: string | null;
  created_at: string;
  started_at?: string | null;
}

export interface AssetEditsResponse {
  asset_id: number;
  active_stack: EditStackOut | null;
  stack_history: EditStackOut[];
  proposals: EditProposalOut[];
  variants: AssetVariantOut[];
  shadow_xmp_exists: boolean;
  active_cloud_jobs?: ActiveCloudJobOut[];
  has_original_backup?: boolean;
  original_backup_bytes?: number | null;
  original_backup_created_at?: string | null;
}

export type RenderVersionDestination =
  | 'managed_variant'
  | 'alongside_original'
  | 'custom_folder'
  | 'replace_original';

export type RenderVersionFormat = 'jpeg' | 'png' | 'webp';

export interface RenderVersionRequest {
  destination: RenderVersionDestination;
  format: RenderVersionFormat;
  quality?: number;
  label?: string | null;
  export_dir?: string | null;
  append_mirrormere_exif?: boolean;
  confirm_replace_original?: boolean;
}

export interface RenderVersionResponse {
  variant: AssetVariantOut;
  saved_path: string;
  filename: string;
  destination: string;
  format: string;
  width: number;
  height: number;
  byte_size: number;
  software_tag?: string | null;
  backup_path?: string | null;
  edit_proxy_rev?: number;
}

export interface CommitEditsRequest {
  quality?: number;
  append_mirrormere_exif?: boolean;
  keep_backup?: boolean;
  confirm: boolean;
}

export interface CommitEditsResponse {
  asset_id: number;
  filename: string;
  saved_path: string;
  format: RenderVersionFormat;
  width: number;
  height: number;
  byte_size: number;
  software_tag?: string | null;
  backup_path?: string | null;
  has_original_backup: boolean;
  edit_proxy_rev: number;
  active_stack: EditStackOut | null;
}

export interface RestoreOriginalResponse {
  asset_id: number;
  filename: string;
  restored_path: string;
  width?: number | null;
  height?: number | null;
  byte_size: number;
  edit_proxy_rev: number;
  active_stack: EditStackOut | null;
}

export interface BatchCommitEditsRequest {
  asset_ids: number[];
  quality?: number;
  append_mirrormere_exif?: boolean;
  keep_backup?: boolean;
  confirm: boolean;
}

export interface BatchCommitSkippedItem {
  asset_id: number;
  filename?: string | null;
  reason: string;
}

export interface BatchCommitEditsResponse {
  committed_count: number;
  skipped_count: number;
  committed_asset_ids: number[];
  skipped: BatchCommitSkippedItem[];
}

export type XmpExportMode = 'export_bundle' | 'sidecar_tree' | 'in_place';
export type XmpNamingStyle = 'standard_stem' | 'darktable_ext';

export interface XmpExportRequest {
  asset_ids: number[];
  mode: XmpExportMode;
  output_dir?: string;
  naming_style?: XmpNamingStyle;
  confirm_in_place?: boolean;
  overwrite_foreign?: boolean;
}

export interface XmpExportResult {
  exported_count: number;
  output_dir: string | null;
  files: string[];
  skipped_foreign: string[];
}

export type CloudProvider = 'gemini' | 'openai_compat' | 'anthropic';

export type CloudOperationType =
  | 'cloud_burst_score'
  | 'cloud_edit_propose'
  | 'cloud_cleanup_nano'
  | 'cloud_book_curate'
  | 'cloud_synthesize_best'
  | 'cloud_ask'
  | 'cloud_vlm_tag';

export type CloudOutputResolution = '1K' | '2K' | '4K';

export interface LikenessReferenceOut {
  face_id: number;
  person_id: number;
  person_name: string;
  crop_url: string;
  captured_year: number | null;
  eye_sharpness: number | null;
  reason: string;
}

export interface CloudEstimateRequest {
  operation_type: CloudOperationType;
  asset_ids: number[];
  provider?: CloudProvider;
  batch_limit?: number;
  all_remaining?: boolean;
  year_filter?: number | null;
  collection_id?: number | null;
  base_asset_id?: number | null;
  burst_group_id?: number;
  book_id?: number;
  pseudonymize_people?: boolean;
  model_id?: string;
  proxy_tier?: string;
  instruction?: string;
  instruction_prompt?: string | null;
  proposal_id?: number;
  output_resolution?: CloudOutputResolution;
  attach_likeness_refs?: boolean;
  reference_face_ids?: number[];
}

export interface CloudEstimateResponse {
  operation_type: CloudOperationType;
  provider?: CloudProvider;
  provider_label?: string;
  untagged_total?: number;
  model_id: string;
  asset_count: number;
  asset_ids: number[];
  proxy_tier: string;
  max_proxy_long_edge: number;
  estimated_payload_mb: number;
  estimated_input_tokens: number;
  estimated_output_tokens: number;
  estimated_cost_usd: number;
  monthly_spent_usd: number;
  monthly_budget_usd: number;
  remaining_budget_usd: number;
  would_exceed_budget: boolean;
  offline_mode: boolean;
  api_key_configured: boolean;
  exif_stripped: boolean;
  pricing_note: string;
  likeness_references?: LikenessReferenceOut[];
}

export interface CloudApproveRequest extends CloudEstimateRequest {
  user_confirmed: true;
  max_budget_usd?: number;
  sync_execute?: boolean;
}

export interface CloudApprovalOut {
  approval_id: number;
  job_id: number | null;
  status: string;
  expires_at: string;
  estimated_cost_usd: number;
  model_id: string;
  proxy_tier: string;
  max_proxy_long_edge: number;
  provider?: CloudProvider;
  enqueued_count?: number;
  variant_id?: number | null;
  variant_url?: string | null;
  variant_width?: number | null;
  variant_height?: number | null;
}

export interface CloudBurstScoreRankingItem {
  asset_id: number;
  score?: number | null;
  notes?: string | null;
}

export interface CloudBurstScoreResult {
  best_asset_id: number;
  rationale: string;
  ranking?: CloudBurstScoreRankingItem[];
  asset_ids: number[];
  model_id: string;
  provider: CloudProvider | string;
  burst_group_id?: number | null;
}

export interface CloudImageGenerationResult {
  variant_id: number;
  variant_url?: string | null;
  asset_id: number;
  variant_type: string;
  width?: number | null;
  height?: number | null;
  model_id: string;
  provider: CloudProvider | string;
}

export interface CloudApprovalResultResponse {
  approval_id: number;
  operation_type: CloudOperationType | string;
  status: 'pending' | 'running' | 'succeeded' | 'failed';
  error?: string | null;
  result?: CloudBurstScoreResult | CloudImageGenerationResult | null;
}

export interface CloudModelsRefreshRequest {
  provider?: CloudProvider;
  base_url?: string;
}

export interface CloudUntaggedCountResponse {
  untagged_count: number;
}

export interface CloudLedgerEntryOut {
  id: number;
  created_at: string;
  operation_type: string;
  model_id: string;
  input_tokens?: number | null;
  output_tokens?: number | null;
  proxy_width?: number | null;
  proxy_height?: number | null;
  estimated_cost_usd: number;
  status: string;
  error_message?: string | null;
}

export interface CloudSpendSummaryResponse {
  month_utc: string;
  monthly_spent_usd: number;
  monthly_budget_usd: number;
  total_calls: number;
  blocked_calls: number;
  entries: CloudLedgerEntryOut[];
}

export interface CloudModelOption {
  id: string;
  display_name: string;
  supports_vision: boolean;
  supports_image_gen: boolean;
}

export interface CloudModelsRefreshResponse {
  models: CloudModelOption[];
}

export interface GeminiKeyTestResponse {
  valid: boolean;
  message: string;
}

// ============================================================================
// Milestone 5: Photo Book Builder, Ops Hardening & Dead-Letter Management
// ============================================================================

export type SpreadTemplate =
  | 'cover'
  | 'title'
  | 'chapter_opener'
  | '1up_full_bleed'
  | '2up_asymmetric'
  | '4up_grid';

export interface PhotoBookSlotOut {
  id: number;
  spread_id: number;
  slot_index: number;
  asset_id: number | null;
  variant_id: number | null;
  crop_json: Record<string, unknown> | null;
  caption: string | null;
  micro_url: string | null;
  grid_url: string | null;
  variant_url: string | null;
  source_width: number | null;
  source_height: number | null;
  effective_dpi: number | null;
  dpi_warning: boolean;
  filename: string | null;
}

export interface PhotoBookSpreadOut {
  id: number;
  book_id: number;
  spread_index: number;
  template: SpreadTemplate;
  chapter_title: string | null;
  caption: string | null;
  dominant_palette: string[];
  slots: PhotoBookSlotOut[];
  has_dpi_warning: boolean;
}

export interface PhotoBookSummaryOut {
  id: number;
  title: string;
  subtitle: string | null;
  page_width_mm: number;
  page_height_mm: number;
  bleed_mm: number;
  min_print_dpi: number;
  source_collection_id: number | null;
  narrative_arc_summary: string | null;
  spread_count: number;
  slot_count: number;
  dpi_warning_count: number;
  cover_url: string | null;
  created_at: string;
  updated_at: string;
}

export interface PhotoBookDetailOut extends PhotoBookSummaryOut {
  spreads: PhotoBookSpreadOut[];
}

export interface PhotoBookListResponse {
  items: PhotoBookSummaryOut[];
}

export interface PhotoBookCreateRequest {
  title: string;
  subtitle?: string;
  page_width_mm?: number;
  page_height_mm?: number;
  bleed_mm?: number;
  min_print_dpi?: number;
  source_collection_id?: number | null;
  asset_ids?: number[];
}

export interface PhotoBookUpdateRequest {
  title?: string;
  subtitle?: string | null;
  page_width_mm?: number;
  page_height_mm?: number;
  bleed_mm?: number;
  narrative_arc_summary?: string | null;
}

export interface SpreadCreateRequest {
  template: SpreadTemplate;
  chapter_title?: string;
  caption?: string;
  insert_index?: number;
}

export interface SpreadUpdateRequest {
  template?: SpreadTemplate;
  chapter_title?: string | null;
  caption?: string | null;
}

export interface SlotAssignRequest {
  slot_index: number;
  asset_id: number | null;
  variant_id?: number | null;
  crop_json?: Record<string, unknown> | null;
  caption?: string | null;
}

export type BookVendorProfile =
  | 'standard'
  | 'blurb'
  | 'saal_digital'
  | 'whitewall'
  | 'artifact_uprising';

export interface BookExportRequest {
  format: 'pdf' | 'spread_jpegs';
  output_path?: string | null;
  vendor_profile?: BookVendorProfile;
}

export interface BookExportResult {
  book_id: number;
  format: string;
  output_path: string;
  download_filename: string;
  page_count: number;
  byte_size: number;
  dpi_warning_count: number;
  vendor_profile?: BookVendorProfile | string;
  preflight_notes?: string[];
}

export interface SystemHealthOut {
  on_ac_power: boolean;
  battery_pct: number | null;
  disk_free_gib: number;
  ram_used_pct: number;
  warnings: string[];
}

export interface DeadLetterJobOut {
  id: number;
  lane: string;
  job_type: string;
  asset_id: number | null;
  asset_filename?: string | null;
  asset_rel_path?: string | null;
  attempts: number;
  error_code: string | null;
  last_error: string | null;
  updated_at: string;
}

export interface DeadLetterListResponse {
  items: DeadLetterJobOut[];
}

export interface DeadLetterBulkActionResponse {
  ok: boolean;
  count: number;
}

export interface BackupResultOut {
  backup_path: string;
  filename: string;
  compressed_bytes: number;
  uncompressed_bytes: number;
  created_at: string;
  pruned_count: number;
  total_backups: number;
}

export interface VerifyHealthOut {
  ok: boolean;
  integrity_status: string;
  schema_version: number;
  db_bytes: number;
  wal_bytes: number;
  asset_count: number;
  proxy_count: number;
  orphan_proxy_count: number;
  missing_variant_count: number;
  dead_letter_count: number;
  warnings: string[];
}

export interface SettingsExportPayload {
  version: number;
  exported_at: string;
  settings: Record<string, string>;
  excluded_secrets: string[];
}

export interface SettingsImportResult {
  imported_count: number;
  settings_version: number;
}

// ============================================================================
// Filesystem Folder Picker (Native OS File Manager + In-App Directory Browser)
// ============================================================================

export type PickDirectoryStatus = 'selected' | 'cancelled' | 'unavailable';

export interface PickDirectoryRequest {
  title?: string;
  initial_path?: string;
}

export interface PickDirectoryResponse {
  status: PickDirectoryStatus;
  path: string | null;
  suggested_name: string | null;
  backend: string | null;
  message?: string | null;
}

export interface FsQuickLink {
  label: string;
  path: string;
}

export interface FsDirectoryEntry {
  name: string;
  path: string;
  is_dir: boolean;
  readable: boolean;
  has_children: boolean;
}

export interface BrowseDirectoryResponse {
  current_path: string;
  parent_path: string | null;
  home_path: string;
  quick_links: FsQuickLink[];
  entries: FsDirectoryEntry[];
  native_picker_available: boolean;
}

export interface CreateDirectoryResponse {
  path: string;
  name: string;
  parent_path: string;
}

// ============================================================================
// Sprint 2A: Visual Similarity, Offline Map, Trip Routes & On-Demand OCR
// ============================================================================

export interface SimilarAssetItem extends AssetSummary {
  similarity: number;
}

export interface SimilarPhotosResponse {
  source_asset_id: number;
  items: SimilarAssetItem[];
  query_ms: number;
}

export interface MapClusterOut {
  id: string;
  lat: number;
  lon: number;
  count: number;
  is_cluster: boolean;
  asset_id: number | null;
  cover_micro_url: string | null;
  bbox: [number, number, number, number];
  place_label: string | null;
}

export interface MapClustersResponse {
  clusters: MapClusterOut[];
  total_in_viewport: number;
  total_geotagged: number;
}

export interface MapClustersQueryParams {
  min_lat?: number;
  max_lat?: number;
  min_lon?: number;
  max_lon?: number;
  zoom?: number;
  library_id?: number | null;
  year_min?: number | null;
  year_max?: number | null;
}

export interface TripRoutePoint {
  asset_id: number;
  lat: number;
  lon: number;
  captured_at: string | null;
  place_label: string | null;
  micro_url: string;
}

export interface TripRouteResponse {
  collection_id: number;
  points: TripRoutePoint[];
}

export interface OcrBlockOut {
  text: string;
  confidence: number;
  box?: number[][];
}

export interface AssetOcrResponse {
  asset_id: number;
  full_text: string;
  blocks: OcrBlockOut[];
  model_version: string;
  updated_at: string;
}

// ============================================================================
// Sprint 2B: Video Intelligence, Film LUTs, AI Masking & Ask Mirrormere
// ============================================================================

export interface VideoSpriteMeta {
  cols: number;
  rows: number;
  frame_count: number;
  frame_width: number;
  frame_height: number;
  duration_sec: number;
}

export interface VideoKeyframeOut {
  id: number;
  asset_id: number;
  timestamp_sec: number;
  thumb_url: string;
}

export interface VideoTranscriptSegmentOut {
  id: number;
  asset_id: number;
  start_sec: number;
  end_sec: number;
  text: string;
  language: string | null;
}

export interface VideoIntelligenceOut {
  asset_id: number;
  sprite_url: string | null;
  sprite_meta: VideoSpriteMeta | null;
  keyframes: VideoKeyframeOut[];
  transcript_segments: VideoTranscriptSegmentOut[];
}

export interface VideoAnalyzeResponse {
  keyframes_count: number;
  sprite_url: string | null;
}

export interface VideoTranscribeResponse {
  segments_count: number;
  transcript_segments: VideoTranscriptSegmentOut[];
}

export interface LutInfoOut {
  id: string;
  name: string;
  description: string;
  category: string;
  is_builtin: boolean;
  preview_swatches: string[];
}

export interface LutListResponse {
  items: LutInfoOut[];
}

export type MaskType =
  | 'subject'
  | 'background'
  | 'sky'
  | 'depth_foreground'
  | 'depth_background';

export interface AssetMaskOut {
  asset_id: number;
  mask_type: MaskType | string;
  mask_url: string;
  width: number;
  height: number;
  engine: string;
  created_at: string;
}

export interface LocalMaskAdjustment {
  mask_type: MaskType | string;
  mask_url?: string | null;
  feather?: number;
  invert: boolean;
  exposure_ev: number;
  contrast: number;
  temp_shift: number;
  vibrance: number;
  saturation?: number;
}

export interface AskHistoryMessage {
  role: 'user' | 'assistant';
  content: string;
}

export interface AskProposedCollection {
  name: string;
  smart_query: SmartQueryAst;
}

export interface AskProposedBook {
  title: string;
  subtitle?: string | null;
  asset_ids: number[];
}

export interface AskRequest {
  question: string;
  history?: AskHistoryMessage[];
  provider?: 'local' | 'cloud';
  approval_id?: number | null;
}

export interface AskResponse {
  answer: string;
  provider_used: string;
  cited_assets: AssetSummary[];
  proposed_collection?: AskProposedCollection | null;
  proposed_book?: AskProposedBook | null;
  tool_calls_summary: string[];
}

// ============================================================================
// Sprint 2C: Likeness Refs, Darkroom Briefing, Personal Taste, Pets & Web Gallery
// ============================================================================

export interface DarkroomBriefingResponse {
  recent_burst_keepers: AssetSummary[];
  archival_rescue_candidates: AssetSummary[];
  on_this_day_count: number;
  on_this_day_preview: AssetSummary[];
  pending_duplicate_groups: number;
  cleanup_candidate_count?: number;
  unnamed_clusters: number;
  total_assets: number;
}

export interface AutoDevelopRequest {
  locked_sliders?: string[];
  current_recipe?: ParametricRecipe;
  include_film_look?: boolean;
  auto_optics?: boolean;
}

export interface AutoDevelopResponse {
  asset_id: number;
  recipe: ParametricRecipe;
  reason: string;
  ranked_lut_ids: string[];
  metrics: Record<string, number>;
}

export interface AssetLensOpticsOut {
  asset_id: number;
  matched: boolean;
  profile_name: string | null;
  source: 'lensfun' | 'builtin' | 'generic_optics' | string;
  has_distortion: boolean;
  has_tca: boolean;
  has_vignetting: boolean;
  recommended_sharpness: number;
  focal_length_mm: number | null;
  aperture: number | null;
  camera_make: string | null;
  camera_model: string | null;
  lens_model: string | null;
  iso: number | null;
}

export type CleanupCategory = 'quality' | 'clutter' | 'date_conflicts' | 'dismissed';

export interface CleanupSummaryResponse {
  total_candidates: number;
  duplicate_groups: number;
  duplicate_redundant_assets: number;
  quality_count: number;
  clutter_count: number;
  date_conflict_count: number;
  dismissed_count: number;
}

export interface CleanupItemOut {
  asset: AssetSummary;
  category: CleanupCategory;
  reason: string;
}

export interface CleanupItemsResponse {
  category: CleanupCategory;
  items: CleanupItemOut[];
  total_count: number;
}

export interface CleanupMutationResponse {
  updated_count: number;
  dismissed_count: number;
}

export interface TasteProfileResponse {
  edit_count: number;
  ready: boolean;
  min_edits_recommended: number;
  median_recipe: ParametricRecipe | null;
  style_summary: string;
  top_luts: Array<{ lut_id: string; count: number }>;
}

export interface TastePredictRequest {
  locked_sliders?: string[];
  current_recipe?: ParametricRecipe;
}

export interface TastePredictResponse {
  asset_id: number;
  recipe: ParametricRecipe;
  confidence: number;
  reference_asset_ids: number[];
  explanation: string;
}

export interface PetDetectResponse {
  detected_count: number;
  faces: FaceDetectionOut[];
}

export interface StaticGalleryExportRequest {
  title?: string;
  subtitle?: string;
  output_dir?: string;
  password?: string;
  max_long_edge?: number;
  include_captions?: boolean;
  include_dates?: boolean;
}

export interface StaticGalleryExportResponse {
  collection_id: number;
  output_dir: string;
  index_html_path: string;
  asset_count: number;
  encrypted: boolean;
  total_bytes: number;
}

// ============================================================================
// V5 Studio: Batch Develop, RAW AI Denoise, Virtual Copies, Presets,
// Local Model Manager, SD Card Shoot Importer & Point-Select Masks
// ============================================================================

export type BatchEditMode = 'relative' | 'absolute' | 'preset' | 'house_style';

export interface BatchEditRequest {
  asset_ids: number[];
  mode?: BatchEditMode;
  recipe?: ParametricRecipe | null;
  adjustments?: Record<string, unknown>;
  preset_id?: number | null;
  preset_slug?: string | null;
  note?: string | null;
}

export interface BatchEditResponse {
  updated_count: number;
  asset_ids: number[];
  skipped_asset_ids: number[];
  preset_applied: string | null;
}

export interface BatchAutoEnhanceRequest {
  asset_ids: number[];
  include_film_look?: boolean;
  auto_optics?: boolean;
}

export interface BatchAutoEnhanceResponse {
  updated_count: number;
  skipped_count: number;
  asset_ids: number[];
}

export interface BatchLensOpticsRequest {
  asset_ids: number[];
  enable?: boolean;
  apply_recommended_sharpness?: boolean;
}

export interface BatchLensOpticsResponse {
  updated_count: number;
  matched_profiles_count: number;
  asset_ids: number[];
}

export interface AutoHorizonRequest {
  asset_ids: number[];
  apply?: boolean;
  min_confidence?: number;
}

export interface AutoHorizonItemOut {
  asset_id: number;
  angle_deg: number;
  confidence: number;
  applied: boolean;
}

export interface AutoHorizonResponse {
  items: AutoHorizonItemOut[];
  applied_count: number;
}

export type DenoiseDevice = 'auto' | 'cuda' | 'cpu';
export type DenoiseStatusState = 'none' | 'queued' | 'running' | 'cached' | 'failed';

export interface AiDenoiseRequest {
  model_id?: string | null;
  amount?: number;
  device?: DenoiseDevice;
  apply_to_stack?: boolean;
  sync_execute?: boolean;
}

export interface BatchAiDenoiseRequest extends AiDenoiseRequest {
  asset_ids: number[];
}

export interface AiDenoiseStatus {
  asset_id: number;
  status: DenoiseStatusState;
  model_id: string | null;
  amount: number;
  provider: string | null;
  width: number | null;
  height: number | null;
  gain_scale: number | null;
  elapsed_ms: number | null;
  job_id: number | null;
  created_at: string | null;
}

export interface BatchAiDenoiseResponse {
  queued_count: number;
  cached_count: number;
  items: AiDenoiseStatus[];
}

export interface ExportLinearDngRequest {
  model_id?: string | null;
  amount?: number;
  output_dir?: string | null;
  run_denoise_if_missing?: boolean;
}

export interface ExportLinearDngResponse {
  asset_id: number;
  output_path: string;
  filename: string;
  width: number;
  height: number;
  byte_size: number;
  model_id: string;
}

export interface ReferenceMatchLutRequest {
  source_asset_id?: number | null;
  reference_asset_id: number;
  name?: string;
  strength?: number;
  apply_to_source?: boolean;
}

export interface VirtualCopyCreateRequest {
  label: string;
  recipe?: ParametricRecipe | null;
  activate?: boolean;
}

export interface VirtualCopyOut {
  id: number;
  asset_id: number;
  label: string;
  recipe: ParametricRecipe;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface EditPresetCreateRequest {
  name: string;
  category?: string;
  recipe: ParametricRecipe;
  is_house_style?: boolean;
}

export interface EditPresetOut {
  id: number;
  slug: string;
  name: string;
  category: string;
  recipe: ParametricRecipe;
  is_house_style: boolean;
  created_at: string;
  updated_at: string;
}

export interface LocalModelOut {
  id: string;
  name: string;
  category: string;
  filename: string;
  download_url: string;
  sha256: string | null;
  size_bytes: number;
  license_name: string;
  commercial_ok: boolean;
  description: string;
  manifest_spec: Record<string, unknown> | null;
  installed: boolean;
  installed_path: string | null;
  installed_size_bytes: number | null;
  installed_sha256: string | null;
  verified: boolean | null;
  manifest_path: string | null;
  is_custom: boolean;
}

export interface ModelsListResponse {
  offline_mode: boolean;
  models: LocalModelOut[];
}

export interface ModelRemoveResponse {
  id: string;
  category: string;
  removed: boolean;
  freed_bytes: number;
}

export interface ModelVerifyItemOut {
  id: string;
  category: string;
  path: string;
  expected_sha256: string | null;
  actual_sha256: string | null;
  valid: boolean;
  status: string;
}

export interface ModelsVerifyResponse {
  ok: boolean;
  checked_count: number;
  valid_count: number;
  corrupt_count: number;
  results: ModelVerifyItemOut[];
}

export interface RemovableVolumeOut {
  path: string;
  label: string;
  has_dcim: boolean;
  dcim_path: string | null;
  camera_folders: string[];
  media_count_estimate: number;
  total_bytes: number;
  used_bytes: number;
  free_bytes: number;
  is_removable: boolean;
}

export interface VolumesListResponse {
  volumes: RemovableVolumeOut[];
}

export interface SdImportScanRequest {
  source_dir: string;
  include_videos?: boolean;
}

export interface SdScannedFileOut {
  rel_path: string;
  filename: string;
  stem: string;
  ext: string;
  media_type: string;
  is_raw: boolean;
  file_size: number;
  mtime_ns: number;
  quick_hash_64: number;
  captured_at_utc: string;
  shoot_date: string;
  camera_make: string | null;
  camera_model: string | null;
  iso: number | null;
  already_imported: boolean;
  existing_asset_id: number | null;
  existing_rel_path: string | null;
  pair_rel_path: string | null;
}

export interface SdDateGroupOut {
  date: string;
  file_count: number;
  new_count: number;
  duplicate_count: number;
  total_bytes: number;
  files: SdScannedFileOut[];
}

export interface SdRawJpegPairOut {
  raw_rel_path: string;
  jpeg_rel_path: string;
  stem: string;
}

export interface SdImportScanResponse {
  source_dir: string;
  total_files: number;
  new_files: number;
  duplicate_files: number;
  raw_count: number;
  jpeg_count: number;
  video_count: number;
  raw_jpeg_pair_count: number;
  total_bytes: number;
  new_bytes: number;
  date_groups: SdDateGroupOut[];
  raw_jpeg_pairs: SdRawJpegPairOut[];
  files: SdScannedFileOut[];
}

export interface SdImportExecuteRequest {
  source_dir: string;
  target_library_id: number;
  selected_rel_paths?: string[] | null;
  skip_duplicates?: boolean;
  target_subfolder?: string;
  folder_template?: string;
  shoot_name?: string;
  normalize_filenames?: boolean;
  include_videos?: boolean;
  preset_id?: number | null;
  preset_slug?: string | null;
  apply_house_style?: boolean;
  auto_enhance?: boolean;
  auto_lens_optics?: boolean;
  auto_horizon?: boolean;
  enqueue_ai_denoise?: boolean;
  min_denoise_iso?: number;
  denoise_model_id?: string | null;
  enqueue_downstream?: boolean;
}

export interface LocalDupCandidateIn {
  rel_path: string;
  filename: string;
  file_size: number;
}

export interface LocalDupCheckRequest {
  items: LocalDupCandidateIn[];
}

export interface LocalDupHit {
  existing_asset_id: number;
  existing_rel_path: string;
}

export interface LocalDupCheckResponse {
  duplicates: Record<string, LocalDupHit>;
}

export interface LocalUploadFileRequest {
  file: File;
  target_library_id: number;
  target_subfolder?: string;
  folder_template?: string;
  shoot_name?: string;
  normalize_filenames?: boolean;
  last_modified_ms?: number;
  skip_duplicates?: boolean;
  enqueue_downstream?: boolean;
}

export interface LocalUploadFileResponse {
  status: 'imported' | 'skipped_duplicate';
  asset_id: number | null;
  existing_rel_path: string | null;
  target_rel_path: string;
  target_folder: string;
  byte_size: number;
  is_raw: boolean;
  iso: number | null;
  media_type: string;
}

export interface LocalImportFinalizeRequest {
  asset_ids: number[];
  preset_id?: number | null;
  preset_slug?: string | null;
  apply_house_style?: boolean;
  auto_enhance?: boolean;
  auto_lens_optics?: boolean;
  auto_horizon?: boolean;
  enqueue_ai_denoise?: boolean;
  min_denoise_iso?: number;
  denoise_model_id?: string | null;
}

export interface LocalImportFinalizeResponse {
  preset_applied_count: number;
  auto_enhanced_count?: number;
  optics_applied_count?: number;
  horizon_adjusted_count: number;
  denoise_queued_count: number;
  processed_count: number;
}

export interface SdImportExecuteResponse {
  import_id: string;
  source_dir: string;
  target_library_id: number;
  imported_count: number;
  skipped_duplicate_count: number;
  failed_count: number;
  preset_applied_count: number;
  auto_enhanced_count?: number;
  optics_applied_count?: number;
  horizon_adjusted_count: number;
  denoise_queued_count: number;
  bytes_copied: number;
  imported_asset_ids: number[];
  items: Array<Record<string, unknown>>;
  errors: Array<Record<string, string>>;
}

export interface PointClickIn {
  x: number;
  y: number;
  label?: 0 | 1;
}

export interface PointSelectMaskRequest {
  points: PointClickIn[];
  mask_type?: MaskType;
}

export interface GpuWorkerStatusOut {
  online: boolean;
  worker_id: string | null;
  hostname: string | null;
  gpu_name: string | null;
  vram_mb: number | null;
  cuda_available: boolean;
  providers: string[];
  models: string[];
  active_job_id: number | null;
  last_seen_ms: number | null;
  last_seen_ago_sec: number | null;
}

export type BatchExportDenoiseMode = 'off' | 'recipe' | 'iso_gated' | 'always';

export interface BatchExportToLibraryRequest {
  asset_ids: number[];
  target_library_id: number;
  target_subfolder?: string;
  folder_template?: string;
  shoot_name?: string;
  format?: 'jpeg' | 'png' | 'webp';
  quality?: number;
  max_edge?: number | null;
  denoise_mode?: BatchExportDenoiseMode;
  min_denoise_iso?: number;
  denoise_model_id?: string | null;
  denoise_amount?: number;
  copy_metadata?: boolean;
  compute_preference?: 'auto' | 'homelab_cpu';
}

export interface BatchExportToLibraryResponse {
  batch_id: string;
  target_library_id: number;
  queued_count: number;
  skipped_count: number;
  gpu_worker: GpuWorkerStatusOut;
}

export interface BatchExportErrorOut {
  asset_id: number | null;
  filename: string | null;
  error: string;
}

export interface BatchExportStatusResponse {
  batch_id: string;
  total: number;
  queued: number;
  running: number;
  succeeded: number;
  failed: number;
  target_library_id: number | null;
  target_folder: string;
  exported_asset_ids: number[];
  active_worker: string | null;
  providers_used: string[];
  errors: BatchExportErrorOut[];
  gpu_worker: GpuWorkerStatusOut;
}
