package app.mirrormere.android.ui.screens

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.itemsIndexed
import androidx.compose.foundation.lazy.grid.rememberLazyGridState
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.GridView
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.mirrormere.android.data.api.MirrormereApi
import app.mirrormere.android.data.model.AssetSummary
import app.mirrormere.android.ui.components.PhotoGridTile
import app.mirrormere.android.ui.theme.MirrormereColors
import kotlinx.coroutines.launch

enum class TimelineFilter(val label: String) {
    ALL("All"),
    PICKS("Picks"),
    FOUR_PLUS("4+ ★"),
    VIDEOS("Videos"),
}

@Composable
fun TimelineScreen(
    api: MirrormereApi,
    baseUrl: String,
    refreshTick: Int,
    onOpenLoupe: (List<AssetSummary>, Int) -> Unit,
) {
    val scope = rememberCoroutineScope()
    val gridState = rememberLazyGridState()
    var filter by remember { mutableStateOf(TimelineFilter.ALL) }
    var columns by remember { mutableIntStateOf(3) }
    var items by remember { mutableStateOf<List<AssetSummary>>(emptyList()) }
    var nextCursor by remember { mutableStateOf<String?>(null) }
    var totalCount by remember { mutableIntStateOf(0) }
    var loading by remember { mutableStateOf(true) }
    var loadingMore by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }

    suspend fun loadPage(cursor: String?) {
        if (cursor == null) loading = true else loadingMore = true
        error = null
        try {
            val res = api.listAssets(
                cursor = cursor,
                limit = 90,
                flag = if (filter == TimelineFilter.PICKS) "pick" else null,
                minRating = if (filter == TimelineFilter.FOUR_PLUS) 4 else null,
                mediaType = if (filter == TimelineFilter.VIDEOS) "video" else null,
            )
            if (cursor == null) {
                items = res.items
            } else {
                val seen = items.map { it.id }.toHashSet()
                items = items + res.items.filter { it.id !in seen }
            }
            nextCursor = res.nextCursor
            totalCount = res.totalCount
        } catch (e: Exception) {
            error = e.message ?: "Failed to load timeline"
        } finally {
            loading = false
            loadingMore = false
        }
    }

    LaunchedEffect(filter, refreshTick) {
        loadPage(null)
    }

    val shouldLoadMore by remember {
        derivedStateOf {
            val lastVisible = gridState.layoutInfo.visibleItemsInfo.lastOrNull()?.index ?: 0
            items.isNotEmpty() && lastVisible >= items.size - 18 && nextCursor != null && !loadingMore && !loading
        }
    }

    LaunchedEffect(shouldLoadMore) {
        if (shouldLoadMore) {
            loadPage(nextCursor)
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(MirrormereColors.Bg),
    ) {
        // Header + Filter Bar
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
                    text = "Timeline",
                    fontSize = 18.sp,
                    fontWeight = FontWeight.Bold,
                    color = MirrormereColors.Fg,
                )
                Text(
                    text = if (totalCount > 0) "%,d items".format(totalCount) else "Mirrormere",
                    fontSize = 11.sp,
                    color = MirrormereColors.FgMuted,
                )
            }
            Row {
                IconButton(onClick = { columns = if (columns == 3) 4 else 3 }) {
                    Icon(Icons.Filled.GridView, contentDescription = "Toggle grid density", tint = MirrormereColors.FgMuted)
                }
                IconButton(onClick = { scope.launch { loadPage(null) } }) {
                    Icon(Icons.Filled.Refresh, contentDescription = "Refresh", tint = MirrormereColors.FgMuted)
                }
            }
        }

        LazyRow(
            contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            modifier = Modifier.fillMaxWidth(),
        ) {
            items(TimelineFilter.entries.size) { idx ->
                val f = TimelineFilter.entries[idx]
                FilterChip(
                    selected = filter == f,
                    onClick = { filter = f },
                    label = { Text(f.label, fontSize = 12.sp) },
                )
            }
        }

        if (error != null && items.isEmpty()) {
            Box(Modifier.fillMaxSize().padding(24.dp), contentAlignment = Alignment.Center) {
                Text(text = error!!, color = MirrormereColors.Danger, fontSize = 13.sp)
            }
        } else if (loading && items.isEmpty()) {
            Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                CircularProgressIndicator(color = MirrormereColors.Accent)
            }
        } else {
            LazyVerticalGrid(
                state = gridState,
                columns = GridCells.Fixed(columns),
                contentPadding = PaddingValues(4.dp),
                horizontalArrangement = Arrangement.spacedBy(4.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp),
                modifier = Modifier.fillMaxSize(),
            ) {
                itemsIndexed(items, key = { _, a -> a.id }) { idx, asset ->
                    PhotoGridTile(
                        asset = asset,
                        baseUrl = baseUrl,
                        onClick = { onOpenLoupe(items, idx) },
                    )
                }
                if (loadingMore) {
                    item {
                        Box(Modifier.fillMaxWidth().padding(16.dp), contentAlignment = Alignment.Center) {
                            CircularProgressIndicator(Modifier.size(22.dp), strokeWidth = 2.dp, color = MirrormereColors.Accent)
                        }
                    }
                }
            }
        }
    }
}
