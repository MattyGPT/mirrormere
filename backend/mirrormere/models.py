"""Shared Pydantic v2 DTOs matching the Mirrormere M1 API and VLM contracts."""

from __future__ import annotations

import json
import math
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MediaType = Literal["photo", "video", "live_photo_motion", "animated"]
FlagValue = Literal["none", "pick", "reject"]
LaneName = Literal[
    "ui_urgent",
    "ingest_fast",
    "thumbs",
    "visual_embed_cpu",
    "face_cpu",
    "ocr_cpu",
    "audio_cpu",
    "vlm_local",
    "cloud_optin",
]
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
EntityType = Literal["person", "pet"]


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


LibraryRole = Literal["main", "inbox"]


class LibraryOut(BaseModel):
    id: int
    name: str
    root_path: str
    is_available: bool = True
    is_read_only: bool = True
    allow_in_place_xmp: bool = False
    include_videos: bool = True
    is_inbox: bool = False
    role: LibraryRole = "main"
    settle_seconds: int = 5
    last_scan_at: str | None = None
    asset_count: int = 0
    created_at: str


class LibraryCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    root_path: str = Field(min_length=1)
    include_videos: bool = True
    is_inbox: bool = False
    role: LibraryRole | None = None
    settle_seconds: int = Field(default=5, ge=0, le=3600)


class LibraryUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    allow_in_place_xmp: bool | None = None
    include_videos: bool | None = None
    is_inbox: bool | None = None
    role: LibraryRole | None = None
    settle_seconds: int | None = Field(default=None, ge=0, le=3600)


class BootstrapResponse(BaseModel):
    app_name: str = "Mirrormere"
    version: str
    csrf_token: str
    theme: ThemeResponse
    settings_version: int
    libraries: list[LibraryOut]
    offline_mode: bool
    is_remote: bool = False
    read_only: bool = False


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
    aesthetic_score: float | None = None
    is_clutter_candidate: bool = False
    has_blinking_face: bool = False
    video_sprite_url: str | None = None
    video_sprite_meta: dict[str, Any] | None = None
    matched_timestamp_sec: float | None = None
    date_precision: Literal["year", "month", "day", "time"] = "time"
    date_source: str | None = None
    date_conflict_year: int | None = None
    quality_issue: Literal["too_dark", "too_bright", "blurry", "low_contrast"] | None = None
    cleanup_dismissed: bool = False
    edit_proxy_rev: int = 0
    video_proxy_url: str | None = None
    has_motion_photo: bool = False
    motion_video_url: str | None = None


class AssetListResponse(BaseModel):
    items: list[AssetSummary]
    next_cursor: str | None = None
    total_count: int
    rejected_count: int | None = None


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
    ear_min: float | None = None
    eye_sharpness: float | None = None
    smile_score: float | None = None
    is_blinking: bool = False
    entity_type: EntityType = "person"


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(val)))


MaskType = Literal["subject", "background", "sky", "depth_foreground", "depth_background"]


class LocalMaskAdjustment(BaseModel):
    mask_type: MaskType
    feather: float = Field(default=4.0, ge=0.0, le=100.0)
    invert: bool = False
    exposure_ev: float = Field(default=0.0, ge=-4.0, le=4.0)
    contrast: float = Field(default=0.0, ge=-100.0, le=100.0)
    temp_shift: float = Field(default=0.0, ge=-100.0, le=100.0)
    vibrance: float = Field(default=0.0, ge=-100.0, le=100.0)


class LutInfoOut(BaseModel):
    id: str
    name: str
    description: str
    category: str
    is_builtin: bool = True
    preview_swatches: list[str] = Field(default_factory=list)


class LutListResponse(BaseModel):
    items: list[LutInfoOut] = Field(default_factory=list)


class AssetMaskOut(BaseModel):
    asset_id: int
    mask_type: MaskType
    mask_url: str
    width: int
    height: int
    engine: str
    created_at: str


class VideoKeyframeOut(BaseModel):
    id: int
    asset_id: int
    timestamp_sec: float
    thumb_url: str


class VideoTranscriptSegmentOut(BaseModel):
    id: int
    asset_id: int
    start_sec: float
    end_sec: float
    text: str
    language: str | None = None


class VideoIntelligenceOut(BaseModel):
    asset_id: int
    sprite_url: str | None = None
    sprite_meta: dict[str, Any] | None = None
    keyframes: list[VideoKeyframeOut] = Field(default_factory=list)
    transcript_segments: list[VideoTranscriptSegmentOut] = Field(default_factory=list)


class ToneCurveParametric(BaseModel):
    """Parametric 4-zone tone curve plus optional per-channel point curves (normalized [0, 1])."""

    highlights: float = Field(default=0.0, ge=-100.0, le=100.0)
    lights: float = Field(default=0.0, ge=-100.0, le=100.0)
    darks: float = Field(default=0.0, ge=-100.0, le=100.0)
    shadows: float = Field(default=0.0, ge=-100.0, le=100.0)
    rgb_points: list[tuple[float, float]] = Field(default_factory=list)
    r_points: list[tuple[float, float]] = Field(default_factory=list)
    g_points: list[tuple[float, float]] = Field(default_factory=list)
    b_points: list[tuple[float, float]] = Field(default_factory=list)


class HslChannelAdjustment(BaseModel):
    """Per-hue-sector HSL adjustment (hue/saturation/luminance in [-100, +100])."""

    hue: float = Field(default=0.0, ge=-100.0, le=100.0)
    saturation: float = Field(default=0.0, ge=-100.0, le=100.0)
    luminance: float = Field(default=0.0, ge=-100.0, le=100.0)


class HslAdjustments(BaseModel):
    """8-channel HSL Color Mixer (Red, Orange, Yellow, Green, Aqua, Blue, Purple, Magenta)."""

    red: HslChannelAdjustment = Field(default_factory=HslChannelAdjustment)
    orange: HslChannelAdjustment = Field(default_factory=HslChannelAdjustment)
    yellow: HslChannelAdjustment = Field(default_factory=HslChannelAdjustment)
    green: HslChannelAdjustment = Field(default_factory=HslChannelAdjustment)
    aqua: HslChannelAdjustment = Field(default_factory=HslChannelAdjustment)
    blue: HslChannelAdjustment = Field(default_factory=HslChannelAdjustment)
    purple: HslChannelAdjustment = Field(default_factory=HslChannelAdjustment)
    magenta: HslChannelAdjustment = Field(default_factory=HslChannelAdjustment)


class ColorWheelGrade(BaseModel):
    """Single 3-way Color Grading wheel (hue 0..360 deg, saturation 0..100, luminance -100..100)."""

    hue: float = Field(default=0.0, ge=0.0, le=360.0)
    saturation: float = Field(default=0.0, ge=0.0, le=100.0)
    luminance: float = Field(default=0.0, ge=-100.0, le=100.0)


class ColorGradingWheels(BaseModel):
    """3-way Color Grading Wheels (Shadows / Midtones / Highlights + blending & balance)."""

    shadows: ColorWheelGrade = Field(default_factory=ColorWheelGrade)
    midtones: ColorWheelGrade = Field(default_factory=ColorWheelGrade)
    highlights: ColorWheelGrade = Field(default_factory=ColorWheelGrade)
    blending: float = Field(default=50.0, ge=0.0, le=100.0)
    balance: float = Field(default=0.0, ge=-100.0, le=100.0)


class SpotHealStroke(BaseModel):
    """Non-destructive local spot-heal (inpaint) or feathered clone stamp stroke."""

    x: float = Field(ge=0.0, le=1.0)
    y: float = Field(ge=0.0, le=1.0)
    radius: float = Field(default=0.02, gt=0.0, le=0.25)
    mode: Literal["heal", "clone"] = "heal"
    source_x: float | None = Field(default=None, ge=0.0, le=1.0)
    source_y: float | None = Field(default=None, ge=0.0, le=1.0)
    feather: float = Field(default=0.35, ge=0.0, le=1.0)
    opacity: float = Field(default=1.0, ge=0.0, le=1.0)


