package app.mirrormere.android.data.prefs

import android.content.Context
import android.content.SharedPreferences
import androidx.security.crypto.EncryptedSharedPreferences
import androidx.security.crypto.MasterKey

class SecureStorageException(
    message: String,
    cause: Throwable? = null,
) : IllegalStateException(message, cause)

/**
 * Encrypted local configuration & credentials store.
 *
 * Security guarantees:
 * - NEVER falls back to unencrypted plaintext SharedPreferences for credentials.
 * - If Android Keystore / EncryptedSharedPreferences is corrupted, attempts to reset the
 *   encrypted store cleanly and prompts the user to reconnect; if Keystore itself is
 *   unavailable, fails closed and refuses to persist bearer tokens in plaintext.
 * - `autoSyncEnabled` strictly defaults to FALSE (explicit user opt-in only).
 */
class AppPrefs {
    private val prefs: SharedPreferences?
    val isSecureStorageAvailable: Boolean

    @Volatile
    var secureStorageError: String? = null
        private set

    constructor(context: Context) {
        // Proactively remove any legacy plaintext fallback file from older builds.
        runCatching { context.deleteSharedPreferences(LEGACY_FALLBACK_PREFS_NAME) }

        var opened: SharedPreferences? = null
        var initError: String? = null

        try {
            opened = openEncryptedPrefs(context)
        } catch (firstError: Exception) {
            // Keystore key or encrypted XML may be corrupted (e.g. after backup restore / OS update).
            // Reset the encrypted file so the user can reconnect cleanly — NEVER write plaintext!
            runCatching { context.deleteSharedPreferences(SECURE_PREFS_NAME) }
            try {
                opened = openEncryptedPrefs(context)
                initError = "Encrypted credential storage was reset due to a Keystore error " +
                    "(${firstError.javaClass.simpleName}). Please reconnect your device."
            } catch (secondError: Exception) {
                opened = null
                initError = "Android Keystore encrypted storage is unavailable " +
                    "(${secondError.javaClass.simpleName}). Credentials cannot be saved safely."
            }
        }

        this.prefs = opened
        this.isSecureStorageAvailable = opened != null
        this.secureStorageError = initError
    }

    internal constructor(
        backingPrefs: SharedPreferences?,
        secureStorageError: String? = null,
        isSecureStorageAvailable: Boolean = backingPrefs != null,
    ) {
        this.prefs = backingPrefs
        this.isSecureStorageAvailable = isSecureStorageAvailable && backingPrefs != null
        this.secureStorageError = secureStorageError
    }

    private fun requireSecurePrefs(): SharedPreferences {
        return prefs?.takeIf { isSecureStorageAvailable }
            ?: throw SecureStorageException(
                secureStorageError
                    ?: "Encrypted credential storage is unavailable. Refusing plaintext fallback.",
            )
    }

    fun clearSecureStorageError() {
        if (isSecureStorageAvailable) {
            secureStorageError = null
        }
    }

    var serverUrl: String
        get() = prefs?.getString(KEY_SERVER_URL, DEFAULT_SERVER_URL)?.trim()?.trimEnd('/')
            ?: DEFAULT_SERVER_URL
        set(value) {
            requireSecurePrefs().edit().putString(KEY_SERVER_URL, value.trim().trimEnd('/')).apply()
        }

    var bearerToken: String?
        get() = if (!isSecureStorageAvailable) {
            null
        } else {
            prefs?.getString(KEY_BEARER_TOKEN, null)?.takeIf { it.isNotBlank() }
        }
        set(value) {
            val cleaned = value?.trim()?.takeIf { it.isNotBlank() }
            if (cleaned == null) {
                prefs?.edit()?.remove(KEY_BEARER_TOKEN)?.apply()
            } else {
                requireSecurePrefs().edit().putString(KEY_BEARER_TOKEN, cleaned).apply()
            }
        }

    var deviceTokenId: Int?
        get() {
            if (!isSecureStorageAvailable) return null
            val raw = prefs?.getInt(KEY_DEVICE_TOKEN_ID, -1) ?: -1
            return raw.takeIf { it > 0 }
        }
        set(value) {
            val target = prefs ?: return
            if (value == null || value <= 0) {
                target.edit().remove(KEY_DEVICE_TOKEN_ID).apply()
            } else {
                requireSecurePrefs().edit().putInt(KEY_DEVICE_TOKEN_ID, value).apply()
            }
        }

    val isConnected: Boolean
        get() = isSecureStorageAvailable && !bearerToken.isNullOrBlank() && serverUrl.startsWith("http")

