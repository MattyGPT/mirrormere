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
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.itemsIndexed
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.automirrored.filled.DriveFileMove
import androidx.compose.material.icons.filled.AutoAwesome
import androidx.compose.material.icons.filled.Bolt
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.ChevronRight
import androidx.compose.material.icons.filled.CloudUpload
import androidx.compose.material.icons.filled.Delete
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
import androidx.compose.material3.FilterChipDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.derivedStateOf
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
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import app.mirrormere.android.data.api.MirrormereApi
import app.mirrormere.android.data.model.AssetSummary
import app.mirrormere.android.data.model.FolderSuggestionOut
import app.mirrormere.android.ui.components.FolderPickerSheet
import app.mirrormere.android.ui.components.PhotoGridTile
import app.mirrormere.android.ui.theme.MirrormereColors
import app.mirrormere.android.ui.viewmodel.InboxViewModel

private data class PendingFileTarget(
    val assetIds: List<Long>,
    val suggestion: FolderSuggestionOut?,
)

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun InboxScreen(
    viewModel: InboxViewModel,
    api: MirrormereApi,
    baseUrl: String,
    readOnly: Boolean,
    pendingSharedUris: List<Uri>,
    onConsumedSharedUris: () -> Unit,
    onOpenLoupe: (List<AssetSummary>, Int) -> Unit,
) {
    val context = LocalContext.current
    val listState = rememberLazyListState()

    val groups by viewModel.groups.collectAsStateWithLifecycle()
    val totalItems by viewModel.totalItems.collectAsStateWithLifecycle()
    val ignoredCount by viewModel.ignoredCount.collectAsStateWithLifecycle()
    val showIgnored by viewModel.showIgnored.collectAsStateWithLifecycle()
    val immediateTrashEnabled by viewModel.immediateTrashEnabled.collectAsStateWithLifecycle()
    val hasMore by viewModel.hasMore.collectAsStateWithLifecycle()
    val loading by viewModel.loading.collectAsStateWithLifecycle()
    val loadingMore by viewModel.loadingMore.collectAsStateWithLifecycle()
    val uploadingText by viewModel.uploadingText.collectAsStateWithLifecycle()
    val targetLibId by viewModel.targetLibId.collectAsStateWithLifecycle()
    val cachedFolderRoot by viewModel.cachedFolderRoot.collectAsStateWithLifecycle()
    val suggestionsByAsset by viewModel.suggestionsByAsset.collectAsStateWithLifecycle()
    val suggesting by viewModel.suggesting.collectAsStateWithLifecycle()
    val openGroupId by viewModel.openGroupId.collectAsStateWithLifecycle()
    val selectedIds by viewModel.selectedIds.collectAsStateWithLifecycle()
    val stagedTrashIds by viewModel.stagedTrashIds.collectAsStateWithLifecycle()
    val busyAction by viewModel.busyAction.collectAsStateWithLifecycle()
    val error by viewModel.error.collectAsStateWithLifecycle()

    var pendingFileTarget by remember { mutableStateOf<PendingFileTarget?>(null) }
    var showBatchRateSheet by remember { mutableStateOf(false) }
    var showBatchGpsSheet by remember { mutableStateOf(false) }
    var pendingTrashIds by remember { mutableStateOf<List<Long>?>(null) }

    val openGroup = remember(groups, openGroupId) {
        groups.firstOrNull { it.groupId == openGroupId }
    }

    BackHandler(enabled = openGroup != null) {
        viewModel.closeGroup()
    }

    fun toast(msg: String, longDuration: Boolean = false) {
        Toast.makeText(context, msg, if (longDuration) Toast.LENGTH_LONG else Toast.LENGTH_SHORT).show()
    }

    fun openFolderPickerFor(assetIds: List<Long>, suggestion: FolderSuggestionOut?) {
        if (assetIds.isEmpty() || readOnly) return
        viewModel.ensureTargetLibraryId { libId ->
            if (libId == null) {
                toast("No main library configured on server")
            } else {
                pendingFileTarget = PendingFileTarget(assetIds = assetIds, suggestion = suggestion)
            }
        }
    }

    fun handleTrashTap(assetIds: List<Long>) {
        if (assetIds.isEmpty() || readOnly) return
        if (immediateTrashEnabled) {
            // Immediate Trash (skip staging & confirmation dialog)
            viewModel.trashAssets(assetIds, immediateLabel = true) { msg ->
                toast(msg, longDuration = msg.contains("failed", ignoreCase = true))
            }
        } else {
            // Safe staged mode: stage items for batch review & confirmation
            viewModel.stageForTrash(assetIds)
            toast("Staged ${assetIds.size} ${if (assetIds.size == 1) "item" else "items"} for Trash")
        }
    }

    val mediaPicker = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.PickMultipleVisualMedia(maxItems = 50),
    ) { uris ->
        if (uris.isNotEmpty() && !readOnly) {
            viewModel.uploadUris(context.contentResolver, uris) { msg ->
                toast(msg, longDuration = true)
            }
        }
    }

    LaunchedEffect(pendingSharedUris) {
        if (pendingSharedUris.isNotEmpty()) {
            val toSend = pendingSharedUris.toList()
            onConsumedSharedUris()
            if (!readOnly) {
                viewModel.uploadUris(context.contentResolver, toSend) { msg ->
                    toast(msg, longDuration = true)
                }
            }
        }
    }

    // Infinite offset pagination trigger when scrolling Inbox groups
    val shouldLoadMore by remember(groups.size, hasMore, loadingMore, loading) {
        derivedStateOf {
            val lastVisible = listState.layoutInfo.visibleItemsInfo.lastOrNull()?.index ?: 0
            groups.isNotEmpty() && lastVisible >= groups.size - 3 && hasMore && !loadingMore && !loading
        }
    }
    LaunchedEffect(shouldLoadMore) {
        if (shouldLoadMore) viewModel.loadMoreInbox()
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
                IconButton(onClick = { viewModel.closeGroup() }) {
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
                        viewModel.setSelection(
                            if (allSelected) emptySet() else groupAssets.map { it.id }.toSet(),
                        )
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

            // Immediate Trash (skip staging) toggle bar inside group view
            if (!readOnly) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                    modifier = Modifier
                        .fillMaxWidth()
                        .background(MirrormereColors.BgElevated.copy(alpha = 0.55f))
                        .padding(horizontal = 12.dp, vertical = 4.dp),
                ) {
                    Text(
                        text = if (immediateTrashEnabled) {
                            "Immediate Trash ON — trash skips staging"
                        } else {
                            "Tap photos to select · expand corner for full size"
                        },
                        color = if (immediateTrashEnabled) MirrormereColors.Danger else MirrormereColors.FgMuted,
                        fontSize = 11.sp,
                        modifier = Modifier.weight(1f),
                    )
                    FilterChip(
                        selected = immediateTrashEnabled,
                        onClick = { viewModel.setImmediateTrashEnabled(!immediateTrashEnabled) },
                        leadingIcon = { Icon(Icons.Filled.Bolt, null, Modifier.size(14.dp)) },
                        label = { Text("Immediate Trash", fontSize = 11.sp) },
                        colors = FilterChipDefaults.filterChipColors(
                            selectedContainerColor = MirrormereColors.Danger.copy(alpha = 0.25f),
                            selectedLabelColor = MirrormereColors.Danger,
                            selectedLeadingIconColor = MirrormereColors.Danger,
                        ),
                    )
                }
            }

            // Staged Trash Review Banner (when Immediate Trash is OFF and items are staged)
            if (!readOnly && !immediateTrashEnabled && stagedTrashIds.isNotEmpty()) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                    modifier = Modifier
                        .fillMaxWidth()
                        .background(MirrormereColors.Danger.copy(alpha = 0.15f))
                        .border(1.dp, MirrormereColors.Danger.copy(alpha = 0.45f))
                        .padding(horizontal = 12.dp, vertical = 6.dp),
                ) {
                    Text(
                        text = "${stagedTrashIds.size} staged for Trash",
                        color = MirrormereColors.Danger,
                        fontSize = 12.sp,
                        fontWeight = FontWeight.SemiBold,
                    )
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        TextButton(onClick = { viewModel.clearStagedTrash() }) {
                            Text("Clear", color = MirrormereColors.FgMuted, fontSize = 12.sp)
                        }
                        Button(
                            enabled = !busyAction,
                            onClick = { pendingTrashIds = stagedTrashIds.toList() },
                            colors = ButtonDefaults.buttonColors(containerColor = MirrormereColors.Danger),
                            contentPadding = PaddingValues(horizontal = 10.dp, vertical = 4.dp),
                        ) {
                            Text("Confirm Trash", color = Color.White, fontSize = 12.sp, fontWeight = FontWeight.SemiBold)
                        }
                    }
                }
            }

            LazyVerticalGrid(
                columns = GridCells.Adaptive(minSize = 110.dp),
                contentPadding = PaddingValues(8.dp),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
                modifier = Modifier.weight(1f).fillMaxWidth(),
            ) {
                itemsIndexed(groupAssets, key = { _, a -> a.id }) { idx, asset ->
                    val isSelected = asset.id in selectedIds
                    val isStagedTrash = asset.id in stagedTrashIds
                    Box(
                        modifier = Modifier
                            .aspectRatio(1f)
                            .clip(RoundedCornerShape(8.dp))
                            .border(
                                width = if (isSelected || isStagedTrash) 2.5.dp else 1.dp,
                                color = when {
                                    isStagedTrash -> MirrormereColors.Danger
                                    isSelected -> MirrormereColors.Accent
                                    else -> MirrormereColors.Border
                                },
                                shape = RoundedCornerShape(8.dp),
                            ),
                    ) {
                        PhotoGridTile(
                            asset = asset,
                            baseUrl = baseUrl,
                            onClick = {
                                if (isStagedTrash) {
                                    viewModel.unstageFromTrash(listOf(asset.id))
                                } else {
                                    viewModel.toggleSelection(asset.id)
                                }
                            },
                            modifier = Modifier.fillMaxSize(),
                        )

                        // Selection or Staged-Trash badge (top-left)
                        if (isStagedTrash) {
                            Row(
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(2.dp),
                                modifier = Modifier
                                    .align(Alignment.TopStart)
                                    .padding(5.dp)
                                    .clip(RoundedCornerShape(6.dp))
                                    .background(MirrormereColors.Danger)
                                    .padding(horizontal = 5.dp, vertical = 2.dp),
                            ) {
                                Icon(Icons.Filled.Delete, "Staged Trash", tint = Color.White, modifier = Modifier.size(12.dp))
                                Text("Trash", color = Color.White, fontSize = 9.sp, fontWeight = FontWeight.Bold)
                            }
                        } else {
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
                        }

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
                        Icon(Icons.AutoMirrored.Filled.DriveFileMove, null, Modifier.size(16.dp))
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
                        onClick = {
                            viewModel.ignoreOrRestoreAssets(activeIds, restore = showIgnored) { msg ->
                                toast(msg, longDuration = msg.contains("failed", ignoreCase = true))
                            }
                        },
                    ) {
                        Icon(
                            if (showIgnored) Icons.Filled.Visibility else Icons.Filled.VisibilityOff,
                            if (showIgnored) "Restore selected" else "Ignore selected",
                            tint = if (hasSelection) MirrormereColors.Accent else MirrormereColors.FgMuted,
                        )
                    }
                    IconButton(
                        enabled = hasSelection,
                        onClick = { handleTrashTap(activeIds) },
                    ) {
                        Icon(
                            Icons.Filled.Delete,
                            if (immediateTrashEnabled) "Trash selected immediately" else "Stage selected for Trash",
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
                    IconButton(onClick = { viewModel.refreshInbox() }) {
                        Icon(Icons.Filled.Refresh, "Refresh", tint = MirrormereColors.FgMuted)
                    }
                }
            }

            // Control strip: Show Ignored + Immediate Trash (skip staging) + AI Suggest
            if (!readOnly && (groups.isNotEmpty() || ignoredCount > 0 || showIgnored)) {
                LazyRow(
                    verticalAlignment = Alignment.CenterVertically,
                    contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    modifier = Modifier
                        .fillMaxWidth()
                        .background(MirrormereColors.Accent.copy(alpha = 0.08f)),
                ) {
                    item(key = "__immediate_trash__") {
                        FilterChip(
                            selected = immediateTrashEnabled,
                            onClick = { viewModel.setImmediateTrashEnabled(!immediateTrashEnabled) },
                            leadingIcon = { Icon(Icons.Filled.Bolt, null, Modifier.size(15.dp)) },
                            label = {
                                Text(
                                    if (immediateTrashEnabled) "Immediate Trash: ON" else "Immediate Trash (skip staging)",
                                    fontSize = 11.sp,
                                )
                            },
                            colors = FilterChipDefaults.filterChipColors(
                                selectedContainerColor = MirrormereColors.Danger.copy(alpha = 0.25f),
                                selectedLabelColor = MirrormereColors.Danger,
                                selectedLeadingIconColor = MirrormereColors.Danger,
                            ),
                        )
                    }
                    if (ignoredCount > 0 || showIgnored) {
                        item(key = "__show_ignored__") {
                            FilterChip(
                                selected = showIgnored,
                                onClick = { viewModel.toggleShowIgnored() },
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
                        }
                    }
                    if (groups.isNotEmpty() && !showIgnored) {
                        item(key = "__suggest__") {
                            OutlinedButton(
                                enabled = !suggesting,
                                onClick = {
                                    viewModel.suggestFoldersForLoadedGroups { msg -> toast(msg) }
                                },
                                contentPadding = PaddingValues(horizontal = 10.dp, vertical = 4.dp),
                            ) {
                                Icon(Icons.Filled.AutoAwesome, null, Modifier.size(15.dp), tint = MirrormereColors.Warning)
                                Spacer(Modifier.size(5.dp))
                                Text(if (suggesting) "Analyzing…" else "Suggest Folders", fontSize = 11.sp)
                            }
                        }
                    }
                }
            }

            // Staged Trash summary bar on main Inbox list too
            if (!readOnly && !immediateTrashEnabled && stagedTrashIds.isNotEmpty()) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                    modifier = Modifier
                        .fillMaxWidth()
                        .background(MirrormereColors.Danger.copy(alpha = 0.15f))
                        .border(1.dp, MirrormereColors.Danger.copy(alpha = 0.45f))
                        .padding(horizontal = 12.dp, vertical = 6.dp),
                ) {
                    Text(
                        text = "${stagedTrashIds.size} items staged for Trash",
                        color = MirrormereColors.Danger,
                        fontSize = 12.sp,
                        fontWeight = FontWeight.SemiBold,
                    )
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        TextButton(onClick = { viewModel.clearStagedTrash() }) {
                            Text("Clear", color = MirrormereColors.FgMuted, fontSize = 12.sp)
                        }
                        Button(
                            enabled = !busyAction,
                            onClick = { pendingTrashIds = stagedTrashIds.toList() },
                            colors = ButtonDefaults.buttonColors(containerColor = MirrormereColors.Danger),
                            contentPadding = PaddingValues(horizontal = 10.dp, vertical = 4.dp),
                        ) {
                            Text("Trash (${stagedTrashIds.size})", color = Color.White, fontSize = 12.sp, fontWeight = FontWeight.SemiBold)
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
                    state = listState,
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
                                        viewModel.openGroup(group.groupId, groupIds.toSet())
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

                            // Action strip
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
                                                    viewModel.fileAssetsToFolder(
                                                        assetIds = groupIds,
                                                        libraryId = targetLibId!!,
                                                        folder = firstSuggestion.suggestedFolder,
                                                        normalizeFilenames = false,
                                                    ) { msg -> toast(msg) }
                                                },
                                                colors = ButtonDefaults.buttonColors(
                                                    containerColor = MirrormereColors.Success,
                                                    contentColor = Color(0xFF11121A),
                                                ),
                                                modifier = Modifier.weight(1f),
                                            ) {
                                                Icon(Icons.AutoMirrored.Filled.DriveFileMove, null, Modifier.size(15.dp))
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
                                                viewModel.openGroup(group.groupId, groupIds.toSet())
                                            },
                                        ) {
                                            Text("Review All", fontSize = 12.sp)
                                        }
                                        IconButton(
                                            enabled = !busyAction,
                                            onClick = {
                                                viewModel.ignoreOrRestoreAssets(groupIds, restore = showIgnored) { msg ->
                                                    toast(msg, longDuration = msg.contains("failed", ignoreCase = true))
                                                }
                                            },
                                        ) {
                                            Icon(
                                                if (showIgnored) Icons.Filled.Visibility else Icons.Filled.VisibilityOff,
                                                if (showIgnored) "Restore group" else "Ignore group",
                                                tint = if (showIgnored) MirrormereColors.Accent else MirrormereColors.FgMuted,
                                            )
                                        }
                                        IconButton(
                                            enabled = !busyAction,
                                            onClick = { handleTrashTap(groupIds) },
                                        ) {
                                            Icon(
                                                Icons.Filled.Delete,
                                                if (immediateTrashEnabled) "Trash group immediately" else "Stage group for Trash",
                                                tint = MirrormereColors.Danger,
                                            )
                                        }
                                    }
                                }
                            }
                        }
                    }

                    if (loadingMore) {
                        item(key = "__inbox_loading_more__") {
                            Box(Modifier.fillMaxWidth().padding(14.dp), contentAlignment = Alignment.Center) {
                                CircularProgressIndicator(Modifier.size(22.dp), strokeWidth = 2.dp, color = MirrormereColors.Accent)
                            }
                        }
                    }
                }
            }
        }
    }

    // === FULL FOLDER PICKER SHEET (Semantic/Fuzzy Search, Tree Browser, AI Alternatives) ===
    val fileTarget = pendingFileTarget
    val resolvedTargetLib = targetLibId
    if (fileTarget != null && resolvedTargetLib != null) {
        FolderPickerSheet(
            api = api,
            targetLibraryId = resolvedTargetLib,
            itemCount = fileTarget.assetIds.size,
            initialSuggestion = fileTarget.suggestion,
            cachedRoot = cachedFolderRoot,
            onLoadedRoot = { viewModel.updateCachedFolderRoot(it) },
            onDismiss = { pendingFileTarget = null },
            onConfirm = { libId, folder, normalize ->
                pendingFileTarget = null
                viewModel.fileAssetsToFolder(
                    assetIds = fileTarget.assetIds,
                    libraryId = libId,
                    folder = folder,
                    normalizeFilenames = normalize,
                ) { msg -> toast(msg, longDuration = msg.contains("failed", ignoreCase = true)) }
            },
        )
    }

    // === BATCH RATE SHEET (uses Phase 1 PATCH /api/assets/batch!) ===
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
                                showBatchRateSheet = false
                                viewModel.batchRateSelected(stars) { msg -> toast(msg) }
                            },
                        ) {
                            Text("$stars★", color = MirrormereColors.Warning, fontWeight = FontWeight.Bold)
                        }
                    }
                }
            }
        }
    }

    // === BATCH GPS PICKER DIALOG ===
    if (showBatchGpsSheet) {
        val activeIds = selectedIds.toList()
        GpsTagDialog(
            assetIds = activeIds,
            api = api,
            baseUrl = baseUrl,
            onDismiss = { showBatchGpsSheet = false },
            onTagged = { label ->
                toast("Tagged ${activeIds.size} photos -> $label", longDuration = true)
                showBatchGpsSheet = false
                viewModel.refreshInbox()
            },
        )
    }

    // === CONFIRM STAGED TRASH DIALOG ===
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
                    onClick = {
                        pendingTrashIds = null
                        viewModel.trashAssets(trashIds, immediateLabel = false) { msg ->
                            toast(msg, longDuration = msg.contains("failed", ignoreCase = true))
                        }
                    },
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
