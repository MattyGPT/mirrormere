package app.mirrormere.android

import android.app.Application
import app.mirrormere.android.data.api.ApiClientFactory
import app.mirrormere.android.data.api.MirrormereApi
import app.mirrormere.android.data.prefs.AppPrefs
import app.mirrormere.android.sync.CameraBackupWorker
import coil3.ImageLoader
import coil3.PlatformContext
import coil3.SingletonImageLoader
import okhttp3.OkHttpClient

class MirrormereApp : Application(), SingletonImageLoader.Factory {
    lateinit var prefs: AppPrefs
        private set

    @Volatile
    private var cachedClient: OkHttpClient? = null

    @Volatile
    private var cachedApi: MirrormereApi? = null

    @Volatile
    private var cachedBaseUrl: String? = null

    override fun onCreate() {
        super.onCreate()
        prefs = AppPrefs(this)
        // Respect opt-in preference strictly: cancels work if autoSyncEnabled is false (default)
        CameraBackupWorker.syncScheduleWithPrefs(this, prefs)
    }

    fun getOkHttpClient(): OkHttpClient {
        return cachedClient ?: synchronized(this) {
            cachedClient ?: ApiClientFactory.buildOkHttpClient(prefs).also { cachedClient = it }
        }
    }

    fun getApi(): MirrormereApi {
        val currentUrl = prefs.serverUrl
        val existing = cachedApi
        if (existing != null && cachedBaseUrl == currentUrl) return existing
        return synchronized(this) {
            val api = ApiClientFactory.buildApi(currentUrl, getOkHttpClient())
            cachedApi = api
            cachedBaseUrl = currentUrl
            api
        }
    }

    fun resetApiClients() {
        synchronized(this) {
            cachedClient?.connectionPool?.evictAll()
            cachedClient = null
            cachedApi = null
            cachedBaseUrl = null
        }
    }

    override fun newImageLoader(context: PlatformContext): ImageLoader {
        return ApiClientFactory.buildImageLoader(this, getOkHttpClient())
    }
}
