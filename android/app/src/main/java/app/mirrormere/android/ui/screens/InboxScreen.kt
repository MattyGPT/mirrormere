package app.mirrormere.android.ui.screens

import android.net.Uri
import android.widget.Toast
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.itemsIndexed
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.CloudUpload
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.mirrormere.android.data.api.MirrormereApi
import app.mirrormere.android.data.model.AssetSummary
import app.mirrormere.android.sync.MediaUploadHelper
import app.mirrormere.android.ui.components.PhotoGridTile
import app.mirrormere.android.ui.theme.MirrormereColors
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

@Composable
fun InboxScreen(
    api: MirrormereApi,
    baseUrl: String,
    readOnly: Boolean,
    pendingSharedUris: List<Uri>,
    onConsumedSharedUris: () -> Unit,
    onOpenLoupe: (List<AssetSummary>, Int) -> Unit,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var assets by remember { mutableStateOf<List<AssetSummary>>(emptyList()) }
    var totalItems by remember { mutableIntStateOf(0) }
    var loading by remember { mutableStateOf(true) }
    var uploadingText by remember { mutableStateOf<String?>(null) }
    var error by remember { mutableStateOf<String?>(null) }

    suspend fun refreshInbox() {
        loading = true
        error = null
        try {
            val overview = api.getInboxOverview(limit = 90)
            totalItems = overview.totalItems
            assets = overview.groups.flatMap { g -> g.items.map { it.asset } }
        } catch (e: Exception) {
            error = e.message ?: "Failed to load Inbox"
        } finally {
            loading = false
        }
    }

    fun uploadUris(uris: List<Uri>) {
        if (uris.isEmpty() || readOnly) return
        scope.launch {
            var uploaded = 0
            var dupes = 0
            var failed = 0
            uris.forEachIndexed { idx, uri ->
                uploadingText = "Uploading ${idx + 1} of ${uris.size}…"
                try {
                    val res = withContext(Dispatchers.IO) {
                        MediaUploadHelper.uploadUri(context.contentResolver, api, uri)
                    }
                    if (res.status == "duplicate") dupes += 1 else uploaded += 1
                } catch (_: Exception) {
                    failed += 1
                }
            }
            uploadingText = null
            val msg = "Uploaded $uploaded" +
                (if (dupes > 0) " ($dupes already backed up)" else "") +
                (if (failed > 0) ", $failed failed" else "")
            Toast.makeText(context, msg, Toast.LENGTH_LONG).show()
            refreshInbox()
        }
    }

    val mediaPicker = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.PickMultipleVisualMedia(maxItems = 50),
    ) { uris ->
        if (uris.isNotEmpty()) uploadUris(uris)
    }

    LaunchedEffect(Unit) {
        refreshInbox()
    }

    LaunchedEffect(pendingSharedUris) {
        if (pendingSharedUris.isNotEmpty()) {
            val toSend = pendingSharedUris.toList()
            onConsumedSharedUris()
            uploadUris(toSend)
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(MirrormereColors.Bg),
    ) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
            modifier = Modifier
                .fillMaxWidth()
                .background(MirrormereColors.BgElevated)
                .padding(horizontal = 14.dp, vertical = 10.dp),
        ) {
            Column {
                Text("Phone Inbox", fontSize = 18.sp, fontWeight = FontWeight.Bold, color = MirrormereColors.Fg)
                Text(
                    text = uploadingText ?: "%,d items awaiting review".format(totalItems),
                    fontSize = 11.sp,
                    color = if (uploadingText != null) MirrormereColors.Accent else MirrormereColors.FgMuted,
                )
            }
            Row(verticalAlignment = Alignment.CenterVertically) {
                if (!readOnly) {
                    Button(
                        enabled = uploadingText == null,
                        onClick = {
                            mediaPicker.launch(
                                PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.ImageAndVideo)
                            )
                        },
                        colors = ButtonDefaults.buttonColors(
                            containerColor = MirrormereColors.Accent,
                            contentColor = Color(0xFF11121A),
                        ),
                    ) {
                        Icon(Icons.Filled.CloudUpload, null, Modifier.size(16.dp))
                        Spacer(Modifier.size(6.dp))
                        Text("Upload", fontWeight = FontWeight.SemiBold, fontSize = 12.sp)
                    }
                }
                IconButton(onClick = { scope.launch { refreshInbox() } }) {
                    Icon(Icons.Filled.Refresh, "Refresh", tint = MirrormereColors.FgMuted)
                }
            }
        }

        if (loading && assets.isEmpty()) {
            Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                CircularProgressIndicator(color = MirrormereColors.Accent)
            }
        } else if (error != null && assets.isEmpty()) {
            Box(Modifier.fillMaxSize().padding(24.dp), contentAlignment = Alignment.Center) {
                Text(error!!, color = MirrormereColors.Danger)
            }
        } else if (assets.isEmpty()) {
            Box(Modifier.fillMaxSize().padding(24.dp), contentAlignment = Alignment.Center) {
                Text(
                    text = "Inbox is empty! Tap Upload above or share any photo from your Gallery to Mirrormere.",
                    color = MirrormereColors.FgMuted,
                    fontSize = 13.sp,
                )
            }
        } else {
            LazyVerticalGrid(
                columns = GridCells.Fixed(3),
                contentPadding = PaddingValues(4.dp),
                horizontalArrangement = Arrangement.spacedBy(4.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp),
                modifier = Modifier.fillMaxSize(),
            ) {
                itemsIndexed(assets, key = { _, a -> a.id }) { idx, asset ->
                    PhotoGridTile(
                        asset = asset,
                        baseUrl = baseUrl,
                        onClick = { onOpenLoupe(assets, idx) },
                    )
                }
            }
        }
    }
}
