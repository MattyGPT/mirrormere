package app.mirrormere.android.data.prefs

import android.content.Context
import android.content.SharedPreferences
import androidx.security.crypto.EncryptedSharedPreferences
import androidx.security.crypto.MasterKey

/**
 * Encrypted local configuration & credentials store.
 * NOTE: `autoSyncEnabled` strictly defaults to FALSE (explicit user opt-in only).
 */
class AppPrefs(context: Context) {
    private val prefs: SharedPreferences = run {
        try {
            val masterKey = MasterKey.Builder(context)
                .setKeyScheme(MasterKey.KeyScheme.AES256_GCM)
                .build()
            EncryptedSharedPreferences.create(
                context,
                "mirrormere_secure_prefs",
                masterKey,
                EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
                EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM,
            )
        } catch (_: Exception) {
            context.getSharedPreferences("mirrormere_fallback_prefs", Context.MODE_PRIVATE)
        }
    }

    var serverUrl: String
        get() = prefs.getString(KEY_SERVER_URL, DEFAULT_SERVER_URL)?.trim()?.trimEnd('/')
            ?: DEFAULT_SERVER_URL
        set(value) = prefs.edit().putString(KEY_SERVER_URL, value.trim().trimEnd('/')).apply()

    var bearerToken: String?
        get() = prefs.getString(KEY_BEARER_TOKEN, null)?.takeIf { it.isNotBlank() }
        set(value) = prefs.edit().putString(KEY_BEARER_TOKEN, value?.trim()).apply()

    val isConnected: Boolean
        get() = !bearerToken.isNullOrBlank() && serverUrl.startsWith("http")

    // Strictly OPT-IN: OFF by default so Resilio or manual uploads are never surprised
    var autoSyncEnabled: Boolean
        get() = prefs.getBoolean(KEY_AUTO_SYNC_ENABLED, false)
        set(value) = prefs.edit().putBoolean(KEY_AUTO_SYNC_ENABLED, value).apply()

    var syncWifiOnly: Boolean
        get() = prefs.getBoolean(KEY_SYNC_WIFI_ONLY, true)
        set(value) = prefs.edit().putBoolean(KEY_SYNC_WIFI_ONLY, value).apply()

    var syncChargingOnly: Boolean
        get() = prefs.getBoolean(KEY_SYNC_CHARGING_ONLY, false)
        set(value) = prefs.edit().putBoolean(KEY_SYNC_CHARGING_ONLY, value).apply()

    var syncIncludeVideos: Boolean
        get() = prefs.getBoolean(KEY_SYNC_INCLUDE_VIDEOS, true)
        set(value) = prefs.edit().putBoolean(KEY_SYNC_INCLUDE_VIDEOS, value).apply()

    var biometricLockEnabled: Boolean
        get() = prefs.getBoolean(KEY_BIOMETRIC_LOCK, false)
        set(value) = prefs.edit().putBoolean(KEY_BIOMETRIC_LOCK, value).apply()

    var lastSyncSummary: String
        get() = prefs.getString(KEY_LAST_SYNC_SUMMARY, "Never synced") ?: "Never synced"
        set(value) = prefs.edit().putString(KEY_LAST_SYNC_SUMMARY, value).apply()

    fun clearSession() {
        prefs.edit()
            .remove(KEY_BEARER_TOKEN)
            .putBoolean(KEY_AUTO_SYNC_ENABLED, false)
            .apply()
    }

    companion object {
        const val DEFAULT_SERVER_URL = "https://mirrormere.app"
        private const val KEY_SERVER_URL = "server_url"
        private const val KEY_BEARER_TOKEN = "bearer_token"
        private const val KEY_AUTO_SYNC_ENABLED = "auto_sync_enabled"
        private const val KEY_SYNC_WIFI_ONLY = "sync_wifi_only"
        private const val KEY_SYNC_CHARGING_ONLY = "sync_charging_only"
        private const val KEY_SYNC_INCLUDE_VIDEOS = "sync_include_videos"
        private const val KEY_BIOMETRIC_LOCK = "biometric_lock"
        private const val KEY_LAST_SYNC_SUMMARY = "last_sync_summary"
    }
}
