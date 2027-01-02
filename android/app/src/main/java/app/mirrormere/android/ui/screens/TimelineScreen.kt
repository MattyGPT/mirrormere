package app.mirrormere.android.ui.screens

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.widget.Toast
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.GridItemSpan
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.rememberLazyGridState
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.AutoAwesome
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.CloudOff
import androidx.compose.material.icons.filled.CollectionsBookmark
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.GridView
import androidx.compose.material.icons.filled.Link
import androidx.compose.material.icons.filled.LocationOn
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Share
import androidx.compose.material.icons.filled.Star
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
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
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.FileProvider
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.paging.LoadState
import androidx.paging.compose.collectAsLazyPagingItems
import androidx.paging.compose.itemKey
import app.mirrormere.android.data.api.ApiClientFactory
import app.mirrormere.android.data.api.MediaFileHelper
import app.mirrormere.android.data.api.MirrormereApi
import app.mirrormere.android.data.model.AssetSummary
import app.mirrormere.android.ui.components.PhotoGridTile
import app.mirrormere.android.ui.theme.MirrormereColors
import app.mirrormere.android.ui.viewmodel.TimelineUiItem
import app.mirrormere.android.ui.viewmodel.TimelineViewModel
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request
import java.io.File

enum class TimelineFilter(val label: String) {
    ALL("All"),
    PICKS("Picks"),
    FOUR_PLUS("4+ ★"),
    VIDEOS("Videos"),
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun TimelineScreen(
    viewModel: TimelineViewModel,
    api: MirrormereApi,
    okHttpClient: OkHttpClient,
    baseUrl: String,
    readOnly: Boolean,
    onOpenLoupe: (List<AssetSummary>, Int) -> Unit,
    onOpenAsk: () -> Unit,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val gridState = rememberLazyGridState()

    val filter by viewModel.filter.collectAsStateWithLifecycle()
    val activeYear by viewModel.activeYear.collectAsStateWithLifecycle()
    val columns by viewModel.columns.collectAsStateWithLifecycle()
    val years by viewModel.years.collectAsStateWithLifecycle()
    val totalCount by viewModel.totalCount.collectAsStateWithLifecycle()
    val selectedIds by viewModel.selectedIds.collectAsStateWithLifecycle()
    val manualCollections by viewModel.manualCollections.collectAsStateWithLifecycle()
    val pagingItems = viewModel.pagedItems.collectAsLazyPagingItems()

    val selectionMode = selectedIds.isNotEmpty()
    var showBulkGpsSheet by remember { mutableStateOf(false) }
    var showBulkRateDialog by remember { mutableStateOf(false) }
    var showBulkCollectionDialog by remember { mutableStateOf(false) }
    var confirmBulkTrash by remember { mutableStateOf(false) }

    BackHandler(enabled = selectionMode) {
        viewModel.clearSelection()
    }

    fun toast(msg: String, longDuration: Boolean = false) {
        Toast.makeText(context, msg, if (longDuration) Toast.LENGTH_LONG else Toast.LENGTH_SHORT).show()
    }

    fun snapshotLoadedPhotos(): List<AssetSummary> {
        return pagingItems.itemSnapshotList.items
            .filterIsInstance<TimelineUiItem.Photo>()
            .map { it.asset }
    }

    fun shareSelectedNatively() {
        val chosen = snapshotLoadedPhotos().filter { it.id in selectedIds }.take(10)
        if (chosen.isEmpty()) return
        scope.launch {
            toast("Preparing ${chosen.size} items to share…")
            try {
                val downloaded = withContext(Dispatchers.IO) {
                    val dir = File(context.cacheDir, "shared").apply { mkdirs() }
                    chosen.mapNotNull { asset ->
                        val isVideo = asset.mediaType == "video"
                        val candidatePaths = if (isVideo) {
                            listOf("/media/original/${asset.id}")
                        } else {
                            listOfNotNull(
                                "/media/proxy/${asset.id}/loupe_2560",
                                asset.gridUrl,
                                asset.microUrl,
                            ).distinct()
                        }

                        var sharedEntry: Pair<android.net.Uri, String>? = null
                        for (path in candidatePaths) {
                            val url = if (isVideo) {
                                ApiClientFactory.resolveMediaUrl(baseUrl, path)
                            } else {
                                ApiClientFactory.resolveProxyUrl(baseUrl, path, asset.editProxyRev)
                            } ?: continue
                            val req = Request.Builder().url(url).build()
                            val entry = okHttpClient.newCall(req).execute().use { resp ->
                                if (!resp.isSuccessful) return@use null
                                val body = resp.body ?: return@use null
                                val mime = MediaFileHelper.inferMimeType(
                                    contentTypeHeader = resp.header("Content-Type"),
                                    filename = asset.filename,
                                    isVideo = isVideo,
                                )
                                val fallbackExt = MediaFileHelper.extensionForMimeType(
                                    mime,
                                    fallbackExt = if (isVideo) "mp4" else "webp",
                                )
                                val safeBase = MediaFileHelper.sanitizeFilename(
                                    rawName = asset.filename,
                                    fallbackBase = "media_${asset.id}",
                                    fallbackExt = fallbackExt,
                                )
                                val alignedName = MediaFileHelper.alignFilenameExtension(safeBase, mime)
                                val uniqueName = "${asset.id}_$alignedName"
                                val out = MediaFileHelper.resolveSafeChildFile(dir, uniqueName)
                                body.byteStream().use { input ->
                                    out.outputStream().use { o -> input.copyTo(o) }
                                }
                                FileProvider.getUriForFile(
                                    context,
                                    "${context.packageName}.fileprovider",
                                    out,
                                ) to mime
                            }
                            if (entry != null) {
                                sharedEntry = entry
                                break
                            }
                        }
                        sharedEntry
                    }
                }
                if (downloaded.isNotEmpty()) {
                    val uris = ArrayList(downloaded.map { it.first })
                    val allImages = downloaded.all { it.second.startsWith("image/") }
                    val allVideos = downloaded.all { it.second.startsWith("video/") }
                    val intent = Intent(Intent.ACTION_SEND_MULTIPLE).apply {
                        type = when {
                            allImages -> "image/*"
                            allVideos -> "video/*"
                            else -> "*/*"
                        }
                        putParcelableArrayListExtra(Intent.EXTRA_STREAM, uris)
                        addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                    }
                    context.startActivity(Intent.createChooser(intent, "Share ${uris.size} items"))
                    viewModel.clearSelection()
                } else {
                    toast("Could not download selected items for sharing", longDuration = true)
                }
            } catch (e: Exception) {
                toast("Share failed: ${ApiClientFactory.friendlyError(e)}", longDuration = true)
            }
        }
    }

    val refreshState = pagingItems.loadState.refresh
    val appendState = pagingItems.loadState.append
    val isOfflineWithCache = refreshState is LoadState.Error && pagingItems.itemCount > 0

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(MirrormereColors.Bg),
    ) {
        // Header or Multi-Select Action Bar
        if (selectionMode) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
                modifier = Modifier
                    .fillMaxWidth()
                    .background(MirrormereColors.Accent.copy(alpha = 0.2f))
                    .padding(horizontal = 8.dp, vertical = 6.dp),
            ) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    IconButton(onClick = { viewModel.clearSelection() }) {
                        Icon(Icons.Filled.Close, "Cancel selection", tint = MirrormereColors.Fg)
                    }
                    Text(
                        text = "${selectedIds.size} selected",
                        fontSize = 15.sp,
                        fontWeight = FontWeight.Bold,
                        color = MirrormereColors.Fg,
                    )
                }
                Row(verticalAlignment = Alignment.CenterVertically) {
                    if (!readOnly) {
                        IconButton(onClick = { showBulkRateDialog = true }) {
                            Icon(Icons.Filled.Star, "Bulk rate", tint = MirrormereColors.StarGold)
                        }
                        IconButton(onClick = { showBulkGpsSheet = true }) {
                            Icon(Icons.Filled.LocationOn, "Bulk GPS", tint = MirrormereColors.Accent)
                        }
                        IconButton(
                            onClick = {
                                viewModel.loadManualCollections(
                                    onLoaded = { showBulkCollectionDialog = true },
                                    onError = { toast(it) },
                                )
                            },
                        ) {
                            Icon(Icons.Filled.CollectionsBookmark, "Add to collection", tint = MirrormereColors.Fg)
                        }
                        IconButton(
                            onClick = {
                                viewModel.createShareLinkForSelected(
                                    baseUrl = baseUrl,
                                    onSuccess = { fullUrl, count ->
                                        val cm = context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                                        cm.setPrimaryClip(ClipData.newPlainText("Mirrormere Share Link", fullUrl))
                                        toast("Share link for $count photos copied!")
                                    },
                                    onError = { toast(it) },
                                )
                            },
                        ) {
                            Icon(Icons.Filled.Link, "Create album share link", tint = MirrormereColors.Fg)
                        }
                    }
                    IconButton(onClick = { shareSelectedNatively() }) {
                        Icon(Icons.Filled.Share, "Share photos", tint = MirrormereColors.Fg)
                    }
                    if (!readOnly) {
                        IconButton(onClick = { confirmBulkTrash = true }) {
                            Icon(Icons.Filled.Delete, "Move to Trash", tint = MirrormereColors.Danger)
                        }
                    }
                }
            }
        } else {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
                modifier = Modifier
                    .fillMaxWidth()
                    .background(MirrormereColors.BgElevated)
                    .padding(horizontal = 14.dp, vertical = 8.dp),
            ) {
                Column {
                    Text(
                        text = if (activeYear != null) "Timeline · $activeYear" else "Timeline",
                        fontSize = 18.sp,
                        fontWeight = FontWeight.Bold,
                        color = MirrormereColors.Fg,
                    )
                    Text(
                        text = if (totalCount > 0) "%,d items · long-press to select".format(totalCount) else "Mirrormere",
                        fontSize = 11.sp,
                        color = MirrormereColors.FgMuted,
                    )
                }
                Row {
                    IconButton(onClick = onOpenAsk) {
                        Icon(Icons.Filled.AutoAwesome, "Ask Mirrormere AI", tint = MirrormereColors.Warning)
                    }
                    IconButton(onClick = { viewModel.toggleColumns() }) {
                        Icon(Icons.Filled.GridView, "Toggle grid density", tint = MirrormereColors.FgMuted)
                    }
                    IconButton(
                        onClick = {
                            viewModel.loadBuckets()
                            pagingItems.refresh()
                        },
                    ) {
                        Icon(Icons.Filled.Refresh, "Refresh", tint = MirrormereColors.FgMuted)
                    }
                }
            }
        }

        // Offline Cache Banner (non-blocking — Room cached items remain browsable below!)
        if (isOfflineWithCache) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
                modifier = Modifier
                    .fillMaxWidth()
                    .background(MirrormereColors.Warning.copy(alpha = 0.14f))
                    .padding(horizontal = 12.dp, vertical = 5.dp),
            ) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    modifier = Modifier.weight(1f),
                ) {
                    Icon(Icons.Filled.CloudOff, null, tint = MirrormereColors.Warning, modifier = Modifier.size(14.dp))
                    Text(
                        text = "Offline — browsing cached timeline",
                        color = MirrormereColors.Warning,
                        fontSize = 11.sp,
                        fontWeight = FontWeight.Medium,
                    )
                }
                TextButton(
                    onClick = { pagingItems.refresh() },
                    contentPadding = PaddingValues(horizontal = 8.dp, vertical = 0.dp),
                ) {
                    Text("Retry", color = MirrormereColors.Warning, fontSize = 11.sp, fontWeight = FontWeight.SemiBold)
                }
            }
        }

        // Filter Chips + Active Year Clear Chip
        LazyRow(
            contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            modifier = Modifier.fillMaxWidth(),
        ) {
            if (activeYear != null) {
                item {
                    FilterChip(
                        selected = true,
                        onClick = { viewModel.setActiveYear(null) },
                        label = { Text("$activeYear ×", fontSize = 12.sp) },
                    )
                }
            }
            items(TimelineFilter.entries.size) { idx ->
                val f = TimelineFilter.entries[idx]
                FilterChip(
                    selected = filter == f,
                    onClick = { viewModel.setFilter(f) },
                    label = { Text(f.label, fontSize = 12.sp) },
                )
            }
        }

        Box(modifier = Modifier.weight(1f).fillMaxWidth()) {
            if (refreshState is LoadState.Error && pagingItems.itemCount == 0) {
                Column(
                    horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = Arrangement.spacedBy(10.dp),
                    modifier = Modifier.align(Alignment.Center).padding(24.dp),
                ) {
                    Text(
                        text = ApiClientFactory.friendlyError(refreshState.error),
                        color = MirrormereColors.Danger,
                        fontSize = 13.sp,
                    )
                    OutlinedButton(onClick = { pagingItems.refresh() }) {
                        Text("Retry")
                    }
                }
            } else if (refreshState is LoadState.Loading && pagingItems.itemCount == 0) {
                Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                    CircularProgressIndicator(color = MirrormereColors.Accent)
                }
            } else {
                LazyVerticalGrid(
                    state = gridState,
                    columns = GridCells.Fixed(columns),
                    contentPadding = PaddingValues(
                        start = 4.dp,
                        top = 4.dp,
                        end = if (years.size > 1) 40.dp else 4.dp,
                        bottom = 8.dp,
                    ),
                    horizontalArrangement = Arrangement.spacedBy(4.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp),
                    modifier = Modifier.fillMaxSize(),
                ) {
                    items(
                        count = pagingItems.itemCount,
                        key = pagingItems.itemKey { item ->
                            when (item) {
                                is TimelineUiItem.Header -> item.key
                                is TimelineUiItem.Photo -> item.asset.id
                            }
                        },
                        span = { idx ->
                            when (pagingItems.peek(idx)) {
                                is TimelineUiItem.Header -> GridItemSpan(columns)
                                else -> GridItemSpan(1)
                            }
                        },
                    ) { idx ->
                        when (val item = pagingItems[idx]) {
                            is TimelineUiItem.Header -> {
                                Text(
                                    text = item.label,
                                    fontSize = 13.sp,
                                    fontWeight = FontWeight.SemiBold,
                                    color = MirrormereColors.Fg,
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .padding(horizontal = 6.dp, vertical = 8.dp),
                                )
                            }
                            is TimelineUiItem.Photo -> {
                                val asset = item.asset
                                val isSelected = asset.id in selectedIds
                                PhotoGridTile(
                                    asset = asset,
                                    baseUrl = baseUrl,
                                    selectionMode = selectionMode,
                                    selected = isSelected,
                                    onClick = {
                                        if (selectionMode) {
                                            viewModel.toggleSelection(asset.id)
                                        } else {
                                            val photos = snapshotLoadedPhotos()
                                            val photoIdx = photos.indexOfFirst { it.id == asset.id }.coerceAtLeast(0)
                                            onOpenLoupe(photos, photoIdx)
                                        }
                                    },
                                    onLongClick = {
                                        viewModel.toggleSelection(asset.id)
                                    },
                                )
                            }
                            null -> Unit
                        }
                    }

                    if (appendState is LoadState.Loading) {
                        item(span = { GridItemSpan(columns) }) {
                            Box(Modifier.fillMaxWidth().padding(16.dp), contentAlignment = Alignment.Center) {
                                CircularProgressIndicator(
                                    Modifier.size(22.dp),
                                    strokeWidth = 2.dp,
                                    color = MirrormereColors.Accent,
                                )
                            }
                        }
                    } else if (appendState is LoadState.Error) {
                        item(span = { GridItemSpan(columns) }) {
                            Box(Modifier.fillMaxWidth().padding(12.dp), contentAlignment = Alignment.Center) {
                                TextButton(onClick = { pagingItems.retry() }) {
                                    Text("Failed to load more — Tap to retry", color = MirrormereColors.Warning, fontSize = 12.sp)
                                }
                            }
                        }
                    }
                }

                // Right-Edge Fast Year Scrubber Rail (instant jump across 131k photos)
                if (years.size > 1) {
                    LazyColumn(
                        horizontalAlignment = Alignment.CenterHorizontally,
                        verticalArrangement = Arrangement.spacedBy(2.dp),
                        contentPadding = PaddingValues(vertical = 8.dp),
                        modifier = Modifier
                            .align(Alignment.CenterEnd)
                            .fillMaxHeight()
                            .width(38.dp)
                            .background(MirrormereColors.Bg.copy(alpha = 0.72f)),
                    ) {
                        item {
                            Text(
                                text = "All",
                                fontSize = 10.sp,
                                fontWeight = if (activeYear == null) FontWeight.Bold else FontWeight.Normal,
                                color = if (activeYear == null) MirrormereColors.Accent else MirrormereColors.FgMuted,
                                modifier = Modifier
                                    .clip(RoundedCornerShape(4.dp))
                                    .clickable { viewModel.setActiveYear(null) }
                                    .padding(horizontal = 4.dp, vertical = 4.dp),
                            )
                        }
                        items(years) { yr ->
                            val isAct = activeYear == yr
                            Text(
                                text = yr.toString().takeLast(2).let { "'$it" },
                                fontSize = 10.sp,
                                fontWeight = if (isAct) FontWeight.Bold else FontWeight.Normal,
                                color = if (isAct) Color(0xFF11121A) else MirrormereColors.FgMuted,
                                modifier = Modifier
                                    .clip(RoundedCornerShape(4.dp))
                                    .background(if (isAct) MirrormereColors.Accent else Color.Transparent)
                                    .clickable { viewModel.setActiveYear(if (isAct) null else yr) }
                                    .padding(horizontal = 5.dp, vertical = 4.dp),
                            )
                        }
                    }
                }
            }
        }
    }

    // Bulk Star Rating Dialog (powered by Phase 1 PATCH /api/assets/batch!)
    if (showBulkRateDialog) {
        AlertDialog(
            onDismissRequest = { showBulkRateDialog = false },
            title = { Text("Rate ${selectedIds.size} photos") },
            text = {
                Row(
                    horizontalArrangement = Arrangement.SpaceEvenly,
                    modifier = Modifier.fillMaxWidth().padding(vertical = 8.dp),
                ) {
                    for (r in 0..5) {
                        TextButton(
                            onClick = {
                                showBulkRateDialog = false
                                viewModel.bulkRateSelected(r) { msg -> toast(msg) }
                            },
                        ) {
                            Text(
                                text = if (r == 0) "Clear" else "$r★",
                                color = if (r == 0) MirrormereColors.FgMuted else MirrormereColors.StarGold,
                                fontWeight = FontWeight.Bold,
                            )
                        }
                    }
                }
            },
            confirmButton = {},
            dismissButton = { TextButton(onClick = { showBulkRateDialog = false }) { Text("Cancel") } },
        )
    }

    // Bulk Add to Collection Dialog
    if (showBulkCollectionDialog) {
        AlertDialog(
            onDismissRequest = { showBulkCollectionDialog = false },
            title = { Text("Add ${selectedIds.size} photos to Collection") },
            text = {
                if (manualCollections.isEmpty()) {
                    Text("No manual collections found yet.", color = MirrormereColors.FgMuted)
                } else {
                    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        manualCollections.forEach { col ->
                            Row(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .clip(RoundedCornerShape(8.dp))
                                    .background(MirrormereColors.Bg)
                                    .border(1.dp, MirrormereColors.Border, RoundedCornerShape(8.dp))
                                    .clickable {
                                        showBulkCollectionDialog = false
                                        viewModel.addSelectedToCollection(col) { msg -> toast(msg) }
                                    }
                                    .padding(12.dp),
                                horizontalArrangement = Arrangement.SpaceBetween,
                            ) {
                                Text(col.name, color = MirrormereColors.Fg, fontWeight = FontWeight.Medium)
                                Text("${col.assetCount}", color = MirrormereColors.FgMuted, fontSize = 12.sp)
                            }
                        }
                    }
                }
            },
            confirmButton = {},
            dismissButton = { TextButton(onClick = { showBulkCollectionDialog = false }) { Text("Cancel") } },
        )
    }

    // Bulk Trash Confirm
    if (confirmBulkTrash) {
        AlertDialog(
            onDismissRequest = { confirmBulkTrash = false },
            title = { Text("Move ${selectedIds.size} photos to Trash?") },
            text = { Text("Selected files will be moved to your desktop Trash on your home PC.") },
            confirmButton = {
                TextButton(
                    onClick = {
                        confirmBulkTrash = false
                        viewModel.bulkTrashSelected { msg, _ ->
                            toast(msg, longDuration = msg.contains("failed"))
                        }
                    },
                ) { Text("Move to Trash", color = MirrormereColors.Danger) }
            },
            dismissButton = { TextButton(onClick = { confirmBulkTrash = false }) { Text("Cancel") } },
        )
    }

    // Bulk GPS Tag Dialog
    if (showBulkGpsSheet) {
        GpsTagDialog(
            assetIds = selectedIds.toList(),
            api = api,
            baseUrl = baseUrl,
            onDismiss = { showBulkGpsSheet = false },
            onTagged = { label ->
                toast("GPS tagged ${selectedIds.size} photos -> $label (EXIF queued)")
                viewModel.clearSelection()
                showBulkGpsSheet = false
                pagingItems.refresh()
            },
        )
    }
}
