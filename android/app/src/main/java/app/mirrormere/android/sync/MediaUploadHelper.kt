package app.mirrormere.android.sync

import android.content.ContentResolver
import android.net.Uri
import android.provider.OpenableColumns
import app.mirrormere.android.data.api.MirrormereApi
import app.mirrormere.android.data.local.PersistedUploadSession
import app.mirrormere.android.data.local.UploadSessionStore
import app.mirrormere.android.data.model.ChunkedUploadCompleteRequest
import app.mirrormere.android.data.model.ChunkedUploadInitRequest
import app.mirrormere.android.data.model.MobileUploadResponse
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MediaType.Companion.toMediaTypeOrNull
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import okio.BufferedSink
import okio.source
import retrofit2.HttpException
import java.io.EOFException
import java.io.File
import java.io.FileInputStream
import java.io.InputStream
import java.io.RandomAccessFile
import java.security.MessageDigest
import java.time.Instant

/**
 * Random-access byte source backing both Android ContentResolver URIs and pure-JVM File
 * tests so the exact same resumable chunked upload state machine runs everywhere.
 */
interface UploadByteSource {
    val totalBytes: Long
    val mimeType: String
    fun openStream(): InputStream
    fun readSlice(offset: Long, length: Int): ByteArray
}

class FileUploadByteSource(
    private val file: File,
    override val mimeType: String = "application/octet-stream",
) : UploadByteSource {
    override val totalBytes: Long = file.length()

    override fun openStream(): InputStream = file.inputStream()

    override fun readSlice(offset: Long, length: Int): ByteArray {
        val toRead = minOf(length.toLong(), (totalBytes - offset).coerceAtLeast(0L)).toInt()
        if (toRead <= 0) return ByteArray(0)
        val out = ByteArray(toRead)
        RandomAccessFile(file, "r").use { raf ->
            raf.seek(offset)
            raf.readFully(out)
        }
        return out
    }
}

class ContentUriUploadByteSource(
    private val resolver: ContentResolver,
    private val uri: Uri,
    override val totalBytes: Long,
    override val mimeType: String,
) : UploadByteSource {
    override fun openStream(): InputStream {
        return resolver.openInputStream(uri)
            ?: throw IllegalStateException("Unable to open media URI")
    }

    override fun readSlice(offset: Long, length: Int): ByteArray {
        val toRead = minOf(length.toLong(), (totalBytes - offset).coerceAtLeast(0L)).toInt()
        if (toRead <= 0) return ByteArray(0)

        // Prefer O(1) FileChannel seek via ParcelFileDescriptor (zero multi-GB skipping overhead)
        val pfd = runCatching { resolver.openFileDescriptor(uri, "r") }.getOrNull()
        if (pfd != null) {
            pfd.use { descriptor ->
                try {
                    FileInputStream(descriptor.fileDescriptor).use { fis ->
                        val channel = fis.channel
                        channel.position(offset)
                        val buf = java.nio.ByteBuffer.allocate(toRead)
                        while (buf.hasRemaining()) {
                            val n = channel.read(buf)
                            if (n < 0) break
                        }
                        val readCount = buf.position()
                        return if (readCount == toRead) {
                            buf.array()
                        } else {
                            buf.array().copyOf(readCount)
                        }
                    }
                } catch (_: Exception) {
                    // Fall through to stream skip for non-seekable virtual documents
                }
            }
        }

        // Fallback stream skip for non-seekable providers
        val out = ByteArray(toRead)
        openStream().use { input ->
            var remainingSkip = offset
            val skipScratch = ByteArray(64 * 1024)
            while (remainingSkip > 0L) {
                val skipped = input.skip(remainingSkip)
                if (skipped > 0L) {
                    remainingSkip -= skipped
                } else {
                    val r = input.read(skipScratch, 0, minOf(skipScratch.size.toLong(), remainingSkip).toInt())
                    if (r < 0) throw EOFException("Unexpected EOF while skipping to offset $offset")
                    remainingSkip -= r
                }
            }
            var filled = 0
            while (filled < toRead) {
                val r = input.read(out, filled, toRead - filled)
                if (r < 0) break
                filled += r
            }
            return if (filled == toRead) out else out.copyOf(filled)
        }
    }
}