class ParametricRecipe(BaseModel):
    """Engine-neutral non-destructive Track 1 parametric edit recipe."""

    crop_x: float = Field(default=0.0, ge=0.0, le=1.0)
    crop_y: float = Field(default=0.0, ge=0.0, le=1.0)
    crop_w: float = Field(default=1.0, gt=0.0, le=1.0)
    crop_h: float = Field(default=1.0, gt=0.0, le=1.0)
    aspect_ratio: str | None = None
    straighten_deg: float = Field(default=0.0, ge=-45.0, le=45.0)
    rotation_90: Literal[0, 90, 180, 270] = 0
    flip_h: bool = False
    flip_v: bool = False
    exposure_ev: float = Field(default=0.0, ge=-4.0, le=4.0)
    contrast: float = Field(default=0.0, ge=-100.0, le=100.0)
    highlights: float = Field(default=0.0, ge=-100.0, le=100.0)
    shadows: float = Field(default=0.0, ge=-100.0, le=100.0)
    whites: float = Field(default=0.0, ge=-100.0, le=100.0)
    blacks: float = Field(default=0.0, ge=-100.0, le=100.0)
    temperature_k: int | None = Field(default=None, ge=2000, le=12000)
    temp_shift: float = Field(default=0.0, ge=-100.0, le=100.0)
    tint: float = Field(default=0.0, ge=-100.0, le=100.0)
    vibrance: float = Field(default=0.0, ge=-100.0, le=100.0)
    saturation: float = Field(default=0.0, ge=-100.0, le=100.0)
    clarity: float = Field(default=0.0, ge=-100.0, le=100.0)
    lut_id: str | None = None
    lut_strength: float = Field(default=0.5, ge=0.0, le=1.0)
    masks: list[LocalMaskAdjustment] = Field(default_factory=list)
    # V5 Extended 32-bit Linear Darkroom controls (all neutral/off by default)
    tone_curve: ToneCurveParametric | None = None
    hsl_adjustments: HslAdjustments | None = None
    color_grading: ColorGradingWheels | None = None
    dehaze: float = Field(default=0.0, ge=-100.0, le=100.0)
    texture: float = Field(default=0.0, ge=-100.0, le=100.0)
    sharpen_amount: float = Field(default=0.0, ge=0.0, le=150.0)
    sharpen_radius: float = Field(default=1.0, ge=0.3, le=5.0)
    sharpen_detail: float = Field(default=25.0, ge=0.0, le=100.0)
    sharpen_masking: float = Field(default=20.0, ge=0.0, le=100.0)
    defringe: float = Field(default=0.0, ge=0.0, le=100.0)
    vignette_amount: float = Field(default=0.0, ge=-100.0, le=100.0)
    vignette_midpoint: float = Field(default=50.0, ge=0.0, le=100.0)
    vignette_feather: float = Field(default=50.0, ge=0.0, le=100.0)
    grain_amount: float = Field(default=0.0, ge=0.0, le=100.0)
    grain_size: float = Field(default=25.0, ge=5.0, le=100.0)
    grain_roughness: float = Field(default=50.0, ge=0.0, le=100.0)
    spot_heals: list[SpotHealStroke] = Field(default_factory=list)
    denoise_ai_model: str | None = None
    denoise_ai_amount: float = Field(default=0.0, ge=0.0, le=100.0)
    # DxO-inspired Smart Lighting, ClearView Plus & Optical Lens Corrections / Sharpness
    smart_lighting: float = Field(default=0.0, ge=0.0, le=100.0)
    clearview_plus: float = Field(default=0.0, ge=0.0, le=100.0)
    lens_correction: bool = False
    lens_distortion: float = Field(default=100.0, ge=0.0, le=100.0)
    lens_vignetting: float = Field(default=100.0, ge=0.0, le=100.0)
    lens_ca: bool = True
    lens_sharpness: float = Field(default=0.0, ge=0.0, le=100.0)

    @model_validator(mode="after")
    def _validate_crop_bounds(self) -> ParametricRecipe:
        if self.crop_x + self.crop_w > 1.0001:
            raise ValueError("crop_x + crop_w must be <= 1.0")
        if self.crop_y + self.crop_h > 1.0001:
            raise ValueError("crop_y + crop_h must be <= 1.0")
        if self.crop_x + self.crop_w > 1.0:
            self.crop_w = max(0.01, round(1.0 - self.crop_x, 6))
        if self.crop_y + self.crop_h > 1.0:
            self.crop_h = max(0.01, round(1.0 - self.crop_y, 6))
        return self


def clamp_ai_parametric_recipe(recipe: ParametricRecipe) -> ParametricRecipe:
    """Clamp AI-proposed parametric edits to restrained, natural-looking photographic bounds."""
    return recipe.model_copy(
        update={
            "straighten_deg": round(_clamp(recipe.straighten_deg, -10.0, 10.0), 2),
            "exposure_ev": round(_clamp(recipe.exposure_ev, -1.5, 1.5), 2),
            "contrast": round(_clamp(recipe.contrast, -35.0, 35.0), 1),
            "highlights": round(_clamp(recipe.highlights, -50.0, 50.0), 1),
            "shadows": round(_clamp(recipe.shadows, -50.0, 50.0), 1),
            "whites": round(_clamp(recipe.whites, -35.0, 35.0), 1),
            "blacks": round(_clamp(recipe.blacks, -35.0, 35.0), 1),
            "temp_shift": round(_clamp(recipe.temp_shift, -35.0, 35.0), 1),
            "tint": round(_clamp(recipe.tint, -25.0, 25.0), 1),
            "vibrance": round(_clamp(recipe.vibrance, -35.0, 35.0), 1),
            "saturation": round(_clamp(recipe.saturation, -35.0, 35.0), 1),
            "clarity": round(_clamp(recipe.clarity, -25.0, 25.0), 1),
            "dehaze": round(_clamp(recipe.dehaze, -25.0, 35.0), 1),
            "smart_lighting": round(_clamp(recipe.smart_lighting, 0.0, 65.0), 1),
            "clearview_plus": round(_clamp(recipe.clearview_plus, 0.0, 55.0), 1),
            "lens_sharpness": round(_clamp(recipe.lens_sharpness, 0.0, 75.0), 1),
        }
    )


class EditStackOut(BaseModel):
    id: int
    asset_id: int
    version: int
    is_active: bool = True
    source: str = "user"
    note: str | None = None
    recipe: ParametricRecipe
    base_proposal_id: int | None = None
    shadow_xmp_rel_path: str | None = None
    last_exported_xmp_at: str | None = None
    created_at: str


class EditProposalOut(BaseModel):
    id: int
    asset_id: int
    track: Literal["parametric", "generative_cleanup"]
    source: Literal["gemini", "user", "preset", "local_auto"]
    approval_id: int | None = None
    title: str
    rationale: str | None = None
    status: Literal["proposed", "accepted", "rejected", "superseded"] = "proposed"
    recipe: ParametricRecipe | None = None
    cleanup_instruction: str | None = None
    target_bbox: dict[str, Any] | list[float] | None = None
    created_at: str
    decided_at: str | None = None


class AssetVariantOut(BaseModel):
    id: int
    asset_id: int
    variant_type: Literal["generative_cleanup", "rendered_export", "best_take_synthesis"]
    proposal_id: int | None = None
    approval_id: int | None = None
    usage_ledger_id: int | None = None
    model_id: str | None = None
    prompt_text: str | None = None
    source_asset_ids: list[int] = Field(default_factory=list)
    reference_face_ids: list[int] = Field(default_factory=list)
    is_ai_generated: bool = True
    rel_path: str
    variant_url: str
    format: Literal["png", "webp", "jpeg", "tiff"] = "png"
    width: int
    height: int
    byte_size: int
    sha256: str
    status: Literal["proposed", "accepted", "rejected", "deleted"] = "proposed"
    is_active: bool = True
    created_at: str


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
    active_edit_stack: EditStackOut | None = None
    variants: list[AssetVariantOut] = Field(default_factory=list)
    edit_proposals: list[EditProposalOut] = Field(default_factory=list)
    user_caption: str | None = None
    status: str = "active"
    ocr_full_text: str | None = None
    ocr_blocks: list[dict[str, Any]] = Field(default_factory=list)
    video_intelligence: VideoIntelligenceOut | None = None
    available_masks: list[AssetMaskOut] = Field(default_factory=list)
    burst_group: BurstGroupOut | None = None


class AssetUpdateRequest(BaseModel):
    rating: int | None = Field(default=None, ge=0, le=5)
    flag: FlagValue | None = None
    is_hidden: bool | None = None
    user_caption: str | None = Field(default=None, max_length=2000)


DeleteAssetMode = Literal["trash", "permanent"]


