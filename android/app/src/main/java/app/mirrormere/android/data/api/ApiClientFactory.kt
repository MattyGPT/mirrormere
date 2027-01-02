package app.mirrormere.android.data.api

import android.content.Context
import app.mirrormere.android.data.prefs.AppPrefs
import coil3.ImageLoader
import coil3.disk.DiskCache
import coil3.memory.MemoryCache
import coil3.network.okhttp.OkHttpNetworkFetcherFactory
import coil3.request.crossfade
import kotlinx.serialization.ExperimentalSerializationApi
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.Cookie
import okhttp3.CookieJar
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okio.Path.Companion.toOkioPath
import retrofit2.HttpException
import retrofit2.Retrofit
import retrofit2.converter.kotlinx.serialization.asConverterFactory
import java.io.File
import java.util.Locale
import java.util.concurrent.TimeUnit

object ApiClientFactory {
    @OptIn(ExperimentalSerializationApi::class)
    val json = Json {
        ignoreUnknownKeys = true
        isLenient = true
        coerceInputValues = true
        encodeDefaults = true
        explicitNulls = false
    }

    /** Extract clean backend `detail` or friendly offline message from Retrofit exceptions. */
    fun friendlyError(error: Throwable): String {
        if (error is HttpException) {
            val code = error.code()
            if (code == 502 || code == 503 || code == 504) {
                return "Home PC is asleep or unreachable (HTTP $code) — try again once awake"
            }
            val body = try {
                error.response()?.errorBody()?.string()
            } catch (_: Exception) {
                null
            }
            if (!body.isNullOrBlank()) {
                val detail = try {
                    json.parseToJsonElement(body).jsonObject["detail"]?.jsonPrimitive?.content
                } catch (_: Exception) {
                    null
                }
                if (!detail.isNullOrBlank()) return detail
            }
            return "HTTP $code"
        }
        return error.message ?: "Request failed"
    }

    /** True when the request targets a binary media endpoint (`/media/...`). */
    internal fun isMediaRequest(url: HttpUrl): Boolean {
        val path = url.encodedPath
        return path == "/media" || path.startsWith("/media/")
    }

    /**
     * Strict origin check (scheme + host + port) so bearer tokens are NEVER leaked
     * to third-party hosts, cross-host redirects, alternate ports, or scheme downgrades.
     */
    internal fun isSameServerOrigin(requestUrl: HttpUrl, serverBaseUrl: String): Boolean {
        val serverUrl = serverBaseUrl.trim().toHttpUrlOrNull() ?: return false
        return requestUrl.scheme.equals(serverUrl.scheme, ignoreCase = true) &&
            requestUrl.host.equals(serverUrl.host, ignoreCase = true) &&
            requestUrl.port == serverUrl.port
    }

    /** Lightweight in-memory cookie jar used during Password+TOTP sign-in -> token minting. */
    private class EphemeralCookieJar : CookieJar {
        private val store = mutableListOf<Cookie>()

        @Synchronized
        override fun saveFromResponse(url: HttpUrl, cookies: List<Cookie>) {
            for (c in cookies) {
                store.removeAll { it.name == c.name && it.domain == c.domain }
                if (c.expiresAt > System.currentTimeMillis()) {
                    store.add(c)
                }
            }
        }

        @Synchronized
        override fun loadForRequest(url: HttpUrl): List<Cookie> {
            val now = System.currentTimeMillis()
            store.removeAll { it.expiresAt <= now }
            return store.filter { it.matches(url) }
        }
    }

    fun buildOkHttpClient(prefs: AppPrefs, includeCookies: Boolean = false): OkHttpClient {
        return buildOkHttpClient(
            serverUrlProvider = { prefs.serverUrl },
            bearerTokenProvider = { prefs.bearerToken },
            includeCookies = includeCookies,
        )
    }

