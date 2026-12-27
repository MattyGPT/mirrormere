package app.mirrormere.android.data.model

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

@Serializable
data class MobileCapabilities(
    val app: String = "Mirrormere",
    val version: String = "0.1.0",
    @SerialName("read_only") val readOnly: Boolean = false,
    @SerialName("upload_supported") val uploadSupported: Boolean = false,
    @SerialName("max_upload_bytes") val maxUploadBytes: Long = 524288000L,
    @SerialName("target_library_id") val targetLibraryId: Int? = null,
    @SerialName("target_library_name") val targetLibraryName: String? = null,
)

@Serializable
data class AuthStatusDto(
    @SerialName("is_remote") val isRemote: Boolean = true,
    @SerialName("read_only") val readOnly: Boolean = false,
    @SerialName("setup_required") val setupRequired: Boolean = false,
    val authenticated: Boolean = false,
    @SerialName("csrf_token") val csrfToken: String = "",
)

@Serializable
data class LoginRequest(val username: String, val password: String)

@Serializable
data class LoginResponse(
    val authenticated: Boolean = false,
    @SerialName("mfa_required") val mfaRequired: Boolean = false,
)

@Serializable
data class MfaVerifyRequest(val code: String)

@Serializable
data class CreateTokenRequest(val name: String, val scopes: String = "full")

@Serializable
data class CreatedTokenResponse(
    val id: Int,
    val name: String,
    @SerialName("token_prefix") val tokenPrefix: String,
    val token: String,
    val scopes: String = "full",
)

@Serializable
data class AssetSummary(
    val id: Long,
    @SerialName("library_id") val libraryId: Int = 1,
    @SerialName("rel_path") val relPath: String = "",
    val filename: String = "",
    @SerialName("media_type") val mediaType: String = "photo",
    val width: Int? = null,
    val height: Int? = null,
    @SerialName("aspect_ratio") val aspectRatio: Float? = null,
    @SerialName("captured_at") val capturedAt: String? = null,
    val rating: Int = 0,
    val flag: String = "none",
    @SerialName("has_live_photo") val hasLivePhoto: Boolean = false,
    @SerialName("has_raw_pair") val hasRawPair: Boolean = false,
    @SerialName("location_short") val locationShort: String? = null,
    @SerialName("scene_summary") val sceneSummary: String? = null,
    @SerialName("micro_url") val microUrl: String? = null,
    @SerialName("grid_url") val gridUrl: String? = null,
    @SerialName("duration_sec") val durationSec: Double? = null,
    @SerialName("burst_count") val burstCount: Int? = null,
)

@Serializable
data class AssetListResponse(
    val items: List<AssetSummary> = emptyList(),
    @SerialName("next_cursor") val nextCursor: String? = null,
    @SerialName("total_count") val totalCount: Int = 0,
)

@Serializable
data class SearchResponse(
    val items: List<AssetSummary> = emptyList(),
    @SerialName("next_cursor") val nextCursor: String? = null,
    @SerialName("total_count") val totalCount: Int = 0,
    val mode: String = "hybrid",
    @SerialName("query_ms") val queryMs: Double = 0.0,
)

@Serializable
data class AssetMetadata(
    @SerialName("camera_make") val cameraMake: String? = null,
    @SerialName("camera_model") val cameraModel: String? = null,
    @SerialName("lens_model") val lensModel: String? = null,
    @SerialName("focal_length_mm") val focalLengthMm: Double? = null,
    val aperture: Double? = null,
    @SerialName("shutter_speed") val shutterSpeed: String? = null,
    val iso: Int? = null,
    @SerialName("gps_lat") val gpsLat: Double? = null,
    @SerialName("gps_lon") val gpsLon: Double? = null,
)

@Serializable
data class AssetLocation(
    val country: String? = null,
    val region: String? = null,
    val city: String? = null,
    val locality: String? = null,
    val source: String? = null,
)

@Serializable
data class AssetVlm(
    @SerialName("scene_summary") val sceneSummary: String? = null,
    val tags: List<String> = emptyList(),
    val mood: List<String> = emptyList(),
    val setting: String? = null,
    val lighting: String? = null,
)

@Serializable
data class AssetFace(
    val id: Long,
    @SerialName("person_id") val personId: Long? = null,
    @SerialName("person_name") val personName: String? = null,
)

@Serializable
data class AssetDetail(
    val id: Long,
    @SerialName("library_id") val libraryId: Int = 1,
    @SerialName("rel_path") val relPath: String = "",
    val filename: String = "",
    @SerialName("media_type") val mediaType: String = "photo",
    val width: Int? = null,
    val height: Int? = null,
    @SerialName("captured_at") val capturedAt: String? = null,
    val rating: Int = 0,
    val flag: String = "none",
    @SerialName("location_short") val locationShort: String? = null,
    @SerialName("micro_url") val microUrl: String? = null,
    @SerialName("grid_url") val gridUrl: String? = null,
    @SerialName("loupe_url") val loupeUrl: String? = null,
    @SerialName("original_url") val originalUrl: String? = null,
    @SerialName("byte_size") val byteSize: Long? = null,
    val metadata: AssetMetadata? = null,
    val location: AssetLocation? = null,
    val vlm: AssetVlm? = null,
    @SerialName("user_caption") val userCaption: String? = null,
    val faces: List<AssetFace> = emptyList(),
)