class DeleteAssetRequest(BaseModel):
    confirm: bool = False
    mode: DeleteAssetMode = "trash"
    include_paired_files: bool = True
    survivor_asset_ids: list[int] = Field(default_factory=list)
    verify_unchanged: bool = False


class DeleteAssetResponse(BaseModel):
    asset_id: int
    deleted_asset_ids: list[int] = Field(default_factory=list)
    mode: DeleteAssetMode = "trash"
    deleted_paths: list[str] = Field(default_factory=list)
    trash_paths: list[str] = Field(default_factory=list)
    already_missing: bool = False


class BatchDeletePreviewRequest(BaseModel):
    asset_ids: list[int] = Field(default_factory=list, max_length=10_000)
    rejected_only: bool = False
    library_id: int | None = None
    folder_path: str | None = None
    include_subfolders: bool = True
    year: int | None = None
    month: int | None = Field(default=None, ge=1, le=12)
    q: str | None = None
    include_paired_files: bool = True
    include_sidecars: bool = True


class BatchDeletePreviewResponse(BaseModel):
    asset_ids: list[int] = Field(default_factory=list)
    total_assets: int = 0
    raw_count: int = 0
    rejected_count: int = 0
    rejected_asset_ids: list[int] = Field(default_factory=list)
    companion_count: int = 0
    sidecar_count: int = 0
    total_bytes: int = 0
    sample_filenames: list[str] = Field(default_factory=list)


class BatchDeleteAssetsRequest(BatchDeletePreviewRequest):
    confirm: bool = False
    mode: DeleteAssetMode = "trash"


class BatchDeleteFailedItem(BaseModel):
    asset_id: int
    filename: str = ""
    error: str


class BatchDeleteAssetsResponse(BaseModel):
    deleted_count: int = 0
    deleted_asset_ids: list[int] = Field(default_factory=list)
    failed_count: int = 0
    failed: list[BatchDeleteFailedItem] = Field(default_factory=list)
    mode: DeleteAssetMode = "trash"
    freed_bytes: int = 0
    deleted_sidecars_count: int = 0
    already_missing_count: int = 0
    trash_paths: list[str] = Field(default_factory=list)


class LaneState(BaseModel):
    lane: LaneName
    lane_order: int = 0
    state: LaneStateValue
    concurrency_limit: int
    circuit_state: CircuitStateValue
    circuit_open_until: int | None = None
    consecutive_failures: int = 0
    queued: int = 0
    expired_queued: int = 0
    cloud_covered_queued: int = 0
    running: int = 0
    succeeded: int = 0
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


ThermalStateValue = Literal["normal", "warm", "throttled"]


class SystemHealthOut(BaseModel):
    on_ac_power: bool = True
    battery_pct: int | None = None
    disk_free_gib: float = 0.0
    ram_used_pct: float = 0.0
    warnings: list[str] = Field(default_factory=list)


class ThermalStatusOut(BaseModel):
    guard_enabled: bool = True
    state: ThermalStateValue = "normal"
    cpu_temp_c: float | None = None
    gpu_temp_c: float | None = None
    nvme_temp_c: float | None = None
    max_compute_temp_c: float | None = None
    max_cpu_gpu_c: int = 85
    resume_cpu_gpu_c: int = 77
    max_nvme_c: int = 58
    resume_nvme_c: int = 52
    vlm_cooldown_seconds: float = 3.0
    effective_vlm_cooldown_seconds: float = 3.0
    paused_lanes: list[str] = Field(default_factory=list)
    reason: str | None = None
    captured_at: str | None = None


class PipelineStatus(BaseModel):
    lanes: list[LaneState]
    counts: PipelineCounts
    llama_status: LlamaStatusOut
    offline_mode: bool
    system_health: SystemHealthOut | None = None
    thermal_status: ThermalStatusOut | None = None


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
    "bbox",
    "aesthetic_score",
    "exclude_blinks",
    "exclude_clutter",
]
SmartRuleOp = Literal["eq", "neq", "gt", "gte", "lt", "lte", "contains", "in"]


class SearchResultItem(AssetSummary):
    score: float = 0.0
    keyword_rank: int | None = None
    semantic_rank: int | None = None
    visual_rank: int | None = None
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
    selection_source: str | None = None
    gemini_rationale: str | None = None


AssetDetail.model_rebuild()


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


DuplicateGroupType = Literal["exact", "near", "mixed"]


class DuplicateGroupMemberOut(AssetSummary):
    face_count: int = 0
    is_recommended: bool = False
    recommended_reason: str | None = None


class DuplicateGroupOut(BaseModel):
    group_key: str
    group_type: DuplicateGroupType
    min_distance: float | None = None
    recommended_best_id: int
    members: list[DuplicateGroupMemberOut]
    pair_ids: list[int] = Field(default_factory=list)
    existing_synthesized_variants: list[AssetVariantOut] = Field(default_factory=list)


class DuplicateGroupListResponse(BaseModel):
    items: list[DuplicateGroupOut]
    total_count: int


class DuplicatePickBestRequest(BaseModel):
    asset_ids: list[int] = Field(min_length=2)
    best_asset_id: int
    hide_others: bool = True
    mark_pick: bool = True


class DuplicatePickBestResponse(BaseModel):
    best_asset_id: int
    hidden_asset_ids: list[int] = Field(default_factory=list)
    resolved_pair_count: int = 0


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
    entity_type: EntityType = "person"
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
    entity_type: EntityType = "person"
    face_count: int
    representative_face_id: int | None = None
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
    ignored_clusters: int = 0


class PeopleOverviewResponse(BaseModel):
    people: list[PersonSummaryOut]
    clusters: list[FaceClusterOut]
    ignored_cluster_count: int = 0
    latest_undo_batch_uuid: str | None = None
    stats: PeopleStatsOut


class IgnoredClustersResponse(BaseModel):
    clusters: list[FaceClusterOut]
    total_count: int = 0
    limit: int = 24
    offset: int = 0


class SuggestionPersonSummaryOut(BaseModel):
    person_id: int
    name: str
    entity_type: EntityType = "person"
    cover_face_id: int | None = None
    cover_crop_url: str | None = None
    suggestion_count: int = 0


class AllSuggestionsResponse(BaseModel):
    suggestions: list[FaceDetectionOut]
    people: list[SuggestionPersonSummaryOut] = Field(default_factory=list)
    total_count: int = 0
    global_total_count: int = 0
    limit: int = 60
    offset: int = 0


class PersonCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    entity_type: EntityType = "person"


class PersonUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    is_favorite: bool | None = None
    cover_face_id: int | None = None


class ClusterNameRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    person_id: int | None = None
    entity_type: EntityType = "person"
    sample_face_ids: list[int] | None = None


class ClusterIgnoreRequest(BaseModel):
    sample_face_ids: list[int] | None = None


class ClusterUnignoreRequest(BaseModel):
    sample_face_ids: list[int] | None = None


class FaceAssignRequest(BaseModel):
    person_id: int | None = None
    new_person_name: str | None = Field(default=None, min_length=1, max_length=120)
    entity_type: EntityType = "person"


class FaceRejectRequest(BaseModel):
    person_id: int | None = None


class PersonSuggestionsBatchRequest(BaseModel):
    face_ids: list[int] | None = None


class ConfirmAllSuggestionsRequest(BaseModel):
    entity_type: Literal["all", "person", "pet"] = "all"


class GlobalSuggestionsBatchRequest(BaseModel):
    face_ids: list[int] = Field(min_length=1)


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
# Milestone 4 DTOs: Dual-Track Edits, XMP Export & 5-Layer Cloud Guardrails
# ============================================================================

CloudProvider = Literal["gemini", "openai_compat", "anthropic"]
CloudOperationType = Literal[
    "cloud_burst_score",
    "cloud_edit_propose",
    "cloud_cleanup_nano",
    "cloud_book_curate",
    "cloud_synthesize_best",
    "cloud_ask",
    "cloud_vlm_tag",
]
CloudOutputResolution = Literal["1K", "2K", "4K"]
XmpExportMode = Literal["export_bundle", "sidecar_tree", "in_place"]
XmpNamingStyle = Literal["standard_stem", "darktable_ext"]
CloudLedgerStatus = Literal[
    "succeeded",
    "failed",
    "blocked_offline",
    "blocked_budget",
    "blocked_unapproved",
]


class EditStackSaveRequest(BaseModel):
    recipe: ParametricRecipe
    note: str | None = Field(default=None, max_length=500)