    fun buildOkHttpClient(
        serverUrlProvider: () -> String,
        bearerTokenProvider: () -> String?,
        includeCookies: Boolean = false,
    ): OkHttpClient {
        val builder = OkHttpClient.Builder()
            .connectTimeout(15, TimeUnit.SECONDS)
            .readTimeout(90, TimeUnit.SECONDS)
            .writeTimeout(180, TimeUnit.SECONDS)
            .addInterceptor { chain ->
                val orig = chain.request()
                val reqBuilder = orig.newBuilder()
                // Only advertise JSON Accept on API endpoints, never on binary /media/ requests.
                if (!isMediaRequest(orig.url) && orig.header("Accept") == null) {
                    reqBuilder.header("Accept", "application/json")
                }
                chain.proceed(reqBuilder.build())
            }
            // Network interceptor executes on every wire hop, including redirects, ensuring
            // Authorization is strictly scoped to the configured Mirrormere server origin.
            .addNetworkInterceptor { chain ->
                val orig = chain.request()
                val reqBuilder = orig.newBuilder()
                val token = bearerTokenProvider()?.trim()
                val allowedOrigin = isSameServerOrigin(orig.url, serverUrlProvider())
                if (allowedOrigin && !token.isNullOrBlank()) {
                    reqBuilder.header("Authorization", "Bearer $token")
                } else {
                    reqBuilder.removeHeader("Authorization")
                }
                if (isMediaRequest(orig.url) && orig.header("Accept") == "application/json") {
                    reqBuilder.removeHeader("Accept")
                }
                chain.proceed(reqBuilder.build())
            }
        if (includeCookies) {
            builder.cookieJar(EphemeralCookieJar())
        }
        return builder.build()
    }

    fun buildApi(baseUrl: String, client: OkHttpClient): MirrormereApi {
        val normalized = if (baseUrl.endsWith("/")) baseUrl else "$baseUrl/"
        return Retrofit.Builder()
            .baseUrl(normalized)
            .client(client)
            .addConverterFactory(json.asConverterFactory("application/json".toMediaType()))
            .build()
            .create(MirrormereApi::class.java)
    }

    fun buildImageLoader(context: Context, okHttpClient: OkHttpClient): ImageLoader {
        val cacheDir = File(context.cacheDir, "mirrormere_image_cache")
        return ImageLoader.Builder(context)
            .components {
                add(OkHttpNetworkFetcherFactory(callFactory = { okHttpClient }))
            }
            .memoryCache {
                MemoryCache.Builder()
                    .maxSizePercent(context, 0.25)
                    .build()
            }
            .diskCache {
                DiskCache.Builder()
                    .directory(cacheDir.toOkioPath())
                    .maxSizeBytes(250L * 1024L * 1024L) // 250 MB offline thumbnail cache
                    .build()
            }
            .crossfade(true)
            .build()
    }

    fun resolveMediaUrl(baseUrl: String, relativeOrAbsolute: String?): String? {
        if (relativeOrAbsolute.isNullOrBlank()) return null
        if (relativeOrAbsolute.startsWith("http://") || relativeOrAbsolute.startsWith("https://")) {
            return relativeOrAbsolute
        }
        val cleanBase = baseUrl.trimEnd('/')
        val cleanPath = if (relativeOrAbsolute.startsWith("/")) relativeOrAbsolute else "/$relativeOrAbsolute"
        return "$cleanBase$cleanPath"
    }

    /**
     * Resolve a proxy image URL and append `?rev=<editProxyRev>` (or `&rev=<editProxyRev>`
     * when query parameters are already present) whenever [editProxyRev] > 0 so Coil's
     * 250 MB disk & memory caches automatically bust after non-destructive edits.
     */
    fun resolveProxyUrl(
        baseUrl: String,
        relativeOrAbsolute: String?,
        editProxyRev: Int = 0,
    ): String? {
        val resolved = resolveMediaUrl(baseUrl, relativeOrAbsolute) ?: return null
        return appendProxyRevision(resolved, editProxyRev)
    }

