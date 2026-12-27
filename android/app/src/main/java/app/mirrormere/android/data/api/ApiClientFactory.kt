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
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okio.Path.Companion.toOkioPath
import retrofit2.HttpException
import retrofit2.Retrofit
import retrofit2.converter.kotlinx.serialization.asConverterFactory
import java.io.File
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
        val builder = OkHttpClient.Builder()
            .connectTimeout(15, TimeUnit.SECONDS)
            .readTimeout(90, TimeUnit.SECONDS)
            .writeTimeout(180, TimeUnit.SECONDS)
            .addInterceptor { chain ->
                val token = prefs.bearerToken
                val req = chain.request().newBuilder()
                    .header("Accept", "application/json")
                    .apply {
                        if (!token.isNullOrBlank()) {
                            header("Authorization", "Bearer $token")
                        }
                    }
                    .build()
                chain.proceed(req)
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
}
