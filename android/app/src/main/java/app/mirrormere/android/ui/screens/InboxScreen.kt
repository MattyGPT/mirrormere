package app.mirrormere.android.ui.screens

import android.net.Uri
import android.widget.Toast
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.border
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
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.AutoAwesome
import androidx.compose.material.icons.filled.CloudUpload
import androidx.compose.material.icons.filled.DriveFileMove
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.OutlinedButton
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
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.mirrormere.android.data.api.MirrormereApi
import app.mirrormere.android.data.model.AssetSummary
import app.mirrormere.android.data.model.FileAssetsRequest
import app.mirrormere.android.data.model.FileItemRequest
import app.mirrormere.android.data.model.FolderSuggestionOut
import app.mirrormere.android.data.model.InboxEventGroup
import app.mirrormere.android.data.model.SuggestFoldersRequest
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
    var groups by remember { mutableStateOf<List<InboxEventGroup>>(emptyList()) }
    var totalItems by remember { mutableIntStateOf(0) }
    var loading by remember { mutableStateOf(true) }
    var uploadingText by remember { mutableStateOf<String?>(null) }
    var targetLibId by remember { mutableStateOf<Int?>(null) }
    var suggestionsByAsset by remember { mutableStateOf<Map<Long, FolderSuggestionOut>>(emptyMap()) }
    var suggesting by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }

    suspend fun refreshInbox() {
        loading = true
        error = null
        try {
            val overview = api.getInboxOverview(limit = 90)
            totalItems = overview.totalItems
            groups = overview.groups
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
            Column(modifier = Modifier.weight(1f)) {
                Text("Phone Inbox", fontSize = 18.sp, fontWeight = FontWeight.Bold, color = MirrormereColors.Fg)
                Text(
                    text = uploadingText ?: "%,d items awaiting filing".format(totalItems),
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

        // Smart AI Folder Filing Banner
        if (!readOnly && groups.isNotEmpty()) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
                modifier = Modifier
                    .fillMaxWidth()
                    .background(MirrormereColors.Accent.copy(alpha = 0.08f))
                    .padding(horizontal = 12.dp, vertical = 8.dp),
            ) {
                Text(
                    text = "AI Smart Filing proposes main library folders",
                    fontSize = 12.sp,
                    color = MirrormereColors.FgMuted,
                    modifier = Modifier.weight(1f),
                )
                OutlinedButton(
                    enabled = !suggesting,
                    onClick = {
                        scope.launch {
                            suggesting = true
                            try {
                                val ids = groups.flatMap { g -> g.items.map { it.asset.id } }.take(120)
                                val res = api.suggestInboxFolders(SuggestFoldersRequest(ids))
                                targetLibId = res.targetLibraryId
                                suggestionsByAsset = res.suggestions.associateBy { it.assetId }
                                Toast.makeText(
                                    context,
                                    "Suggested folders for ${res.suggestions.size} items!",
                                    Toast.LENGTH_SHORT,
                                ).show()
                            } catch (e: Exception) {
                                Toast.makeText(context, "Suggest failed: ${e.message}", Toast.LENGTH_SHORT).show()
                            } finally {
                                suggesting = false
                            }
                        }
                    },
                ) {
                    Icon(Icons.Filled.AutoAwesome, null, Modifier.size(15.dp), tint = MirrormereColors.Warning)
                    Spacer(Modifier.size(5.dp))
                    Text(if (suggesting) "Analyzing…" else "Suggest Folders", fontSize = 12.sp)
                }
            }
        }

        if (loading && groups.isEmpty()) {
            Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                CircularProgressIndicator(color = MirrormereColors.Accent)
            }
        } else if (error != null && groups.isEmpty()) {
            Box(Modifier.fillMaxSize().padding(24.dp), contentAlignment = Alignment.Center) {
                Text(error!!, color = MirrormereColors.Danger)
            }
        } else if (groups.isEmpty()) {
            Box(Modifier.fillMaxSize().padding(24.dp), contentAlignment = Alignment.Center) {
                Text(
                    text = "Inbox is empty! Tap Upload above or share any photo from your Gallery to Mirrormere.",
                    color = MirrormereColors.FgMuted,
                    fontSize = 13.sp,
                )
            }
        } else {
            LazyColumn(
                contentPadding = PaddingValues(12.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
                modifier = Modifier.fillMaxSize(),
            ) {
                items(groups, key = { it.groupId }) { group ->
                    val groupAssets = group.items.map { it.asset }
                    val firstSuggestion = group.items.firstNotNullOfOrNull { suggestionsByAsset[it.asset.id] }

                    Column(
                        verticalArrangement = Arrangement.spacedBy(8.dp),
                        modifier = Modifier
                            .fillMaxWidth()
                            .clip(RoundedCornerShape(12.dp))
                            .background(MirrormereColors.BgElevated)
                            .border(1.dp, MirrormereColors.Border, RoundedCornerShape(12.dp))
                            .padding(12.dp),
                    ) {
                        Row(
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.SpaceBetween,
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Column(modifier = Modifier.weight(1f)) {
                                Text(
                                    text = group.title,
                                    fontSize = 14.sp,
                                    fontWeight = FontWeight.SemiBold,
                                    color = MirrormereColors.Fg,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                )
                                Text(
                                    text = "${group.dateLabel} · ${group.itemCount} items",
                                    fontSize = 11.sp,
                                    color = MirrormereColors.FgMuted,
                                )
                            }
                        }

                        LazyRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                            itemsIndexed(groupAssets, key = { _, a -> a.id }) { idx, asset ->
                                PhotoGridTile(
                                    asset = asset,
                                    baseUrl = baseUrl,
                                    onClick = { onOpenLoupe(groupAssets, idx) },
                                    modifier = Modifier.size(96.dp),
                                )
                            }
                        }

                        if (!readOnly && firstSuggestion != null && targetLibId != null) {
                            Row(
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.SpaceBetween,
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .clip(RoundedCornerShape(8.dp))
                                    .background(MirrormereColors.Success.copy(alpha = 0.1f))
                                    .border(1.dp, MirrormereColors.Success.copy(alpha = 0.35f), RoundedCornerShape(8.dp))
                                    .padding(10.dp),
                            ) {
                                Column(modifier = Modifier.weight(1f).padding(end = 8.dp)) {
                                    Text(
                                        text = "-> ${firstSuggestion.suggestedFolder}",
                                        fontSize = 12.sp,
                                        fontWeight = FontWeight.SemiBold,
                                        color = MirrormereColors.Fg,
                                    )
                                    Text(firstSuggestion.reason, fontSize = 11.sp, color = MirrormereColors.FgMuted)
                                }
                                Button(
                                    onClick = {
                                        scope.launch {
                                            try {
                                                val fileItems = group.items.map { item ->
                                                    val s = suggestionsByAsset[item.asset.id] ?: firstSuggestion
                                                    FileItemRequest(
                                                        assetId = item.asset.id,
                                                        targetLibraryId = targetLibId!!,
                                                        targetFolder = s.suggestedFolder,
                                                    )
                                                }
                                                val res = api.fileInboxAssets(FileAssetsRequest(fileItems))
                                                Toast.makeText(
                                                    context,
                                                    "Filed ${res.movedCount} photos -> ${firstSuggestion.suggestedFolder}",
                                                    Toast.LENGTH_SHORT,
                                                ).show()
                                                refreshInbox()
                                            } catch (e: Exception) {
                                                Toast.makeText(context, "Filing failed: ${e.message}", Toast.LENGTH_SHORT).show()
                                            }
                                        }
                                    },
                                    colors = ButtonDefaults.buttonColors(
                                        containerColor = MirrormereColors.Success,
                                        contentColor = Color(0xFF11121A),
                                    ),
                                ) {
                                    Icon(Icons.Filled.DriveFileMove, null, Modifier.size(16.dp))
                                    Spacer(Modifier.size(4.dp))
                                    Text("File", fontWeight = FontWeight.SemiBold, fontSize = 12.sp)
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
