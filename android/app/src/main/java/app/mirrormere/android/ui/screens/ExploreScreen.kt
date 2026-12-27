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
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.lazy.grid.itemsIndexed
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.CalendarMonth
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.CollectionsBookmark
import androidx.compose.material.icons.filled.Folder
import androidx.compose.material.icons.filled.LocationOn
import androidx.compose.material.icons.filled.Map
import androidx.compose.material.icons.filled.People
import androidx.compose.material.icons.filled.VisibilityOff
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
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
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
import app.mirrormere.android.data.api.ApiClientFactory
import app.mirrormere.android.data.api.MirrormereApi
import app.mirrormere.android.data.model.AssetSummary
import app.mirrormere.android.data.model.CollectionOut
import app.mirrormere.android.data.model.FolderNode
import app.mirrormere.android.data.model.GeoIgnoreRequest
import app.mirrormere.android.data.model.GeoTagRequest
import app.mirrormere.android.data.model.LibraryFolderRoot
import app.mirrormere.android.data.model.MapClusterOut
import app.mirrormere.android.data.model.OnThisDayYearGroup
import app.mirrormere.android.data.model.PersonSummary
import app.mirrormere.android.data.model.UntaggedGroup
import app.mirrormere.android.ui.components.InteractiveTileMap
import app.mirrormere.android.ui.components.MapViewport
import app.mirrormere.android.ui.components.PhotoGridTile
import app.mirrormere.android.ui.theme.MirrormereColors
import coil3.compose.AsyncImage
import kotlinx.coroutines.launch

private enum class ExploreTab(val label: String) {
    PEOPLE("People"),
    MAP("Map"),
    NEEDS_GPS("Needs GPS"),
    FOLDERS("Folders"),
    COLLECTIONS("Albums"),
    MEMORIES("On This Day"),
}

