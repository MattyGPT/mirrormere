package app.mirrormere.android

import android.app.Application
import app.mirrormere.android.data.api.ApiClientFactory
import app.mirrormere.android.data.api.MirrormereApi
import app.mirrormere.android.data.local.MirrormereDatabase
import app.mirrormere.android.data.local.RoomUploadSessionStore
import app.mirrormere.android.data.local.UploadSessionStore
import app.mirrormere.android.data.model.AssetSummary
import app.mirrormere.android.data.prefs.AppPrefs
import app.mirrormere.android.sync.CameraBackupWorker
import coil3.ImageLoader
import coil3.PlatformContext
import coil3.SingletonImageLoader
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.asSharedFlow
import okhttp3.OkHttpClient
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicLong

sealed interface AssetMutationEvent {
    data class Rated(val assetIds: List<Long>, val rating: Int) : AssetMutationEvent
    data class Flagged(val assetIds: List<Long>, val flag: String) : AssetMutationEvent
    data class Deleted(val assetIds: List<Long>) : AssetMutationEvent
    data object MetadataChanged : AssetMutationEvent
}

/**
 * In-memory session store backing Jetpack Navigation transitions into LoupeScreen so
 * large swipeable asset lists do not exceed Binder SavedState limits while the route
 * itself carries `sessionId`, `initialIndex`, and `initialAssetId` in SavedStateHandle.
 */
class LoupeSessionStore {
    private val seq = AtomicLong(1L)
    private val sessions = ConcurrentHashMap<Long, List<AssetSummary>>()

    fun createSession(assets: List<AssetSummary>): Long {
        val id = seq.getAndIncrement()
        sessions[id] = assets
        // Keep bounded memory if user opens Loupe repeatedly across tabs
        if (sessions.size > 16) {
            val oldest = sessions.keys.minOrNull()
            if (oldest != null && oldest != id) sessions.remove(oldest)
        }
        return id
    }

    fun getSession(sessionId: Long): List<AssetSummary>? = sessions[sessionId]

    fun clear() {
        sessions.clear()
    }
}

class MirrormereApp : Application(), SingletonImageLoader.Factory {
    lateinit var prefs: AppPrefs
        private set

    val loupeSessionStore = LoupeSessionStore()

    private val _mutationEvents = MutableSharedFlow<AssetMutationEvent>(extraBufferCapacity = 32)
    val mutationEvents: SharedFlow<AssetMutationEvent> = _mutationEvents.asSharedFlow()

    @Volatile
    private var cachedClient: OkHttpClient? = null

    @Volatile
    private var cachedApi: MirrormereApi? = null

    @Volatile
    private var cachedBaseUrl: String? = null

    @Volatile
    private var cachedDb: MirrormereDatabase? = null

    @Volatile
    private var cachedUploadStore: UploadSessionStore? = null

    override fun onCreate() {
        super.onCreate()
        prefs = AppPrefs(this)
        // Respect opt-in preference strictly: cancels work if autoSyncEnabled is false (default)
        CameraBackupWorker.syncScheduleWithPrefs(this, prefs)
    }

    fun getDatabase(): MirrormereDatabase {
        return cachedDb ?: synchronized(this) {
            cachedDb ?: MirrormereDatabase.getInstance(this).also { cachedDb = it }
        }
    }

    fun getUploadSessionStore(): UploadSessionStore {
        return cachedUploadStore ?: synchronized(this) {
            cachedUploadStore ?: RoomUploadSessionStore(getDatabase().uploadSessionDao())
                .also { cachedUploadStore = it }
        }
    }

    fun emitAssetMutation(event: AssetMutationEvent) {
        _mutationEvents.tryEmit(event)
    }

    suspend fun clearLocalCaches() {
        loupeSessionStore.clear()
        val db = getDatabase()
        db.assetDao().clearAllAssets()
        db.assetDao().clearAllRemoteKeys()
        db.uploadSessionDao().clearAll()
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
