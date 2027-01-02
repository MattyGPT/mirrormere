package app.mirrormere.android.ui.screens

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
import androidx.compose.foundation.lazy.grid.GridItemSpan
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.automirrored.filled.DriveFileMove
import androidx.compose.material.icons.filled.AutoAwesome
import androidx.compose.material.icons.filled.CalendarMonth
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.CollectionsBookmark
import androidx.compose.material.icons.filled.Folder
import androidx.compose.material.icons.filled.LocationOn
import androidx.compose.material.icons.filled.Map
import androidx.compose.material.icons.filled.People
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.filled.VisibilityOff
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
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
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.paging.LoadState
import androidx.paging.compose.LazyPagingItems
import androidx.paging.compose.collectAsLazyPagingItems
import androidx.paging.compose.itemKey
import app.mirrormere.android.data.api.ApiClientFactory
import app.mirrormere.android.data.api.MirrormereApi
import app.mirrormere.android.data.model.AssetSummary
import app.mirrormere.android.data.model.UntaggedGroup
import app.mirrormere.android.ui.components.FolderPickerSheet
import app.mirrormere.android.ui.components.InteractiveTileMap
import app.mirrormere.android.ui.components.PhotoGridTile
import app.mirrormere.android.ui.theme.MirrormereColors
import app.mirrormere.android.ui.viewmodel.ExploreTab
import app.mirrormere.android.ui.viewmodel.ExploreViewModel
import app.mirrormere.android.ui.viewmodel.FolderDrill
import coil3.compose.AsyncImage

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ExploreScreen(
    viewModel: ExploreViewModel,
    api: MirrormereApi,
    baseUrl: String,
    readOnly: Boolean,
    onOpenLoupe: (List<AssetSummary>, Int) -> Unit,
) {
    val context = LocalContext.current
    val tab by viewModel.tab.collectAsStateWithLifecycle()

    val selectedPerson by viewModel.selectedPerson.collectAsStateWithLifecycle()
    val selectedCollection by viewModel.selectedCollection.collectAsStateWithLifecycle()
    val folderStack by viewModel.folderStack.collectAsStateWithLifecycle()
    val selectedFolderAssetIds by viewModel.selectedFolderAssetIds.collectAsStateWithLifecycle()
    val mapClusterQuery by viewModel.mapClusterQuery.collectAsStateWithLifecycle()

    val people by viewModel.people.collectAsStateWithLifecycle()
    val mapClusters by viewModel.mapClusters.collectAsStateWithLifecycle()
    val totalGeotagged by viewModel.totalGeotagged.collectAsStateWithLifecycle()
    val untaggedGroups by viewModel.untaggedGroups.collectAsStateWithLifecycle()
    val totalUntagged by viewModel.totalUntagged.collectAsStateWithLifecycle()
    val untaggedHasMore by viewModel.untaggedHasMore.collectAsStateWithLifecycle()
    val loadingMoreUntagged by viewModel.loadingMoreUntagged.collectAsStateWithLifecycle()
    val folderRoots by viewModel.folderRoots.collectAsStateWithLifecycle()
    val folderSearchQuery by viewModel.folderSearchQuery.collectAsStateWithLifecycle()
    val folderSearchHits by viewModel.folderSearchHits.collectAsStateWithLifecycle()
    val folderSearchUsedSemantic by viewModel.folderSearchUsedSemantic.collectAsStateWithLifecycle()
    val searchingFolders by viewModel.searchingFolders.collectAsStateWithLifecycle()
    val collections by viewModel.collections.collectAsStateWithLifecycle()
    val memories by viewModel.memories.collectAsStateWithLifecycle()
    val loading by viewModel.loading.collectAsStateWithLifecycle()
    val error by viewModel.error.collectAsStateWithLifecycle()

    val personPagingItems = viewModel.personPagedAssets.collectAsLazyPagingItems()
    val collectionPagingItems = viewModel.collectionPagedAssets.collectAsLazyPagingItems()
    val folderPagingItems = viewModel.folderPagedAssets.collectAsLazyPagingItems()
    val mapPagingItems = viewModel.mapClusterPagedAssets.collectAsLazyPagingItems()

    var gpsSheetGroup by remember { mutableStateOf<UntaggedGroup?>(null) }
    var showMoveFolderSheet by remember { mutableStateOf(false) }

    val inDrillDown = selectedPerson != null || selectedCollection != null ||
        folderStack.isNotEmpty() || mapClusterQuery != null
    val folderSelectionMode = selectedFolderAssetIds.isNotEmpty()

    BackHandler(enabled = inDrillDown || folderSelectionMode) {
        viewModel.popDrillDown()
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(MirrormereColors.Bg),
    ) {
        // Header: Folder Multi-Select Move Bar, Drill-Down Bar, or Explore Tab Strip
        if (folderSelectionMode && folderStack.isNotEmpty()) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
                modifier = Modifier
                    .fillMaxWidth()
                    .background(MirrormereColors.Accent.copy(alpha = 0.2f))
                    .padding(horizontal = 8.dp, vertical = 6.dp),
            ) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    IconButton(onClick = { viewModel.clearFolderAssetSelection() }) {
                        Icon(Icons.Filled.Close, "Cancel selection", tint = MirrormereColors.Fg)
                    }
                    Text(
                        text = "${selectedFolderAssetIds.size} selected",
                        fontSize = 15.sp,
                        fontWeight = FontWeight.Bold,
                        color = MirrormereColors.Fg,
                    )
                }
                if (!readOnly) {
                    Button(
                        onClick = { showMoveFolderSheet = true },
                        colors = ButtonDefaults.buttonColors(
                            containerColor = MirrormereColors.Accent,
                            contentColor = Color(0xFF11121A),
                        ),
                        contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp),
                    ) {
                        Icon(Icons.AutoMirrored.Filled.DriveFileMove, null, Modifier.size(16.dp))
                        Spacer(Modifier.size(5.dp))
                        Text("Move to Folder", fontWeight = FontWeight.SemiBold, fontSize = 12.sp)
                    }
                }
            }
        } else if (inDrillDown) {
            val title = when {
                mapClusterQuery != null -> mapClusterQuery!!.label
                selectedPerson != null -> selectedPerson!!.name
                selectedCollection != null -> selectedCollection!!.name
                else -> folderStack.lastOrNull()?.title ?: "Folder"
            }
            Row(
                verticalAlignment = Alignment.CenterVertically,
                modifier = Modifier
                    .fillMaxWidth()
                    .background(MirrormereColors.BgElevated)
                    .padding(horizontal = 6.dp, vertical = 6.dp),
            ) {
                IconButton(onClick = { viewModel.popDrillDown() }) {
                    Icon(Icons.AutoMirrored.Filled.ArrowBack, "Back", tint = MirrormereColors.Fg)
                }
                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        text = title,
                        fontSize = 17.sp,
                        fontWeight = FontWeight.Bold,
                        color = MirrormereColors.Fg,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    if (folderStack.isNotEmpty() && !readOnly) {
                        Text(
                            text = "Long-press photos to Move to Folder",
                            fontSize = 11.sp,
                            color = MirrormereColors.FgMuted,
                        )
                    }
                }
            }
        } else {
            LazyRow(
                contentPadding = PaddingValues(horizontal = 10.dp, vertical = 8.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                modifier = Modifier
                    .fillMaxWidth()
                    .background(MirrormereColors.BgElevated),
            ) {
                items(ExploreTab.entries) { item ->
                    val icon = when (item) {
                        ExploreTab.PEOPLE -> Icons.Filled.People
                        ExploreTab.MAP -> Icons.Filled.Map
                        ExploreTab.NEEDS_GPS -> Icons.Filled.LocationOn
                        ExploreTab.FOLDERS -> Icons.Filled.Folder
                        ExploreTab.COLLECTIONS -> Icons.Filled.CollectionsBookmark
                        ExploreTab.MEMORIES -> Icons.Filled.CalendarMonth
                    }
                    FilterChip(
                        selected = tab == item,
                        onClick = { viewModel.selectTab(item) },
                        label = {
                            val txt = if (item == ExploreTab.NEEDS_GPS && totalUntagged > 0) {
                                "Needs GPS (%,d)".format(totalUntagged)
                            } else {
                                item.label
                            }
                            Text(txt, fontSize = 12.sp)
                        },
                        leadingIcon = { Icon(icon, null, Modifier.size(15.dp)) },
                    )
                }
            }
        }

        // Content Body
        if (mapClusterQuery != null) {
            PagedAssetGrid(
                pagingItems = mapPagingItems,
                baseUrl = baseUrl,
                onOpenLoupe = onOpenLoupe,
            )
        } else if (selectedPerson != null) {
            PagedAssetGrid(
                pagingItems = personPagingItems,
                baseUrl = baseUrl,
                onOpenLoupe = onOpenLoupe,
            )
        } else if (selectedCollection != null) {
            PagedAssetGrid(
                pagingItems = collectionPagingItems,
                baseUrl = baseUrl,
                onOpenLoupe = onOpenLoupe,
            )
        } else if (folderStack.isNotEmpty()) {
            val currentFolder = folderStack.last()
            Column(Modifier.fillMaxSize()) {
                if (currentFolder.children.isNotEmpty()) {
                    LazyRow(
                        contentPadding = PaddingValues(horizontal = 10.dp, vertical = 8.dp),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        items(currentFolder.children, key = { it.path }) { child ->
                            Row(
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(6.dp),
                                modifier = Modifier
                                    .clip(RoundedCornerShape(8.dp))
                                    .background(MirrormereColors.BgElevated)
                                    .border(1.dp, MirrormereColors.Border, RoundedCornerShape(8.dp))
                                    .clickable {
                                        viewModel.pushFolder(
                                            FolderDrill(
                                                currentFolder.libraryId,
                                                child.name,
                                                child.path,
                                                child.children,
                                            ),
                                        )
                                    }
                                    .padding(horizontal = 10.dp, vertical = 8.dp),
                            ) {
                                Icon(Icons.Filled.Folder, null, tint = MirrormereColors.Accent, modifier = Modifier.size(16.dp))
                                Text("${child.name} (${child.totalCount})", fontSize = 12.sp, color = MirrormereColors.Fg)
                            }
                        }
                    }
                }
                PagedAssetGrid(
                    pagingItems = folderPagingItems,
                    baseUrl = baseUrl,
                    selectionMode = folderSelectionMode,
                    selectedIds = selectedFolderAssetIds,
                    onToggleSelect = if (!readOnly) { id -> viewModel.toggleFolderAssetSelection(id) } else null,
                    onOpenLoupe = onOpenLoupe,
                    modifier = Modifier.weight(1f),
                )
            }
        } else if (tab == ExploreTab.MAP) {
            Box(Modifier.fillMaxSize()) {
                InteractiveTileMap(
                    baseUrl = baseUrl,
                    initialLat = 40.4406,
                    initialLon = -79.9959,
                    initialZoom = 5.0,
                    clusters = mapClusters,
                    onViewportChanged = { viewModel.onMapViewportChanged(it) },
                    onClusterClick = { cluster ->
                        viewModel.openMapPin(
                            cluster = cluster,
                            onOpenSingleAsset = { single -> onOpenLoupe(listOf(single), 0) },
                        )
                    },
                    modifier = Modifier.fillMaxSize(),
                )
                if (totalGeotagged > 0) {
                    Text(
                        text = "%,d geotagged photos · tap a cluster to zoom in".format(totalGeotagged),
                        fontSize = 11.sp,
                        color = Color.White,
                        modifier = Modifier
                            .align(Alignment.BottomStart)
                            .padding(10.dp)
                            .clip(RoundedCornerShape(8.dp))
                            .background(Color.Black.copy(alpha = 0.72f))
                            .padding(horizontal = 10.dp, vertical = 5.dp),
                    )
                }
            }
        } else if (loading) {
            Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                CircularProgressIndicator(color = MirrormereColors.Accent)
            }
        } else if (error != null) {
            Box(Modifier.fillMaxSize().padding(20.dp), contentAlignment = Alignment.Center) {
                Text(error!!, color = MirrormereColors.Danger)
            }
        } else {
            when (tab) {
                ExploreTab.PEOPLE -> {
                    LazyVerticalGrid(
                        columns = GridCells.Fixed(3),
                        contentPadding = PaddingValues(12.dp),
                        horizontalArrangement = Arrangement.spacedBy(12.dp),
                        verticalArrangement = Arrangement.spacedBy(14.dp),
                        modifier = Modifier.fillMaxSize(),
                    ) {
                        items(people, key = { it.id }) { person ->
                            Column(
                                horizontalAlignment = Alignment.CenterHorizontally,
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .clickable { viewModel.selectPerson(person) },
                            ) {
                                val avatarUrl = ApiClientFactory.resolveMediaUrl(baseUrl, person.coverCropUrl)
                                Box(
                                    modifier = Modifier
                                        .fillMaxWidth(0.85f)
                                        .aspectRatio(1f)
                                        .clip(CircleShape)
                                        .background(MirrormereColors.BgElevated)
                                        .border(1.5.dp, MirrormereColors.Accent.copy(alpha = 0.45f), CircleShape),
                                ) {
                                    if (avatarUrl != null) {
                                        AsyncImage(
                                            model = avatarUrl,
                                            contentDescription = person.name,
                                            contentScale = ContentScale.Crop,
                                            modifier = Modifier.fillMaxSize(),
                                        )
                                    }
                                }
                                Spacer(Modifier.height(6.dp))
                                Text(person.name, fontSize = 13.sp, fontWeight = FontWeight.Medium, color = MirrormereColors.Fg, maxLines = 1, overflow = TextOverflow.Ellipsis)
                                Text("${person.assetCount}", fontSize = 11.sp, color = MirrormereColors.FgMuted)
                            }
                        }
                    }
                }

                ExploreTab.NEEDS_GPS -> {
                    val untaggedListState = rememberLazyListState()
                    val shouldLoadMoreUntagged by remember(untaggedGroups.size, untaggedHasMore, loadingMoreUntagged) {
                        derivedStateOf {
                            val lastVisible = untaggedListState.layoutInfo.visibleItemsInfo.lastOrNull()?.index ?: 0
                            untaggedGroups.isNotEmpty() &&
                                lastVisible >= untaggedGroups.size - 6 &&
                                untaggedHasMore &&
                                !loadingMoreUntagged
                        }
                    }
                    LaunchedEffect(shouldLoadMoreUntagged) {
                        if (shouldLoadMoreUntagged) viewModel.loadMoreUntaggedGroups()
                    }

                    LazyColumn(
                        state = untaggedListState,
                        contentPadding = PaddingValues(12.dp),
                        verticalArrangement = Arrangement.spacedBy(12.dp),
                        modifier = Modifier.fillMaxSize(),
                    ) {
                        items(untaggedGroups, key = { it.groupKey }) { group ->
                            Column(
                                verticalArrangement = Arrangement.spacedBy(8.dp),
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .clip(RoundedCornerShape(12.dp))
                                    .background(MirrormereColors.BgElevated)
                                    .border(1.dp, MirrormereColors.Border, RoundedCornerShape(12.dp))
                                    .padding(12.dp),
                            ) {
                                Text(
                                    text = "${group.captureDay} · ${group.folderName}",
                                    fontWeight = FontWeight.SemiBold,
                                    fontSize = 14.sp,
                                    color = MirrormereColors.Fg,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                )
                                Text("${group.photoCount} photos · ${group.cameraModel}", fontSize = 11.sp, color = MirrormereColors.FgMuted)

                                if (group.previews.isNotEmpty()) {
                                    LazyRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                        items(group.previews.take(6), key = { it.id }) { prev ->
                                            val url = ApiClientFactory.resolveMediaUrl(baseUrl, prev.microUrl ?: prev.gridUrl)
                                            Box(
                                                modifier = Modifier
                                                    .size(64.dp)
                                                    .clip(RoundedCornerShape(6.dp))
                                                    .background(MirrormereColors.Bg),
                                            ) {
                                                if (url != null) {
                                                    AsyncImage(url, prev.filename, contentScale = ContentScale.Crop, modifier = Modifier.fillMaxSize())
                                                }
                                            }
                                        }
                                    }
                                }

                                group.topRecommendation?.let { rec ->
                                    Column(
                                        modifier = Modifier
                                            .fillMaxWidth()
                                            .clip(RoundedCornerShape(8.dp))
                                            .background(MirrormereColors.Success.copy(alpha = 0.1f))
                                            .border(1.dp, MirrormereColors.Success.copy(alpha = 0.35f), RoundedCornerShape(8.dp))
                                            .padding(10.dp),
                                    ) {
                                        Text("${rec.displayPath} (${(rec.confidence * 100).toInt()}%)", fontWeight = FontWeight.SemiBold, fontSize = 12.sp, color = MirrormereColors.Fg)
                                        if (rec.reason.isNotBlank()) Text(rec.reason, fontSize = 11.sp, color = MirrormereColors.FgMuted)
                                        if (!readOnly) {
                                            Spacer(Modifier.height(6.dp))
                                            Button(
                                                onClick = {
                                                    viewModel.acceptGeoRecommendation(
                                                        group = group,
                                                        lat = rec.lat,
                                                        lon = rec.lon,
                                                        placeName = rec.placeName,
                                                    ) { msg ->
                                                        Toast.makeText(context, msg, Toast.LENGTH_SHORT).show()
                                                    }
                                                },
                                                colors = ButtonDefaults.buttonColors(containerColor = MirrormereColors.Success, contentColor = Color(0xFF11121A)),
                                                modifier = Modifier.fillMaxWidth(),
                                            ) {
                                                Icon(Icons.Filled.Check, null, Modifier.size(16.dp))
                                                Spacer(Modifier.size(6.dp))
                                                Text("Accept for ${group.photoCount} Photos", fontWeight = FontWeight.SemiBold)
                                            }
                                        }
                                    }
                                }

                                if (!readOnly) {
                                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.fillMaxWidth()) {
                                        OutlinedButton(onClick = { gpsSheetGroup = group }, modifier = Modifier.weight(1f)) {
                                            Icon(Icons.Filled.LocationOn, null, Modifier.size(16.dp))
                                            Spacer(Modifier.size(4.dp))
                                            Text("Pick on Map / Search", fontSize = 12.sp)
                                        }
                                        OutlinedButton(
                                            onClick = {
                                                viewModel.ignoreUntaggedGroup(group) { msg ->
                                                    Toast.makeText(context, msg, Toast.LENGTH_SHORT).show()
                                                }
                                            },
                                        ) {
                                            Icon(Icons.Filled.VisibilityOff, null, Modifier.size(16.dp))
                                            Spacer(Modifier.size(4.dp))
                                            Text("Ignore", fontSize = 12.sp)
                                        }
                                    }
                                }
                            }
                        }

                        if (loadingMoreUntagged) {
                            item(key = "__loading_more_untagged__") {
                                Box(Modifier.fillMaxWidth().padding(14.dp), contentAlignment = Alignment.Center) {
                                    CircularProgressIndicator(Modifier.size(22.dp), strokeWidth = 2.dp, color = MirrormereColors.Accent)
                                }
                            }
                        }
                    }
                }

                ExploreTab.FOLDERS -> {
                    Column(Modifier.fillMaxSize()) {
                        // Semantic + Fuzzy Folder Search Bar (`GET /api/folders/search?q=...`)
                        OutlinedTextField(
                            value = folderSearchQuery,
                            onValueChange = { viewModel.updateFolderSearchQuery(it) },
                            singleLine = true,
                            leadingIcon = { Icon(Icons.Filled.Search, null, tint = MirrormereColors.FgMuted) },
                            trailingIcon = {
                                if (searchingFolders) {
                                    CircularProgressIndicator(
                                        modifier = Modifier.size(18.dp),
                                        strokeWidth = 2.dp,
                                        color = MirrormereColors.Accent,
                                    )
                                } else if (folderSearchQuery.isNotEmpty()) {
                                    IconButton(onClick = { viewModel.updateFolderSearchQuery("") }) {
                                        Icon(Icons.Filled.Close, "Clear search", tint = MirrormereColors.FgMuted)
                                    }
                                }
                            },
                            placeholder = { Text("Search folders (fuzzy & AI semantic…)", fontSize = 13.sp) },
                            modifier = Modifier
                                .fillMaxWidth()
                                .padding(horizontal = 12.dp, vertical = 8.dp),
                        )

                        if (folderSearchQuery.isNotBlank()) {
                            LazyColumn(
                                contentPadding = PaddingValues(horizontal = 12.dp, vertical = 4.dp),
                                verticalArrangement = Arrangement.spacedBy(8.dp),
                                modifier = Modifier.weight(1f),
                            ) {
                                if (folderSearchUsedSemantic) {
                                    item(key = "__folder_semantic_hint__") {
                                        Row(
                                            verticalAlignment = Alignment.CenterVertically,
                                            horizontalArrangement = Arrangement.spacedBy(5.dp),
                                            modifier = Modifier.padding(bottom = 2.dp),
                                        ) {
                                            Icon(Icons.Filled.AutoAwesome, null, tint = MirrormereColors.Accent, modifier = Modifier.size(13.dp))
                                            Text("Fuzzy + AI semantic folder matches", color = MirrormereColors.Accent, fontSize = 11.sp)
                                        }
                                    }
                                }
                                if (folderSearchHits.isEmpty() && !searchingFolders) {
                                    item(key = "__folder_search_empty__") {
                                        Text(
                                            text = "No folders matched \"${folderSearchQuery.trim()}\".",
                                            color = MirrormereColors.FgMuted,
                                            fontSize = 13.sp,
                                            modifier = Modifier.padding(16.dp),
                                        )
                                    }
                                }
                                items(folderSearchHits, key = { "${it.libraryId}:${it.folderPath}" }) { hit ->
                                    Row(
                                        verticalAlignment = Alignment.CenterVertically,
                                        horizontalArrangement = Arrangement.SpaceBetween,
                                        modifier = Modifier
                                            .fillMaxWidth()
                                            .clip(RoundedCornerShape(10.dp))
                                            .background(MirrormereColors.BgElevated)
                                            .border(1.dp, MirrormereColors.Border, RoundedCornerShape(10.dp))
                                            .clickable { viewModel.openFolderFromSearchHit(hit) }
                                            .padding(12.dp),
                                    ) {
                                        Row(
                                            verticalAlignment = Alignment.CenterVertically,
                                            horizontalArrangement = Arrangement.spacedBy(10.dp),
                                            modifier = Modifier.weight(1f),
                                        ) {
                                            Icon(Icons.Filled.Folder, null, tint = MirrormereColors.Accent)
                                            Column(modifier = Modifier.weight(1f)) {
                                                Text(
                                                    text = hit.folderPath.ifBlank { hit.libraryName },
                                                    color = MirrormereColors.Fg,
                                                    fontWeight = FontWeight.Medium,
                                                    fontSize = 13.sp,
                                                    maxLines = 1,
                                                    overflow = TextOverflow.Ellipsis,
                                                )
                                                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                                    if (hit.libraryName.isNotBlank()) {
                                                        Text(hit.libraryName, color = MirrormereColors.FgMuted, fontSize = 11.sp)
                                                    }
                                                    Text(
                                                        text = if (hit.matchReason == "semantic") "AI semantic" else hit.matchReason,
                                                        color = if (hit.matchReason == "semantic") MirrormereColors.Accent else MirrormereColors.Success,
                                                        fontSize = 10.sp,
                                                        fontWeight = FontWeight.Medium,
                                                    )
                                                }
                                            }
                                        }
                                        Text("%,d".format(hit.assetCount), color = MirrormereColors.FgMuted, fontSize = 12.sp)
                                    }
                                }
                            }
                        } else {
                            LazyColumn(
                                contentPadding = PaddingValues(horizontal = 12.dp, vertical = 4.dp),
                                verticalArrangement = Arrangement.spacedBy(8.dp),
                                modifier = Modifier.weight(1f),
                            ) {
                                folderRoots.forEach { lib ->
                                    item(key = "lib:${lib.libraryId}") {
                                        Text(
                                            text = "${lib.libraryName} (%,d)".format(lib.totalCount),
                                            fontSize = 13.sp,
                                            fontWeight = FontWeight.Bold,
                                            color = MirrormereColors.Accent,
                                            modifier = Modifier.padding(vertical = 4.dp),
                                        )
                                    }
                                    items(lib.children, key = { "${lib.libraryId}:${it.path}" }) { folder ->
                                        Row(
                                            verticalAlignment = Alignment.CenterVertically,
                                            horizontalArrangement = Arrangement.SpaceBetween,
                                            modifier = Modifier
                                                .fillMaxWidth()
                                                .clip(RoundedCornerShape(10.dp))
                                                .background(MirrormereColors.BgElevated)
                                                .border(1.dp, MirrormereColors.Border, RoundedCornerShape(10.dp))
                                                .clickable {
                                                    viewModel.pushFolder(
                                                        FolderDrill(lib.libraryId, folder.name, folder.path, folder.children),
                                                    )
                                                }
                                                .padding(12.dp),
                                        ) {
                                            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                                                Icon(Icons.Filled.Folder, null, tint = MirrormereColors.Accent)
                                                Text(folder.name, color = MirrormereColors.Fg, fontWeight = FontWeight.Medium)
                                            }
                                            Text("%,d".format(folder.totalCount), color = MirrormereColors.FgMuted, fontSize = 12.sp)
                                        }
                                    }
                                }
                            }
                        }
                    }
                }

                ExploreTab.COLLECTIONS -> {
                    LazyVerticalGrid(
                        columns = GridCells.Fixed(2),
                        contentPadding = PaddingValues(12.dp),
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                        verticalArrangement = Arrangement.spacedBy(10.dp),
                        modifier = Modifier.fillMaxSize(),
                    ) {
                        items(collections, key = { it.id }) { col ->
                            Column(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .clip(RoundedCornerShape(12.dp))
                                    .background(MirrormereColors.BgElevated)
                                    .border(1.dp, MirrormereColors.Border, RoundedCornerShape(12.dp))
                                    .clickable { viewModel.selectCollection(col) },
                            ) {
                                val cover = ApiClientFactory.resolveMediaUrl(baseUrl, col.coverUrls.firstOrNull())
                                Box(
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .aspectRatio(1.4f)
                                        .background(MirrormereColors.Bg),
                                ) {
                                    if (cover != null) {
                                        AsyncImage(cover, col.name, contentScale = ContentScale.Crop, modifier = Modifier.fillMaxSize())
                                    }
                                }
                                Column(Modifier.padding(10.dp)) {
                                    Text(col.name, fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = MirrormereColors.Fg, maxLines = 1, overflow = TextOverflow.Ellipsis)
                                    Text("${col.assetCount} photos · ${col.kind}", fontSize = 11.sp, color = MirrormereColors.FgMuted)
                                }
                            }
                        }
                    }
                }

                ExploreTab.MEMORIES -> {
                    if (memories.isEmpty()) {
                        Box(Modifier.fillMaxSize().padding(24.dp), contentAlignment = Alignment.Center) {
                            Text("No On This Day memories for today yet.", color = MirrormereColors.FgMuted)
                        }
                    } else {
                        LazyColumn(
                            contentPadding = PaddingValues(12.dp),
                            verticalArrangement = Arrangement.spacedBy(16.dp),
                            modifier = Modifier.fillMaxSize(),
                        ) {
                            items(memories, key = { it.memoryKey }) { group ->
                                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                                    Text(
                                        text = "${group.year} · ${group.yearsAgo} ${if (group.yearsAgo == 1) "year" else "years"} ago (${group.totalCount})",
                                        fontSize = 15.sp,
                                        fontWeight = FontWeight.Bold,
                                        color = MirrormereColors.Fg,
                                    )
                                    LazyRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                        itemsIndexed(group.assets, key = { _, a -> a.id }) { idx, asset ->
                                            PhotoGridTile(
                                                asset = asset,
                                                baseUrl = baseUrl,
                                                onClick = { onOpenLoupe(group.assets, idx) },
                                                modifier = Modifier.size(124.dp),
                                            )
                                        }
                                    }
                                }
                            }
                        }
                    }
                }

                ExploreTab.MAP -> Unit
            }
        }
    }

    // Move Selected Folder Items Sheet (`POST /api/folders/move-assets`)
    val activeFolder = folderStack.lastOrNull()
    if (showMoveFolderSheet && activeFolder != null && selectedFolderAssetIds.isNotEmpty()) {
        val cachedRoot = folderRoots.firstOrNull { it.libraryId == activeFolder.libraryId }
        FolderPickerSheet(
            api = api,
            targetLibraryId = activeFolder.libraryId,
            itemCount = selectedFolderAssetIds.size,
            cachedRoot = cachedRoot,
            title = "Move to Folder",
            actionVerb = "Move",
            showNormalizeToggle = false,
            onDismiss = { showMoveFolderSheet = false },
            onConfirm = { targetLibId, targetFolder, _ ->
                showMoveFolderSheet = false
                viewModel.moveSelectedFolderAssets(
                    targetLibraryId = targetLibId,
                    targetFolderPath = targetFolder,
                ) { result ->
                    result.onSuccess { res ->
                        val msg = buildString {
                            append("Moved ${res.movedCount} ${if (res.movedCount == 1) "item" else "items"} -> $targetFolder")
                            if (res.failedCount > 0) append(" (${res.failedCount} failed)")
                        }
                        Toast.makeText(context, msg, Toast.LENGTH_SHORT).show()
                    }.onFailure { err ->
                        Toast.makeText(
                            context,
                            "Move failed: ${ApiClientFactory.friendlyError(err)}",
                            Toast.LENGTH_LONG,
                        ).show()
                    }
                }
            },
        )
    }

    gpsSheetGroup?.let { group ->
        GpsTagDialog(
            assetIds = group.assetIds,
            api = api,
            baseUrl = baseUrl,
            onDismiss = { gpsSheetGroup = null },
            onTagged = { label ->
                viewModel.markUntaggedGroupTagged(group)
                gpsSheetGroup = null
                Toast.makeText(context, "Tagged ${group.photoCount} photos -> $label", Toast.LENGTH_SHORT).show()
            },
        )
    }
}

