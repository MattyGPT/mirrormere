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
import androidx.compose.foundation.lazy.grid.GridItemSpan
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.rememberLazyGridState
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Search
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.paging.LoadState
import androidx.paging.compose.collectAsLazyPagingItems
import androidx.paging.compose.itemKey
import app.mirrormere.android.data.api.ApiClientFactory
import app.mirrormere.android.data.model.AssetSummary
import app.mirrormere.android.ui.components.PhotoGridTile
import app.mirrormere.android.ui.theme.MirrormereColors
import app.mirrormere.android.ui.viewmodel.SearchViewModel

@Composable
fun SearchScreen(
    viewModel: SearchViewModel,
    baseUrl: String,
    onOpenLoupe: (List<AssetSummary>, Int) -> Unit,
) {
    val gridState = rememberLazyGridState()
    val query by viewModel.query.collectAsStateWithLifecycle()
    val fourPlusOnly by viewModel.fourPlusOnly.collectAsStateWithLifecycle()
    val hideClutter by viewModel.hideClutter.collectAsStateWithLifecycle()
    val videosOnly by viewModel.videosOnly.collectAsStateWithLifecycle()
    val searchedOnce by viewModel.searchedOnce.collectAsStateWithLifecycle()
    val totalCount by viewModel.totalCount.collectAsStateWithLifecycle()
    val queryMs by viewModel.queryMs.collectAsStateWithLifecycle()
    val pagingItems = viewModel.pagedResults.collectAsLazyPagingItems()

    val refreshState = pagingItems.loadState.refresh
    val appendState = pagingItems.loadState.append

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(MirrormereColors.Bg),
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .background(MirrormereColors.BgElevated)
                .padding(12.dp),
        ) {
            Text(
                text = "Hybrid AI Search",
                fontSize = 18.sp,
                fontWeight = FontWeight.Bold,
                color = MirrormereColors.Fg,
            )
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                modifier = Modifier.fillMaxWidth().padding(top = 8.dp),
            ) {
                OutlinedTextField(
                    value = query,
                    onValueChange = { viewModel.setQuery(it) },
                    placeholder = { Text("beach sunset, dog, Pittsburgh, concert…") },
                    singleLine = true,
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                    keyboardActions = KeyboardActions(onSearch = { viewModel.runSearch() }),
                    modifier = Modifier.weight(1f),
                )
                Button(
                    onClick = { viewModel.runSearch() },
                    colors = ButtonDefaults.buttonColors(
                        containerColor = MirrormereColors.Accent,
                        contentColor = Color(0xFF11121A),
                    ),
                ) {
                    Icon(Icons.Filled.Search, contentDescription = "Search")
                }
            }
            LazyRow(
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                modifier = Modifier.padding(top = 8.dp),
            ) {
                item {
                    FilterChip(
                        selected = fourPlusOnly,
                        onClick = { viewModel.toggleFourPlus() },
                        label = { Text("4+ ★", fontSize = 12.sp) },
                    )
                }
                item {
                    FilterChip(
                        selected = hideClutter,
                        onClick = { viewModel.toggleHideClutter() },
                        label = { Text("Hide Clutter", fontSize = 12.sp) },
                    )
                }
                item {
                    FilterChip(
                        selected = videosOnly,
                        onClick = { viewModel.toggleVideosOnly() },
                        label = { Text("Videos", fontSize = 12.sp) },
                    )
                }
            }
            if (searchedOnce && refreshState !is LoadState.Loading && refreshState !is LoadState.Error) {
                Text(
                    text = "%,d matches%s".format(
                        totalCount,
                        queryMs?.let { " · %.0f ms".format(it) } ?: "",
                    ),
                    fontSize = 11.sp,
                    color = MirrormereColors.FgMuted,
                    modifier = Modifier.padding(top = 4.dp),
                )
            }
        }

        if (searchedOnce && refreshState is LoadState.Loading && pagingItems.itemCount == 0) {
            Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                CircularProgressIndicator(color = MirrormereColors.Accent)
            }
        } else if (searchedOnce && refreshState is LoadState.Error && pagingItems.itemCount == 0) {
            Column(
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(10.dp),
                modifier = Modifier.fillMaxSize().padding(24.dp),
            ) {
                Text(
                    text = ApiClientFactory.friendlyError(refreshState.error),
                    color = MirrormereColors.Danger,
                )
                OutlinedButton(onClick = { pagingItems.retry() }) {
                    Text("Retry")
                }
            }
        } else if (searchedOnce && refreshState is LoadState.NotLoading && pagingItems.itemCount == 0) {
            Box(Modifier.fillMaxSize().padding(24.dp), contentAlignment = Alignment.Center) {
                Text("No matching photos found.", color = MirrormereColors.FgMuted)
            }
        } else {
            LazyVerticalGrid(
                state = gridState,
                columns = GridCells.Fixed(3),
                contentPadding = PaddingValues(4.dp),
                horizontalArrangement = Arrangement.spacedBy(4.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp),
                modifier = Modifier.fillMaxSize(),
            ) {
                items(
                    count = pagingItems.itemCount,
                    key = pagingItems.itemKey { it.id },
                ) { idx ->
                    val asset = pagingItems[idx] ?: return@items
                    PhotoGridTile(
                        asset = asset,
                        baseUrl = baseUrl,
                        onClick = {
                            val loaded = pagingItems.itemSnapshotList.items
                            val safeIdx = loaded.indexOfFirst { it.id == asset.id }.coerceAtLeast(0)
                            onOpenLoupe(loaded, safeIdx)
                        },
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
                                Text("Load more failed — Tap to retry", color = MirrormereColors.Warning, fontSize = 12.sp)
                            }
                        }
                    }
                }
            }
        }
    }
}
