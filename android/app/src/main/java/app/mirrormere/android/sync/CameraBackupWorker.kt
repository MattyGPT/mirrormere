package app.mirrormere.android.sync

import android.content.ContentUris
import android.content.Context
import android.net.Uri
import android.os.Build
import android.provider.MediaStore
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import app.mirrormere.android.data.api.ApiClientFactory
import app.mirrormere.android.data.api.MirrormereApi
import app.mirrormere.android.data.local.MirrormereDatabase
import app.mirrormere.android.data.local.RoomUploadSessionStore
import app.mirrormere.android.data.local.UploadSessionStore
import app.mirrormere.android.data.model.CheckHashesRequest
import app.mirrormere.android.data.prefs.AppPrefs
import kotlinx.serialization.Serializable
import kotlinx.serialization.encodeToString
import java.io.FileNotFoundException
import java.time.Instant
import java.util.concurrent.TimeUnit

/**
 * Persisted sync cursor for a single MediaStore stream (Images OR Videos).
 *
 * - `(lastDateModified, lastMediaId)` is the contiguous high-watermark in
 *   `(DATE_MODIFIED ASC, _ID ASC)` order. Everything `<= watermark` is synced.
 * - `syncedAfterWatermark` records `mediaId -> dateModified` for items that succeeded
 *   after a transient failure or pending recording, so they are NEVER re-hashed on retry
 *   and are automatically pruned once the contiguous watermark catches up.
 */
@Serializable
data class StreamSyncCursor(
    val lastDateModified: Long = 0L,
    val lastMediaId: Long = 0L,
    val syncedAfterWatermark: Map<Long, Long> = emptyMap(),
)

/**
 * Independent persisted state for Images and Videos so large photo libraries can NEVER
 * starve video backup and already-synced files are never re-hashed across periodic runs.
 * Stored as JSON in AppPrefs (ready for direct Phase 2 Room migration).
 */
@Serializable
data class CameraBackupState(
    val images: StreamSyncCursor = StreamSyncCursor(),
    val videos: StreamSyncCursor = StreamSyncCursor(),
)

data class MediaStoreCandidate(
    val id: Long,
    val filename: String,
    val dateTakenMs: Long,
    val dateAddedSec: Long,
    val dateModifiedSec: Long,
    val relativePath: String,
    val isPending: Boolean = false,
) {
    fun capturedAtIso(): String? = when {
        dateTakenMs > 0L -> Instant.ofEpochMilli(dateTakenMs).toString()
        dateAddedSec > 0L -> Instant.ofEpochSecond(dateAddedSec).toString()
        dateModifiedSec > 0L -> Instant.ofEpochSecond(dateModifiedSec).toString()
        else -> null
    }
}

sealed class ScanSlot {
    abstract val dateModifiedSec: Long
    abstract val id: Long

    data class AlreadySynced(
        override val dateModifiedSec: Long,
        override val id: Long,
    ) : ScanSlot()

    data class Pending(
        override val dateModifiedSec: Long,
        override val id: Long,
    ) : ScanSlot()

    data class ToProcess(
        val item: MediaStoreCandidate,
    ) : ScanSlot() {
        override val dateModifiedSec: Long get() = item.dateModifiedSec
        override val id: Long get() = item.id
    }
}

data class PlannedStreamBatch(
    val items: List<MediaStoreCandidate>,
    val slots: List<ScanSlot>,
    val hasMore: Boolean,
)

/**
 * Pure-Kotlin planning & cursor advancement logic for Camera Roll backup.
 * Decoupled from Android ContentResolver so all batching, non-starvation,
 * deduplication, and watermark edge cases are directly unit-testable on the JVM.
 */
object CameraBackupBatchPlanner {
    const val MAX_IMAGES_PER_RUN = 200
    const val MAX_VIDEOS_PER_RUN = 50
    const val CHECK_HASH_CHUNK_SIZE = 50

    fun decodeState(rawJson: String?): CameraBackupState {
        if (rawJson.isNullOrBlank()) return CameraBackupState()
        return try {
            ApiClientFactory.json.decodeFromString<CameraBackupState>(rawJson)
        } catch (_: Exception) {
            CameraBackupState()
        }
    }

    fun encodeState(state: CameraBackupState): String {
        return ApiClientFactory.json.encodeToString(state)
    }

    fun isCameraFolderPath(relativePath: String): Boolean {
        return relativePath.isBlank() ||
            relativePath.contains("DCIM", ignoreCase = true) ||
            relativePath.contains("Camera", ignoreCase = true)
    }