    // Strictly OPT-IN: OFF by default so Resilio or manual uploads are never surprised
    var autoSyncEnabled: Boolean
        get() = prefs?.getBoolean(KEY_AUTO_SYNC_ENABLED, false) ?: false
        set(value) {
            prefs?.edit()?.putBoolean(KEY_AUTO_SYNC_ENABLED, value)?.apply()
        }

    var syncWifiOnly: Boolean
        get() = prefs?.getBoolean(KEY_SYNC_WIFI_ONLY, true) ?: true
        set(value) {
            prefs?.edit()?.putBoolean(KEY_SYNC_WIFI_ONLY, value)?.apply()
        }

    var syncChargingOnly: Boolean
        get() = prefs?.getBoolean(KEY_SYNC_CHARGING_ONLY, false) ?: false
        set(value) {
            prefs?.edit()?.putBoolean(KEY_SYNC_CHARGING_ONLY, value)?.apply()
        }

    var syncIncludeVideos: Boolean
        get() = prefs?.getBoolean(KEY_SYNC_INCLUDE_VIDEOS, true) ?: true
        set(value) {
            prefs?.edit()?.putBoolean(KEY_SYNC_INCLUDE_VIDEOS, value)?.apply()
        }

    var biometricLockEnabled: Boolean
        get() = prefs?.getBoolean(KEY_BIOMETRIC_LOCK, false) ?: false
        set(value) {
            prefs?.edit()?.putBoolean(KEY_BIOMETRIC_LOCK, value)?.apply()
        }

    var inboxImmediateTrashEnabled: Boolean
        get() = prefs?.getBoolean(KEY_INBOX_IMMEDIATE_TRASH, false) ?: false
        set(value) {
            prefs?.edit()?.putBoolean(KEY_INBOX_IMMEDIATE_TRASH, value)?.apply()
        }

    var lastSyncSummary: String
        get() = prefs?.getString(KEY_LAST_SYNC_SUMMARY, "Never synced") ?: "Never synced"
        set(value) {
            prefs?.edit()?.putString(KEY_LAST_SYNC_SUMMARY, value)?.apply()
        }

    var cameraBackupStateJson: String?
        get() = prefs?.getString(KEY_CAMERA_BACKUP_STATE, null)?.takeIf { it.isNotBlank() }
        set(value) {
            val target = prefs ?: return
            if (value.isNullOrBlank()) {
                target.edit().remove(KEY_CAMERA_BACKUP_STATE).apply()
            } else {
                target.edit().putString(KEY_CAMERA_BACKUP_STATE, value).apply()
            }
        }

    fun clearSession() {
        prefs?.edit()
            ?.remove(KEY_BEARER_TOKEN)
            ?.remove(KEY_DEVICE_TOKEN_ID)
            ?.remove(KEY_CAMERA_BACKUP_STATE)
            ?.putBoolean(KEY_AUTO_SYNC_ENABLED, false)
            ?.putString(KEY_LAST_SYNC_SUMMARY, "Never synced")
            ?.apply()
    }

    companion object {
        const val DEFAULT_SERVER_URL = "https://mirrormere.app"
        private const val SECURE_PREFS_NAME = "mirrormere_secure_prefs"
        private const val LEGACY_FALLBACK_PREFS_NAME = "mirrormere_fallback_prefs"
        private const val KEY_SERVER_URL = "server_url"
        private const val KEY_BEARER_TOKEN = "bearer_token"
        private const val KEY_DEVICE_TOKEN_ID = "device_token_id"
        private const val KEY_AUTO_SYNC_ENABLED = "auto_sync_enabled"
        private const val KEY_SYNC_WIFI_ONLY = "sync_wifi_only"
        private const val KEY_SYNC_CHARGING_ONLY = "sync_charging_only"
        private const val KEY_SYNC_INCLUDE_VIDEOS = "sync_include_videos"
        private const val KEY_BIOMETRIC_LOCK = "biometric_lock"
        private const val KEY_INBOX_IMMEDIATE_TRASH = "inbox_immediate_trash"
        private const val KEY_LAST_SYNC_SUMMARY = "last_sync_summary"
        private const val KEY_CAMERA_BACKUP_STATE = "camera_backup_state_v1"

        private fun openEncryptedPrefs(context: Context): SharedPreferences {
            val masterKey = MasterKey.Builder(context)
                .setKeyScheme(MasterKey.KeyScheme.AES256_GCM)
                .build()
            return EncryptedSharedPreferences.create(
                context,
                SECURE_PREFS_NAME,
                masterKey,
                EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
                EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM,
            )
        }
    }
}