class EditStackRevertRequest(BaseModel):
    version: int | None = None


class EditProposalActionRequest(BaseModel):
    action: Literal["accept", "reject"]


class ActiveCloudJobOut(BaseModel):
    job_id: int
    job_type: str
    status: str
    provider: str
    model_id: str | None = None
    instruction_prompt: str | None = None
    created_at: str
    started_at: str | None = None


RenderDestination = Literal[
    "managed_variant",
    "alongside_original",
    "custom_folder",
    "replace_original",
]
RenderFormat = Literal["jpeg", "png", "webp"]


class RenderVersionRequest(BaseModel):
    destination: RenderDestination = "alongside_original"
    format: RenderFormat = "jpeg"
    quality: int = Field(default=95, ge=60, le=100)
    label: str | None = Field(default=None, max_length=200)
    export_dir: str | None = Field(default=None, max_length=1000)
    append_mirrormere_exif: bool = True
    confirm_replace_original: bool = False


class RenderVersionResponse(BaseModel):
    variant: AssetVariantOut
    saved_path: str
    filename: str
    destination: RenderDestination
    format: RenderFormat
    width: int
    height: int
    byte_size: int
    software_tag: str | None = None
    backup_path: str | None = None
    edit_proxy_rev: int = 0


class CommitEditsRequest(BaseModel):
    quality: int = Field(default=95, ge=60, le=100)
    append_mirrormere_exif: bool = True
    keep_backup: bool = True
    confirm: bool = False


class CommitEditsResponse(BaseModel):
    asset_id: int
    filename: str
    saved_path: str
    format: RenderFormat
    width: int
    height: int
    byte_size: int
    software_tag: str | None = None
    backup_path: str | None = None
    has_original_backup: bool = False
    edit_proxy_rev: int = 0
    active_stack: EditStackOut | None = None


class RestoreOriginalResponse(BaseModel):
    asset_id: int
    filename: str
    restored_path: str
    width: int | None = None
    height: int | None = None
    byte_size: int
    edit_proxy_rev: int = 0
    active_stack: EditStackOut | None = None


class BatchCommitEditsRequest(BaseModel):
    asset_ids: list[int] = Field(..., min_length=1, max_length=2000)
    quality: int = Field(default=95, ge=60, le=100)
    append_mirrormere_exif: bool = True
    keep_backup: bool = True
    confirm: bool = False


class BatchCommitSkippedItem(BaseModel):
    asset_id: int
    filename: str | None = None
    reason: str


class BatchCommitEditsResponse(BaseModel):
    committed_count: int
    skipped_count: int
    committed_asset_ids: list[int] = Field(default_factory=list)
    skipped: list[BatchCommitSkippedItem] = Field(default_factory=list)


class AssetEditsResponse(BaseModel):
    asset_id: int
    active_stack: EditStackOut | None = None
    stack_history: list[EditStackOut] = Field(default_factory=list)
    proposals: list[EditProposalOut] = Field(default_factory=list)
    variants: list[AssetVariantOut] = Field(default_factory=list)
    shadow_xmp_exists: bool = False
    active_cloud_jobs: list[ActiveCloudJobOut] = Field(default_factory=list)
    has_original_backup: bool = False
    original_backup_bytes: int | None = None
    original_backup_created_at: str | None = None


class XmpExportRequest(BaseModel):
    asset_ids: list[int] = Field(min_length=1)
    mode: XmpExportMode = "export_bundle"
    output_dir: str | None = None
    naming_style: XmpNamingStyle = "standard_stem"
    confirm_in_place: bool = False
    overwrite_foreign: bool = False


class XmpExportResult(BaseModel):
    exported_count: int
    output_dir: str
    files: list[str] = Field(default_factory=list)
    skipped_foreign: list[str] = Field(default_factory=list)


class LikenessReferenceOut(BaseModel):
    face_id: int
    person_id: int
    person_name: str
    crop_url: str
    captured_year: int | None = None
    eye_sharpness: float | None = None
    reason: str = ""


class CloudEstimateRequest(BaseModel):
    operation_type: CloudOperationType
    provider: CloudProvider | None = None
    asset_ids: list[int] = Field(default_factory=list)
    base_asset_id: int | None = None
    burst_group_id: int | None = None
    book_id: int | None = None
    pseudonymize_people: bool = True
    model_id: str | None = None
    proxy_tier: Literal["micro_320", "grid_640", "vlm_1024", "loupe_2560"] | None = None
    instruction: str | None = Field(default=None, max_length=1000)
    instruction_prompt: str | None = Field(default=None, max_length=1000)
    proposal_id: int | None = None
    output_resolution: CloudOutputResolution | None = None
    attach_likeness_refs: bool = True
    reference_face_ids: list[int] | None = None
    batch_limit: int | None = Field(default=None, ge=1, le=500_000)
    all_remaining: bool = False
    year_filter: int | None = None
    collection_id: int | None = None

    @model_validator(mode="after")
    def _sync_instruction_fields(self) -> CloudEstimateRequest:
        prompt = (self.instruction_prompt or "").strip() or None
        instr = (self.instruction or "").strip() or None
        effective = prompt if prompt is not None else instr
        self.instruction_prompt = effective
        self.instruction = effective
        return self


class CloudEstimateResponse(BaseModel):
    operation_type: CloudOperationType
    provider: CloudProvider = "gemini"
    provider_label: str = ""
    model_id: str
    asset_count: int
    asset_ids: list[int]
    untagged_total: int = 0
    proxy_tier: Literal["micro_320", "grid_640", "vlm_1024", "loupe_2560"]
    max_proxy_long_edge: int = Field(le=2560)
    estimated_payload_mb: float
    estimated_input_tokens: int
    estimated_output_tokens: int
    estimated_cost_usd: float
    monthly_spent_usd: float
    monthly_budget_usd: float
    remaining_budget_usd: float
    would_exceed_budget: bool
    offline_mode: bool
    api_key_configured: bool
    exif_stripped: bool = True
    pricing_note: str
    likeness_references: list[LikenessReferenceOut] = Field(default_factory=list)


class CloudApproveRequest(CloudEstimateRequest):
    max_budget_usd: float | None = Field(default=None, ge=0.0)
    user_confirmed: bool = True
    sync_execute: bool = False


class CloudApprovalOut(BaseModel):
    approval_id: int
    job_id: int
    provider: CloudProvider = "gemini"
    enqueued_count: int = 1
    status: str
    expires_at: str
    estimated_cost_usd: float
    model_id: str
    proxy_tier: Literal["micro_320", "grid_640", "vlm_1024", "loupe_2560"]
    max_proxy_long_edge: int
    variant_id: int | None = None
    variant_url: str | None = None
    variant_width: int | None = None
    variant_height: int | None = None


class CloudBurstScoreRankingItem(BaseModel):
    asset_id: int
    score: float | None = None
    notes: str | None = None


class CloudBurstScoreResultOut(BaseModel):
    best_asset_id: int
    rationale: str
    ranking: list[CloudBurstScoreRankingItem] = Field(default_factory=list)
    asset_ids: list[int] = Field(default_factory=list)
    model_id: str
    provider: str
    burst_group_id: int | None = None


class CloudApprovalResultResponse(BaseModel):
    approval_id: int
    operation_type: str
    status: Literal["pending", "running", "succeeded", "failed"]
    error: str | None = None
    result: CloudBurstScoreResultOut | dict[str, Any] | None = None


class OpenAICompatKeyRequest(BaseModel):
    api_key: str = Field(min_length=1, max_length=4096)


class AnthropicKeyRequest(BaseModel):
    api_key: str = Field(min_length=1, max_length=4096)


class CloudProviderTestRequest(BaseModel):
    provider: CloudProvider = "openai_compat"
    base_url: str | None = None


class CloudProviderModelsRequest(BaseModel):
    provider: CloudProvider | None = None
    base_url: str | None = None


class UntaggedCountResponse(BaseModel):
    untagged_count: int = 0


class CloudLedgerEntryOut(BaseModel):
    id: int
    approval_id: int | None = None
    asset_id: int | None = None
    job_id: int | None = None
    provider: str
    model_id: str
    operation_type: str
    proxy_width: int | None = None
    proxy_height: int | None = None
    proxy_bytes: int | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    image_tokens: int = 0
    estimated_cost_usd: float = 0.0
    latency_ms: int | None = None
    http_status: int | None = None
    status: CloudLedgerStatus
    error_message: str | None = None
    created_at: str