@Composable
private fun PagedAssetGrid(
    pagingItems: LazyPagingItems<AssetSummary>,
    baseUrl: String,
    onOpenLoupe: (List<AssetSummary>, Int) -> Unit,
    modifier: Modifier = Modifier,
    selectionMode: Boolean = false,
    selectedIds: Set<Long> = emptySet(),
    onToggleSelect: ((Long) -> Unit)? = null,
) {
    val refreshState = pagingItems.loadState.refresh
    val appendState = pagingItems.loadState.append

    if (refreshState is LoadState.Loading && pagingItems.itemCount == 0) {
        Box(modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
            CircularProgressIndicator(color = MirrormereColors.Accent)
        }
    } else if (refreshState is LoadState.Error && pagingItems.itemCount == 0) {
        Column(
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.Center,
            modifier = modifier.fillMaxSize().padding(24.dp),
        ) {
            Text(ApiClientFactory.friendlyError(refreshState.error), color = MirrormereColors.Danger, fontSize = 13.sp)
            Spacer(Modifier.height(10.dp))
            OutlinedButton(onClick = { pagingItems.retry() }) {
                Text("Retry")
            }
        }
    } else {
        LazyVerticalGrid(
            columns = GridCells.Fixed(3),
            contentPadding = PaddingValues(4.dp),
            horizontalArrangement = Arrangement.spacedBy(4.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp),
            modifier = modifier.fillMaxSize(),
        ) {
            items(
                count = pagingItems.itemCount,
                key = pagingItems.itemKey { it.id },
            ) { idx ->
                val asset = pagingItems[idx] ?: return@items
                val isSelected = asset.id in selectedIds
                PhotoGridTile(
                    asset = asset,
                    baseUrl = baseUrl,
                    selectionMode = selectionMode,
                    selected = isSelected,
                    onClick = {
                        if (selectionMode && onToggleSelect != null) {
                            onToggleSelect(asset.id)
                        } else {
                            val loaded = pagingItems.itemSnapshotList.items
                            val safeIdx = loaded.indexOfFirst { it.id == asset.id }.coerceAtLeast(0)
                            onOpenLoupe(loaded, safeIdx)
                        }
                    },
                    onLongClick = onToggleSelect?.let { toggle -> { toggle(asset.id) } },
                )
            }

            if (appendState is LoadState.Loading) {
                item(span = { GridItemSpan(3) }) {
                    Box(Modifier.fillMaxWidth().padding(16.dp), contentAlignment = Alignment.Center) {
                        CircularProgressIndicator(
                            Modifier.size(22.dp),
                            strokeWidth = 2.dp,
                            color = MirrormereColors.Accent,
                        )
                    }
                }
            } else if (appendState is LoadState.Error) {
                item(span = { GridItemSpan(3) }) {
                    Box(Modifier.fillMaxWidth().padding(12.dp), contentAlignment = Alignment.Center) {
                        TextButton(onClick = { pagingItems.retry() }) {
                            Text("Failed to load more — Tap to retry", color = MirrormereColors.Warning, fontSize = 12.sp)
                        }
                    }
                }
            }
        }
    }
}