    fun isAtOrBeforeWatermark(dateModifiedSec: Long, id: Long, cursor: StreamSyncCursor): Boolean {
        if (cursor.lastDateModified <= 0L && cursor.lastMediaId <= 0L) return false
        return dateModifiedSec < cursor.lastDateModified ||
            (dateModifiedSec == cursor.lastDateModified && id <= cursor.lastMediaId)
    }

    fun isAlreadySynced(item: MediaStoreCandidate, cursor: StreamSyncCursor): Boolean {
        if (isAtOrBeforeWatermark(item.dateModifiedSec, item.id, cursor)) return true
        return cursor.syncedAfterWatermark[item.id] == item.dateModifiedSec
    }

    /**
     * Select up to `maxBatchSize` eligible camera media items from an ordered
     * `(dateModifiedSec ASC, id ASC)` stream, skipping non-DCIM folders and already-synced
     * entries without hashing them.
     */
    fun selectBatch(
        orderedItems: Sequence<MediaStoreCandidate>,
        cursor: StreamSyncCursor,
        maxBatchSize: Int,
    ): PlannedStreamBatch {
        if (maxBatchSize <= 0) {
            return PlannedStreamBatch(emptyList(), emptyList(), hasMore = false)
        }
        val selected = mutableListOf<MediaStoreCandidate>()
        val slots = mutableListOf<ScanSlot>()
        var hasMore = false

        for (item in orderedItems) {
            if (!isCameraFolderPath(item.relativePath)) continue
            if (isAtOrBeforeWatermark(item.dateModifiedSec, item.id, cursor)) continue

            if (cursor.syncedAfterWatermark[item.id] == item.dateModifiedSec) {
                if (selected.size < maxBatchSize) {
                    slots.add(ScanSlot.AlreadySynced(item.dateModifiedSec, item.id))
                }
                continue
            }

            if (item.isPending) {
                if (selected.size < maxBatchSize) {
                    slots.add(ScanSlot.Pending(item.dateModifiedSec, item.id))
                }
                continue
            }

            if (selected.size < maxBatchSize) {
                selected.add(item)
                slots.add(ScanSlot.ToProcess(item))
            } else {
                hasMore = true
                break
            }
        }

        return PlannedStreamBatch(items = selected, slots = slots, hasMore = hasMore)
    }

    /**
     * Partition a planned batch's slots into sub-batches of at most `chunkSize` `ToProcess`
     * items so each sub-batch can advance and persist the watermark incrementally.
     */
    fun chunkSlots(slots: List<ScanSlot>, chunkSize: Int = CHECK_HASH_CHUNK_SIZE): List<List<ScanSlot>> {
        if (slots.isEmpty()) return emptyList()
        val limit = chunkSize.coerceAtLeast(1)
        val chunks = mutableListOf<List<ScanSlot>>()
        var current = mutableListOf<ScanSlot>()
        var toProcessCount = 0

        for (slot in slots) {
            current.add(slot)
            if (slot is ScanSlot.ToProcess) {
                toProcessCount += 1
                if (toProcessCount >= limit) {
                    chunks.add(current)
                    current = mutableListOf()
                    toProcessCount = 0
                }
            }
        }
        if (current.isNotEmpty()) {
            chunks.add(current)
        }
        return chunks
    }

    /**
     * Advance `cursor` after processing `slots` with `succeededIds` (items that were either
     * uploaded successfully or confirmed already present on the server via `checkHashes`).
     *
     * - Contiguous succeeded/already-synced slots advance `(lastDateModified, lastMediaId)`.
     * - The first failed or pending slot halts watermark advancement so it will be retried
     *   next run, while later succeeded items are recorded in `syncedAfterWatermark` so they
     *   are NEVER re-hashed.
     * - Any `syncedAfterWatermark` entries now covered by the advanced watermark are pruned.
     */
    fun advanceCursor(
        cursor: StreamSyncCursor,
        slots: List<ScanSlot>,
        succeededIds: Set<Long>,
    ): StreamSyncCursor {
        val updatedSynced = cursor.syncedAfterWatermark.toMutableMap()
        for (slot in slots) {
            if (slot is ScanSlot.ToProcess && slot.id in succeededIds) {
                updatedSynced[slot.id] = slot.dateModifiedSec
            }
        }

        var wmDate = cursor.lastDateModified
        var wmId = cursor.lastMediaId

        for (slot in slots) {
            when (slot) {
                is ScanSlot.AlreadySynced -> {
                    if (slot.dateModifiedSec > wmDate ||
                        (slot.dateModifiedSec == wmDate && slot.id > wmId)
                    ) {
                        wmDate = slot.dateModifiedSec
                        wmId = slot.id
                    }
                }
                is ScanSlot.Pending -> break
                is ScanSlot.ToProcess -> {
                    if (slot.id in succeededIds) {
                        if (slot.dateModifiedSec > wmDate ||
                            (slot.dateModifiedSec == wmDate && slot.id > wmId)
                        ) {
                            wmDate = slot.dateModifiedSec
                            wmId = slot.id
                        }
                    } else {
                        break
                    }
                }
            }
        }

        val prunedSynced = updatedSynced.filter { (id, dm) ->
            dm > wmDate || (dm == wmDate && id > wmId)
        }

        return StreamSyncCursor(
            lastDateModified = wmDate,
            lastMediaId = wmId,
            syncedAfterWatermark = prunedSynced,
        )
    }
}

