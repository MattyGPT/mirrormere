"""Shared Pydantic v2 DTOs matching the Mirrormere M1 API and VLM contracts."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

MediaType = Literal["photo", "video", "live_photo_motion", "animated"]
FlagValue = Literal["none", "pick", "reject"]
LaneName = Literal["ui_urgent", "ingest_fast", "thumbs", "face_cpu", "vlm_local", "cloud_optin"]
LaneStateValue = Literal["running", "paused_user", "paused_circuit_breaker", "paused_offline"]
CircuitStateValue = Literal["closed", "open", "half_open"]
LocationSource = Literal["exif_gps", "vlm_inferred", "user_override"]

VlmSetting = Literal["indoor", "outdoor", "studio", "vehicle", "underwater", "other"]
VlmLighting = Literal[
    "golden_hour",
    "daylight",
    "harsh_sun",
    "overcast",
    "blue_hour",
    "night",
    "artificial",
    "backlit",
    "low_light",
]
VlmSharpness = Literal["sharp", "slightly_soft", "motion_blur", "out_of_focus"]
VlmExposure = Literal["balanced", "underexposed", "overexposed", "high_contrast"]
VlmFraming = Literal["strong", "adequate", "clipped_subject", "tilted_horizon", "cluttered"]
FaceAssignmentState = Literal[
    "unassigned",
    "auto_suggested",
    "auto_assigned",
    "user_confirmed",
    "user_rejected",
    "ignored_non_face",
]


class SecretStatus(BaseModel):
    configured: bool
    hint: str | None = None


class HardwareProfileOut(BaseModel):
    cpu_cores: int
    ram_gib: float
    gpu_name: str | None = None
    vram_mib: int | None = None
    disk_free_gib: float
    recommended_lanes: dict[str, int] = Field(default_factory=dict)
    recommended_proxy_cache_gib: int = 30


class ThemeTokens(BaseModel):
    bg: str = "#1a1b26"
    bg_elevated: str = "#24283b"
    fg: str = "#c0caf5"
    fg_muted: str = "#565f89"
    accent: str = "#7aa2f7"
    border: str = "#2f3549"
    danger: str = "#f7768e"
    warning: str = "#e0af68"
    success: str = "#9ece6a"
    radius_px: int = 6


class ThemeResponse(BaseModel):
    source: str = "fallback_dark"
    tokens: ThemeTokens = Field(default_factory=ThemeTokens)


class LibraryOut(BaseModel):
    id: int
    name: str
    root_path: str
    is_available: bool = True
    is_read_only: bool = True
    allow_in_place_xmp: bool = False
    include_videos: bool = True
    last_scan_at: str | None = None
    asset_count: int = 0
    created_at: str


class LibraryCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    root_path: str = Field(min_length=1)
    include_videos: bool = True


class BootstrapResponse(BaseModel):
    app_name: str = "Mirrormere"
    version: str
    csrf_token: str
    theme: ThemeResponse
    settings_version: int
    libraries: list[LibraryOut]
    offline_mode: bool


class AssetSummary(BaseModel):
    id: int
    library_id: int
    rel_path: str
    filename: str
    media_type: MediaType
    width: int | None = None
    height: int | None = None
    aspect_ratio: float | None = None
    captured_at: str
    rating: int = Field(default=0, ge=0, le=5)
    flag: FlagValue = "none"
    has_live_photo: bool = False
    has_raw_pair: bool = False
    location_short: str | None = None
    scene_summary: str | None = None
    blurhash_or_color: str | None = None
    micro_url: str
    grid_url: str
    duration_ms: int | None = None
    duration_sec: float | None = None
    burst_group_id: int | None = None
    burst_count: int = 1
    sharpness_score: float | None = None
    byte_size: int | None = None


class AssetListResponse(BaseModel):
    items: list[AssetSummary]
    next_cursor: str | None = None
    total_count: int


class TimelineBucket(BaseModel):
    year: int
    month: int
    count: int


class TimelineBucketsResponse(BaseModel):
    buckets: list[TimelineBucket]


class AssetMetadataOut(BaseModel):
    camera_make: str | None = None
    camera_model: str | None = None
    lens_model: str | None = None
    focal_length_mm: float | None = None
    aperture: float | None = None
    shutter_speed: str | None = None
    iso: int | None = None
    gps_lat: float | None = None
    gps_lon: float | None = None
    date_source: str | None = None


class AssetLocationOut(BaseModel):
    country: str | None = None
    region: str | None = None
    city: str | None = None
    locality: str | None = None
    source: LocationSource
    display_path: str | None = None
    confidence: float | None = None


class AssetVlmOut(BaseModel):
    model_id: str
    scene_summary: str
    tags: list[str] = Field(default_factory=list)
    subjects: list[str] = Field(default_factory=list)
    objects: list[str] = Field(default_factory=list)
    setting: VlmSetting | None = None
    lighting: VlmLighting | None = None
    mood: list[str] = Field(default_factory=list)
    dominant_colors: list[str] = Field(default_factory=list)
    quality_sharpness: VlmSharpness | None = None
    quality_exposure: VlmExposure | None = None
    quality_framing: VlmFraming | None = None
    aesthetic_tier: int | None = Field(default=None, ge=1, le=5)
    is_screenshot_or_doc: bool = False
    ocr_text: str | None = None


class AssetPairOut(BaseModel):
    id: int
    pair_type: Literal["raw_jpeg", "live_photo", "exact_duplicate", "near_duplicate"]
    primary_asset_id: int
    secondary_asset_id: int
    partner_asset_id: int
    partner_rel_path: str
    partner_media_type: MediaType


class FaceDetectionOut(BaseModel):
    id: int
    asset_id: int
    bbox_x: float
    bbox_y: float
    bbox_w: float
    bbox_h: float
    det_score: float
    quality_score: float
    cluster_eligible: bool = True
    assignment_state: FaceAssignmentState = "unassigned"
    person_id: int | None = None
    person_name: str | None = None
    suggested_person_id: int | None = None
    suggested_person_name: str | None = None
    suggestion_confidence: float | None = None
    cluster_id: int | None = None
    crop_url: str
    is_exemplar: bool = False


class AssetDetail(AssetSummary):
    loupe_url: str
    original_url: str
    live_video_url: str | None = None
    byte_size: int
    metadata: AssetMetadataOut | None = None
    location: AssetLocationOut | None = None
    vlm: AssetVlmOut | None = None
    pairs: list[AssetPairOut] = Field(default_factory=list)
    faces: list[FaceDetectionOut] = Field(default_factory=list)
    user_caption: str | None = None
    status: str = "active"


class AssetUpdateRequest(BaseModel):
    rating: int | None = Field(default=None, ge=0, le=5)
    flag: FlagValue | None = None
    is_hidden: bool | None = None
    user_caption: str | None = Field(default=None, max_length=2000)


class LaneState(BaseModel):
    lane: LaneName
    lane_order: int = 0
    state: LaneStateValue
    concurrency_limit: int
    circuit_state: CircuitStateValue
    circuit_open_until: int | None = None
    consecutive_failures: int = 0
    queued: int = 0
    running: int = 0
    failed: int = 0


class PipelineCounts(BaseModel):
    queued: int = 0
    running: int = 0
    succeeded: int = 0
    failed: int = 0
    dead_letter: int = 0


class LlamaStatusOut(BaseModel):
    reachable: bool = False
    base_url: str = "http://127.0.0.1:1234"
    loaded_models: list[str] = Field(default_factory=list)
    active_model: str | None = None


class PipelineStatus(BaseModel):
    lanes: list[LaneState]
    counts: PipelineCounts
    llama_status: LlamaStatusOut
    offline_mode: bool


class SettingsResponse(BaseModel):
    settings_version: int
    settings: dict[str, str]
    secrets: dict[str, SecretStatus]
    hardware_profile: HardwareProfileOut


class SettingsPatch(BaseModel):
    updates: dict[str, str] = Field(default_factory=dict)


class LlamaModelInfo(BaseModel):
    id: str
    loaded: bool = False
    is_vision: bool = False


class LlamaProbeResponse(BaseModel):
    reachable: bool
    models: list[LlamaModelInfo] = Field(default_factory=list)
    error: str | None = None


class GeoNamesStatusResponse(BaseModel):
    installed: bool
    path: str
    place_count: int = 0
    has_landmarks: bool = False


# ============================================================================
# Milestone 2 DTOs: Hybrid Search, Bursts, Duplicates, Collections, Trips & Memories
# ============================================================================

SearchMode = Literal["hybrid", "keyword", "semantic", "filter"]
DuplicatePairType = Literal["exact_duplicate", "near_duplicate"]
DuplicateResolveAction = Literal["hide_secondary", "ignore_pair", "keep_both"]
CollectionKind = Literal["manual", "smart", "trip", "ai_curated"]

SmartRuleField = Literal[
    "rating",
    "flag",
    "media_type",
    "country",
    "region",
    "city",
    "camera_model",
    "lens_model",
    "year",
    "tag",
    "quality_sharpness",
    "quality_exposure",
    "quality_framing",
    "has_vlm",
    "person",
    "text",
]
SmartRuleOp = Literal["eq", "neq", "gt", "gte", "lt", "lte", "contains", "in"]


class SearchResultItem(AssetSummary):
    score: float = 0.0
    keyword_rank: int | None = None
    semantic_rank: int | None = None
    snippet: str | None = None


class SearchResponse(BaseModel):
    items: list[SearchResultItem]
    total_count: int
    mode: SearchMode
    query_ms: float
    next_cursor: str | None = None


class SearchFacetsResponse(BaseModel):
    cameras: list[str] = Field(default_factory=list)
    lenses: list[str] = Field(default_factory=list)
    countries: list[str] = Field(default_factory=list)
    regions: list[str] = Field(default_factory=list)
    cities: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    years: list[int] = Field(default_factory=list)
    media_types: list[str] = Field(default_factory=list)
    people: list[dict[str, Any]] = Field(default_factory=list)


class BurstFrameOut(AssetSummary):
    is_best: bool = False


class BurstGroupOut(BaseModel):
    id: int
    best_asset_id: int | None = None
    frame_count: int
    captured_start_utc: str
    captured_end_utc: str
    cover_micro_url: str | None = None


class BurstGroupDetail(BaseModel):
    group: BurstGroupOut
    frames: list[BurstFrameOut]


class BurstPickRequest(BaseModel):
    asset_id: int
    mark_pick: bool = False


class DuplicatePairOut(BaseModel):
    pair_id: int
    pair_type: DuplicatePairType
    distance: float | None = None
    primary_asset: AssetSummary
    secondary_asset: AssetSummary
    status: str = "unresolved"


class DuplicateListResponse(BaseModel):
    items: list[DuplicatePairOut]
    total_count: int


class DuplicateResolveRequest(BaseModel):
    action: DuplicateResolveAction


class DuplicateResolveResponse(BaseModel):
    pair_id: int
    status: str


class SmartRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: SmartRuleField
    op: SmartRuleOp = "eq"
    value: Any


class SmartQueryAst(BaseModel):
    model_config = ConfigDict(extra="forbid")

    match: Literal["all", "any"] = "all"
    rules: list[SmartRule] = Field(default_factory=list)


class CollectionOut(BaseModel):
    id: int
    name: str
    description: str | None = None
    kind: CollectionKind
    smart_query_json: str | None = None
    asset_count: int = 0
    cover_urls: list[str] = Field(default_factory=list)
    trip_start_utc: str | None = None
    trip_end_utc: str | None = None
    trip_location_label: str | None = None
    updated_at: str


class CollectionListResponse(BaseModel):
    items: list[CollectionOut]


class CollectionCreate(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    description: str | None = None
    kind: Literal["manual", "smart", "trip"] = "manual"
    smart_query_json: str | dict[str, Any] | SmartQueryAst | None = None


class CollectionUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    description: str | None = None
    smart_query_json: str | dict[str, Any] | SmartQueryAst | None = None


class CollectionItemAddRequest(BaseModel):
    asset_ids: list[int] = Field(min_length=1)


class CollectionReorderRequest(BaseModel):
    asset_id: int
    before_asset_id: int | None = None
    after_asset_id: int | None = None


class TripSummaryOut(CollectionOut):
    start_utc: str | None = None
    end_utc: str | None = None
    location_label: str | None = None


class OnThisDayYearGroup(BaseModel):
    year: int
    years_ago: int
    memory_key: str
    assets: list[AssetSummary]
    total_count: int


class OnThisDayResponse(BaseModel):
    month: int
    day: int
    groups: list[OnThisDayYearGroup]


# ============================================================================
# Milestone 3 DTOs: Deterministic People, Faces, Prototypes & Transactional Undo
# ============================================================================


class PersonPrototypeOut(BaseModel):
    id: int
    person_id: int
    prototype_type: Literal["primary_centroid", "era_subcentroid", "user_exemplar"]
    source_face_id: int | None = None
    era_year_start: int | None = None
    era_year_end: int | None = None
    sample_count: int = 1
    crop_url: str | None = None
    updated_at: str


class PersonSummaryOut(BaseModel):
    id: int
    name: str
    face_count: int = 0
    asset_count: int = 0
    suggestion_count: int = 0
    cover_face_id: int | None = None
    cover_crop_url: str | None = None
    is_favorite: bool = False
    created_at: str


class PersonDetailOut(PersonSummaryOut):
    prototypes: list[PersonPrototypeOut] = Field(default_factory=list)
    suggestions: list[FaceDetectionOut] = Field(default_factory=list)
    recent_faces: list[FaceDetectionOut] = Field(default_factory=list)


class FaceClusterOut(BaseModel):
    id: int
    face_count: int
    sample_faces: list[FaceDetectionOut] = Field(default_factory=list)
    suggested_person_id: int | None = None
    suggested_person_name: str | None = None
    suggestion_confidence: float | None = None


class PeopleStatsOut(BaseModel):
    total_faces: int = 0
    assigned_faces: int = 0
    suggested_faces: int = 0
    unnamed_clusters: int = 0
    named_people: int = 0


class PeopleOverviewResponse(BaseModel):
    people: list[PersonSummaryOut]
    clusters: list[FaceClusterOut]
    latest_undo_batch_uuid: str | None = None
    stats: PeopleStatsOut


class PersonCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class PersonUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    is_favorite: bool | None = None
    cover_face_id: int | None = None


class ClusterNameRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    person_id: int | None = None


class FaceAssignRequest(BaseModel):
    person_id: int | None = None
    new_person_name: str | None = Field(default=None, min_length=1, max_length=120)


class FaceRejectRequest(BaseModel):
    person_id: int | None = None


class PersonMergeRequest(BaseModel):
    source_person_ids: list[int] = Field(min_length=1)
    target_person_id: int


class PersonSplitRequest(BaseModel):
    face_ids: list[int] = Field(min_length=1)
    new_person_name: str | None = Field(default=None, min_length=1, max_length=120)
    add_negative_constraint: bool = True


class FacePinRequest(BaseModel):
    face_id: int
    set_as_cover: bool = False


class UndoRequest(BaseModel):
    batch_uuid: str | None = None


class UndoResponse(BaseModel):
    undone_batch_uuid: str
    action_type: str
    affected_faces: int
    affected_people: int


# ============================================================================
# Local VLM structured output contract (photo_analysis_v1)
# ============================================================================


class VlmQuality(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sharpness: VlmSharpness
    exposure: VlmExposure
    framing: VlmFraming
    is_screenshot_or_doc: bool
    aesthetic_tier: int = Field(ge=1, le=5)


class VlmInferredLocation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    landmark: str | None = None
    city: str | None = None
    region: str | None = None
    country: str | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    visual_cues: str = Field(max_length=160)


class VlmPhotoAnalysis(BaseModel):
    """Strict 1:1 Pydantic v2 model for llama-server photo_analysis_v1 JSON schema."""

    model_config = ConfigDict(extra="forbid")

    scene_summary: str = Field(max_length=320)
    tags: list[str] = Field(min_length=1, max_length=15)
    subjects: list[str] = Field(default_factory=list, max_length=10)
    setting: VlmSetting
    lighting: VlmLighting
    mood: list[str] = Field(default_factory=list, max_length=4)
    dominant_colors: list[str] = Field(default_factory=list, max_length=4)
    quality: VlmQuality
    ocr_text: str | None = Field(default=None, max_length=200)
    inferred_location: VlmInferredLocation | None = None

    @classmethod
    def response_format_for_llama(cls) -> dict[str, Any]:
        """Return OpenAI/llama-server strict json_schema response_format payload."""
        return {
            "type": "json_schema",
            "json_schema": {
                "name": "photo_analysis_v1",
                "strict": True,
                "schema": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "scene_summary",
                        "tags",
                        "subjects",
                        "setting",
                        "lighting",
                        "mood",
                        "dominant_colors",
                        "quality",
                        "ocr_text",
                        "inferred_location",
                    ],
                    "properties": {
                        "scene_summary": {"type": "string", "maxLength": 320},
                        "tags": {
                            "type": "array",
                            "items": {"type": "string"},
                            "minItems": 3,
                            "maxItems": 15,
                        },
                        "subjects": {
                            "type": "array",
                            "items": {"type": "string"},
                            "maxItems": 10,
                        },
                        "setting": {
                            "type": "string",
                            "enum": [
                                "indoor",
                                "outdoor",
                                "studio",
                                "vehicle",
                                "underwater",
                                "other",
                            ],
                        },
                        "lighting": {
                            "type": "string",
                            "enum": [
                                "golden_hour",
                                "daylight",
                                "harsh_sun",
                                "overcast",
                                "blue_hour",
                                "night",
                                "artificial",
                                "backlit",
                                "low_light",
                            ],
                        },
                        "mood": {
                            "type": "array",
                            "items": {"type": "string"},
                            "maxItems": 4,
                        },
                        "dominant_colors": {
                            "type": "array",
                            "items": {"type": "string"},
                            "maxItems": 4,
                        },
                        "quality": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": [
                                "sharpness",
                                "exposure",
                                "framing",
                                "is_screenshot_or_doc",
                                "aesthetic_tier",
                            ],
                            "properties": {
                                "sharpness": {
                                    "type": "string",
                                    "enum": [
                                        "sharp",
                                        "slightly_soft",
                                        "motion_blur",
                                        "out_of_focus",
                                    ],
                                },
                                "exposure": {
                                    "type": "string",
                                    "enum": [
                                        "balanced",
                                        "underexposed",
                                        "overexposed",
                                        "high_contrast",
                                    ],
                                },
                                "framing": {
                                    "type": "string",
                                    "enum": [
                                        "strong",
                                        "adequate",
                                        "clipped_subject",
                                        "tilted_horizon",
                                        "cluttered",
                                    ],
                                },
                                "is_screenshot_or_doc": {"type": "boolean"},
                                "aesthetic_tier": {
                                    "type": "integer",
                                    "minimum": 1,
                                    "maximum": 5,
                                },
                            },
                        },
                        "ocr_text": {"type": ["string", "null"], "maxLength": 200},
                        "inferred_location": {
                            "type": ["object", "null"],
                            "additionalProperties": False,
                            "required": [
                                "landmark",
                                "city",
                                "region",
                                "country",
                                "confidence",
                                "visual_cues",
                            ],
                            "properties": {
                                "landmark": {"type": ["string", "null"]},
                                "city": {"type": ["string", "null"]},
                                "region": {"type": ["string", "null"]},
                                "country": {"type": ["string", "null"]},
                                "confidence": {
                                    "type": "number",
                                    "minimum": 0,
                                    "maximum": 1,
                                },
                                "visual_cues": {"type": "string", "maxLength": 160},
                            },
                        },
                    },
                },
            },
        }
