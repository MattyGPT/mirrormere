package app.mirrormere.android.data.local

import androidx.room.ColumnInfo
import androidx.room.Entity
import androidx.room.Index
import app.mirrormere.android.data.model.AssetSummary

/**
 * Room entity caching timeline asset metadata locally so scrolled timeline pages remain
 * browsable offline alongside Coil's 250 MB disk thumbnail cache.
 *
 * Keyed by `(query_key, asset_id)` with `sort_order` so multiple timeline filters/years
 * retain their exact server keyset ordering independently.
 */
@Entity(
    tableName = "cached_assets",
    primaryKeys = ["query_key", "asset_id"],
    indices = [
        Index(value = ["query_key", "sort_order"]),
        Index(value = ["asset_id"]),
    ],
)
data class AssetEntity(
    @ColumnInfo(name = "query_key") val queryKey: String,
    @ColumnInfo(name = "asset_id") val assetId: Long,
    @ColumnInfo(name = "sort_order") val sortOrder: Int,
    @ColumnInfo(name = "library_id") val libraryId: Int = 1,
    @ColumnInfo(name = "rel_path") val relPath: String = "",
    val filename: String = "",
    @ColumnInfo(name = "media_type") val mediaType: String = "photo",
    val width: Int? = null,
    val height: Int? = null,
    @ColumnInfo(name = "aspect_ratio") val aspectRatio: Float? = null,
    @ColumnInfo(name = "captured_at") val capturedAt: String? = null,
    val rating: Int = 0,
    val flag: String = "none",
    @ColumnInfo(name = "has_live_photo") val hasLivePhoto: Boolean = false,
    @ColumnInfo(name = "has_raw_pair") val hasRawPair: Boolean = false,
    @ColumnInfo(name = "location_short") val locationShort: String? = null,
    @ColumnInfo(name = "scene_summary") val sceneSummary: String? = null,
    @ColumnInfo(name = "micro_url") val microUrl: String? = null,
    @ColumnInfo(name = "grid_url") val gridUrl: String? = null,
    @ColumnInfo(name = "duration_sec") val durationSec: Double? = null,
    @ColumnInfo(name = "burst_count") val burstCount: Int? = null,
    @ColumnInfo(name = "edit_proxy_rev") val editProxyRev: Int = 0,
    @ColumnInfo(name = "video_proxy_url") val videoProxyUrl: String? = null,
    @ColumnInfo(name = "has_motion_photo") val hasMotionPhoto: Boolean = false,
    @ColumnInfo(name = "motion_video_url") val motionVideoUrl: String? = null,
    @ColumnInfo(name = "cached_at_ms") val cachedAtMs: Long = 0L,
)

fun AssetSummary.toEntity(
    queryKey: String,
    sortOrder: Int,
    cachedAtMs: Long = System.currentTimeMillis(),
): AssetEntity = AssetEntity(
    queryKey = queryKey,
    assetId = id,
    sortOrder = sortOrder,
    libraryId = libraryId,
    relPath = relPath,
    filename = filename,
    mediaType = mediaType,
    width = width,
    height = height,
    aspectRatio = aspectRatio,
    capturedAt = capturedAt,
    rating = rating,
    flag = flag,
    hasLivePhoto = hasLivePhoto,
    hasRawPair = hasRawPair,
    locationShort = locationShort,
    sceneSummary = sceneSummary,
    microUrl = microUrl,
    gridUrl = gridUrl,
    durationSec = durationSec,
    burstCount = burstCount,
    editProxyRev = editProxyRev,
    videoProxyUrl = videoProxyUrl,
    hasMotionPhoto = hasMotionPhoto,
    motionVideoUrl = motionVideoUrl,
    cachedAtMs = cachedAtMs,
)

fun AssetEntity.toSummary(): AssetSummary = AssetSummary(
    id = assetId,
    libraryId = libraryId,
    relPath = relPath,
    filename = filename,
    mediaType = mediaType,
    width = width,
    height = height,
    aspectRatio = aspectRatio,
    capturedAt = capturedAt,
    rating = rating,
    flag = flag,
    hasLivePhoto = hasLivePhoto,
    hasRawPair = hasRawPair,
    locationShort = locationShort,
    sceneSummary = sceneSummary,
    microUrl = microUrl,
    gridUrl = gridUrl,
    durationSec = durationSec,
    burstCount = burstCount,
    editProxyRev = editProxyRev,
    videoProxyUrl = videoProxyUrl,
    hasMotionPhoto = hasMotionPhoto,
    motionVideoUrl = motionVideoUrl,
)