@Serializable
data class AssetPatchRequest(
    val rating: Int? = null,
    val flag: String? = null,
    @SerialName("user_caption") val userCaption: String? = null,
)

@Serializable
data class DeleteAssetRequest(val permanent: Boolean = false)

@Serializable
data class PersonSummary(
    val id: Long,
    val name: String,
    @SerialName("face_count") val faceCount: Int = 0,
    @SerialName("asset_count") val assetCount: Int = 0,
    @SerialName("cover_crop_url") val coverCropUrl: String? = null,
    @SerialName("is_favorite") val isFavorite: Boolean = false,
    @SerialName("entity_type") val entityType: String = "person",
)

@Serializable
data class PeopleOverviewResponse(
    val people: List<PersonSummary> = emptyList(),
)

@Serializable
data class GeoSearchResult(
    val name: String,
    @SerialName("display_name") val displayName: String,
    val lat: Double,
    val lon: Double,
    val source: String = "nominatim",
)

@Serializable
data class GeoSearchResponse(
    val results: List<GeoSearchResult> = emptyList(),
)

@Serializable
data class GeoRecommendation(
    val lat: Double,
    val lon: Double,
    @SerialName("place_name") val placeName: String,
    @SerialName("display_path") val displayPath: String,
    val confidence: Double = 0.0,
    val signals: List<String> = emptyList(),
    val reason: String = "",
)

@Serializable
data class GeoRecommendationsRequest(
    @SerialName("asset_ids") val assetIds: List<Long>,
)

@Serializable
data class GeoRecommendationsResponse(
    val recommendations: List<GeoRecommendation> = emptyList(),
)

@Serializable
data class GeoTagRequest(
    @SerialName("asset_ids") val assetIds: List<Long>,
    val lat: Double,
    val lon: Double,
    @SerialName("place_name") val placeName: String? = null,
    @SerialName("write_exif") val writeExif: Boolean = true,
    val background: Boolean = true,
)

@Serializable
data class GeoTagResponse(
    @SerialName("tagged_count") val taggedCount: Int = 0,
    @SerialName("exif_queued_count") val exifQueuedCount: Int = 0,
    @SerialName("display_path") val displayPath: String = "",
)

@Serializable
data class GeoIgnoreRequest(
    @SerialName("asset_ids") val assetIds: List<Long>,
)

@Serializable
data class UntaggedPreview(
    val id: Long,
    val filename: String = "",
    @SerialName("micro_url") val microUrl: String? = null,
    @SerialName("grid_url") val gridUrl: String? = null,
)

@Serializable
data class UntaggedGroup(
    @SerialName("group_key") val groupKey: String,
    @SerialName("capture_day") val captureDay: String,
    @SerialName("folder_name") val folderName: String = "",
    @SerialName("camera_model") val cameraModel: String = "",
    @SerialName("photo_count") val photoCount: Int = 0,
    @SerialName("asset_ids") val assetIds: List<Long> = emptyList(),
    val previews: List<UntaggedPreview> = emptyList(),
    @SerialName("top_recommendation") val topRecommendation: GeoRecommendation? = null,
)

@Serializable
data class UntaggedGroupsResponse(
    @SerialName("total_untagged_assets") val totalUntaggedAssets: Int = 0,
    @SerialName("ignored_count") val ignoredCount: Int = 0,
    val groups: List<UntaggedGroup> = emptyList(),
)

@Serializable
data class InboxItem(
    val asset: AssetSummary,
    @SerialName("library_id") val libraryId: Int = 1,
    @SerialName("rel_path") val relPath: String = "",
    @SerialName("location_label") val locationLabel: String? = null,
)

@Serializable
data class InboxEventGroup(
    @SerialName("group_id") val groupId: String,
    val title: String,
    @SerialName("date_label") val dateLabel: String = "",
    @SerialName("item_count") val itemCount: Int = 0,
    val items: List<InboxItem> = emptyList(),
)

@Serializable
data class InboxOverviewResponse(
    @SerialName("total_items") val totalItems: Int = 0,
    val groups: List<InboxEventGroup> = emptyList(),
)

@Serializable
data class ShareLinkCreateRequest(
    val title: String,
    @SerialName("asset_ids") val assetIds: List<Long>,
    @SerialName("strip_metadata") val stripMetadata: Boolean = true,
    @SerialName("bake_edits") val bakeEdits: Boolean = true,
    @SerialName("size_preset") val sizePreset: String = "2k",
    @SerialName("allow_download") val allowDownload: Boolean = true,
)

@Serializable
data class ShareLinkOut(
    val id: Long,
    val token: String,
    val title: String,
    @SerialName("share_url") val shareUrl: String,
    @SerialName("asset_count") val assetCount: Int = 1,
)

@Serializable
data class CheckHashesRequest(val sha256s: List<String>)

@Serializable
data class CheckHashesResponse(
    val existing: List<String> = emptyList(),
    val missing: List<String> = emptyList(),
)

@Serializable
data class MobileUploadResponse(
    val status: String = "uploaded",
    val filename: String = "",
    @SerialName("rel_path") val relPath: String = "",
    @SerialName("byte_size") val byteSize: Long = 0,
    val sha256: String = "",
)