object MediaUploadHelper {
    /** Files strictly larger than 8 MiB use resumable chunked uploads; smaller files use single-POST fast-path. */
    const val CHUNKED_UPLOAD_THRESHOLD_BYTES: Long = 8L * 1024L * 1024L

    /** Default 4 MiB chunk size for reliable mobile Wi-Fi/cellular resumability. */
    const val DEFAULT_CHUNK_SIZE_BYTES: Int = 4 * 1024 * 1024

    private const val MAX_OFFSET_RESYNC_RETRIES = 3
    private val OCTET_STREAM_MEDIA_TYPE = "application/octet-stream".toMediaType()

    fun computeSha256(resolver: ContentResolver, uri: Uri): String {
        val stream = resolver.openInputStream(uri)
            ?: throw IllegalStateException("Unable to open media URI")
        return stream.use { computeSha256(it) }
    }

    fun computeSha256(file: File): String = file.inputStream().use { computeSha256(it) }

    fun computeSha256(stream: InputStream): String {
        val md = MessageDigest.getInstance("SHA-256")
        val buf = ByteArray(64 * 1024)
        while (true) {
            val read = stream.read(buf)
            if (read <= 0) break
            md.update(buf, 0, read)
        }
        return md.digest().joinToString("") { "%02x".format(it) }
    }