class CloudSpendSummaryResponse(BaseModel):
    month_utc: str
    monthly_spent_usd: float
    monthly_budget_usd: float
    total_calls: int
    blocked_calls: int
    entries: list[CloudLedgerEntryOut] = Field(default_factory=list)


# ============================================================================
# Milestone 5 DTOs: Photo Book Builder, Backups, Verification & Settings Portability
# ============================================================================

SpreadTemplate = Literal[
    "cover",
    "title",
    "chapter_opener",
    "1up_full_bleed",
    "2up_asymmetric",
    "4up_grid",
]


class PhotoBookSlotOut(BaseModel):
    id: int
    spread_id: int
    slot_index: int
    asset_id: int | None = None
    variant_id: int | None = None
    crop_json: dict[str, Any] | None = None
    caption: str | None = None
    micro_url: str | None = None
    grid_url: str | None = None
    variant_url: str | None = None
    source_width: int | None = None
    source_height: int | None = None
    effective_dpi: float | None = None
    dpi_warning: bool = False
    filename: str | None = None


class PhotoBookSpreadOut(BaseModel):
    id: int
    book_id: int
    spread_index: int
    template: SpreadTemplate
    chapter_title: str | None = None
    caption: str | None = None
    dominant_palette: list[str] = Field(default_factory=list)
    slots: list[PhotoBookSlotOut] = Field(default_factory=list)
    has_dpi_warning: bool = False


class PhotoBookSummaryOut(BaseModel):
    id: int
    title: str
    subtitle: str | None = None
    page_width_mm: float = 280.0
    page_height_mm: float = 216.0
    bleed_mm: float = 3.0
    min_print_dpi: int = 240
    source_collection_id: int | None = None
    narrative_arc_summary: str | None = None
    spread_count: int = 0
    slot_count: int = 0
    dpi_warning_count: int = 0
    cover_url: str | None = None
    created_at: str
    updated_at: str


class PhotoBookDetailOut(PhotoBookSummaryOut):
    spreads: list[PhotoBookSpreadOut] = Field(default_factory=list)


class PhotoBookListResponse(BaseModel):
    items: list[PhotoBookSummaryOut]


class PhotoBookCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    subtitle: str | None = Field(default=None, max_length=300)
    page_width_mm: float = Field(default=280.0, gt=50.0, le=1000.0)
    page_height_mm: float = Field(default=216.0, gt=50.0, le=1000.0)
    bleed_mm: float = Field(default=3.0, ge=0.0, le=25.0)
    min_print_dpi: int = Field(default=240, ge=72, le=600)
    source_collection_id: int | None = None
    asset_ids: list[int] | None = None
    narrative_arc_summary: str | None = None


class PhotoBookUpdateRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    subtitle: str | None = Field(default=None, max_length=300)
    page_width_mm: float | None = Field(default=None, gt=50.0, le=1000.0)
    page_height_mm: float | None = Field(default=None, gt=50.0, le=1000.0)
    bleed_mm: float | None = Field(default=None, ge=0.0, le=25.0)
    min_print_dpi: int | None = Field(default=None, ge=72, le=600)
    narrative_arc_summary: str | None = None


class SpreadCreateRequest(BaseModel):
    template: SpreadTemplate = "1up_full_bleed"
    chapter_title: str | None = Field(default=None, max_length=200)
    caption: str | None = Field(default=None, max_length=1000)
    insert_index: int | None = Field(default=None, ge=0)


class SpreadUpdateRequest(BaseModel):
    template: SpreadTemplate | None = None
    chapter_title: str | None = Field(default=None, max_length=200)
    caption: str | None = Field(default=None, max_length=1000)


class SpreadReorderRequest(BaseModel):
    spread_ids: list[int] = Field(min_length=1)


class SlotAssignRequest(BaseModel):
    slot_index: int = Field(ge=0, le=12)
    asset_id: int | None = None
    variant_id: int | None = None
    crop_json: dict[str, Any] | None = None
    caption: str | None = Field(default=None, max_length=1000)


BookVendorProfile = Literal[
    "standard",
    "blurb",
    "saal_digital",
    "whitewall",
    "artifact_uprising",
]


class BookExportRequest(BaseModel):
    format: Literal["pdf", "spread_jpegs"] = "pdf"
    output_path: str | None = None
    vendor_profile: BookVendorProfile = "standard"


class BookExportResult(BaseModel):
    book_id: int
    format: Literal["pdf", "spread_jpegs"]
    output_path: str
    download_filename: str
    page_count: int
    byte_size: int
    dpi_warning_count: int = 0
    vendor_profile: BookVendorProfile = "standard"
    preflight_notes: list[str] = Field(default_factory=list)


class BackupResultOut(BaseModel):
    backup_path: str
    filename: str
    compressed_bytes: int
    uncompressed_bytes: int
    created_at: str
    pruned_count: int = 0
    total_backups: int = 1


class VerifyHealthOut(BaseModel):
    ok: bool
    integrity_status: str
    schema_version: int
    db_bytes: int
    wal_bytes: int
    asset_count: int
    proxy_count: int
    orphan_proxy_count: int
    missing_variant_count: int
    dead_letter_count: int
    warnings: list[str] = Field(default_factory=list)


class DeadLetterJobOut(BaseModel):
    id: int
    lane: str
    job_type: str
    asset_id: int | None = None
    asset_filename: str | None = None
    asset_rel_path: str | None = None
    attempts: int
    error_code: str | None = None
    last_error: str | None = None
    updated_at: str


class DeadLetterListResponse(BaseModel):
    items: list[DeadLetterJobOut]


class SettingsExportPayload(BaseModel):
    version: int = 1
    exported_at: str
    settings: dict[str, str]
    excluded_secrets: list[str] = Field(default_factory=list)


class SettingsImportRequest(BaseModel):
    settings: dict[str, str] = Field(default_factory=dict)


class SettingsImportResponse(BaseModel):
    imported_count: int
    settings_version: int


# ============================================================================
# Sprint 2A DTOs: Visual Similarity, Offline Map, Trip Routes & Local CPU OCR
# ============================================================================


class SimilarAssetOut(AssetSummary):
    similarity: float


class SimilarAssetsResponse(BaseModel):
    source_asset_id: int
    items: list[SimilarAssetOut] = Field(default_factory=list)
    query_ms: float


class MapClusterOut(BaseModel):
    id: str
    lat: float
    lon: float
    count: int
    is_cluster: bool
    asset_id: int | None = None
    cover_micro_url: str | None = None
    bbox: list[float] = Field(default_factory=list)
    place_label: str | None = None


class MapClustersResponse(BaseModel):
    clusters: list[MapClusterOut] = Field(default_factory=list)
    total_in_viewport: int = 0
    total_geotagged: int = 0


class TripRoutePointOut(BaseModel):
    asset_id: int
    lat: float
    lon: float
    captured_at: str | None = None
    place_label: str | None = None
    micro_url: str


class TripRouteResponse(BaseModel):
    collection_id: int
    points: list[TripRoutePointOut] = Field(default_factory=list)


class AssetOcrResponse(BaseModel):
    asset_id: int
    full_text: str = ""
    blocks: list[dict[str, Any]] = Field(default_factory=list)
    model_version: str
    updated_at: str


# ============================================================================
# Sprint 2B DTOs: "Ask Mirrormere" Conversational Curation
# ============================================================================


class AskMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    history: list[AskMessage] = Field(default_factory=list)
    provider: Literal["local", "cloud"] = "local"
    approval_id: int | None = None


class AskProposedCollection(BaseModel):
    name: str
    smart_query: SmartQueryAst


class AskProposedBook(BaseModel):
    title: str
    subtitle: str | None = None
    asset_ids: list[int] = Field(default_factory=list)


class AskResponse(BaseModel):
    answer: str
    provider_used: str
    cited_assets: list[AssetSummary] = Field(default_factory=list)
    proposed_collection: AskProposedCollection | None = None
    proposed_book: AskProposedBook | None = None
    tool_calls_summary: list[str] = Field(default_factory=list)


# ============================================================================
# Sprint 2C DTOs: Darkroom Briefing, Personal Taste Profile & Static Galleries
# ============================================================================