    fun appendProxyRevision(url: String, editProxyRev: Int): String {
        if (editProxyRev <= 0) return url
        val queryStart = url.indexOf('?')
        if (queryStart >= 0) {
            val query = url.substring(queryStart + 1)
            val alreadyHasRev = query.split('&').any { param ->
                param.substringBefore('=') == "rev"
            }
            if (alreadyHasRev) return url
            return "$url&rev=$editProxyRev"
        }
        return "$url?rev=$editProxyRev"
    }
}

/**
 * Pure-Kotlin filename sanitization & MIME-type inference utilities for Share Sheet
 * exports and Gallery downloads.
 */
object MediaFileHelper {
    private val UNSAFE_CHARS_REGEX = Regex("[^A-Za-z0-9._ -]+")
    private val MULTI_DOT_REGEX = Regex("\\.{2,}")

    private val EXT_TO_MIME = mapOf(
        "jpg" to "image/jpeg",
        "jpeg" to "image/jpeg",
        "png" to "image/png",
        "webp" to "image/webp",
        "heic" to "image/heic",
        "heif" to "image/heif",
        "avif" to "image/avif",
        "gif" to "image/gif",
        "tif" to "image/tiff",
        "tiff" to "image/tiff",
        "dng" to "image/x-adobe-dng",
        "arw" to "image/x-sony-arw",
        "cr2" to "image/x-canon-cr2",
        "cr3" to "image/x-canon-cr3",
        "nef" to "image/x-nikon-nef",
        "raf" to "image/x-fuji-raf",
        "orf" to "image/x-olympus-orf",
        "rw2" to "image/x-panasonic-rw2",
        "mp4" to "video/mp4",
        "m4v" to "video/mp4",
        "mov" to "video/quicktime",
        "webm" to "video/webm",
        "mkv" to "video/x-matroska",
        "3gp" to "video/3gpp",
    )

    private val MIME_TO_EXT = mapOf(
        "image/jpeg" to "jpg",
        "image/jpg" to "jpg",
        "image/png" to "png",
        "image/webp" to "webp",
        "image/heic" to "heic",
        "image/heif" to "heif",
        "image/avif" to "avif",
        "image/gif" to "gif",
        "image/tiff" to "tif",
        "image/x-adobe-dng" to "dng",
        "image/x-sony-arw" to "arw",
        "image/x-canon-cr2" to "cr2",
        "image/x-canon-cr3" to "cr3",
        "image/x-nikon-nef" to "nef",
        "image/x-fuji-raf" to "raf",
        "image/x-olympus-orf" to "orf",
        "image/x-panasonic-rw2" to "rw2",
        "video/mp4" to "mp4",
        "video/quicktime" to "mov",
        "video/webm" to "webm",
        "video/x-matroska" to "mkv",
        "video/3gpp" to "3gp",
    )

    /**
     * Sanitize an untrusted asset filename so it can NEVER escape a target cache directory
     * via `/`, `\`, `..`, NUL bytes, or leading dots.
     */
    fun sanitizeFilename(
        rawName: String?,
        fallbackBase: String,
        fallbackExt: String,
    ): String {
        val cleanFallbackExt = fallbackExt.trim().trimStart('.').lowercase(Locale.ROOT).ifBlank { "bin" }
        val cleanFallbackBase = fallbackBase
            .replace(UNSAFE_CHARS_REGEX, "_")
            .trim('.', ' ')
            .ifBlank { "media" }

        if (rawName.isNullOrBlank()) {
            return "$cleanFallbackBase.$cleanFallbackExt"
        }

        // Strip NUL/control bytes, normalize separators, take final path segment only.
        val withoutControls = rawName.filter { it.code >= 0x20 && it.code != 0x7F }
        val lastSegment = withoutControls
            .replace('\\', '/')
            .substringAfterLast('/')
            .trim()

        if (lastSegment.isEmpty() || lastSegment == "." || lastSegment == "..") {
            return "$cleanFallbackBase.$cleanFallbackExt"
        }

        val sanitized = lastSegment
            .replace(UNSAFE_CHARS_REGEX, "_")
            .replace(MULTI_DOT_REGEX, ".")
            .trim('.', ' ')

        if (sanitized.isEmpty() || sanitized == "." || sanitized == "..") {
            return "$cleanFallbackBase.$cleanFallbackExt"
        }

        val dotIdx = sanitized.lastIndexOf('.')
        return if (dotIdx <= 0 || dotIdx == sanitized.lastIndex) {
            "$sanitized.$cleanFallbackExt"
        } else {
            sanitized
        }
    }

