package app.mirrormere.android

import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.SystemClock
import android.view.WindowManager
import androidx.activity.SystemBarStyle
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.biometric.BiometricManager
import androidx.biometric.BiometricPrompt
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Explore
import androidx.compose.material.icons.filled.Fingerprint
import androidx.compose.material.icons.filled.Inbox
import androidx.compose.material.icons.filled.Lock
import androidx.compose.material.icons.filled.PhotoLibrary
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import androidx.fragment.app.FragmentActivity
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.navigation.NavGraph.Companion.findStartDestination
import androidx.navigation.NavType
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.currentBackStackEntryAsState
import androidx.navigation.compose.rememberNavController
import androidx.navigation.navArgument
import app.mirrormere.android.data.model.AssetSummary
import app.mirrormere.android.ui.screens.AskScreen
import app.mirrormere.android.ui.screens.ConnectScreen
import app.mirrormere.android.ui.screens.ExploreScreen
import app.mirrormere.android.ui.screens.InboxScreen
import app.mirrormere.android.ui.screens.LoupeScreen
import app.mirrormere.android.ui.screens.SearchScreen
import app.mirrormere.android.ui.screens.SettingsScreen
import app.mirrormere.android.ui.screens.TimelineScreen
import app.mirrormere.android.ui.theme.MirrormereColors
import app.mirrormere.android.ui.theme.MirrormereTheme
import app.mirrormere.android.ui.viewmodel.ExploreViewModel
import app.mirrormere.android.ui.viewmodel.InboxViewModel
import app.mirrormere.android.ui.viewmodel.LoupeViewModel
import app.mirrormere.android.ui.viewmodel.SearchViewModel
import app.mirrormere.android.ui.viewmodel.TimelineViewModel

enum class BiometricCheckOutcome {
    CAN_PROMPT,
    LOCKED_UNAVAILABLE,
}

data class BiometricGateDecision(
    val outcome: BiometricCheckOutcome,
    val errorMessage: String? = null,
)

/**
 * Pure-Kotlin biometric lock policy:
 * - Always fails CLOSED whenever biometric/credential hardware is unavailable or unenrolled.
 * - Re-locks when returning from background after [RELOCK_GRACE_WINDOW_MS].
 */
object BiometricLockPolicy {
    const val RELOCK_GRACE_WINDOW_MS = 10_000L

    fun evaluateCanAuthenticate(status: Int): BiometricGateDecision {
        return when (status) {
            BiometricManager.BIOMETRIC_SUCCESS -> BiometricGateDecision(
                outcome = BiometricCheckOutcome.CAN_PROMPT,
            )
            BiometricManager.BIOMETRIC_ERROR_HW_UNAVAILABLE -> BiometricGateDecision(
                outcome = BiometricCheckOutcome.LOCKED_UNAVAILABLE,
                errorMessage = "Biometric hardware is temporarily unavailable. Tap Unlock to retry.",
            )
            BiometricManager.BIOMETRIC_ERROR_NONE_ENROLLED -> BiometricGateDecision(
                outcome = BiometricCheckOutcome.LOCKED_UNAVAILABLE,
                errorMessage = "No biometrics or device screen lock enrolled. Configure a PIN or biometric lock in Android Settings.",
            )
            BiometricManager.BIOMETRIC_ERROR_SECURITY_UPDATE_REQUIRED -> BiometricGateDecision(
                outcome = BiometricCheckOutcome.LOCKED_UNAVAILABLE,
                errorMessage = "A system security update is required before biometric unlock can be used.",
            )
            else -> BiometricGateDecision(
                outcome = BiometricCheckOutcome.LOCKED_UNAVAILABLE,
                errorMessage = "Biometric authentication is unavailable on this device.",
            )
        }
    }

    fun shouldRelockOnResume(
        biometricLockEnabled: Boolean,
        isConnected: Boolean,
        currentlyUnlocked: Boolean,
        backgroundedAtElapsedMs: Long,
        nowElapsedMs: Long,
        graceWindowMs: Long = RELOCK_GRACE_WINDOW_MS,
    ): Boolean {
        if (!biometricLockEnabled || !isConnected || !currentlyUnlocked) return false
        if (backgroundedAtElapsedMs <= 0L) return false
        return (nowElapsedMs - backgroundedAtElapsedMs) >= graceWindowMs
    }
}