class DarkroomBriefingResponse(BaseModel):
    recent_burst_keepers: list[AssetSummary] = Field(default_factory=list)
    archival_rescue_candidates: list[AssetSummary] = Field(default_factory=list)
    on_this_day_count: int = 0
    on_this_day_preview: list[AssetSummary] = Field(default_factory=list)
    pending_duplicate_groups: int = 0
    cleanup_candidate_count: int = 0
    unnamed_clusters: int = 0
    total_assets: int = 0


class AutoDevelopRequest(BaseModel):
    locked_sliders: list[str] = Field(default_factory=list)
    current_recipe: ParametricRecipe | None = None
    include_film_look: bool = False
    auto_optics: bool = False


class AutoDevelopResponse(BaseModel):
    asset_id: int
    recipe: ParametricRecipe
    reason: str = ""
    ranked_lut_ids: list[str] = Field(default_factory=list)
    metrics: dict[str, float] = Field(default_factory=dict)


CleanupCategory = Literal["quality", "clutter", "date_conflicts", "dismissed"]


class CleanupSummaryResponse(BaseModel):
    total_candidates: int = 0
    duplicate_groups: int = 0
    duplicate_redundant_assets: int = 0
    quality_count: int = 0
    clutter_count: int = 0
    date_conflict_count: int = 0
    dismissed_count: int = 0


class CleanupItemOut(BaseModel):
    asset: AssetSummary
    category: CleanupCategory
    reason: str


class CleanupItemsResponse(BaseModel):
    category: CleanupCategory
    items: list[CleanupItemOut] = Field(default_factory=list)
    total_count: int = 0


class CleanupKeepRequest(BaseModel):
    asset_ids: list[int] = Field(..., min_length=1, max_length=1000)


class CleanupReviewAgainRequest(BaseModel):
    asset_ids: list[int] | None = None


class CleanupMutationResponse(BaseModel):
    updated_count: int = 0
    dismissed_count: int = 0


class TasteProfileResponse(BaseModel):
    edit_count: int = 0
    ready: bool = False
    min_edits_recommended: int = 3
    median_recipe: ParametricRecipe | None = None
    style_summary: str = ""
    top_luts: list[dict[str, Any]] = Field(default_factory=list)


class TastePredictRequest(BaseModel):
    locked_sliders: list[str] = Field(default_factory=list)
    current_recipe: ParametricRecipe | None = None


class TastePredictResponse(BaseModel):
    asset_id: int
    recipe: ParametricRecipe
    confidence: float = Field(ge=0.0, le=1.0)
    reference_asset_ids: list[int] = Field(default_factory=list)
    explanation: str = ""


