package app.mirrormere.android.ui.screens

import android.net.Uri
import android.widget.Toast
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.itemsIndexed
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.AutoAwesome
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.ChevronRight
import androidx.compose.material.icons.filled.CloudUpload
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.DriveFileMove
import androidx.compose.material.icons.filled.FolderOpen
import androidx.compose.material.icons.filled.LocationOn
import androidx.compose.material.icons.filled.OpenInFull
import androidx.compose.material.icons.filled.RadioButtonUnchecked
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Star
import androidx.compose.material.icons.filled.Visibility
import androidx.compose.material.icons.filled.VisibilityOff
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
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
import app.mirrormere.android.data.api.ApiClientFactory
import app.mirrormere.android.data.api.MirrormereApi
import app.mirrormere.android.data.model.AssetPatchRequest
import app.mirrormere.android.data.model.AssetSummary
import app.mirrormere.android.data.model.CheckHashesRequest
import app.mirrormere.android.data.model.FileAssetsRequest
import app.mirrormere.android.data.model.FileItemRequest
import app.mirrormere.android.data.model.FolderSuggestionOut
import app.mirrormere.android.data.model.InboxEventGroup
import app.mirrormere.android.data.model.InboxIgnoreRequest
import app.mirrormere.android.data.model.LibraryFolderRoot
import app.mirrormere.android.data.model.SuggestFoldersRequest
import app.mirrormere.android.data.model.TrashAssetsRequest
import app.mirrormere.android.sync.MediaUploadHelper
import app.mirrormere.android.ui.components.FolderPickerSheet
import app.mirrormere.android.ui.components.PhotoGridTile
import app.mirrormere.android.ui.theme.MirrormereColors
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

private data class PendingFileTarget(
    val assetIds: List<Long>,
    val suggestion: FolderSuggestionOut?,
)