    /**
     * Resolve `filename` strictly inside `parentDir`, throwing [SecurityException] if canonical
     * path resolution would ever escape `parentDir`.
     */
    fun resolveSafeChildFile(parentDir: File, filename: String): File {
        if (filename.contains('/') || filename.contains('\\') || filename.contains('\u0000') || filename == "." || filename == "..") {
            throw SecurityException("Unsafe filename rejected: $filename")
        }
        val canonicalParent = parentDir.canonicalFile
        val candidate = File(canonicalParent, filename).canonicalFile
        val parentPrefix = canonicalParent.path.let { if (it.endsWith(File.separator)) it else "$it${File.separator}" }
        if (!candidate.path.startsWith(parentPrefix)) {
            throw SecurityException("Path traversal blocked for filename: $filename")
        }
        return candidate
    }

    /**
     * Infer the true MIME type from the HTTP `Content-Type` header first, falling back to
     * the filename extension and finally `isVideo`.
     */
    fun inferMimeType(
        contentTypeHeader: String?,
        filename: String?,
        isVideo: Boolean = false,
    ): String {
        val headerMime = normalizeMime(contentTypeHeader)
        if (headerMime != null && headerMime != "application/octet-stream" && headerMime != "binary/octet-stream") {
            return headerMime
        }
        val ext = filename
            ?.substringAfterLast('/')
            ?.substringAfterLast('\\')
            ?.substringAfterLast('.', "")
            ?.lowercase(Locale.ROOT)
            ?.takeIf { it.isNotBlank() }
        if (ext != null) {
            EXT_TO_MIME[ext]?.let { return it }
        }
        return if (isVideo) "video/mp4" else "image/jpeg"
    }

    fun extensionForMimeType(mimeType: String?, fallbackExt: String = "jpg"): String {
        val normalized = normalizeMime(mimeType) ?: return fallbackExt
        return MIME_TO_EXT[normalized] ?: fallbackExt
    }

    /**
     * Ensure `safeFilename`'s extension matches the actual downloaded `mimeType` bytes
     * (e.g., WebP proxy bytes served for `DSC0123.ARW` or `IMG_001.JPG` become `.webp`).
     */
    fun alignFilenameExtension(safeFilename: String, mimeType: String?): String {
        val normalizedMime = normalizeMime(mimeType) ?: return safeFilename
        val expectedExt = MIME_TO_EXT[normalizedMime] ?: return safeFilename
        val dotIdx = safeFilename.lastIndexOf('.')
        if (dotIdx <= 0 || dotIdx == safeFilename.lastIndex) {
            return "$safeFilename.$expectedExt"
        }
        val stem = safeFilename.substring(0, dotIdx)
        val currentExt = safeFilename.substring(dotIdx + 1).lowercase(Locale.ROOT)
        val currentMime = EXT_TO_MIME[currentExt]
        return if (currentMime == normalizedMime) {
            safeFilename
        } else {
            "$stem.$expectedExt"
        }
    }

    private fun normalizeMime(raw: String?): String? {
        if (raw.isNullOrBlank()) return null
        val cleaned = raw.substringBefore(';').trim().lowercase(Locale.ROOT)
        if (cleaned.isBlank() || !cleaned.contains('/')) return null
        return if (cleaned == "image/jpg") "image/jpeg" else cleaned
    }
}