private data class FolderDrill(
    val libraryId: Int,
    val title: String,
    val path: String,
    val children: List<FolderNode>,
)

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ExploreScreen(
    api: MirrormereApi,
    baseUrl: String,
    readOnly: Boolean,
    onOpenLoupe: (List<AssetSummary>, Int) -> Unit,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var tab by rememberSaveable { mutableStateOf(ExploreTab.PEOPLE) }

    // Drill-down sub-states
    var selectedPerson by remember { mutableStateOf<PersonSummary?>(null) }
    var selectedCollection by remember { mutableStateOf<CollectionOut?>(null) }
    var folderStack by remember { mutableStateOf<List<FolderDrill>>(emptyList()) }
    var mapClusterPhotos by remember { mutableStateOf<Pair<String, List<AssetSummary>>?>(null) }

    // Data holders
    var people by remember { mutableStateOf<List<PersonSummary>>(emptyList()) }
    var drillAssets by remember { mutableStateOf<List<AssetSummary>>(emptyList()) }
    var mapClusters by remember { mutableStateOf<List<MapClusterOut>>(emptyList()) }
    var totalGeotagged by remember { mutableIntStateOf(0) }
    var untaggedGroups by remember { mutableStateOf<List<UntaggedGroup>>(emptyList()) }
    var totalUntagged by remember { mutableIntStateOf(0) }
    var gpsSheetGroup by remember { mutableStateOf<UntaggedGroup?>(null) }
    var folderRoots by remember { mutableStateOf<List<LibraryFolderRoot>>(emptyList()) }
    var collections by remember { mutableStateOf<List<CollectionOut>>(emptyList()) }
    var memories by remember { mutableStateOf<List<OnThisDayYearGroup>>(emptyList()) }
    var loading by remember { mutableStateOf(true) }
    var error by remember { mutableStateOf<String?>(null) }

    val inDrillDown = selectedPerson != null || selectedCollection != null ||
        folderStack.isNotEmpty() || mapClusterPhotos != null

    BackHandler(enabled = inDrillDown) {
        when {
            mapClusterPhotos != null -> mapClusterPhotos = null
            selectedPerson != null -> selectedPerson = null
            selectedCollection != null -> selectedCollection = null
            folderStack.isNotEmpty() -> folderStack = folderStack.dropLast(1)
        }
    }

    LaunchedEffect(tab) {
        error = null
        loading = true
        try {
            when (tab) {
                ExploreTab.PEOPLE -> people = api.getPeopleOverview().people
                ExploreTab.MAP -> {
                    val res = api.getMapClusters(20.0, 55.0, -130.0, -60.0, 4)
                    mapClusters = res.clusters
                    totalGeotagged = res.totalGeotagged
                }
                ExploreTab.NEEDS_GPS -> {
                    val res = api.getUntaggedGroups(limit = 25, showIgnored = false)
                    untaggedGroups = res.groups
                    totalUntagged = res.totalUntaggedAssets
                }
                ExploreTab.FOLDERS -> folderRoots = api.getFolderTree().libraries
                ExploreTab.COLLECTIONS -> collections = api.getCollections().items
                ExploreTab.MEMORIES -> memories = api.getOnThisDay().groups
            }
        } catch (e: Exception) {
            error = e.message ?: "Failed to load ${tab.label}"
        } finally {
            loading = false
        }
    }

    LaunchedEffect(selectedPerson?.id) {
        val p = selectedPerson ?: return@LaunchedEffect
        loading = true
        try {
            drillAssets = api.getPersonAssets(p.id, limit = 120).items
        } catch (_: Exception) {
            drillAssets = emptyList()
        } finally {
            loading = false
        }
    }

    LaunchedEffect(selectedCollection?.id) {
        val c = selectedCollection ?: return@LaunchedEffect
        loading = true
        try {
            drillAssets = api.getCollectionAssets(c.id, limit = 120).items
        } catch (_: Exception) {
            drillAssets = emptyList()
        } finally {
            loading = false
        }
    }

    LaunchedEffect(folderStack.lastOrNull()?.path, folderStack.lastOrNull()?.libraryId) {
        val top = folderStack.lastOrNull() ?: return@LaunchedEffect
        loading = true
        try {
            drillAssets = api.getFolderAssets(
                libraryId = top.libraryId,
                folderPath = top.path,
                includeSubfolders = false,
                limit = 120,
            ).items
        } catch (_: Exception) {
            drillAssets = emptyList()
        } finally {
            loading = false
        }
    }

    fun fetchMapViewport(vp: MapViewport) {
        scope.launch {
            try {
                val res = api.getMapClusters(vp.minLat, vp.maxLat, vp.minLon, vp.maxLon, vp.zoom)
                mapClusters = res.clusters
                totalGeotagged = res.totalGeotagged
            } catch (_: Exception) {
            }
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(MirrormereColors.Bg),
    ) {
        // Header or Drill-down Bar
        if (inDrillDown) {
            val title = when {
                mapClusterPhotos != null -> mapClusterPhotos!!.first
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
                IconButton(
                    onClick = {
                        when {
                            mapClusterPhotos != null -> mapClusterPhotos = null
                            selectedPerson != null -> selectedPerson = null
                            selectedCollection != null -> selectedCollection = null
                            folderStack.isNotEmpty() -> folderStack = folderStack.dropLast(1)
                        }
                    },
                ) {
                    Icon(Icons.AutoMirrored.Filled.ArrowBack, "Back", tint = MirrormereColors.Fg)
                }
                Text(
                    text = title,
                    fontSize = 17.sp,
                    fontWeight = FontWeight.Bold,
                    color = MirrormereColors.Fg,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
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
                        onClick = { tab = item },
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
        if (mapClusterPhotos != null) {
            val photos = mapClusterPhotos!!.second
            LazyVerticalGrid(
                columns = GridCells.Fixed(3),
                contentPadding = PaddingValues(4.dp),
                horizontalArrangement = Arrangement.spacedBy(4.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp),
                modifier = Modifier.fillMaxSize(),
            ) {
                itemsIndexed(photos, key = { _, a -> a.id }) { idx, asset ->
                    PhotoGridTile(asset, baseUrl, onClick = { onOpenLoupe(photos, idx) })
                }
            }
        } else if (selectedPerson != null || selectedCollection != null) {
            if (loading) {
                Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                    CircularProgressIndicator(color = MirrormereColors.Accent)
                }
            } else {
                LazyVerticalGrid(
                    columns = GridCells.Fixed(3),
                    contentPadding = PaddingValues(4.dp),
                    horizontalArrangement = Arrangement.spacedBy(4.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp),
                    modifier = Modifier.fillMaxSize(),
                ) {
                    itemsIndexed(drillAssets, key = { _, a -> a.id }) { idx, asset ->
                        PhotoGridTile(asset, baseUrl, onClick = { onOpenLoupe(drillAssets, idx) })
                    }
                }
            }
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
                                        folderStack = folderStack + FolderDrill(
                                            currentFolder.libraryId,
                                            child.name,
                                            child.path,
                                            child.children,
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
                if (loading) {
                    Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                        CircularProgressIndicator(color = MirrormereColors.Accent)
                    }
                } else {
                    LazyVerticalGrid(
                        columns = GridCells.Fixed(3),
                        contentPadding = PaddingValues(4.dp),
                        horizontalArrangement = Arrangement.spacedBy(4.dp),
                        verticalArrangement = Arrangement.spacedBy(4.dp),
                        modifier = Modifier.weight(1f),
                    ) {
                        itemsIndexed(drillAssets, key = { _, a -> a.id }) { idx, asset ->
                            PhotoGridTile(asset, baseUrl, onClick = { onOpenLoupe(drillAssets, idx) })
                        }
                    }
                }
            }
        } else if (tab == ExploreTab.MAP) {
            Box(Modifier.fillMaxSize()) {
                InteractiveTileMap(
                    baseUrl = baseUrl,
                    initialLat = 40.4406,
                    initialLon = -79.9959,
                    initialZoom = 5.0,
                    clusters = mapClusters,
                    onViewportChanged = { fetchMapViewport(it) },
                    onClusterClick = { cluster ->
                        if (cluster.bbox.size == 4) {
                            scope.launch {
                                try {
                                    // bbox is [min_lon, min_lat, max_lon, max_lat]
                                    val bboxParam = cluster.bbox.joinToString(",")
                                    val res = api.search(bbox = bboxParam, limit = 90)
                                    if (res.items.isNotEmpty()) {
                                        mapClusterPhotos = (cluster.placeLabel ?: "${cluster.count} Photos Here") to res.items
                                    }
                                } catch (_: Exception) {
                                }
                            }
                        }
                    },
                    modifier = Modifier.fillMaxSize(),
                )
                if (totalGeotagged > 0) {
                    Text(
                        text = "%,d geotagged photos · tap a cluster to open".format(totalGeotagged),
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
                                    .clickable { selectedPerson = person },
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
                    LazyColumn(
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
                                                    scope.launch {
                                                        try {
                                                            api.tagAssetsGeo(
                                                                GeoTagRequest(
                                                                    assetIds = group.assetIds,
                                                                    lat = rec.lat,
                                                                    lon = rec.lon,
                                                                    placeName = rec.placeName,
                                                                    writeExif = true,
                                                                    background = true,
                                                                )
                                                            )
                                                            untaggedGroups = untaggedGroups.filterNot { it.groupKey == group.groupKey }
                                                            Toast.makeText(context, "Tagged ${group.photoCount} photos (EXIF queued)", Toast.LENGTH_SHORT).show()
                                                        } catch (e: Exception) {
                                                            Toast.makeText(context, "Failed: ${e.message}", Toast.LENGTH_SHORT).show()
                                                        }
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
                                                scope.launch {
                                                    try {
                                                        api.ignoreUntagged(GeoIgnoreRequest(group.assetIds))
                                                        untaggedGroups = untaggedGroups.filterNot { it.groupKey == group.groupKey }
                                                        Toast.makeText(context, "Ignored group", Toast.LENGTH_SHORT).show()
                                                    } catch (e: Exception) {
                                                        Toast.makeText(context, "Ignore failed: ${e.message}", Toast.LENGTH_SHORT).show()
                                                    }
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
                    }
                }

                ExploreTab.FOLDERS -> {
                    LazyColumn(
                        contentPadding = PaddingValues(12.dp),
                        verticalArrangement = Arrangement.spacedBy(8.dp),
                        modifier = Modifier.fillMaxSize(),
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
                                            folderStack = listOf(
                                                FolderDrill(lib.libraryId, folder.name, folder.path, folder.children)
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
                                    .clickable { selectedCollection = col },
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

    gpsSheetGroup?.let { group ->
        ModalBottomSheet(
            onDismissRequest = { gpsSheetGroup = null },
            containerColor = MirrormereColors.BgElevated,
        ) {
            GpsTagSheetContent(
                assetIds = group.assetIds,
                api = api,
                baseUrl = baseUrl,
                onTagged = { label ->
                    untaggedGroups = untaggedGroups.filterNot { it.groupKey == group.groupKey }
                    gpsSheetGroup = null
                    Toast.makeText(context, "Tagged ${group.photoCount} photos -> $label", Toast.LENGTH_SHORT).show()
                },
            )
        }
    }
}