class MainActivity : FragmentActivity() {
    private val sharedUrisState = mutableStateOf<List<Uri>>(emptyList())
    private val biometricUnlockedState = mutableStateOf(false)
    private val biometricErrorState = mutableStateOf<String?>(null)
    private var backgroundedAtElapsedMs: Long = 0L
    private var biometricPromptInFlight: Boolean = false

    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge(
            statusBarStyle = SystemBarStyle.dark(android.graphics.Color.TRANSPARENT),
            navigationBarStyle = SystemBarStyle.dark(android.graphics.Color.TRANSPARENT),
        )
        super.onCreate(savedInstanceState)
        extractSharedUris(intent)

        val app = application as MirrormereApp
        applyWindowSecurityFlag(app.prefs.biometricLockEnabled)

        if (!app.prefs.biometricLockEnabled) {
            biometricUnlockedState.value = true
        } else if (app.prefs.isConnected) {
            biometricUnlockedState.value = false
            promptBiometricUnlock()
        } else {
            biometricUnlockedState.value = false
        }

        setContent {
            MirrormereTheme {
                MirrormereRoot(
                    app = app,
                    biometricUnlocked = biometricUnlockedState.value,
                    biometricError = biometricErrorState.value,
                    onRequestUnlock = { promptBiometricUnlock() },
                    onBiometricLockChanged = { enabled ->
                        applyWindowSecurityFlag(enabled)
                        if (!enabled) {
                            biometricUnlockedState.value = true
                            biometricErrorState.value = null
                            backgroundedAtElapsedMs = 0L
                        }
                    },
                    sharedUris = sharedUrisState.value,
                    onConsumedSharedUris = { sharedUrisState.value = emptyList() },
                )
            }
        }
    }

    override fun onStop() {
        super.onStop()
        val app = application as MirrormereApp
        if (!isChangingConfigurations &&
            !biometricPromptInFlight &&
            app.prefs.biometricLockEnabled &&
            app.prefs.isConnected &&
            biometricUnlockedState.value
        ) {
            backgroundedAtElapsedMs = SystemClock.elapsedRealtime()
        }
    }

    override fun onResume() {
        super.onResume()
        val app = application as MirrormereApp
        applyWindowSecurityFlag(app.prefs.biometricLockEnabled)

        if (!app.prefs.biometricLockEnabled) {
            biometricUnlockedState.value = true
            biometricErrorState.value = null
            backgroundedAtElapsedMs = 0L
            return
        }

        val now = SystemClock.elapsedRealtime()
        if (BiometricLockPolicy.shouldRelockOnResume(
                biometricLockEnabled = app.prefs.biometricLockEnabled,
                isConnected = app.prefs.isConnected,
                currentlyUnlocked = biometricUnlockedState.value,
                backgroundedAtElapsedMs = backgroundedAtElapsedMs,
                nowElapsedMs = now,
            )
        ) {
            biometricUnlockedState.value = false
            biometricErrorState.value = null
            backgroundedAtElapsedMs = 0L
            promptBiometricUnlock()
        } else {
            backgroundedAtElapsedMs = 0L
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        extractSharedUris(intent)
    }

    private fun applyWindowSecurityFlag(secure: Boolean) {
        if (secure) {
            window.setFlags(
                WindowManager.LayoutParams.FLAG_SECURE,
                WindowManager.LayoutParams.FLAG_SECURE,
            )
        } else {
            window.clearFlags(WindowManager.LayoutParams.FLAG_SECURE)
        }
    }

    private fun extractSharedUris(intent: Intent?) {
        if (intent == null) return
        val extracted = mutableListOf<Uri>()
        when (intent.action) {
            Intent.ACTION_SEND -> {
                val uri = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    intent.getParcelableExtra(Intent.EXTRA_STREAM, Uri::class.java)
                } else {
                    @Suppress("DEPRECATION")
                    intent.getParcelableExtra(Intent.EXTRA_STREAM)
                }
                if (uri != null) extracted.add(uri)
            }
            Intent.ACTION_SEND_MULTIPLE -> {
                val uris = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    intent.getParcelableArrayListExtra(Intent.EXTRA_STREAM, Uri::class.java)
                } else {
                    @Suppress("DEPRECATION")
                    intent.getParcelableArrayListExtra(Intent.EXTRA_STREAM)
                }
                if (uris != null) extracted.addAll(uris)
            }
        }
        if (extracted.isNotEmpty()) {
            sharedUrisState.value = extracted
        }
    }

    private fun promptBiometricUnlock() {
        if (biometricPromptInFlight) return
        val manager = BiometricManager.from(this)
        val authenticators = BiometricManager.Authenticators.BIOMETRIC_STRONG or
            BiometricManager.Authenticators.DEVICE_CREDENTIAL
        val decision = BiometricLockPolicy.evaluateCanAuthenticate(manager.canAuthenticate(authenticators))
        if (decision.outcome != BiometricCheckOutcome.CAN_PROMPT) {
            // FAIL CLOSED: never unlock if biometric hardware reports unavailable or error!
            biometricUnlockedState.value = false
            biometricErrorState.value = decision.errorMessage
            return
        }

        biometricPromptInFlight = true
        biometricErrorState.value = null
        val executor = ContextCompat.getMainExecutor(this)
        val prompt = BiometricPrompt(
            this,
            executor,
            object : BiometricPrompt.AuthenticationCallback() {
                override fun onAuthenticationSucceeded(result: BiometricPrompt.AuthenticationResult) {
                    biometricPromptInFlight = false
                    biometricErrorState.value = null
                    biometricUnlockedState.value = true
                }

                override fun onAuthenticationError(errorCode: Int, errString: CharSequence) {
                    biometricPromptInFlight = false
                    biometricUnlockedState.value = false
                    biometricErrorState.value = errString.toString().ifBlank {
                        "Authentication failed. Tap Unlock to try again."
                    }
                }

                override fun onAuthenticationFailed() {
                    biometricUnlockedState.value = false
                    biometricErrorState.value = "Authentication not recognized. Try again."
                }
            },
        )
        val info = BiometricPrompt.PromptInfo.Builder()
            .setTitle("Unlock Mirrormere")
            .setSubtitle("Verify your identity to access your private photo library")
            .setAllowedAuthenticators(authenticators)
            .build()
        prompt.authenticate(info)
    }
}

