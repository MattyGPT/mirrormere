package app.mirrormere.android.sync

import android.content.ContentUris
import android.content.Context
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
import app.mirrormere.android.data.model.CheckHashesRequest
import app.mirrormere.android.data.prefs.AppPrefs
import java.time.Instant
import java.util.concurrent.TimeUnit

/**
 * Strictly OPT-IN background Camera Roll sync worker.
 * NEVER scheduled automatically on install — only runs when the user explicitly toggles
 * `autoSyncEnabled = true` in Settings or taps "Back Up Camera Roll Now".
 */
class CameraBackupWorker(
    appContext: Context,
    params: WorkerParameters,
) : CoroutineWorker(appContext, params) {

    private data class LocalMediaCandidate(
        val uri: android.net.Uri,
        val filename: String,
        val capturedAtIso: String?,
        val sha256: String,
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

        val candidates = scanRecentCameraMedia(includeVideos = prefs.syncIncludeVideos, maxCount = 60)
        if (candidates.isEmpty()) {
            prefs.lastSyncSummary = "Up to date (0 new files)"
            return Result.success()
        }

        // Batch SHA-256 deduplication against server (avoids re-uploading Resilio/existing files)
        val checkResp = try {
            api.checkHashes(CheckHashesRequest(candidates.map { it.sha256 }))
        } catch (_: Exception) {
            return Result.retry()
        }
        val missingSet = checkResp.missing.toHashSet()
        val toUpload = candidates.filter { it.sha256 in missingSet }

        var uploaded = 0
        var skipped = candidates.size - toUpload.size
        var failed = 0

        for (item in toUpload) {
            try {
                val res = MediaUploadHelper.uploadUri(
                    resolver = applicationContext.contentResolver,
                    api = api,
                    uri = item.uri,
                    explicitName = item.filename,
                    capturedAtIso = item.capturedAtIso,
                    precomputedSha256 = item.sha256,
                )
                if (res.status == "duplicate") skipped += 1 else uploaded += 1
            } catch (_: Exception) {
                failed += 1
            }
        }

        prefs.lastSyncSummary =
            "Uploaded $uploaded · Skipped $skipped existing" + if (failed > 0) " · $failed failed" else ""
        return if (failed > 0 && uploaded == 0) Result.retry() else Result.success()
    }

    private fun scanRecentCameraMedia(includeVideos: Boolean, maxCount: Int): List<LocalMediaCandidate> {
        val resolver = applicationContext.contentResolver
        val results = mutableListOf<LocalMediaCandidate>()

        fun queryCollection(collection: android.net.Uri) {
            val projection = arrayOf(
                MediaStore.MediaColumns._ID,
                MediaStore.MediaColumns.DISPLAY_NAME,
                MediaStore.MediaColumns.DATE_TAKEN,
                MediaStore.MediaColumns.DATE_ADDED,
                MediaStore.MediaColumns.RELATIVE_PATH,
            )
            val sortOrder = "${MediaStore.MediaColumns.DATE_ADDED} DESC"
            resolver.query(collection, projection, null, null, sortOrder)?.use { cursor ->
                val idCol = cursor.getColumnIndexOrThrow(MediaStore.MediaColumns._ID)
                val nameCol = cursor.getColumnIndexOrThrow(MediaStore.MediaColumns.DISPLAY_NAME)
                val takenCol = cursor.getColumnIndexOrThrow(MediaStore.MediaColumns.DATE_TAKEN)
                val addedCol = cursor.getColumnIndexOrThrow(MediaStore.MediaColumns.DATE_ADDED)
                val pathCol = cursor.getColumnIndex(MediaStore.MediaColumns.RELATIVE_PATH)

                while (cursor.moveToNext() && results.size < maxCount) {
                    val relPath = if (pathCol >= 0) cursor.getString(pathCol).orEmpty() else ""
                    // Focus on DCIM / Camera photos so screenshots & downloads don't flood Inbox
                    if (relPath.isNotBlank() && !relPath.contains("DCIM", ignoreCase = true) &&
                        !relPath.contains("Camera", ignoreCase = true)
                    ) {
                        continue
                    }
                    val id = cursor.getLong(idCol)
                    val name = cursor.getString(nameCol) ?: continue
                    val takenMs = cursor.getLong(takenCol)
                    val addedSec = cursor.getLong(addedCol)
                    val capturedIso = when {
                        takenMs > 0L -> Instant.ofEpochMilli(takenMs).toString()
                        addedSec > 0L -> Instant.ofEpochSecond(addedSec).toString()
                        else -> null
                    }
                    val uri = ContentUris.withAppendedId(collection, id)
                    val sha = try {
                        MediaUploadHelper.computeSha256(resolver, uri)
                    } catch (_: Exception) {
                        continue
                    }
                    results.add(LocalMediaCandidate(uri, name, capturedIso, sha))
                }
            }
        }

        val imageUri = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            MediaStore.Images.Media.getContentUri(MediaStore.VOLUME_EXTERNAL)
        } else {
            MediaStore.Images.Media.EXTERNAL_CONTENT_URI
        }
        queryCollection(imageUri)

        if (includeVideos && results.size < maxCount) {
            val videoUri = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                MediaStore.Video.Media.getContentUri(MediaStore.VOLUME_EXTERNAL)
            } else {
                MediaStore.Video.Media.EXTERNAL_CONTENT_URI
            }
            queryCollection(videoUri)
        }
        return results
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
