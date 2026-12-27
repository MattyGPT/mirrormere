package app.mirrormere.android.sync

import android.content.ContentResolver
import android.net.Uri
import android.provider.OpenableColumns
import app.mirrormere.android.data.api.MirrormereApi
import app.mirrormere.android.data.model.MobileUploadResponse
import okhttp3.MediaType.Companion.toMediaTypeOrNull
import okhttp3.RequestBody
import okio.BufferedSink
import okio.source
import java.security.MessageDigest
import java.time.Instant

object MediaUploadHelper {
    fun computeSha256(resolver: ContentResolver, uri: Uri): String {
        val md = MessageDigest.getInstance("SHA-256")
        val buf = ByteArray(64 * 1024)
        resolver.openInputStream(uri)?.use { stream ->
            while (true) {
                val read = stream.read(buf)
                if (read <= 0) break
                md.update(buf, 0, read)
            }
        } ?: throw IllegalStateException("Unable to open media URI")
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

    suspend fun uploadUri(
        resolver: ContentResolver,
        api: MirrormereApi,
        uri: Uri,
        explicitName: String? = null,
        capturedAtIso: String? = null,
        precomputedSha256: String? = null,
    ): MobileUploadResponse {
        val filename = explicitName?.takeIf { it.isNotBlank() } ?: resolveDisplayName(resolver, uri)
        val sha = precomputedSha256 ?: computeSha256(resolver, uri)
        val mime = resolver.getType(uri) ?: "application/octet-stream"
        val body = object : RequestBody() {
            override fun contentType() = mime.toMediaTypeOrNull()
            override fun writeTo(sink: BufferedSink) {
                resolver.openInputStream(uri)?.use { input ->
                    sink.writeAll(input.source())
                } ?: throw IllegalStateException("Unable to stream media URI")
            }
        }
        return api.uploadMedia(
            filename = filename,
            sha256 = sha,
            capturedAt = capturedAtIso,
            body = body,
        )
    }
}
