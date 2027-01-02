package app.mirrormere.android

import androidx.biometric.BiometricManager
import app.mirrormere.android.data.prefs.AppPrefs
import app.mirrormere.android.data.prefs.SecureStorageException
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class SecurityPolicyTest {

    @Test
    fun appPrefsFailsClosedWhenEncryptedStorageUnavailable() {
        val prefs = AppPrefs(
            backingPrefs = null,
            secureStorageError = "Keystore unavailable",
            isSecureStorageAvailable = false,
        )
        assertFalse(prefs.isSecureStorageAvailable)
        assertFalse(prefs.isConnected)
        assertNull(prefs.bearerToken)
        assertEquals("Keystore unavailable", prefs.secureStorageError)

        var threwOnTokenWrite = false
        try {
            prefs.bearerToken = "mmt_must_never_be_plaintext"
        } catch (_: SecureStorageException) {
            threwOnTokenWrite = true
        }
        assertTrue("Expected SecureStorageException when Keystore is unavailable", threwOnTokenWrite)

        var threwOnUrlWrite = false
        try {
            prefs.serverUrl = "https://mirrormere.app"
        } catch (_: SecureStorageException) {
            threwOnUrlWrite = true
        }
        assertTrue("Expected SecureStorageException when Keystore is unavailable", threwOnUrlWrite)
    }

    @Test
    fun biometricPolicyFailsClosedOnAnyUnavailableHardwareState() {
        val ok = BiometricLockPolicy.evaluateCanAuthenticate(BiometricManager.BIOMETRIC_SUCCESS)
        assertEquals(BiometricCheckOutcome.CAN_PROMPT, ok.outcome)
        assertNull(ok.errorMessage)

        val failClosedStatuses = listOf(
            BiometricManager.BIOMETRIC_ERROR_HW_UNAVAILABLE,
            BiometricManager.BIOMETRIC_ERROR_NO_HARDWARE,
            BiometricManager.BIOMETRIC_ERROR_NONE_ENROLLED,
            BiometricManager.BIOMETRIC_ERROR_SECURITY_UPDATE_REQUIRED,
            BiometricManager.BIOMETRIC_ERROR_UNSUPPORTED,
            BiometricManager.BIOMETRIC_STATUS_UNKNOWN,
        )
        for (status in failClosedStatuses) {
            val decision = BiometricLockPolicy.evaluateCanAuthenticate(status)
            assertEquals(
                "Status $status MUST fail closed, never unlock",
                BiometricCheckOutcome.LOCKED_UNAVAILABLE,
                decision.outcome,
            )
            assertNotNull(decision.errorMessage)
        }
    }

    @Test
    fun biometricPolicyRelocksAfterBackgroundGraceWindow() {
        val grace = BiometricLockPolicy.RELOCK_GRACE_WINDOW_MS
        // Brief background within grace window stays unlocked
        assertFalse(
            BiometricLockPolicy.shouldRelockOnResume(
                biometricLockEnabled = true,
                isConnected = true,
                currentlyUnlocked = true,
                backgroundedAtElapsedMs = 1_000L,
                nowElapsedMs = 1_000L + grace - 1L,
            ),
        )
        // Returning at or past grace window re-locks
        assertTrue(
            BiometricLockPolicy.shouldRelockOnResume(
                biometricLockEnabled = true,
                isConnected = true,
                currentlyUnlocked = true,
                backgroundedAtElapsedMs = 1_000L,
                nowElapsedMs = 1_000L + grace,
            ),
        )
        // Disabled lock or disconnected session does not trigger re-lock
        assertFalse(
            BiometricLockPolicy.shouldRelockOnResume(
                biometricLockEnabled = false,
                isConnected = true,
                currentlyUnlocked = true,
                backgroundedAtElapsedMs = 1_000L,
                nowElapsedMs = 1_000L + grace + 60_000L,
            ),
        )
        assertFalse(
            BiometricLockPolicy.shouldRelockOnResume(
                biometricLockEnabled = true,
                isConnected = false,
                currentlyUnlocked = true,
                backgroundedAtElapsedMs = 1_000L,
                nowElapsedMs = 1_000L + grace + 60_000L,
            ),
        )
    }
}