@OptIn(ExperimentalMaterial3Api::class)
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
    var ignoredCount by remember { mutableIntStateOf(0) }
    var showIgnored by remember { mutableStateOf(false) }
    var loading by remember { mutableStateOf(true) }
    var uploadingText by remember { mutableStateOf<String?>(null) }
    var targetLibId by remember { mutableStateOf<Int?>(null) }
    var cachedFolderRoot by remember { mutableStateOf<LibraryFolderRoot?>(null) }
    var suggestionsByAsset by remember { mutableStateOf<Map<Long, FolderSuggestionOut>>(emptyMap()) }
    var suggesting by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }

    // Drill-down group view + batch selection state
    var openGroupId by remember { mutableStateOf<String?>(null) }
    var selectedIds by remember { mutableStateOf<Set<Long>>(emptySet()) }
    var pendingFileTarget by remember { mutableStateOf<PendingFileTarget?>(null) }
    var showBatchRateSheet by remember { mutableStateOf(false) }
    var showBatchGpsSheet by remember { mutableStateOf(false) }
    var pendingTrashIds by remember { mutableStateOf<List<Long>?>(null) }
    var busyAction by remember { mutableStateOf(false) }

    val openGroup = remember(groups, openGroupId) {
        groups.firstOrNull { it.groupId == openGroupId }
    }

    // Intercept system back gesture when viewing a date group
    BackHandler(enabled = openGroup != null) {
        openGroupId = null
        selectedIds = emptySet()
    }

    suspend fun refreshInbox(showIgnoredOverride: Boolean = showIgnored) {
        loading = true
        error = null
        try {
            val overview = api.getInboxOverview(limit = 120, showIgnored = showIgnoredOverride)
            totalItems = overview.totalItems
            ignoredCount = overview.ignoredCount
            groups = overview.groups
            if (targetLibId == null && overview.mainLibraries.isNotEmpty()) {
                targetLibId = overview.mainLibraries.first().id
            }
            // Keep open group selection valid after filing/trashing/ignoring
            val currentOpen = overview.groups.firstOrNull { it.groupId == openGroupId }
            if (openGroupId != null && currentOpen == null) {
                openGroupId = null
                selectedIds = emptySet()
            } else if (currentOpen != null) {
                val validIds = currentOpen.items.map { it.asset.id }.toSet()
                selectedIds = selectedIds.intersect(validIds)
            }
        } catch (e: Exception) {
            error = e.message ?: "Failed to load Inbox"
        } finally {
            loading = false
        }
    }

    fun ignoreOrRestoreAssets(assetIds: List<Long>, restore: Boolean) {
        if (assetIds.isEmpty() || readOnly) return
        scope.launch {
            busyAction = true
            try {
                val req = InboxIgnoreRequest(assetIds = assetIds)
                val res = if (restore) api.unignoreInboxAssets(req) else api.ignoreInboxAssets(req)
                ignoredCount = res.ignoredCount
                selectedIds = selectedIds - assetIds.toSet()
                Toast.makeText(
                    context,
                    if (restore) {
                        "Restored ${res.count} ${if (res.count == 1) "item" else "items"} to Inbox"
                    } else {
                        "Ignored ${res.count} ${if (res.count == 1) "item" else "items"}"
                    },
                    Toast.LENGTH_SHORT,
                ).show()
                refreshInbox(showIgnored)
            } catch (e: Exception) {
                Toast.makeText(
                    context,
                    "${if (restore) "Restore" else "Ignore"} failed: ${ApiClientFactory.friendlyError(e)}",
                    Toast.LENGTH_LONG,
                ).show()
            } finally {
                busyAction = false
            }
        }
    }

    fun fileAssetsToFolder(
        assetIds: List<Long>,
        libraryId: Int,
        folder: String,
        normalizeFilenames: Boolean,
    ) {
        if (assetIds.isEmpty() || readOnly) return
        scope.launch {
            busyAction = true
            try {
                val fileItems = assetIds.map { id ->
                    FileItemRequest(
                        assetId = id,
                        targetLibraryId = libraryId,
                        targetFolder = folder,
                    )
                }
                val res = api.fileInboxAssets(
                    FileAssetsRequest(items = fileItems, normalizeFilenames = normalizeFilenames),
                )
                Toast.makeText(
                    context,
                    "Filed ${res.movedCount} ${if (res.movedCount == 1) "photo" else "photos"} -> $folder",
                    Toast.LENGTH_SHORT,
                ).show()
                pendingFileTarget = null
                selectedIds = selectedIds - assetIds.toSet()
                // Refresh cached folder tree in case a brand-new folder was created
                cachedFolderRoot = null
                refreshInbox()
            } catch (e: Exception) {
                Toast.makeText(context, "Filing failed: ${ApiClientFactory.friendlyError(e)}", Toast.LENGTH_LONG).show()
            } finally {
                busyAction = false
            }
        }
    }

    fun trashAssets(assetIds: List<Long>) {
        if (assetIds.isEmpty() || readOnly) return
        scope.launch {
            busyAction = true
            try {
                val res = api.trashInboxAssets(TrashAssetsRequest(assetIds = assetIds, confirm = true))
                Toast.makeText(
                    context,
                    "Moved ${res.trashedCount} ${if (res.trashedCount == 1) "item" else "items"} to Trash",
                    Toast.LENGTH_SHORT,
                ).show()
                pendingTrashIds = null
                selectedIds = selectedIds - assetIds.toSet()
                refreshInbox()
            } catch (e: Exception) {
                Toast.makeText(context, "Trash failed: ${ApiClientFactory.friendlyError(e)}", Toast.LENGTH_LONG).show()
            } finally {
                busyAction = false
            }
        }
    }

    fun openFolderPickerFor(assetIds: List<Long>, suggestion: FolderSuggestionOut?) {
        if (assetIds.isEmpty() || readOnly) return
        scope.launch {
            var libId = targetLibId
            if (libId == null) {
                try {
                    val tree = api.getFolderTree()
                    val first = tree.libraries.firstOrNull()
                    if (first != null) {
                        libId = first.libraryId
                        targetLibId = libId
                        cachedFolderRoot = first
                    }
                } catch (_: Exception) {
                }
            }
            if (libId == null) {
                Toast.makeText(context, "No main library configured on server", Toast.LENGTH_SHORT).show()
            } else {
                pendingFileTarget = PendingFileTarget(assetIds = assetIds, suggestion = suggestion)
            }
        }
    }

    fun uploadUris(uris: List<Uri>) {
        if (uris.isEmpty() || readOnly) return
        scope.launch {
            var uploaded = 0
            var dupes = 0
            var failed = 0
            var firstError: String? = null

            // 1. Compute SHA-256 locally and deduplicate within this batch
            val uniqueHashed = mutableListOf<Pair<Uri, String>>()
            val seenLocalHashes = HashSet<String>()
            uris.forEachIndexed { idx, uri ->
                uploadingText = "Checking ${idx + 1} of ${uris.size}…"
                try {
                    val sha = withContext(Dispatchers.IO) {
                        MediaUploadHelper.computeSha256(context.contentResolver, uri)
                    }.lowercase()
                    if (seenLocalHashes.add(sha)) {
                        uniqueHashed.add(uri to sha)
                    } else {
                        dupes += 1
                    }
                } catch (e: Exception) {
                    failed += 1
                    if (firstError == null) firstError = ApiClientFactory.friendlyError(e)
                }
            }

            // 2. Pre-upload SHA-256 check against server so already-backed-up files (e.g. 400 MB
            //    videos) are NEVER streamed over the network needlessly.
            val existingOnServer = HashSet<String>()
            for (chunk in uniqueHashed.chunked(500)) {
                try {
                    val checkResp = api.checkHashes(CheckHashesRequest(chunk.map { it.second }))
                    checkResp.existing.forEach { existingOnServer.add(it.lowercase()) }
                } catch (e: Exception) {
                    // If server is unreachable / errors out, stop before wasting bandwidth
                    uploadingText = null
                    Toast.makeText(
                        context,
                        "Upload check failed: ${ApiClientFactory.friendlyError(e)}",
                        Toast.LENGTH_LONG,
                    ).show()
                    return@launch
                }
            }

            val toUpload = mutableListOf<Pair<Uri, String>>()
            for (entry in uniqueHashed) {
                if (entry.second in existingOnServer) {
                    dupes += 1
                } else {
                    toUpload.add(entry)
                }
            }

            // 3. Stream only truly missing items, reusing precomputed SHA-256
            toUpload.forEachIndexed { idx, (uri, sha) ->
                uploadingText = "Uploading ${idx + 1} of ${toUpload.size}…"
                try {
                    val res = withContext(Dispatchers.IO) {
                        MediaUploadHelper.uploadUri(
                            resolver = context.contentResolver,
                            api = api,
                            uri = uri,
                            precomputedSha256 = sha,
                        )
                    }
                    if (res.status == "duplicate") dupes += 1 else uploaded += 1
                } catch (e: Exception) {
                    failed += 1
                    if (firstError == null) firstError = ApiClientFactory.friendlyError(e)
                }
            }

            uploadingText = null
            val msg = buildString {
                append("Uploaded $uploaded")
                if (dupes > 0) append(" ($dupes already backed up)")
                if (failed > 0) {
                    append(", $failed failed")
                    if (!firstError.isNullOrBlank()) append(": $firstError")
                }
            }
            Toast.makeText(context, msg, Toast.LENGTH_LONG).show()
            if (uploaded > 0) {
                refreshInbox()
            }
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
        if (openGroup != null) {
            // === INBOX DATE GROUP BATCH VIEW ===
            val groupAssets = openGroup.items.map { it.asset }
            val allSelected = groupAssets.isNotEmpty() && selectedIds.size == groupAssets.size
            val firstSuggestion = openGroup.items.firstNotNullOfOrNull { suggestionsByAsset[it.asset.id] }

            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
                modifier = Modifier
                    .fillMaxWidth()
                    .background(MirrormereColors.BgElevated)
                    .padding(horizontal = 6.dp, vertical = 8.dp),
            ) {
                IconButton(
                    onClick = {
                        openGroupId = null
                        selectedIds = emptySet()
                    },
                ) {
                    Icon(Icons.AutoMirrored.Filled.ArrowBack, "Back to Inbox", tint = MirrormereColors.Fg)
                }
                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        text = openGroup.title,
                        color = MirrormereColors.Fg,
                        fontSize = 16.sp,
                        fontWeight = FontWeight.Bold,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    Text(
                        text = "${openGroup.dateLabel} · ${selectedIds.size} of ${groupAssets.size} selected",
                        color = MirrormereColors.Accent,
                        fontSize = 12.sp,
                    )
                }
                TextButton(
                    onClick = {
                        selectedIds = if (allSelected) emptySet() else groupAssets.map { it.id }.toSet()
                    },
                ) {
                    Text(
                        text = if (allSelected) "Clear" else "Select All",
                        color = MirrormereColors.Accent,
                        fontWeight = FontWeight.SemiBold,
                        fontSize = 12.sp,
                    )
                }
            }

            Text(
                text = "Tap photos to select/deselect · tap corner expand icon to view full size",
                color = MirrormereColors.FgMuted,
                fontSize = 11.sp,
                modifier = Modifier
                    .fillMaxWidth()
                    .background(MirrormereColors.BgElevated.copy(alpha = 0.55f))
                    .padding(horizontal = 14.dp, vertical = 5.dp),
            )

            LazyVerticalGrid(
                columns = GridCells.Adaptive(minSize = 110.dp),
                contentPadding = PaddingValues(8.dp),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
                modifier = Modifier.weight(1f).fillMaxWidth(),
            ) {
                itemsIndexed(groupAssets, key = { _, a -> a.id }) { idx, asset ->
                    val isSelected = asset.id in selectedIds
                    Box(
                        modifier = Modifier
                            .aspectRatio(1f)
                            .clip(RoundedCornerShape(8.dp))
                            .border(
                                width = if (isSelected) 2.5.dp else 1.dp,
                                color = if (isSelected) MirrormereColors.Accent else MirrormereColors.Border,
                                shape = RoundedCornerShape(8.dp),
                            ),
                    ) {
                        PhotoGridTile(
                            asset = asset,
                            baseUrl = baseUrl,
                            onClick = {
                                selectedIds = if (isSelected) selectedIds - asset.id else selectedIds + asset.id
                            },
                            modifier = Modifier.fillMaxSize(),
                        )

                        // Selection checkmark badge (top-left)
                        Icon(
                            imageVector = if (isSelected) Icons.Filled.CheckCircle else Icons.Filled.RadioButtonUnchecked,
                            contentDescription = if (isSelected) "Selected" else "Not selected",
                            tint = if (isSelected) MirrormereColors.Accent else Color.White.copy(alpha = 0.85f),
                            modifier = Modifier
                                .align(Alignment.TopStart)
                                .padding(6.dp)
                                .size(22.dp)
                                .background(Color(0x88000000), CircleShape),
                        )

                        // Full-size Loupe button (bottom-right)
                        Box(
                            contentAlignment = Alignment.Center,
                            modifier = Modifier
                                .align(Alignment.BottomEnd)
                                .padding(5.dp)
                                .size(28.dp)
                                .clip(RoundedCornerShape(6.dp))
                                .background(Color(0xAA0C0D12))
                                .clickable { onOpenLoupe(groupAssets, idx) },
                        ) {
                            Icon(
                                imageVector = Icons.Filled.OpenInFull,
                                contentDescription = "Open full size",
                                tint = Color.White,
                                modifier = Modifier.size(15.dp),
                            )
                        }
                    }
                }
            }

            // Bottom Batch Action Bar
            if (!readOnly) {
                val activeIds = selectedIds.toList()
                val hasSelection = activeIds.isNotEmpty() && !busyAction
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    modifier = Modifier
                        .fillMaxWidth()
                        .background(MirrormereColors.BgElevated)
                        .border(1.dp, MirrormereColors.Border)
                        .padding(horizontal = 10.dp, vertical = 8.dp),
                ) {
                    Button(
                        enabled = hasSelection,
                        onClick = { openFolderPickerFor(activeIds, firstSuggestion) },
                        colors = ButtonDefaults.buttonColors(
                            containerColor = MirrormereColors.Success,
                            contentColor = Color(0xFF11121A),
                        ),
                        modifier = Modifier.weight(1.3f),
                    ) {
                        Icon(Icons.Filled.DriveFileMove, null, Modifier.size(16.dp))
                        Spacer(Modifier.size(4.dp))
                        Text("File (${activeIds.size})", fontWeight = FontWeight.SemiBold, fontSize = 12.sp)
                    }
                    OutlinedButton(
                        enabled = hasSelection,
                        onClick = { showBatchRateSheet = true },
                        contentPadding = PaddingValues(horizontal = 10.dp, vertical = 6.dp),
                    ) {
                        Icon(Icons.Filled.Star, null, Modifier.size(15.dp), tint = MirrormereColors.Warning)
                        Spacer(Modifier.size(3.dp))
                        Text("Rate", fontSize = 12.sp)
                    }
                    OutlinedButton(
                        enabled = hasSelection,
                        onClick = { showBatchGpsSheet = true },
                        contentPadding = PaddingValues(horizontal = 10.dp, vertical = 6.dp),
                    ) {
                        Icon(Icons.Filled.LocationOn, null, Modifier.size(15.dp), tint = MirrormereColors.Accent)
                        Spacer(Modifier.size(3.dp))
                        Text("GPS", fontSize = 12.sp)
                    }
                    IconButton(
                        enabled = hasSelection,
                        onClick = { ignoreOrRestoreAssets(activeIds, restore = showIgnored) },
                    ) {
                        Icon(
                            if (showIgnored) Icons.Filled.Visibility else Icons.Filled.VisibilityOff,
                            if (showIgnored) "Restore selected" else "Ignore selected",
                            tint = if (hasSelection) MirrormereColors.Accent else MirrormereColors.FgMuted,
                        )
                    }
                    IconButton(
                        enabled = hasSelection,
                        onClick = { pendingTrashIds = activeIds },
                    ) {
                        Icon(
                            Icons.Filled.Delete,
                            "Trash selected",
                            tint = if (hasSelection) MirrormereColors.Danger else MirrormereColors.FgMuted,
                        )
                    }
                }
            }
        } else {
            // === MAIN INBOX EVENT GROUPS LIST ===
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
                        text = uploadingText
                            ?: if (showIgnored) {
                                "Viewing %,d ignored items".format(totalItems)
                            } else {
                                "%,d items awaiting filing · tap any date to batch-action".format(totalItems)
                            },
                        fontSize = 11.sp,
                        color = if (uploadingText != null || showIgnored) MirrormereColors.Accent else MirrormereColors.FgMuted,
                    )
                }
                Row(verticalAlignment = Alignment.CenterVertically) {
                    if (!readOnly) {
                        Button(
                            enabled = uploadingText == null,
                            onClick = {
                                mediaPicker.launch(
                                    PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.ImageAndVideo),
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

            // Show Ignored toggle + Smart AI Folder Filing Banner
            if (!readOnly && (groups.isNotEmpty() || ignoredCount > 0 || showIgnored)) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    modifier = Modifier
                        .fillMaxWidth()
                        .background(MirrormereColors.Accent.copy(alpha = 0.08f))
                        .padding(horizontal = 12.dp, vertical = 6.dp),
                ) {
                    if (ignoredCount > 0 || showIgnored) {
                        FilterChip(
                            selected = showIgnored,
                            onClick = {
                                val next = !showIgnored
                                showIgnored = next
                                openGroupId = null
                                selectedIds = emptySet()
                                scope.launch { refreshInbox(next) }
                            },
                            leadingIcon = {
                                Icon(
                                    if (showIgnored) Icons.Filled.Visibility else Icons.Filled.VisibilityOff,
                                    null,
                                    Modifier.size(15.dp),
                                )
                            },
                            label = {
                                Text(
                                    if (showIgnored) "Ignored ($ignoredCount)" else "Show Ignored ($ignoredCount)",
                                    fontSize = 11.sp,
                                )
                            },
                        )
                    } else {
                        Text(
                            text = "AI Smart Filing or pick any folder",
                            fontSize = 12.sp,
                            color = MirrormereColors.FgMuted,
                            modifier = Modifier.weight(1f),
                        )
                    }
                    Spacer(Modifier.weight(1f))
                    if (groups.isNotEmpty() && !showIgnored) {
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
                                        Toast.makeText(context, "Suggest failed: ${ApiClientFactory.friendlyError(e)}", Toast.LENGTH_LONG).show()
                                    } finally {
                                        suggesting = false
                                    }
                                }
                            },
                        ) {
                            Icon(Icons.Filled.AutoAwesome, null, Modifier.size(15.dp), tint = MirrormereColors.Warning)
                            Spacer(Modifier.size(5.dp))
                            Text(if (suggesting) "Analyzing…" else "Suggest", fontSize = 12.sp)
                        }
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
                        val groupIds = groupAssets.map { it.id }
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
                            // Tappable Date/Event Header -> opens Group Batch View with all items pre-selected!
                            Row(
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.SpaceBetween,
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .clip(RoundedCornerShape(8.dp))
                                    .clickable {
                                        openGroupId = group.groupId
                                        selectedIds = groupIds.toSet()
                                    }
                                    .padding(vertical = 2.dp),
                            ) {
                                Column(modifier = Modifier.weight(1f)) {
                                    Text(
                                        text = group.title,
                                        fontSize = 15.sp,
                                        fontWeight = FontWeight.SemiBold,
                                        color = MirrormereColors.Fg,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                    )
                                    Text(
                                        text = buildString {
                                            append("${group.dateLabel} · ${group.itemCount} ${if (group.itemCount == 1) "item" else "items"}")
                                            if (!group.locationLabel.isNullOrBlank()) {
                                                append(" · ${group.locationLabel}")
                                            }
                                        },
                                        fontSize = 11.sp,
                                        color = MirrormereColors.FgMuted,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                    )
                                }
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    Text(
                                        text = "Select & Act",
                                        fontSize = 11.sp,
                                        color = MirrormereColors.Accent,
                                        fontWeight = FontWeight.Medium,
                                    )
                                    Icon(
                                        Icons.Filled.ChevronRight,
                                        contentDescription = "Open group",
                                        tint = MirrormereColors.Accent,
                                        modifier = Modifier.size(18.dp),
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

                            // Action strip: either AI Suggestion + Choose Folder, or Choose Folder + Trash
                            if (!readOnly) {
                                if (firstSuggestion != null && targetLibId != null) {
                                    Column(
                                        verticalArrangement = Arrangement.spacedBy(8.dp),
                                        modifier = Modifier
                                            .fillMaxWidth()
                                            .clip(RoundedCornerShape(8.dp))
                                            .background(MirrormereColors.Success.copy(alpha = 0.09f))
                                            .border(1.dp, MirrormereColors.Success.copy(alpha = 0.35f), RoundedCornerShape(8.dp))
                                            .padding(10.dp),
                                    ) {
                                        Column {
                                            Text(
                                                text = "Suggested: ${firstSuggestion.suggestedFolder}",
                                                fontSize = 12.sp,
                                                fontWeight = FontWeight.SemiBold,
                                                color = MirrormereColors.Fg,
                                            )
                                            Text(firstSuggestion.reason, fontSize = 11.sp, color = MirrormereColors.FgMuted)
                                        }
                                        Row(
                                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                                            modifier = Modifier.fillMaxWidth(),
                                        ) {
                                            Button(
                                                enabled = !busyAction,
                                                onClick = {
                                                    fileAssetsToFolder(
                                                        assetIds = groupIds,
                                                        libraryId = targetLibId!!,
                                                        folder = firstSuggestion.suggestedFolder,
                                                        normalizeFilenames = false,
                                                    )
                                                },
                                                colors = ButtonDefaults.buttonColors(
                                                    containerColor = MirrormereColors.Success,
                                                    contentColor = Color(0xFF11121A),
                                                ),
                                                modifier = Modifier.weight(1f),
                                            ) {
                                                Icon(Icons.Filled.DriveFileMove, null, Modifier.size(15.dp))
                                                Spacer(Modifier.size(4.dp))
                                                Text("Accept & File", fontWeight = FontWeight.SemiBold, fontSize = 12.sp)
                                            }
                                            OutlinedButton(
                                                enabled = !busyAction,
                                                onClick = { openFolderPickerFor(groupIds, firstSuggestion) },
                                            ) {
                                                Icon(Icons.Filled.FolderOpen, null, Modifier.size(15.dp))
                                                Spacer(Modifier.size(4.dp))
                                                Text("Other Folder…", fontSize = 12.sp)
                                            }
                                        }
                                    }
                                } else {
                                    Row(
                                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                                        verticalAlignment = Alignment.CenterVertically,
                                        modifier = Modifier.fillMaxWidth(),
                                    ) {
                                        OutlinedButton(
                                            enabled = !busyAction,
                                            onClick = { openFolderPickerFor(groupIds, null) },
                                            modifier = Modifier.weight(1f),
                                        ) {
                                            Icon(Icons.Filled.FolderOpen, null, Modifier.size(15.dp))
                                            Spacer(Modifier.size(5.dp))
                                            Text("File to Folder…", fontSize = 12.sp)
                                        }
                                        OutlinedButton(
                                            enabled = !busyAction,
                                            onClick = {
                                                openGroupId = group.groupId
                                                selectedIds = groupIds.toSet()
                                            },
                                        ) {
                                            Text("Review All", fontSize = 12.sp)
                                        }
                                        IconButton(
                                            enabled = !busyAction,
                                            onClick = { ignoreOrRestoreAssets(groupIds, restore = showIgnored) },
                                        ) {
                                            Icon(
                                                if (showIgnored) Icons.Filled.Visibility else Icons.Filled.VisibilityOff,
                                                if (showIgnored) "Restore group" else "Ignore group",
                                                tint = if (showIgnored) MirrormereColors.Accent else MirrormereColors.FgMuted,
                                            )
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    // === FULL FOLDER PICKER SHEET (Browse tree, search, AI alternatives, or create new folder) ===
    val fileTarget = pendingFileTarget
    val resolvedTargetLib = targetLibId
    if (fileTarget != null && resolvedTargetLib != null) {
        FolderPickerSheet(
            api = api,
            targetLibraryId = resolvedTargetLib,
            itemCount = fileTarget.assetIds.size,
            initialSuggestion = fileTarget.suggestion,
            cachedRoot = cachedFolderRoot,
            onLoadedRoot = { cachedFolderRoot = it },
            onDismiss = { pendingFileTarget = null },
            onConfirm = { libId, folder, normalize ->
                fileAssetsToFolder(
                    assetIds = fileTarget.assetIds,
                    libraryId = libId,
                    folder = folder,
                    normalizeFilenames = normalize,
                )
            },
        )
    }

    // === BATCH RATE SHEET ===
    if (showBatchRateSheet) {
        val activeIds = selectedIds.toList()
        ModalBottomSheet(
            onDismissRequest = { showBatchRateSheet = false },
            containerColor = MirrormereColors.BgElevated,
        ) {
            Column(
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(12.dp),
                modifier = Modifier.fillMaxWidth().padding(20.dp).padding(bottom = 20.dp),
            ) {
                Text(
                    text = "Rate ${activeIds.size} Selected Photos",
                    color = MirrormereColors.Fg,
                    fontSize = 16.sp,
                    fontWeight = FontWeight.Bold,
                )
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    (1..5).forEach { stars ->
                        OutlinedButton(
                            onClick = {
                                scope.launch {
                                    var updated = 0
                                    activeIds.forEach { id ->
                                        try {
                                            api.patchAsset(id, AssetPatchRequest(rating = stars))
                                            updated += 1
                                        } catch (_: Exception) {
                                        }
                                    }
                                    Toast.makeText(context, "Rated $updated photos $stars★", Toast.LENGTH_SHORT).show()
                                    showBatchRateSheet = false
                                    refreshInbox()
                                }
                            },
                        ) {
                            Text("$stars★", color = MirrormereColors.Warning, fontWeight = FontWeight.Bold)
                        }
                    }
                }
            }
        }
    }

    // === BATCH GPS PICKER DIALOG (Full-screen so keyboard & map panning work smoothly) ===
    if (showBatchGpsSheet) {
        val activeIds = selectedIds.toList()
        GpsTagDialog(
            assetIds = activeIds,
            api = api,
            baseUrl = baseUrl,
            onDismiss = { showBatchGpsSheet = false },
            onTagged = { label ->
                Toast.makeText(context, "Tagged ${activeIds.size} photos -> $label", Toast.LENGTH_LONG).show()
                showBatchGpsSheet = false
                scope.launch { refreshInbox() }
            },
        )
    }

    // === CONFIRM TRASH DIALOG ===
    val trashIds = pendingTrashIds
    if (trashIds != null) {
        AlertDialog(
            onDismissRequest = { pendingTrashIds = null },
            containerColor = MirrormereColors.BgElevated,
            title = { Text("Move to Trash?", color = MirrormereColors.Fg, fontWeight = FontWeight.Bold) },
            text = {
                Text(
                    "Move ${trashIds.size} inbox ${if (trashIds.size == 1) "photo" else "photos"} to your desktop Trash?",
                    color = MirrormereColors.FgMuted,
                )
            },
            confirmButton = {
                Button(
                    onClick = { trashAssets(trashIds) },
                    colors = ButtonDefaults.buttonColors(containerColor = MirrormereColors.Danger),
                ) {
                    Text("Move to Trash", color = Color.White)
                }
            },
            dismissButton = {
                TextButton(onClick = { pendingTrashIds = null }) {
                    Text("Cancel", color = MirrormereColors.FgMuted)
                }
            },
        )
    }
}