private object MirrormereRoutes {
    const val TIMELINE = "timeline"
    const val SEARCH = "search"
    const val EXPLORE = "explore"
    const val INBOX = "inbox"
    const val SETTINGS = "settings"
    const val ASK = "ask"
    const val LOUPE_PATTERN =
        "loupe/{${LoupeViewModel.ARG_SESSION_ID}}/{${LoupeViewModel.ARG_INITIAL_INDEX}}/{${LoupeViewModel.ARG_INITIAL_ASSET_ID}}"

    fun loupe(sessionId: Long, initialIndex: Int, initialAssetId: Long): String {
        return "loupe/$sessionId/$initialIndex/$initialAssetId"
    }
}

private enum class BottomTab(
    val route: String,
    val label: String,
    val icon: ImageVector,
) {
    TIMELINE(MirrormereRoutes.TIMELINE, "Timeline", Icons.Filled.PhotoLibrary),
    SEARCH(MirrormereRoutes.SEARCH, "Search", Icons.Filled.Search),
    EXPLORE(MirrormereRoutes.EXPLORE, "Explore", Icons.Filled.Explore),
    INBOX(MirrormereRoutes.INBOX, "Inbox", Icons.Filled.Inbox),
    SETTINGS(MirrormereRoutes.SETTINGS, "Settings", Icons.Filled.Settings);

    companion object {
        val routes: Set<String> = entries.mapTo(HashSet()) { it.route }
    }
}

