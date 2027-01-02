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
    @SerialName("max_chunked_upload_bytes") val maxChunkedUploadBytes: Long = 17179869184L,
    @SerialName("chunk_size") val chunkSize: Int = 8388608,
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
data class DeviceTokenSummary(
    val id: Int,
    val name: String = "",
    @SerialName("token_prefix") val tokenPrefix: String = "",
    val scopes: String = "full",
    val revoked: Boolean = false,
)

@Serializable
data class DeviceTokenListResponse(
    val items: List<DeviceTokenSummary> = emptyList(),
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
    @SerialName("edit_proxy_rev") val editProxyRev: Int = 0,
    @SerialName("video_proxy_url") val videoProxyUrl: String? = null,
    @SerialName("has_motion_photo") val hasMotionPhoto: Boolean = false,
    @SerialName("motion_video_url") val motionVideoUrl: String? = null,
)

@Serializable
data class AssetListResponse(
    val items: List<AssetSummary> = emptyList(),
    @SerialName("next_cursor") val nextCursor: String? = null,
    @SerialName("total_count") val totalCount: Int = 0,
)

@Serializable
data class TimelineBucket(
    val year: Int,
    val month: Int,
    val count: Int = 0,
)

@Serializable
data class TimelineBucketsResponse(
    val buckets: List<TimelineBucket> = emptyList(),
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
    @SerialName("has_live_photo") val hasLivePhoto: Boolean = false,
    @SerialName("has_raw_pair") val hasRawPair: Boolean = false,
    @SerialName("micro_url") val microUrl: String? = null,
    @SerialName("grid_url") val gridUrl: String? = null,
    @SerialName("loupe_url") val loupeUrl: String? = null,
    @SerialName("original_url") val originalUrl: String? = null,
    @SerialName("live_video_url") val liveVideoUrl: String? = null,
    @SerialName("edit_proxy_rev") val editProxyRev: Int = 0,
    @SerialName("video_proxy_url") val videoProxyUrl: String? = null,
    @SerialName("has_motion_photo") val hasMotionPhoto: Boolean = false,
    @SerialName("motion_video_url") val motionVideoUrl: String? = null,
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
data class BatchAssetPatchRequest(
    @SerialName("asset_ids") val assetIds: List<Long>,
    val rating: Int? = null,
    val flag: String? = null,
)

@Serializable
data class BatchAssetPatchResponse(
    @SerialName("updated_ids") val updatedIds: List<Long> = emptyList(),
    @SerialName("updated_count") val updatedCount: Int = 0,
    val rating: Int? = null,
    val flag: String? = null,
)

@Serializable
data class AssetIdsResponse(
    @SerialName("asset_ids") val assetIds: List<Long> = emptyList(),
    @SerialName("total_count") val totalCount: Int = 0,
    val truncated: Boolean = false,
)

@Serializable
data class DeleteAssetRequest(
    val confirm: Boolean = true,
    val mode: String = "trash",
)

// --- People ---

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

// --- Map, GPS & Capture Date ---

@Serializable
data class MapClusterOut(
    val id: String,
    val lat: Double,
    val lon: Double,
    val count: Int = 1,
    @SerialName("is_cluster") val isCluster: Boolean = false,
    @SerialName("asset_id") val assetId: Long? = null,
    @SerialName("cover_micro_url") val coverMicroUrl: String? = null,
    val bbox: List<Double> = emptyList(),
    @SerialName("place_label") val placeLabel: String? = null,
)

@Serializable
data class MapClustersResponse(
    val clusters: List<MapClusterOut> = emptyList(),
    @SerialName("total_in_viewport") val totalInViewport: Int = 0,
    @SerialName("total_geotagged") val totalGeotagged: Int = 0,
)

@Serializable
data class GeoSearchResult(
    @SerialName("short_name") val shortName: String = "",
    @SerialName("display_name") val displayName: String = "",
    val subtitle: String = "",
    val lat: Double,
    val lon: Double,
    val source: String = "geonames",
) {
    val name: String get() = shortName.ifBlank { displayName }
}

@Serializable
data class GeoSearchResponse(
    val query: String = "",
    @SerialName("online_used") val onlineUsed: Boolean = false,
    val items: List<GeoSearchResult> = emptyList(),
)

@Serializable
data class SavedPlaceOut(
    val id: String = "",
    val name: String = "",
    val address: String? = null,
    val lat: Double,
    val lon: Double,
    @SerialName("is_home") val isHome: Boolean = false,
    @SerialName("display_path") val displayPath: String = "",
)

@Serializable
data class SavedPlacesListResponse(
    val items: List<SavedPlaceOut> = emptyList(),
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
data class DateSuggestion(
    @SerialName("captured_at") val capturedAt: String,
    val label: String = "",
    val source: String = "",
    val count: Int = 0,
)

@Serializable
data class DateSuggestionsRequest(
    @SerialName("asset_ids") val assetIds: List<Long>,
)

@Serializable
data class DateSuggestionsResponse(
    val suggestions: List<DateSuggestion> = emptyList(),
    @SerialName("folder_year") val folderYear: Int? = null,
)

@Serializable
data class UpdateCaptureDateRequest(
    @SerialName("asset_ids") val assetIds: List<Long>,
    @SerialName("captured_at") val capturedAt: String? = null,
    val mode: String = "set",
    @SerialName("shift_amount") val shiftAmount: Int = 0,
    @SerialName("shift_unit") val shiftUnit: String = "hours",
    @SerialName("preserve_time") val preserveTime: Boolean = false,
    @SerialName("write_exif") val writeExif: Boolean = true,
    @SerialName("sync_file_mtime") val syncFileMtime: Boolean = true,
    val background: Boolean = true,
)

@Serializable
data class UpdateCaptureDateResponse(
    @SerialName("updated_count") val updatedCount: Int = 0,
    @SerialName("exif_queued_count") val exifQueuedCount: Int = 0,
    @SerialName("captured_at") val capturedAt: String = "",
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
    @SerialName("has_more") val hasMore: Boolean = false,
    @SerialName("next_offset") val nextOffset: Int? = null,
)

// --- Folders, Collections, Trips & On This Day ---

@Serializable
data class FolderNode(
    val path: String = "",
    val name: String = "",
    @SerialName("direct_count") val directCount: Int = 0,
    @SerialName("total_count") val totalCount: Int = 0,
    @SerialName("cover_asset_id") val coverAssetId: Long? = null,
    val children: List<FolderNode> = emptyList(),
)

@Serializable
data class LibraryFolderRoot(
    @SerialName("library_id") val libraryId: Int,
    @SerialName("library_name") val libraryName: String = "",
    @SerialName("direct_count") val directCount: Int = 0,
    @SerialName("total_count") val totalCount: Int = 0,
    @SerialName("cover_asset_id") val coverAssetId: Long? = null,
    val children: List<FolderNode> = emptyList(),
)

@Serializable
data class FolderTreeResponse(
    val libraries: List<LibraryFolderRoot> = emptyList(),
)

@Serializable
data class FolderAssetsResponse(
    val items: List<AssetSummary> = emptyList(),
    val total: Int = 0,
    @SerialName("has_more") val hasMore: Boolean = false,
    @SerialName("next_offset") val nextOffset: Int? = null,
)

@Serializable
data class FolderSearchHit(
    @SerialName("library_id") val libraryId: Int,
    @SerialName("library_name") val libraryName: String = "",
    @SerialName("folder_path") val folderPath: String = "",
    @SerialName("leaf_name") val leafName: String = "",
    @SerialName("asset_count") val assetCount: Int = 0,
    @SerialName("direct_count") val directCount: Int = 0,
    @SerialName("cover_asset_id") val coverAssetId: Long? = null,
    @SerialName("cover_url") val coverUrl: String? = null,
    val score: Double = 0.0,
    @SerialName("match_reason") val matchReason: String = "tokens",
)

@Serializable
data class FolderSearchResponse(
    val query: String = "",
    val items: List<FolderSearchHit> = emptyList(),
    val total: Int = 0,
    @SerialName("used_semantic") val usedSemantic: Boolean = false,
)

@Serializable
data class MoveAssetsRequest(
    @SerialName("asset_ids") val assetIds: List<Long>,
    @SerialName("target_library_id") val targetLibraryId: Int,
    @SerialName("target_folder_path") val targetFolderPath: String = "",
    @SerialName("create_folder") val createFolder: Boolean = true,
    @SerialName("move_companions") val moveCompanions: Boolean = true,
)

@Serializable
data class MoveAssetError(
    @SerialName("asset_id") val assetId: Long,
    val error: String = "",
)

@Serializable
data class MoveAssetsResponse(
    @SerialName("moved_count") val movedCount: Int = 0,
    @SerialName("skipped_count") val skippedCount: Int = 0,
    @SerialName("failed_count") val failedCount: Int = 0,
    @SerialName("target_library_id") val targetLibraryId: Int = 0,
    @SerialName("target_folder_path") val targetFolderPath: String = "",
    val errors: List<MoveAssetError> = emptyList(),
)

@Serializable
data class CollectionOut(
    val id: Long,
    val name: String,
    val description: String? = null,
    val kind: String = "manual",
    @SerialName("asset_count") val assetCount: Int = 0,
    @SerialName("cover_urls") val coverUrls: List<String> = emptyList(),
    @SerialName("trip_start_utc") val tripStartUtc: String? = null,
    @SerialName("trip_end_utc") val tripEndUtc: String? = null,
    @SerialName("trip_location_label") val tripLocationLabel: String? = null,
)

@Serializable
data class CollectionListResponse(
    val items: List<CollectionOut> = emptyList(),
)

@Serializable
data class AddCollectionItemsRequest(
    @SerialName("asset_ids") val assetIds: List<Long>,
)

@Serializable
data class OnThisDayYearGroup(
    val year: Int,
    @SerialName("years_ago") val yearsAgo: Int = 0,
    @SerialName("memory_key") val memoryKey: String = "",
    val assets: List<AssetSummary> = emptyList(),
    @SerialName("total_count") val totalCount: Int = 0,
)

@Serializable
data class OnThisDayResponse(
    val month: Int = 1,
    val day: Int = 1,
    val groups: List<OnThisDayYearGroup> = emptyList(),
)

// --- Inbox & Smart Folder Filing ---

@Serializable
data class InboxLibraryOut(
    val id: Int,
    val name: String = "",
    @SerialName("root_path") val rootPath: String = "",
    val role: String = "main",
    @SerialName("asset_count") val assetCount: Int = 0,
    @SerialName("indexed_count") val indexedCount: Int = 0,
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
    @SerialName("location_label") val locationLabel: String? = null,
    @SerialName("item_count") val itemCount: Int = 0,
    val items: List<InboxItem> = emptyList(),
)

@Serializable
data class InboxOverviewResponse(
    @SerialName("inbox_libraries") val inboxLibraries: List<InboxLibraryOut> = emptyList(),
    @SerialName("main_libraries") val mainLibraries: List<InboxLibraryOut> = emptyList(),
    @SerialName("total_items") val totalItems: Int = 0,
    @SerialName("ignored_count") val ignoredCount: Int = 0,
    val groups: List<InboxEventGroup> = emptyList(),
    @SerialName("has_more") val hasMore: Boolean = false,
    @SerialName("next_offset") val nextOffset: Int? = null,
)

@Serializable
data class InboxIgnoreRequest(
    @SerialName("asset_ids") val assetIds: List<Long> = emptyList(),
    @SerialName("ignore_all") val ignoreAll: Boolean = false,
    @SerialName("library_id") val libraryId: Int? = null,
)

@Serializable
data class InboxIgnoreResponse(
    val count: Int = 0,
    @SerialName("ignored_count") val ignoredCount: Int = 0,
)

@Serializable
data class SuggestFoldersRequest(
    @SerialName("asset_ids") val assetIds: List<Long>,
    @SerialName("target_library_id") val targetLibraryId: Int? = null,
)

@Serializable
data class FolderAlternativeOut(
    val folder: String,
    @SerialName("is_new_folder") val isNewFolder: Boolean = false,
    val confidence: Double = 0.0,
    val reason: String = "",
)

@Serializable
data class FolderSuggestionOut(
    @SerialName("asset_id") val assetId: Long,
    @SerialName("suggested_folder") val suggestedFolder: String,
    @SerialName("is_new_folder") val isNewFolder: Boolean = false,
    val confidence: Double = 0.0,
    val reason: String = "",
    val alternatives: List<FolderAlternativeOut> = emptyList(),
)

@Serializable
data class SuggestFoldersResponse(
    @SerialName("target_library_id") val targetLibraryId: Int,
    @SerialName("existing_folders") val existingFolders: List<String> = emptyList(),
    val suggestions: List<FolderSuggestionOut> = emptyList(),
)

@Serializable
data class FileItemRequest(
    @SerialName("asset_id") val assetId: Long,
    @SerialName("target_library_id") val targetLibraryId: Int,
    @SerialName("target_folder") val targetFolder: String,
)

@Serializable
data class FileAssetsRequest(
    val items: List<FileItemRequest>,
    @SerialName("normalize_filenames") val normalizeFilenames: Boolean = false,
)

@Serializable
data class FileAssetsResponse(
    @SerialName("moved_count") val movedCount: Int = 0,
    @SerialName("failed_count") val failedCount: Int = 0,
)

@Serializable
data class TrashAssetsRequest(
    @SerialName("asset_ids") val assetIds: List<Long>,
    val confirm: Boolean = true,
)

@Serializable
data class TrashAssetsResponse(
    @SerialName("trashed_count") val trashedCount: Int = 0,
    @SerialName("failed_count") val failedCount: Int = 0,
)

// --- Ask Mirrormere & Cloud Nano Banana AI ---

@Serializable
data class AskHistoryMessage(
    val role: String,
    val content: String,
)

@Serializable
data class AskRequest(
    val question: String,
    val history: List<AskHistoryMessage> = emptyList(),
    val provider: String = "cloud",
)

@Serializable
data class AskResponse(
    val answer: String = "",
    @SerialName("provider_used") val providerUsed: String = "",
    @SerialName("cited_assets") val citedAssets: List<AssetSummary> = emptyList(),
)

@Serializable
data class CloudEstimateRequest(
    @SerialName("operation_type") val operationType: String,
    @SerialName("asset_ids") val assetIds: List<Long>,
    val instruction: String? = null,
    @SerialName("instruction_prompt") val instructionPrompt: String? = null,
    @SerialName("output_resolution") val outputResolution: String = "4K",
)

@Serializable
data class CloudEstimateResponse(
    @SerialName("operation_type") val operationType: String = "",
    @SerialName("model_id") val modelId: String = "",
    @SerialName("estimated_cost_usd") val estimatedCostUsd: Double = 0.0,
    @SerialName("image_count") val imageCount: Int = 1,
)

@Serializable
data class CloudApproveRequest(
    @SerialName("operation_type") val operationType: String,
    @SerialName("asset_ids") val assetIds: List<Long>,
    val instruction: String? = null,
    @SerialName("instruction_prompt") val instructionPrompt: String? = null,
    @SerialName("output_resolution") val outputResolution: String = "4K",
    @SerialName("user_confirmed") val userConfirmed: Boolean = true,
    @SerialName("sync_execute") val syncExecute: Boolean = false,
)

@Serializable
data class CloudApprovalOut(
    @SerialName("approval_id") val approvalId: Long,
    val status: String = "approved",
    @SerialName("estimated_cost_usd") val estimatedCostUsd: Double = 0.0,
    @SerialName("model_id") val modelId: String = "",
    @SerialName("variant_id") val variantId: Long? = null,
    @SerialName("variant_url") val variantUrl: String? = null,
)

@Serializable
data class CloudImageResultPayload(
    @SerialName("variant_id") val variantId: Long? = null,
    @SerialName("variant_url") val variantUrl: String? = null,
    val summary: String? = null,
)

@Serializable
data class CloudApprovalResultResponse(
    @SerialName("approval_id") val approvalId: Long,
    val status: String = "pending",
    val error: String? = null,
    val result: CloudImageResultPayload? = null,
)

// --- Sharing & Mobile Upload ---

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
    @SerialName("session_id") val sessionId: String? = null,
    @SerialName("library_id") val libraryId: Int? = null,
    val filename: String = "",
    @SerialName("rel_path") val relPath: String = "",
    @SerialName("byte_size") val byteSize: Long = 0,
    val sha256: String = "",
    @SerialName("asset_id") val assetId: Long? = null,
)

@Serializable
data class ChunkedUploadInitRequest(
    val filename: String,
    @SerialName("total_bytes") val totalBytes: Long,
    val sha256: String? = null,
    @SerialName("captured_at") val capturedAt: String? = null,
    @SerialName("chunk_size") val chunkSize: Int? = null,
)

@Serializable
data class ChunkedUploadInitResponse(
    val status: String = "initialized",
    @SerialName("session_id") val sessionId: String = "",
    @SerialName("library_id") val libraryId: Int? = null,
    val filename: String = "",
    @SerialName("total_bytes") val totalBytes: Long = 0L,
    @SerialName("received_bytes") val receivedBytes: Long = 0L,
    @SerialName("chunk_size") val chunkSize: Int = 4 * 1024 * 1024,
    @SerialName("upload_url") val uploadUrl: String? = null,
    @SerialName("complete_url") val completeUrl: String? = null,
    @SerialName("asset_id") val assetId: Long? = null,
    @SerialName("rel_path") val relPath: String = "",
    val sha256: String = "",
)

@Serializable
data class ChunkedUploadStatusResponse(
    val status: String = "uploading",
    @SerialName("session_id") val sessionId: String = "",
    val filename: String = "",
    @SerialName("received_bytes") val receivedBytes: Long = 0L,
    @SerialName("total_bytes") val totalBytes: Long = 0L,
    @SerialName("remaining_bytes") val remainingBytes: Long = 0L,
    val complete: Boolean = false,
)

@Serializable
data class ChunkedUploadCompleteRequest(
    val sha256: String? = null,
    @SerialName("captured_at") val capturedAt: String? = null,
)

@Serializable
data class ChunkedUploadAbortResponse(
    val status: String = "aborted",
    @SerialName("session_id") val sessionId: String = "",
)