    fun resolveDisplayName(resolver: ContentResolver, uri: Uri): String {
        resolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
            if (c.moveToFirst()) {
                val name = c.getString(0)
                if (!name.isNullOrBlank()) return name
            }
        }
        return "IMG_${Instant.now().epochSecond}.jpg"
    }

    fun resolveByteSize(resolver: ContentResolver, uri: Uri): Long {
        resolver.query(uri, arrayOf(OpenableColumns.SIZE), null, null, null)?.use { c ->
            if (c.moveToFirst() && !c.isNull(0)) {
                val size = c.getLong(0)
                if (size > 0L) return size
            }
        }
        runCatching {
            resolver.openAssetFileDescriptor(uri, "r")?.use { afd ->
                if (afd.length > 0L) return afd.length
            }
        }
        runCatching {
            resolver.openFileDescriptor(uri, "r")?.use { pfd ->
                if (pfd.statSize > 0L) return pfd.statSize
            }
        }
        return -1L
    }

    fun sessionKeyFor(sha256: String, totalBytes: Long, filename: String): String {
        return "${sha256.lowercase()}:$totalBytes:$filename"
    }

    suspend fun uploadUri(
        resolver: ContentResolver,
        api: MirrormereApi,
        uri: Uri,
        explicitName: String? = null,
        capturedAtIso: String? = null,
        precomputedSha256: String? = null,
        sessionStore: UploadSessionStore? = null,
        chunkSizeBytes: Int = DEFAULT_CHUNK_SIZE_BYTES,
        chunkedThresholdBytes: Long = CHUNKED_UPLOAD_THRESHOLD_BYTES,
        onProgress: ((uploadedBytes: Long, totalBytes: Long) -> Unit)? = null,
    ): MobileUploadResponse {
        val filename = explicitName?.takeIf { it.isNotBlank() } ?: resolveDisplayName(resolver, uri)
        val sha = (precomputedSha256 ?: computeSha256(resolver, uri)).lowercase()
        val mime = resolver.getType(uri) ?: "application/octet-stream"
        val totalBytes = resolveByteSize(resolver, uri)

        if (totalBytes > chunkedThresholdBytes) {
            val source = ContentUriUploadByteSource(
                resolver = resolver,
                uri = uri,
                totalBytes = totalBytes,
                mimeType = mime,
            )
            return uploadSource(
                source = source,
                api = api,
                filename = filename,
                sha256 = sha,
                capturedAtIso = capturedAtIso,
                sessionStore = sessionStore,
                chunkSizeBytes = chunkSizeBytes,
                chunkedThresholdBytes = chunkedThresholdBytes,
                onProgress = onProgress,
            )
        }

        // Single-POST fast-path for standard photos / clips <= 8 MiB (or unknown-size virtual streams)
        val body = object : RequestBody() {
            override fun contentType() = mime.toMediaTypeOrNull()
            override fun contentLength(): Long = if (totalBytes > 0L) totalBytes else -1L
            override fun writeTo(sink: BufferedSink) {
                resolver.openInputStream(uri)?.use { input ->
                    sink.writeAll(input.source())
                } ?: throw IllegalStateException("Unable to stream media URI")
            }
        }
        val resp = api.uploadMedia(
            filename = filename,
            sha256 = sha,
            capturedAt = capturedAtIso,
            body = body,
        )
        if (totalBytes > 0L) {
            onProgress?.invoke(totalBytes, totalBytes)
        }
        return resp
    }

    /**
     * Upload a [UploadByteSource] using either:
     * - Single-POST `/api/mobile/upload` fast-path when `totalBytes <= chunkedThresholdBytes`, OR
     * - Resumable chunked flow (`init -> PATCH chunks -> complete`) with persisted
     *   [UploadSessionStore] resume recovery (`GET /api/mobile/uploads/{session_id}`) when
     *   `totalBytes > chunkedThresholdBytes`.
     */
    suspend fun uploadSource(
        source: UploadByteSource,
        api: MirrormereApi,
        filename: String,
        sha256: String,
        capturedAtIso: String? = null,
        sessionStore: UploadSessionStore? = null,
        chunkSizeBytes: Int = DEFAULT_CHUNK_SIZE_BYTES,
        chunkedThresholdBytes: Long = CHUNKED_UPLOAD_THRESHOLD_BYTES,
        onProgress: ((uploadedBytes: Long, totalBytes: Long) -> Unit)? = null,
    ): MobileUploadResponse {
        val totalBytes = source.totalBytes
        require(totalBytes > 0L) { "Cannot upload empty file ($filename)" }

        // Fast-path for smaller photos/clips <= threshold (default 8 MiB)
        if (totalBytes <= chunkedThresholdBytes) {
            val body = object : RequestBody() {
                override fun contentType() = source.mimeType.toMediaTypeOrNull()
                override fun contentLength(): Long = totalBytes
                override fun writeTo(sink: BufferedSink) {
                    source.openStream().use { input ->
                        sink.writeAll(input.source())
                    }
                }
            }
            val resp = api.uploadMedia(
                filename = filename,
                sha256 = sha256.lowercase(),
                capturedAt = capturedAtIso,
                body = body,
            )
            onProgress?.invoke(totalBytes, totalBytes)
            return resp
        }

        // Resumable chunked flow for large files (> 8 MiB, e.g. multi-GB 4K videos)
        val normalizedSha = sha256.lowercase()
        val sessionKey = sessionKeyFor(normalizedSha, totalBytes, filename)
        val requestedChunkSize = chunkSizeBytes.coerceAtLeast(1024)

        var sessionId: String? = null
        var offset = 0L
        var effectiveChunkSize = requestedChunkSize

        // 1. Check persisted local session and probe server offset for crash/network resume
        val persisted = sessionStore?.getSession(sessionKey)
        if (persisted != null && persisted.totalBytes == totalBytes) {
            try {
                val status = api.getChunkedUploadStatus(persisted.sessionId)
                if (status.totalBytes == totalBytes && status.receivedBytes in 0L..totalBytes) {
                    sessionId = persisted.sessionId
                    offset = status.receivedBytes
                    effectiveChunkSize = persisted.chunkSize.coerceIn(1024, requestedChunkSize)
                    sessionStore.saveSession(
                        persisted.copy(
                            receivedBytes = offset,
                            updatedAtMs = System.currentTimeMillis(),
                        ),
                    )
                } else {
                    sessionStore.deleteSession(sessionKey)
                }
            } catch (e: HttpException) {
                if (e.code() == 404 || e.code() == 400 || e.code() == 410) {
                    // Server no longer has this staged session; clean up and re-initialize cleanly
                    sessionStore.deleteSession(sessionKey)
                } else {
                    throw e
                }
            }
        }

        // 2. Initialize a new chunked session if no resumable session exists
        if (sessionId == null) {
            val initResp = api.initChunkedUpload(
                ChunkedUploadInitRequest(
                    filename = filename,
                    totalBytes = totalBytes,
                    sha256 = normalizedSha,
                    capturedAt = capturedAtIso,
                    chunkSize = requestedChunkSize,
                ),
            )
            if (initResp.status == "duplicate") {
                sessionStore?.deleteSession(sessionKey)
                onProgress?.invoke(totalBytes, totalBytes)
                return MobileUploadResponse(
                    status = "duplicate",
                    filename = filename,
                    relPath = initResp.relPath,
                    byteSize = totalBytes,
                    sha256 = initResp.sha256.ifBlank { normalizedSha },
                    assetId = initResp.assetId,
                )
            }
            require(initResp.sessionId.isNotBlank()) { "Server returned empty upload session_id" }
            sessionId = initResp.sessionId
            offset = initResp.receivedBytes.coerceIn(0L, totalBytes)
            effectiveChunkSize = initResp.chunkSize.coerceIn(1024, requestedChunkSize)
            sessionStore?.saveSession(
                PersistedUploadSession(
                    sessionKey = sessionKey,
                    sessionId = sessionId,
                    filename = filename,
                    sha256 = normalizedSha,
                    totalBytes = totalBytes,
                    chunkSize = effectiveChunkSize,
                    receivedBytes = offset,
                    updatedAtMs = System.currentTimeMillis(),
                ),
            )
        }

        val activeSessionId = sessionId
        onProgress?.invoke(offset, totalBytes)

        // 3. Stream sequential 4 MiB chunks with 409 offset resync protection
        var conflictRetries = 0
        while (offset < totalBytes) {
            val remaining = totalBytes - offset
            val chunkLen = minOf(effectiveChunkSize.toLong(), remaining).toInt()
            val chunkBytes = source.readSlice(offset, chunkLen)
            if (chunkBytes.isEmpty()) {
                throw EOFException("Unexpected EOF reading chunk at offset $offset of $totalBytes")
            }

            try {
                val patchResp = api.uploadChunk(
                    sessionId = activeSessionId,
                    offset = offset,
                    offsetHeader = offset,
                    body = chunkBytes.toRequestBody(OCTET_STREAM_MEDIA_TYPE),
                )
                offset = patchResp.receivedBytes
                conflictRetries = 0
                sessionStore?.saveSession(
                    PersistedUploadSession(
                        sessionKey = sessionKey,
                        sessionId = activeSessionId,
                        filename = filename,
                        sha256 = normalizedSha,
                        totalBytes = totalBytes,
                        chunkSize = effectiveChunkSize,
                        receivedBytes = offset,
                        updatedAtMs = System.currentTimeMillis(),
                    ),
                )
                onProgress?.invoke(offset, totalBytes)
            } catch (e: HttpException) {
                if (e.code() == 409 && conflictRetries < MAX_OFFSET_RESYNC_RETRIES) {
                    conflictRetries += 1
                    val status = api.getChunkedUploadStatus(activeSessionId)
                    offset = status.receivedBytes.coerceIn(0L, totalBytes)
                    sessionStore?.saveSession(
                        PersistedUploadSession(
                            sessionKey = sessionKey,
                            sessionId = activeSessionId,
                            filename = filename,
                            sha256 = normalizedSha,
                            totalBytes = totalBytes,
                            chunkSize = effectiveChunkSize,
                            receivedBytes = offset,
                            updatedAtMs = System.currentTimeMillis(),
                        ),
                    )
                    onProgress?.invoke(offset, totalBytes)
                } else {
                    // Keep persisted session intact for future resume on transient errors!
                    throw e
                }
            }
        }

        // 4. Finalize & verify SHA-256 on server, then delete local resume record
        val completed = api.completeChunkedUpload(
            sessionId = activeSessionId,
            payload = ChunkedUploadCompleteRequest(
                sha256 = normalizedSha,
                capturedAt = capturedAtIso,
            ),
        )
        sessionStore?.deleteSession(sessionKey)
        onProgress?.invoke(totalBytes, totalBytes)
        return completed
    }
}