class StaticGalleryExportRequest(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    subtitle: str | None = Field(default=None, max_length=400)
    output_dir: str | None = None
    password: str | None = Field(default=None, max_length=200)
    max_long_edge: int = Field(default=1920, ge=320, le=4096)
    include_captions: bool = True
    include_dates: bool = True


class StaticGalleryExportResult(BaseModel):
    collection_id: int
    output_dir: str
    index_html_path: str
    asset_count: int
    encrypted: bool = False
    total_bytes: int = 0


# ============================================================================
# V5 Batch Develop, Auto-Horizon, RAW AI Denoise, Virtual Copies, Presets,
# SD Card Importer & Printable Calendar Models
# ============================================================================


class BatchEditRequest(BaseModel):
    asset_ids: list[int] = Field(..., min_length=1, max_length=2000)
    mode: Literal["relative", "absolute", "preset", "house_style"] = "relative"
    recipe: ParametricRecipe | None = None
    adjustments: dict[str, Any] = Field(default_factory=dict)
    preset_id: int | None = None
    preset_slug: str | None = None
    note: str | None = Field(default=None, max_length=500)


class BatchEditResponse(BaseModel):
    updated_count: int = 0
    asset_ids: list[int] = Field(default_factory=list)
    skipped_asset_ids: list[int] = Field(default_factory=list)
    preset_applied: str | None = None


class AutoHorizonRequest(BaseModel):
    asset_ids: list[int] = Field(..., min_length=1, max_length=500)
    apply: bool = False
    min_confidence: float = Field(default=0.35, ge=0.0, le=1.0)


class AutoHorizonItemOut(BaseModel):
    asset_id: int
    angle_deg: float = 0.0
    confidence: float = 0.0
    applied: bool = False


class AutoHorizonResponse(BaseModel):
    items: list[AutoHorizonItemOut] = Field(default_factory=list)
    applied_count: int = 0


DenoiseDevice = Literal["auto", "cuda", "cpu"]
DenoiseStatusState = Literal["none", "queued", "running", "cached", "failed"]


class AiDenoiseRequest(BaseModel):
    model_id: str | None = Field(default=None, max_length=120)
    amount: float = Field(default=50.0, ge=0.0, le=100.0)
    device: DenoiseDevice = "auto"
    apply_to_stack: bool = True
    sync_execute: bool = False


class BatchAiDenoiseRequest(BaseModel):
    asset_ids: list[int] = Field(..., min_length=1, max_length=500)
    model_id: str | None = Field(default=None, max_length=120)
    amount: float = Field(default=50.0, ge=0.0, le=100.0)
    device: DenoiseDevice = "auto"
    apply_to_stack: bool = True
    sync_execute: bool = False


class AiDenoiseStatus(BaseModel):
    asset_id: int
    status: DenoiseStatusState = "none"
    model_id: str | None = None
    amount: float = 0.0
    provider: str | None = None
    width: int | None = None
    height: int | None = None
    gain_scale: float | None = None
    elapsed_ms: int | None = None
    job_id: int | None = None
    created_at: str | None = None


class BatchAiDenoiseResponse(BaseModel):
    queued_count: int = 0
    cached_count: int = 0
    items: list[AiDenoiseStatus] = Field(default_factory=list)


class ExportLinearDngRequest(BaseModel):
    model_id: str | None = Field(default=None, max_length=120)
    amount: float = Field(default=100.0, ge=0.0, le=100.0)
    output_dir: str | None = Field(default=None, max_length=1000)
    run_denoise_if_missing: bool = True


class ExportLinearDngResponse(BaseModel):
    asset_id: int
    output_path: str
    filename: str
    width: int
    height: int
    byte_size: int
    model_id: str


class ReferenceMatchLutRequest(BaseModel):
    source_asset_id: int | None = None
    reference_asset_id: int
    name: str = Field(default="Matched Look", min_length=1, max_length=120)
    strength: float = Field(default=1.0, ge=0.0, le=1.0)
    apply_to_source: bool = False


class VirtualCopyCreateRequest(BaseModel):
    label: str = Field(..., min_length=1, max_length=120)
    recipe: ParametricRecipe | None = None
    activate: bool = False


class VirtualCopyOut(BaseModel):
    id: int
    asset_id: int
    label: str
    recipe: ParametricRecipe
    is_active: bool = False
    created_at: str
    updated_at: str


class EditPresetCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    category: str = Field(default="custom", max_length=60)
    recipe: ParametricRecipe
    is_house_style: bool = False


class EditPresetOut(BaseModel):
    id: int
    slug: str
    name: str
    category: str = "custom"
    recipe: ParametricRecipe
    is_house_style: bool = False
    created_at: str
    updated_at: str


class SdImportVolumeOut(BaseModel):
    name: str
    mount_path: str
    dcim_path: str | None = None
    total_bytes: int = 0
    free_bytes: int = 0
    used_bytes: int = 0
    has_dcim: bool = False
    camera_folders: list[str] = Field(default_factory=list)


class CalendarProjectOut(BaseModel):
    id: int
    title: str
    year: int
    start_month: int = Field(default=1, ge=1, le=12)
    format_preset: str = "wall_11x17"
    vendor_profile: str = "blurb"
    theme: str = "editorial_paper"
    week_start: Literal["sunday", "monday"] = "sunday"
    holidays_country: str = "US"
    custom_events: list[dict[str, Any]] = Field(default_factory=list)
    cover_asset_id: int | None = None
    months: list[dict[str, Any]] = Field(default_factory=list)
    created_at: str
    updated_at: str


# ============================================================================
# Local VLM structured output contract (photo_analysis_v1)
# ============================================================================

_VLM_SCENE_SUMMARY_MAX_LEN = 600
_VLM_OCR_TEXT_MAX_LEN = 2000
_VLM_VISUAL_CUES_MAX_LEN = 320
_VLM_LANDMARK_MAX_LEN = 200
_VLM_PLACE_MAX_LEN = 120

_VLM_VALID_SETTINGS: frozenset[str] = frozenset(
    {"indoor", "outdoor", "studio", "vehicle", "underwater", "other"}
)
_VLM_SETTING_ALIASES: dict[str, str] = {
    "indoors": "indoor",
    "interior": "indoor",
    "inside": "indoor",
    "outdoors": "outdoor",
    "exterior": "outdoor",
    "outside": "outdoor",
    "nature": "outdoor",
    "street": "outdoor",
    "landscape": "outdoor",
    "car": "vehicle",
    "train": "vehicle",
    "plane": "vehicle",
    "airplane": "vehicle",
    "boat": "vehicle",
    "bus": "vehicle",
    "cabin": "vehicle",
    "unknown": "other",
    "mixed": "other",
    "n/a": "other",
    "none": "other",
}

_VLM_VALID_LIGHTINGS: frozenset[str] = frozenset(
    {
        "golden_hour",
        "daylight",
        "harsh_sun",
        "overcast",
        "blue_hour",
        "night",
        "artificial",
        "backlit",
        "low_light",
    }
)
_VLM_LIGHTING_ALIASES: dict[str, str] = {
    "natural": "daylight",
    "natural_light": "daylight",
    "sunlight": "daylight",
    "sunny": "daylight",
    "bright": "daylight",
    "day": "daylight",
    "daytime": "daylight",
    "ambient": "daylight",
    "window_light": "daylight",
    "diffused": "daylight",
    "soft": "daylight",
    "soft_light": "daylight",
    "sunset": "golden_hour",
    "sunrise": "golden_hour",
    "warm": "golden_hour",
    "golden": "golden_hour",
    "harsh": "harsh_sun",
    "direct_sun": "harsh_sun",
    "direct_sunlight": "harsh_sun",
    "bright_sun": "harsh_sun",
    "midday": "harsh_sun",
    "noon": "harsh_sun",
    "cloudy": "overcast",
    "shade": "overcast",
    "shaded": "overcast",
    "flat": "overcast",
    "twilight": "blue_hour",
    "dusk": "blue_hour",
    "dawn": "blue_hour",
    "nighttime": "night",
    "dark": "night",
    "evening": "night",
    "indoor": "artificial",
    "fluorescent": "artificial",
    "incandescent": "artificial",
    "led": "artificial",
    "flash": "artificial",
    "studio": "artificial",
    "neon": "artificial",
    "warm_artificial": "artificial",
    "mixed": "artificial",
    "tungsten": "artificial",
    "lamp": "artificial",
    "backlight": "backlit",
    "silhouette": "backlit",
    "rim_light": "backlit",
    "contra_jour": "backlit",
    "dim": "low_light",
    "low": "low_light",
    "candlelight": "low_light",
    "moody": "low_light",
}

_VLM_VALID_SHARPNESS: frozenset[str] = frozenset(
    {"sharp", "slightly_soft", "motion_blur", "out_of_focus"}
)
_VLM_SHARPNESS_ALIASES: dict[str, str] = {
    "crisp": "sharp",
    "clear": "sharp",
    "focused": "sharp",
    "in_focus": "sharp",
    "high": "sharp",
    "very_sharp": "sharp",
    "soft": "slightly_soft",
    "moderate": "slightly_soft",
    "medium": "slightly_soft",
    "slightly_blurry": "slightly_soft",
    "fair": "slightly_soft",
    "blur": "motion_blur",
    "blurry": "motion_blur",
    "blurred": "motion_blur",
    "shaky": "motion_blur",
    "camera_shake": "motion_blur",
    "unfocused": "out_of_focus",
    "defocused": "out_of_focus",
    "soft_focus": "out_of_focus",
    "very_blurry": "out_of_focus",
}

_VLM_VALID_EXPOSURE: frozenset[str] = frozenset(
    {"balanced", "underexposed", "overexposed", "high_contrast"}
)
_VLM_EXPOSURE_ALIASES: dict[str, str] = {
    "well_exposed": "balanced",
    "good": "balanced",
    "normal": "balanced",
    "even": "balanced",
    "proper": "balanced",
    "natural": "balanced",
    "neutral": "balanced",
    "dark": "underexposed",
    "under": "underexposed",
    "low": "underexposed",
    "under_exposed": "underexposed",
    "bright": "overexposed",
    "over": "overexposed",
    "blown_out": "overexposed",
    "over_exposed": "overexposed",
    "washed_out": "overexposed",
    "contrasty": "high_contrast",
    "dramatic": "high_contrast",
    "mixed": "high_contrast",
}

_VLM_VALID_FRAMING: frozenset[str] = frozenset(
    {"strong", "adequate", "clipped_subject", "tilted_horizon", "cluttered"}
)
_VLM_FRAMING_ALIASES: dict[str, str] = {
    "good": "strong",
    "great": "strong",
    "excellent": "strong",
    "well_composed": "strong",
    "balanced": "strong",
    "centered": "strong",
    "clean": "strong",
    "okay": "adequate",
    "ok": "adequate",
    "acceptable": "adequate",
    "average": "adequate",
    "decent": "adequate",
    "moderate": "adequate",
    "fair": "adequate",
    "standard": "adequate",
    "clipped": "clipped_subject",
    "cropped": "clipped_subject",
    "cut_off": "clipped_subject",
    "tight": "clipped_subject",
    "tilted": "tilted_horizon",
    "crooked": "tilted_horizon",
    "slanted": "tilted_horizon",
    "uneven_horizon": "tilted_horizon",
    "busy": "cluttered",
    "messy": "cluttered",
    "crowded": "cluttered",
    "distracting": "cluttered",
    "poor": "cluttered",
}


def _truncate_clean(text: str, max_len: int) -> str:
    """Strip outer whitespace and truncate to max_len without trailing spaces."""
    s = text.strip()
    if len(s) <= max_len:
        return s
    return s[:max_len].rstrip()


def _normalize_vlm_enum(
    value: Any,
    valid: frozenset[str],
    aliases: dict[str, str],
    *,
    default: str | None = None,
) -> Any:
    if not isinstance(value, str):
        return default if default is not None else value
    norm = "_".join(value.strip().lower().replace("-", "_").split())
    if norm in valid:
        return norm
    mapped = aliases.get(norm)
    if mapped is not None:
        return mapped
    return default if default is not None else norm


def _clean_vlm_str_list(value: Any, max_items: int) -> Any:
    if value is None:
        return []
    if isinstance(value, str):
        items: list[Any] = [part for part in value.split(",")]
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        return value

    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, str):
            continue
        cleaned = item.strip()
        if not cleaned:
            continue
        key = cleaned.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(cleaned)
        if len(out) >= max_items:
            break
    return out


