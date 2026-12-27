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
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.itemsIndexed
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Search
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.mirrormere.android.data.api.MirrormereApi
import app.mirrormere.android.data.model.AssetSummary
import app.mirrormere.android.ui.components.PhotoGridTile
import app.mirrormere.android.ui.theme.MirrormereColors
import kotlinx.coroutines.launch

@Composable
fun SearchScreen(
    api: MirrormereApi,
    baseUrl: String,
    onOpenLoupe: (List<AssetSummary>, Int) -> Unit,
) {
    val scope = rememberCoroutineScope()
    var query by remember { mutableStateOf("") }
    var fourPlusOnly by remember { mutableStateOf(false) }
    var hideClutter by remember { mutableStateOf(false) }
    var videosOnly by remember { mutableStateOf(false) }
    var results by remember { mutableStateOf<List<AssetSummary>>(emptyList()) }
    var totalCount by remember { mutableIntStateOf(0) }
    var queryMs by remember { mutableStateOf<Double?>(null) }
    var loading by remember { mutableStateOf(false) }
    var searchedOnce by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }

    fun runSearch() {
        scope.launch {
            loading = true
            error = null
            searchedOnce = true
            try {
                val res = api.search(
                    query = query.trim().ifBlank { null },
                    mode = "hybrid",
                    minRating = if (fourPlusOnly) 4 else null,
                    mediaType = if (videosOnly) "video" else null,
                    excludeClutter = if (hideClutter) true else null,
                    limit = 90,
                )
                results = res.items
                totalCount = res.totalCount
                queryMs = res.queryMs
            } catch (e: Exception) {
                error = e.message ?: "Search failed"
            } finally {
                loading = false
            }
        }
    }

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
                    onValueChange = { query = it },
                    placeholder = { Text("beach sunset, dog, Pittsburgh, concert…") },
                    singleLine = true,
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                    keyboardActions = KeyboardActions(onSearch = { runSearch() }),
                    modifier = Modifier.weight(1f),
                )
                Button(
                    onClick = { runSearch() },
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
                        onClick = { fourPlusOnly = !fourPlusOnly },
                        label = { Text("4+ ★", fontSize = 12.sp) },
                    )
                }
                item {
                    FilterChip(
                        selected = hideClutter,
                        onClick = { hideClutter = !hideClutter },
                        label = { Text("Hide Clutter", fontSize = 12.sp) },
                    )
                }
                item {
                    FilterChip(
                        selected = videosOnly,
                        onClick = { videosOnly = !videosOnly },
                        label = { Text("Videos", fontSize = 12.sp) },
                    )
                }
            }
            if (searchedOnce && !loading && error == null) {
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

        if (loading) {
            Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                CircularProgressIndicator(color = MirrormereColors.Accent)
            }
        } else if (error != null) {
            Box(Modifier.fillMaxSize().padding(24.dp), contentAlignment = Alignment.Center) {
                Text(error!!, color = MirrormereColors.Danger)
            }
        } else if (searchedOnce && results.isEmpty()) {
            Box(Modifier.fillMaxSize().padding(24.dp), contentAlignment = Alignment.Center) {
                Text("No matching photos found.", color = MirrormereColors.FgMuted)
            }
        } else {
            LazyVerticalGrid(
                columns = GridCells.Fixed(3),
                contentPadding = PaddingValues(4.dp),
                horizontalArrangement = Arrangement.spacedBy(4.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp),
                modifier = Modifier.fillMaxSize(),
            ) {
                itemsIndexed(results, key = { _, a -> a.id }) { idx, asset ->
                    PhotoGridTile(
                        asset = asset,
                        baseUrl = baseUrl,
                        onClick = { onOpenLoupe(results, idx) },
                    )
                }
            }
        }
    }
}
