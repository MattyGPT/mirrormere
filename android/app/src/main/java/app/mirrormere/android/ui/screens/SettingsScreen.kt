package app.mirrormere.android.ui.screens

import android.Manifest
import android.net.Uri
import android.os.Build
import android.widget.Toast
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.browser.customtabs.CustomTabsIntent
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.mirrormere.android.data.prefs.AppPrefs
import app.mirrormere.android.sync.CameraBackupWorker
import app.mirrormere.android.ui.theme.MirrormereColors
import java.io.File

@Composable
fun SettingsScreen(
    prefs: AppPrefs,
    readOnly: Boolean,
    onSignOut: () -> Unit,
) {
    val context = LocalContext.current
    // Strictly opt-in: autoSyncEnabled defaults to FALSE until explicitly toggled on by the user
    var autoSync by remember { mutableStateOf(prefs.autoSyncEnabled) }
    var wifiOnly by remember { mutableStateOf(prefs.syncWifiOnly) }
    var chargingOnly by remember { mutableStateOf(prefs.syncChargingOnly) }
    var includeVideos by remember { mutableStateOf(prefs.syncIncludeVideos) }
    var biometricLock by remember { mutableStateOf(prefs.biometricLockEnabled) }
    var lastSync by remember { mutableStateOf(prefs.lastSyncSummary) }
    var pendingSyncAction by remember { mutableStateOf<String?>(null) }

    val mediaPermissions = remember {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            arrayOf(Manifest.permission.READ_MEDIA_IMAGES, Manifest.permission.READ_MEDIA_VIDEO)
        } else {
            arrayOf(Manifest.permission.READ_EXTERNAL_STORAGE)
        }
    }

    val permLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.RequestMultiplePermissions(),
    ) { grants ->
        val granted = grants.values.any { it }
        if (!granted) {
            autoSync = false
            prefs.autoSyncEnabled = false
            CameraBackupWorker.syncScheduleWithPrefs(context, prefs)
            Toast.makeText(context, "Media permission required to back up camera roll", Toast.LENGTH_SHORT).show()
            return@rememberLauncherForActivityResult
        }
        when (pendingSyncAction) {
            "enable_auto" -> {
                autoSync = true
                prefs.autoSyncEnabled = true
                CameraBackupWorker.syncScheduleWithPrefs(context, prefs)
                Toast.makeText(context, "Optional background camera sync enabled", Toast.LENGTH_SHORT).show()
            }
            "manual_now" -> {
                CameraBackupWorker.triggerManualBackupNow(context)
                Toast.makeText(context, "Camera roll backup queued…", Toast.LENGTH_SHORT).show()
            }
        }
        pendingSyncAction = null
    }

    Column(
        verticalArrangement = Arrangement.spacedBy(14.dp),
        modifier = Modifier
            .fillMaxSize()
            .background(MirrormereColors.Bg)
            .verticalScroll(rememberScrollState())
            .padding(16.dp),
    ) {
        Text("Settings", fontSize = 20.sp, fontWeight = FontWeight.Bold, color = MirrormereColors.Fg)

        // Connection Status Card
        SettingsCard(title = "Server Connection") {
            Text(prefs.serverUrl, fontSize = 13.sp, color = MirrormereColors.Accent, fontWeight = FontWeight.Medium)
            Text(
                text = if (readOnly) {
                    "Standby Mode — Home PC offline (read-only OCI replica)"
                } else {
                    "Live Home Library — Full read/write & background EXIF enabled"
                },
                fontSize = 12.sp,
                color = if (readOnly) MirrormereColors.Warning else MirrormereColors.Success,
            )
            Spacer(Modifier.height(6.dp))
            OutlinedButton(
                onClick = {
                    val customTabs = CustomTabsIntent.Builder().build()
                    customTabs.launchUrl(context, Uri.parse(prefs.serverUrl))
                },
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text("Open Full Web Studio (Darkroom, Nano Banana, Map)")
            }
        }

        // Optional Background Sync Card (STRICTLY OFF BY DEFAULT)
        SettingsCard(title = "Camera Roll Sync (Optional)") {
            Text(
                text = "Off by default so Resilio or manual uploads stay undisturbed. Enable only if you want Mirrormere to automatically back up new DCIM/Camera files into Inbox with SHA-256 deduplication.",
                fontSize = 11.sp,
                color = MirrormereColors.FgMuted,
            )
            ToggleRow(
                label = "Automatic Background Sync",
                subtitle = "Runs every 30 min when enabled",
                checked = autoSync,
                onCheckedChange = { wantEnable ->
                    if (wantEnable) {
                        pendingSyncAction = "enable_auto"
                        permLauncher.launch(mediaPermissions)
                    } else {
                        autoSync = false
                        prefs.autoSyncEnabled = false
                        CameraBackupWorker.syncScheduleWithPrefs(context, prefs)
                        Toast.makeText(context, "Automatic background sync disabled", Toast.LENGTH_SHORT).show()
                    }
                },
            )
            ToggleRow(
                label = "Wi-Fi Only",
                subtitle = "Never upload over cellular data",
                checked = wifiOnly,
                onCheckedChange = {
                    wifiOnly = it
                    prefs.syncWifiOnly = it
                    CameraBackupWorker.syncScheduleWithPrefs(context, prefs)
                },
            )
            ToggleRow(
                label = "Only While Charging",
                subtitle = "Preserve battery while traveling",
                checked = chargingOnly,
                onCheckedChange = {
                    chargingOnly = it
                    prefs.syncChargingOnly = it
                    CameraBackupWorker.syncScheduleWithPrefs(context, prefs)
                },
            )
            ToggleRow(
                label = "Include Videos",
                subtitle = "Also back up camera videos",
                checked = includeVideos,
                onCheckedChange = {
                    includeVideos = it
                    prefs.syncIncludeVideos = it
                },
            )
            Text("Last status: $lastSync", fontSize = 11.sp, color = MirrormereColors.FgMuted)
            OutlinedButton(
                enabled = !readOnly,
                onClick = {
                    pendingSyncAction = "manual_now"
                    permLauncher.launch(mediaPermissions)
                },
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text("Back Up Camera Roll Now (One-Time)")
            }
        }

        // Security & Cache Card
        SettingsCard(title = "Security & Storage") {
            ToggleRow(
                label = "Biometric App Lock",
                subtitle = "Require fingerprint / face unlock when opening Mirrormere",
                checked = biometricLock,
                onCheckedChange = {
                    biometricLock = it
                    prefs.biometricLockEnabled = it
                },
            )
            OutlinedButton(
                onClick = {
                    File(context.cacheDir, "mirrormere_image_cache").deleteRecursively()
                    File(context.cacheDir, "shared").deleteRecursively()
                    Toast.makeText(context, "Offline thumbnail cache cleared", Toast.LENGTH_SHORT).show()
                },
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text("Clear Offline Thumbnail Cache")
            }
            Button(
                onClick = {
                    prefs.clearSession()
                    CameraBackupWorker.syncScheduleWithPrefs(context, prefs)
                    onSignOut()
                },
                colors = ButtonDefaults.buttonColors(
                    containerColor = MirrormereColors.Danger,
                    contentColor = Color(0xFF11121A),
                ),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text("Disconnect & Sign Out", fontWeight = FontWeight.SemiBold)
            }
        }
    }
}

@Composable
private fun SettingsCard(
    title: String,
    content: @Composable () -> Unit,
) {
    Column(
        verticalArrangement = Arrangement.spacedBy(8.dp),
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(12.dp))
            .background(MirrormereColors.BgElevated)
            .border(1.dp, MirrormereColors.Border, RoundedCornerShape(12.dp))
            .padding(14.dp),
    ) {
        Text(title, fontSize = 14.sp, fontWeight = FontWeight.SemiBold, color = MirrormereColors.Fg)
        content()
    }
}

@Composable
private fun ToggleRow(
    label: String,
    subtitle: String,
    checked: Boolean,
    onCheckedChange: (Boolean) -> Unit,
) {
    Row(
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.SpaceBetween,
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(modifier = Modifier.weight(1f).padding(end = 10.dp)) {
            Text(label, fontSize = 13.sp, color = MirrormereColors.Fg, fontWeight = FontWeight.Medium)
            Text(subtitle, fontSize = 11.sp, color = MirrormereColors.FgMuted)
        }
        Switch(checked = checked, onCheckedChange = onCheckedChange)
    }
}