/**
 * Strictly OPT-IN background Camera Roll sync worker.
 * NEVER scheduled automatically on install — only runs when the user explicitly toggles
 * `autoSyncEnabled = true` in Settings or taps "Back Up Camera Roll Now".
 */
class CameraBackupWorker(
    appContext: Context,
    params: WorkerParameters,
) : CoroutineWorker(appContext, params) {

    private data class StreamRunStats(
        val uploaded: Int = 0,
        val skipped: Int = 0,
        val failed: Int = 0,
        val hasMore: Boolean = false,
        val transientServerError: Boolean = false,
        val updatedCursor: StreamSyncCursor,
    )

    override suspend fun doWork(): Result {
        val prefs = AppPrefs(applicationContext)
        if (!prefs.isConnected) return Result.success()

        val client = ApiClientFactory.buildOkHttpClient(prefs)
        val api = ApiClientFactory.buildApi(prefs.serverUrl, client)

        val caps = try {
            api.getCapabilities()
        } catch (_: Exception) {
            return Result.retry()
        }
        if (caps.readOnly || !caps.uploadSupported) {
            // Home PC is asleep (OCI standby) — retry gracefully later
            return Result.retry()
        }

        var state = CameraBackupBatchPlanner.decodeState(prefs.cameraBackupStateJson)
        val sessionStore = RoomUploadSessionStore(
            MirrormereDatabase.getInstance(applicationContext).uploadSessionDao(),
        )

        // 1. Independently query & sync MediaStore.Images (bounded batch up to 200 images/run)
        val imageCollection = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            MediaStore.Images.Media.getContentUri(MediaStore.VOLUME_EXTERNAL)
        } else {
            MediaStore.Images.Media.EXTERNAL_CONTENT_URI
        }
        val imageStats = syncStream(
            collection = imageCollection,
            initialCursor = state.images,
            maxBatchSize = CameraBackupBatchPlanner.MAX_IMAGES_PER_RUN,
            api = api,
            sessionStore = sessionStore,
            onCursorAdvanced = { nextImages ->
                state = state.copy(images = nextImages)
                prefs.cameraBackupStateJson = CameraBackupBatchPlanner.encodeState(state)
            },
        )
        state = state.copy(images = imageStats.updatedCursor)
        prefs.cameraBackupStateJson = CameraBackupBatchPlanner.encodeState(state)

        // 2. Independently query & sync MediaStore.Video (bounded batch up to 50 videos/run —
        //    NEVER starved by large photo libraries!)
        val videoStats = if (prefs.syncIncludeVideos && !imageStats.transientServerError) {
            val videoCollection = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                MediaStore.Video.Media.getContentUri(MediaStore.VOLUME_EXTERNAL)
            } else {
                MediaStore.Video.Media.EXTERNAL_CONTENT_URI
            }
            syncStream(
                collection = videoCollection,
                initialCursor = state.videos,
                maxBatchSize = CameraBackupBatchPlanner.MAX_VIDEOS_PER_RUN,
                api = api,
                sessionStore = sessionStore,
                onCursorAdvanced = { nextVideos ->
                    state = state.copy(videos = nextVideos)
                    prefs.cameraBackupStateJson = CameraBackupBatchPlanner.encodeState(state)
                },
            ).also {
                state = state.copy(videos = it.updatedCursor)
                prefs.cameraBackupStateJson = CameraBackupBatchPlanner.encodeState(state)
            }
        } else {
            StreamRunStats(updatedCursor = state.videos)
        }

        val totalUploaded = imageStats.uploaded + videoStats.uploaded
        val totalSkipped = imageStats.skipped + videoStats.skipped
        val totalFailed = imageStats.failed + videoStats.failed
        val hasMore = imageStats.hasMore || videoStats.hasMore
        val transientServerError = imageStats.transientServerError || videoStats.transientServerError

        prefs.lastSyncSummary = when {
            transientServerError && totalUploaded == 0 ->
                "Server unreachable during sync — will retry"
            totalUploaded == 0 && totalSkipped == 0 && totalFailed == 0 ->
                "Up to date (0 new files)"
            else -> buildString {
                append("Uploaded $totalUploaded · Skipped $totalSkipped existing")
                if (totalFailed > 0) append(" · $totalFailed failed")
                if (hasMore) append(" · More pending")
            }
        }

        return if (transientServerError || (totalFailed > 0 && totalUploaded == 0)) {
            Result.retry()
        } else {
            Result.success()
        }
    }

    private suspend fun syncStream(
        collection: Uri,
        initialCursor: StreamSyncCursor,
        maxBatchSize: Int,
        api: MirrormereApi,
        sessionStore: UploadSessionStore,
        onCursorAdvanced: (StreamSyncCursor) -> Unit,
    ): StreamRunStats {
        val planned = queryPlannedBatch(collection, initialCursor, maxBatchSize)
        if (planned.slots.isEmpty()) {
            return StreamRunStats(updatedCursor = initialCursor, hasMore = planned.hasMore)
        }

        val resolver = applicationContext.contentResolver
        var cursor = initialCursor
        var uploaded = 0
        var skipped = 0
        var failed = 0

        val slotChunks = CameraBackupBatchPlanner.chunkSlots(
            planned.slots,
            CameraBackupBatchPlanner.CHECK_HASH_CHUNK_SIZE,
        )

        for (chunk in slotChunks) {
            val candidates = chunk.filterIsInstance<ScanSlot.ToProcess>().map { it.item }
            if (candidates.isEmpty()) {
                cursor = CameraBackupBatchPlanner.advanceCursor(cursor, chunk, emptySet())
                onCursorAdvanced(cursor)
                continue
            }

            val succeededIds = mutableSetOf<Long>()
            val hashedItems = mutableListOf<Pair<MediaStoreCandidate, String>>()

            for (item in candidates) {
                val uri = ContentUris.withAppendedId(collection, item.id)
                try {
                    val sha = MediaUploadHelper.computeSha256(resolver, uri)
                    hashedItems.add(item to sha)
                } catch (_: FileNotFoundException) {
                    // Ghost MediaStore row whose underlying file was deleted; mark handled so it
                    // does not permanently stall the watermark.
                    succeededIds.add(item.id)
                } catch (_: Exception) {
                    failed += 1
                }
            }

            if (hashedItems.isNotEmpty()) {
                val checkResp = try {
                    api.checkHashes(CheckHashesRequest(hashedItems.map { it.second }))
                } catch (_: Exception) {
                    // Persist any earlier chunk progress and retry later.
                    return StreamRunStats(
                        uploaded = uploaded,
                        skipped = skipped,
                        failed = failed,
                        hasMore = true,
                        transientServerError = true,
                        updatedCursor = cursor,
                    )
                }

                val missingSet = checkResp.missing.mapTo(HashSet()) { it.lowercase() }
                for ((item, sha) in hashedItems) {
                    if (sha.lowercase() !in missingSet) {
                        skipped += 1
                        succeededIds.add(item.id)
                        continue
                    }
                    val uri = ContentUris.withAppendedId(collection, item.id)
                    try {
                        val res = MediaUploadHelper.uploadUri(
                            resolver = resolver,
                            api = api,
                            uri = uri,
                            explicitName = item.filename,
                            capturedAtIso = item.capturedAtIso(),
                            precomputedSha256 = sha,
                            sessionStore = sessionStore,
                        )
                        if (res.status == "duplicate") skipped += 1 else uploaded += 1
                        succeededIds.add(item.id)
                    } catch (_: Exception) {
                        failed += 1
                    }
                }
            }

            cursor = CameraBackupBatchPlanner.advanceCursor(cursor, chunk, succeededIds)
            onCursorAdvanced(cursor)
        }

        return StreamRunStats(
            uploaded = uploaded,
            skipped = skipped,
            failed = failed,
            hasMore = planned.hasMore,
            updatedCursor = cursor,
        )
    }

    private fun queryPlannedBatch(
        collection: Uri,
        cursorState: StreamSyncCursor,
        maxBatchSize: Int,
    ): PlannedStreamBatch {
        val resolver = applicationContext.contentResolver
        val projection = buildList {
            add(MediaStore.MediaColumns._ID)
            add(MediaStore.MediaColumns.DISPLAY_NAME)
            add(MediaStore.MediaColumns.DATE_TAKEN)
            add(MediaStore.MediaColumns.DATE_ADDED)
            add(MediaStore.MediaColumns.DATE_MODIFIED)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                add(MediaStore.MediaColumns.RELATIVE_PATH)
                add(MediaStore.MediaColumns.IS_PENDING)
            }
        }.toTypedArray()

        val selection: String?
        val selectionArgs: Array<String>?
        if (cursorState.lastDateModified > 0L) {
            selection = "${MediaStore.MediaColumns.DATE_MODIFIED} >= ?"
            selectionArgs = arrayOf(cursorState.lastDateModified.toString())
        } else {
            selection = null
            selectionArgs = null
        }

        val sortOrder = "${MediaStore.MediaColumns.DATE_MODIFIED} ASC, ${MediaStore.MediaColumns._ID} ASC"

        return resolver.query(collection, projection, selection, selectionArgs, sortOrder)?.use { cursor ->
            val idCol = cursor.getColumnIndexOrThrow(MediaStore.MediaColumns._ID)
            val nameCol = cursor.getColumnIndexOrThrow(MediaStore.MediaColumns.DISPLAY_NAME)
            val takenCol = cursor.getColumnIndexOrThrow(MediaStore.MediaColumns.DATE_TAKEN)
            val addedCol = cursor.getColumnIndexOrThrow(MediaStore.MediaColumns.DATE_ADDED)
            val modifiedCol = cursor.getColumnIndexOrThrow(MediaStore.MediaColumns.DATE_MODIFIED)
            val pathCol = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                cursor.getColumnIndex(MediaStore.MediaColumns.RELATIVE_PATH)
            } else {
                -1
            }
            val pendingCol = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                cursor.getColumnIndex(MediaStore.MediaColumns.IS_PENDING)
            } else {
                -1
            }

            val seq = sequence {
                while (cursor.moveToNext()) {
                    val name = cursor.getString(nameCol) ?: continue
                    val id = cursor.getLong(idCol)
                    val takenMs = cursor.getLong(takenCol)
                    val addedSec = cursor.getLong(addedCol)
                    val modifiedSec = cursor.getLong(modifiedCol).takeIf { it > 0L } ?: addedSec
                    val relPath = if (pathCol >= 0) cursor.getString(pathCol).orEmpty() else ""
                    val isPending = pendingCol >= 0 && cursor.getInt(pendingCol) != 0
                    yield(
                        MediaStoreCandidate(
                            id = id,
                            filename = name,
                            dateTakenMs = takenMs,
                            dateAddedSec = addedSec,
                            dateModifiedSec = modifiedSec,
                            relativePath = relPath,
                            isPending = isPending,
                        ),
                    )
                }
            }

            CameraBackupBatchPlanner.selectBatch(
                orderedItems = seq,
                cursor = cursorState,
                maxBatchSize = maxBatchSize,
            )
        } ?: PlannedStreamBatch(emptyList(), emptyList(), hasMore = false)
    }

    companion object {
        const val PERIODIC_WORK_NAME = "mirrormere_optional_camera_sync"
        const val ONESHOT_WORK_NAME = "mirrormere_manual_camera_sync"

        fun syncScheduleWithPrefs(context: Context, prefs: AppPrefs) {
            val wm = WorkManager.getInstance(context)
            if (!prefs.autoSyncEnabled || !prefs.isConnected) {
                wm.cancelUniqueWork(PERIODIC_WORK_NAME)
                return
            }
            val constraints = Constraints.Builder()
                .setRequiredNetworkType(
                    if (prefs.syncWifiOnly) NetworkType.UNMETERED else NetworkType.CONNECTED
                )
                .setRequiresCharging(prefs.syncChargingOnly)
                .build()
            val req = PeriodicWorkRequestBuilder<CameraBackupWorker>(30, TimeUnit.MINUTES)
                .setConstraints(constraints)
                .build()
            wm.enqueueUniquePeriodicWork(
                PERIODIC_WORK_NAME,
                ExistingPeriodicWorkPolicy.UPDATE,
                req,
            )
        }

        fun triggerManualBackupNow(context: Context) {
            val req = OneTimeWorkRequestBuilder<CameraBackupWorker>()
                .setConstraints(
                    Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()
                )
                .build()
            WorkManager.getInstance(context).enqueueUniqueWork(
                ONESHOT_WORK_NAME,
                ExistingWorkPolicy.REPLACE,
                req,
            )
        }
    }
}