@Composable
private fun MirrormereRoot(
    app: MirrormereApp,
    biometricUnlocked: Boolean,
    biometricError: String?,
    onRequestUnlock: () -> Unit,
    onBiometricLockChanged: (Boolean) -> Unit,
    sharedUris: List<Uri>,
    onConsumedSharedUris: () -> Unit,
) {
    var connected by rememberSaveable { mutableStateOf(app.prefs.isConnected) }
    var readOnly by remember { mutableStateOf(false) }

    if (connected && !biometricUnlocked) {
        Box(
            contentAlignment = Alignment.Center,
            modifier = Modifier.fillMaxSize().background(MirrormereColors.Bg).padding(24.dp),
        ) {
            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                Icon(Icons.Filled.Fingerprint, null, tint = MirrormereColors.Accent, modifier = Modifier.size(56.dp))
                Spacer(Modifier.height(12.dp))
                Text("Mirrormere Locked", color = MirrormereColors.Fg, fontSize = 18.sp, fontWeight = FontWeight.Bold)
                if (!biometricError.isNullOrBlank()) {
                    Spacer(Modifier.height(8.dp))
                    Text(
                        text = biometricError,
                        color = MirrormereColors.Danger,
                        fontSize = 12.sp,
                        textAlign = TextAlign.Center,
                    )
                }
                Spacer(Modifier.height(16.dp))
                Button(
                    onClick = onRequestUnlock,
                    colors = ButtonDefaults.buttonColors(
                        containerColor = MirrormereColors.Accent,
                        contentColor = Color(0xFF11121A),
                    ),
                ) {
                    Text("Unlock with Biometrics", fontWeight = FontWeight.SemiBold)
                }
            }
        }
        return
    }

    if (!connected) {
        ConnectScreen(
            prefs = app.prefs,
            onConnected = {
                app.resetApiClients()
                onBiometricLockChanged(app.prefs.biometricLockEnabled)
                connected = true
            },
        )
        return
    }

    val navController = rememberNavController()
    val backStackEntry by navController.currentBackStackEntryAsState()
    val currentRoute = backStackEntry?.destination?.route
    val showTabChrome = currentRoute == null || currentRoute in BottomTab.routes

    fun navigateToTab(route: String) {
        navController.navigate(route) {
            popUpTo(navController.graph.findStartDestination().id) {
                saveState = true
            }
            launchSingleTop = true
            restoreState = true
        }
    }

    fun openLoupe(assets: List<AssetSummary>, index: Int) {
        if (assets.isEmpty()) return
        val safeIdx = index.coerceIn(0, assets.lastIndex)
        val sessionId = app.loupeSessionStore.createSession(assets)
        val assetId = assets[safeIdx].id
        navController.navigate(MirrormereRoutes.loupe(sessionId, safeIdx, assetId))
    }

    // Auto-route incoming Share Sheet photos straight to Inbox while preserving Timeline state
    LaunchedEffect(sharedUris) {
        if (sharedUris.isNotEmpty()) {
            navigateToTab(MirrormereRoutes.INBOX)
        }
    }

    // Probe server capabilities (detect live Home PC vs OCI Standby Read-Only mode)
    LaunchedEffect(connected) {
        try {
            val caps = app.getApi().getCapabilities()
            readOnly = caps.readOnly
        } catch (_: Exception) {
        }
    }

    Scaffold(
        containerColor = MirrormereColors.Bg,
        bottomBar = {
            if (showTabChrome) {
                NavigationBar(containerColor = MirrormereColors.BgElevated) {
                    BottomTab.entries.forEach { tab ->
                        NavigationBarItem(
                            selected = currentRoute == tab.route,
                            onClick = { navigateToTab(tab.route) },
                            icon = { Icon(tab.icon, tab.label) },
                            label = { Text(tab.label, fontSize = 11.sp) },
                        )
                    }
                }
            }
        },
    ) { innerPadding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .then(if (showTabChrome) Modifier.padding(innerPadding) else Modifier),
        ) {
            if (showTabChrome && readOnly) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    modifier = Modifier
                        .fillMaxWidth()
                        .background(MirrormereColors.Warning.copy(alpha = 0.16f))
                        .padding(horizontal = 12.dp, vertical = 6.dp),
                ) {
                    Icon(Icons.Filled.Lock, null, tint = MirrormereColors.Warning, modifier = Modifier.size(14.dp))
                    Text(
                        text = "Home PC offline — browsing OCI standby replica (read-only)",
                        color = MirrormereColors.Warning,
                        fontSize = 11.sp,
                        fontWeight = FontWeight.Medium,
                    )
                }
            }

            NavHost(
                navController = navController,
                startDestination = MirrormereRoutes.TIMELINE,
                modifier = Modifier.weight(1f).fillMaxWidth(),
            ) {
                composable(MirrormereRoutes.TIMELINE) {
                    val vm: TimelineViewModel = viewModel(factory = TimelineViewModel.factory(app))
                    TimelineScreen(
                        viewModel = vm,
                        api = app.getApi(),
                        okHttpClient = app.getOkHttpClient(),
                        baseUrl = app.prefs.serverUrl,
                        readOnly = readOnly,
                        onOpenLoupe = { list, idx -> openLoupe(list, idx) },
                        onOpenAsk = { navController.navigate(MirrormereRoutes.ASK) },
                    )
                }
                composable(MirrormereRoutes.SEARCH) {
                    val vm: SearchViewModel = viewModel(factory = SearchViewModel.factory(app))
                    SearchScreen(
                        viewModel = vm,
                        baseUrl = app.prefs.serverUrl,
                        onOpenLoupe = { list, idx -> openLoupe(list, idx) },
                    )
                }
                composable(MirrormereRoutes.EXPLORE) {
                    val vm: ExploreViewModel = viewModel(factory = ExploreViewModel.factory(app))
                    ExploreScreen(
                        viewModel = vm,
                        api = app.getApi(),
                        baseUrl = app.prefs.serverUrl,
                        readOnly = readOnly,
                        onOpenLoupe = { list, idx -> openLoupe(list, idx) },
                    )
                }
                composable(MirrormereRoutes.INBOX) {
                    val vm: InboxViewModel = viewModel(factory = InboxViewModel.factory(app))
                    InboxScreen(
                        viewModel = vm,
                        api = app.getApi(),
                        baseUrl = app.prefs.serverUrl,
                        readOnly = readOnly,
                        pendingSharedUris = sharedUris,
                        onConsumedSharedUris = onConsumedSharedUris,
                        onOpenLoupe = { list, idx -> openLoupe(list, idx) },
                    )
                }
                composable(MirrormereRoutes.SETTINGS) {
                    SettingsScreen(
                        prefs = app.prefs,
                        api = app.getApi(),
                        readOnly = readOnly,
                        onBiometricLockChanged = onBiometricLockChanged,
                        onSignOut = {
                            app.resetApiClients()
                            connected = false
                        },
                    )
                }
                composable(MirrormereRoutes.ASK) {
                    AskScreen(
                        api = app.getApi(),
                        baseUrl = app.prefs.serverUrl,
                        onClose = { navController.popBackStack() },
                        onOpenLoupe = { list, idx -> openLoupe(list, idx) },
                    )
                }
                composable(
                    route = MirrormereRoutes.LOUPE_PATTERN,
                    arguments = listOf(
                        navArgument(LoupeViewModel.ARG_SESSION_ID) { type = NavType.LongType },
                        navArgument(LoupeViewModel.ARG_INITIAL_INDEX) { type = NavType.IntType },
                        navArgument(LoupeViewModel.ARG_INITIAL_ASSET_ID) { type = NavType.LongType },
                    ),
                ) {
                    val vm: LoupeViewModel = viewModel(factory = LoupeViewModel.factory(app))
                    LoupeScreen(
                        viewModel = vm,
                        api = app.getApi(),
                        okHttpClient = app.getOkHttpClient(),
                        baseUrl = app.prefs.serverUrl,
                        readOnly = readOnly,
                        onClose = { navController.popBackStack() },
                    )
                }
            }
        }
    }
}