class VlmQuality(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sharpness: VlmSharpness
    exposure: VlmExposure
    framing: VlmFraming
    is_screenshot_or_doc: bool
    aesthetic_tier: int = Field(ge=1, le=5)

    @field_validator("sharpness", mode="before")
    @classmethod
    def _norm_sharpness(cls, v: Any) -> Any:
        return _normalize_vlm_enum(v, _VLM_VALID_SHARPNESS, _VLM_SHARPNESS_ALIASES)

    @field_validator("exposure", mode="before")
    @classmethod
    def _norm_exposure(cls, v: Any) -> Any:
        return _normalize_vlm_enum(v, _VLM_VALID_EXPOSURE, _VLM_EXPOSURE_ALIASES)

    @field_validator("framing", mode="before")
    @classmethod
    def _norm_framing(cls, v: Any) -> Any:
        return _normalize_vlm_enum(v, _VLM_VALID_FRAMING, _VLM_FRAMING_ALIASES)


class VlmInferredLocation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    landmark: str | None = Field(default=None, max_length=_VLM_LANDMARK_MAX_LEN)
    city: str | None = Field(default=None, max_length=_VLM_PLACE_MAX_LEN)
    region: str | None = Field(default=None, max_length=_VLM_PLACE_MAX_LEN)
    country: str | None = Field(default=None, max_length=_VLM_PLACE_MAX_LEN)
    confidence: float = Field(ge=0.0, le=1.0)
    visual_cues: str = Field(default="", max_length=_VLM_VISUAL_CUES_MAX_LEN)

    @field_validator("landmark", mode="before")
    @classmethod
    def _norm_landmark(cls, v: Any) -> Any:
        if v is None:
            return None
        if isinstance(v, str):
            cleaned = _truncate_clean(v, _VLM_LANDMARK_MAX_LEN)
            return cleaned or None
        return v

    @field_validator("city", "region", "country", mode="before")
    @classmethod
    def _norm_place(cls, v: Any) -> Any:
        if v is None:
            return None
        if isinstance(v, str):
            cleaned = _truncate_clean(v, _VLM_PLACE_MAX_LEN)
            return cleaned or None
        return v

    @field_validator("confidence", mode="before")
    @classmethod
    def _clamp_confidence(cls, v: Any) -> Any:
        if isinstance(v, bool):
            return v
        if isinstance(v, (int, float)):
            f = float(v)
        elif isinstance(v, str):
            try:
                f = float(v.strip())
            except ValueError:
                return v
        else:
            return v
        if math.isnan(f) or math.isinf(f):
            return 0.0
        return max(0.0, min(1.0, f))

    @field_validator("visual_cues", mode="before")
    @classmethod
    def _norm_visual_cues(cls, v: Any) -> Any:
        if v is None:
            return ""
        if isinstance(v, str):
            return _truncate_clean(v, _VLM_VISUAL_CUES_MAX_LEN)
        return v


class VlmPhotoAnalysis(BaseModel):
    """Strict 1:1 Pydantic v2 model for llama-server photo_analysis_v1 JSON schema."""

    model_config = ConfigDict(extra="forbid")

    scene_summary: str = Field(max_length=_VLM_SCENE_SUMMARY_MAX_LEN)
    tags: list[str] = Field(min_length=1, max_length=15)
    subjects: list[str] = Field(default_factory=list, max_length=10)
    setting: VlmSetting
    lighting: VlmLighting
    mood: list[str] = Field(default_factory=list, max_length=4)
    dominant_colors: list[str] = Field(default_factory=list, max_length=4)
    quality: VlmQuality
    ocr_text: str | None = Field(default=None, max_length=_VLM_OCR_TEXT_MAX_LEN)
    inferred_location: VlmInferredLocation | None = None

    @field_validator("scene_summary", mode="before")
    @classmethod
    def _norm_scene_summary(cls, v: Any) -> Any:
        if isinstance(v, str):
            return _truncate_clean(v, _VLM_SCENE_SUMMARY_MAX_LEN)
        return v

    @field_validator("tags", mode="before")
    @classmethod
    def _norm_tags(cls, v: Any) -> Any:
        return _clean_vlm_str_list(v, 15)

    @field_validator("subjects", mode="before")
    @classmethod
    def _norm_subjects(cls, v: Any) -> Any:
        return _clean_vlm_str_list(v, 10)

    @field_validator("mood", mode="before")
    @classmethod
    def _norm_mood(cls, v: Any) -> Any:
        return _clean_vlm_str_list(v, 4)

    @field_validator("dominant_colors", mode="before")
    @classmethod
    def _norm_dominant_colors(cls, v: Any) -> Any:
        return _clean_vlm_str_list(v, 4)

    @field_validator("setting", mode="before")
    @classmethod
    def _norm_setting(cls, v: Any) -> Any:
        return _normalize_vlm_enum(v, _VLM_VALID_SETTINGS, _VLM_SETTING_ALIASES)

    @field_validator("lighting", mode="before")
    @classmethod
    def _norm_lighting(cls, v: Any) -> Any:
        return _normalize_vlm_enum(v, _VLM_VALID_LIGHTINGS, _VLM_LIGHTING_ALIASES)

    @field_validator("ocr_text", mode="before")
    @classmethod
    def _norm_ocr_text(cls, v: Any) -> Any:
        if v is None:
            return None
        if isinstance(v, list):
            parts = [str(item).strip() for item in v if item is not None and str(item).strip()]
            v = "\n".join(parts)
        if isinstance(v, str):
            cleaned = _truncate_clean(v, _VLM_OCR_TEXT_MAX_LEN)
            return cleaned or None
        return v

    @field_validator("inferred_location", mode="before")
    @classmethod
    def _norm_inferred_location(cls, v: Any) -> Any:
        if v is None:
            return None
        if isinstance(v, str):
            return None if not v.strip() else v
        if isinstance(v, dict):
            if not v:
                return None
            place_keys = ("landmark", "city", "region", "country")
            has_place = any(
                isinstance(v.get(k), str) and bool(v[k].strip()) for k in place_keys
            )
            cues = v.get("visual_cues")
            has_cues = isinstance(cues, str) and bool(cues.strip())
            if not has_place and not has_cues:
                return None
            if not has_place:
                raw_conf = v.get("confidence")
                try:
                    conf_val = 0.0 if raw_conf is None else float(raw_conf)
                except (TypeError, ValueError):
                    conf_val = 0.0
                if conf_val <= 0.0:
                    return None
        return v

    @classmethod
    def from_vlm_payload(cls, raw: dict[str, Any] | str | bytes | bytearray) -> VlmPhotoAnalysis:
        """Parse and harden a raw cloud/local VLM JSON payload without discarding valid results.

        Strips unexpected extra keys (while keeping strict extra='forbid' on direct model_validate),
        normalizes case/aliases/lengths/clamping, and applies safe fallbacks for minor LLM quirks.
        """
        parsed = json.loads(raw) if isinstance(raw, (str, bytes, bytearray)) else raw
        if not isinstance(parsed, dict):
            raise ValueError("VLM analysis payload must be a JSON object")

        allowed_top = set(cls.model_fields.keys())
        data: dict[str, Any] = {k: v for k, v in parsed.items() if k in allowed_top}

        if data.get("scene_summary") is None:
            data["scene_summary"] = ""

        cleaned_tags = _clean_vlm_str_list(data.get("tags"), 15)
        if not isinstance(cleaned_tags, list) or not cleaned_tags:
            data["tags"] = ["photo"]
        else:
            data["tags"] = cleaned_tags

        if "setting" in data:
            data["setting"] = _normalize_vlm_enum(
                data["setting"], _VLM_VALID_SETTINGS, _VLM_SETTING_ALIASES, default="other"
            )
        if "lighting" in data:
            data["lighting"] = _normalize_vlm_enum(
                data["lighting"], _VLM_VALID_LIGHTINGS, _VLM_LIGHTING_ALIASES, default="daylight"
            )

        raw_quality = data.get("quality")
        if isinstance(raw_quality, dict):
            allowed_q = set(VlmQuality.model_fields.keys())
            q: dict[str, Any] = {k: v for k, v in raw_quality.items() if k in allowed_q}
            q["sharpness"] = _normalize_vlm_enum(
                q.get("sharpness"),
                _VLM_VALID_SHARPNESS,
                _VLM_SHARPNESS_ALIASES,
                default="sharp",
            )
            q["exposure"] = _normalize_vlm_enum(
                q.get("exposure"),
                _VLM_VALID_EXPOSURE,
                _VLM_EXPOSURE_ALIASES,
                default="balanced",
            )
            q["framing"] = _normalize_vlm_enum(
                q.get("framing"),
                _VLM_VALID_FRAMING,
                _VLM_FRAMING_ALIASES,
                default="adequate",
            )
            if q.get("is_screenshot_or_doc") is None:
                q["is_screenshot_or_doc"] = False
            tier = q.get("aesthetic_tier")
            if isinstance(tier, bool) or tier is None:
                q["aesthetic_tier"] = 3
            elif isinstance(tier, (int, float)):
                q["aesthetic_tier"] = max(1, min(5, round(float(tier))))
            elif isinstance(tier, str):
                try:
                    q["aesthetic_tier"] = max(1, min(5, round(float(tier.strip()))))
                except ValueError:
                    q["aesthetic_tier"] = 3
            data["quality"] = q

        raw_loc = data.get("inferred_location")
        if isinstance(raw_loc, dict):
            allowed_loc = set(VlmInferredLocation.model_fields.keys())
            loc: dict[str, Any] = {k: v for k, v in raw_loc.items() if k in allowed_loc}
            if loc and loc.get("confidence") is None:
                loc["confidence"] = 0.0
            data["inferred_location"] = loc

        return cls.model_validate(data)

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
                        "scene_summary": {
                            "type": "string",
                            "maxLength": _VLM_SCENE_SUMMARY_MAX_LEN,
                        },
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
                        "ocr_text": {
                            "type": ["string", "null"],
                            "maxLength": _VLM_OCR_TEXT_MAX_LEN,
                        },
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
                                "visual_cues": {
                                    "type": "string",
                                    "maxLength": _VLM_VISUAL_CUES_MAX_LEN,
                                },
                            },
                        },
                    },
                },
            },
        }
