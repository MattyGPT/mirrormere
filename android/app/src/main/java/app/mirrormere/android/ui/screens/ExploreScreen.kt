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
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.LocationOn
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
import app.mirrormere.android.data.model.GeoIgnoreRequest
import app.mirrormere.android.data.model.GeoTagRequest
import app.mirrormere.android.data.model.PersonSummary
import app.mirrormere.android.data.model.UntaggedGroup
import app.mirrormere.android.ui.components.PhotoGridTile
import app.mirrormere.android.ui.theme.MirrormereColors
import coil3.compose.AsyncImage
import kotlinx.coroutines.launch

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
    var tab by remember { mutableStateOf("people") } // "people" | "gps"
    var people by remember { mutableStateOf<List<PersonSummary>>(emptyList()) }
    var selectedPerson by remember { mutableStateOf<PersonSummary?>(null) }
    var personAssets by remember { mutableStateOf<List<AssetSummary>>(emptyList()) }
    var untaggedGroups by remember { mutableStateOf<List<UntaggedGroup>>(emptyList()) }
    var totalUntagged by remember { mutableIntStateOf(0) }
    var gpsSheetGroup by remember { mutableStateOf<UntaggedGroup?>(null) }
    var loading by remember { mutableStateOf(true) }
    var error by remember { mutableStateOf<String?>(null) }

    BackHandler(enabled = selectedPerson != null) {
        selectedPerson = null
    }

    suspend fun loadPeople() {
        loading = true
        error = null
        try {
            people = api.getPeopleOverview().people
        } catch (e: Exception) {
            error = e.message ?: "Failed to load people"
        } finally {
            loading = false
        }
    }

    suspend fun loadUntaggedGps() {
        loading = true
        error = null
        try {
            val res = api.getUntaggedGroups(limit = 25, showIgnored = false)
            untaggedGroups = res.groups
            totalUntagged = res.totalUntaggedAssets
        } catch (e: Exception) {
            error = e.message ?: "Failed to load Needs GPS groups"
        } finally {
            loading = false
        }
    }

    LaunchedEffect(tab) {
        if (tab == "people") loadPeople() else loadUntaggedGps()
    }

    LaunchedEffect(selectedPerson?.id) {
        val p = selectedPerson ?: return@LaunchedEffect
        loading = true
        try {
            personAssets = api.getPersonAssets(p.id, limit = 120).items
        } catch (_: Exception) {
            personAssets = emptyList()
        } finally {
            loading = false
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(MirrormereColors.Bg),
    ) {
        // Header
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            modifier = Modifier
                .fillMaxWidth()
                .background(MirrormereColors.BgElevated)
                .padding(horizontal = 12.dp, vertical = 8.dp),
        ) {
            if (selectedPerson != null) {
                IconButton(onClick = { selectedPerson = null }) {
                    Icon(Icons.AutoMirrored.Filled.ArrowBack, "Back", tint = MirrormereColors.Fg)
                }
                Column {
                    Text(selectedPerson!!.name, fontSize = 17.sp, fontWeight = FontWeight.Bold, color = MirrormereColors.Fg)
                    Text("${selectedPerson!!.assetCount} photos", fontSize = 11.sp, color = MirrormereColors.FgMuted)
                }
            } else {
                FilterChip(
                    selected = tab == "people",
                    onClick = { tab = "people" },
                    label = { Text("People & Pets") },
                    leadingIcon = { Icon(Icons.Filled.People, null, Modifier.size(16.dp)) },
                )
                FilterChip(
                    selected = tab == "gps",
                    onClick = { tab = "gps" },
                    label = {
                        Text(if (totalUntagged > 0) "Needs GPS (%,d)".format(totalUntagged) else "Needs GPS")
                    },
                    leadingIcon = { Icon(Icons.Filled.LocationOn, null, Modifier.size(16.dp)) },
                )
            }
        }

        if (loading) {
            Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                CircularProgressIndicator(color = MirrormereColors.Accent)
            }
        } else if (error != null) {
            Box(Modifier.fillMaxSize().padding(20.dp), contentAlignment = Alignment.Center) {
                Text(error!!, color = MirrormereColors.Danger)
            }
        } else if (selectedPerson != null) {
            LazyVerticalGrid(
                columns = GridCells.Fixed(3),
                contentPadding = PaddingValues(4.dp),
                horizontalArrangement = Arrangement.spacedBy(4.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp),
                modifier = Modifier.fillMaxSize(),
            ) {
                itemsIndexed(personAssets, key = { _, a -> a.id }) { idx, asset ->
                    PhotoGridTile(
                        asset = asset,
                        baseUrl = baseUrl,
                        onClick = { onOpenLoupe(personAssets, idx) },
                    )
                }
            }
        } else if (tab == "people") {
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
                        Text(
                            text = person.name,
                            fontSize = 13.sp,
                            fontWeight = FontWeight.Medium,
                            color = MirrormereColors.Fg,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                        Text(
                            text = "${person.assetCount}",
                            fontSize = 11.sp,
                            color = MirrormereColors.FgMuted,
                        )
                    }
                }
            }
        } else {
            // Needs GPS Studio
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
                        Row(
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.SpaceBetween,
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Column(modifier = Modifier.weight(1f)) {
                                Text(
                                    text = "${group.captureDay} · ${group.folderName}",
                                    fontWeight = FontWeight.SemiBold,
                                    fontSize = 14.sp,
                                    color = MirrormereColors.Fg,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                )
                                Text(
                                    text = "${group.photoCount} photos · ${group.cameraModel}",
                                    fontSize = 11.sp,
                                    color = MirrormereColors.FgMuted,
                                )
                            }
                        }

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
                                            AsyncImage(
                                                model = url,
                                                contentDescription = prev.filename,
                                                contentScale = ContentScale.Crop,
                                                modifier = Modifier.fillMaxSize(),
                                            )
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
                                Text(
                                    text = "${rec.displayPath} (${(rec.confidence * 100).toInt()}%)",
                                    fontWeight = FontWeight.SemiBold,
                                    fontSize = 12.sp,
                                    color = MirrormereColors.Fg,
                                )
                                if (rec.reason.isNotBlank()) {
                                    Text(rec.reason, fontSize = 11.sp, color = MirrormereColors.FgMuted)
                                }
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
                                                    Toast.makeText(
                                                        context,
                                                        "Tagged ${group.photoCount} photos (EXIF queued)",
                                                        Toast.LENGTH_SHORT,
                                                    ).show()
                                                } catch (e: Exception) {
                                                    Toast.makeText(context, "Failed: ${e.message}", Toast.LENGTH_SHORT).show()
                                                }
                                            }
                                        },
                                        colors = ButtonDefaults.buttonColors(
                                            containerColor = MirrormereColors.Success,
                                            contentColor = Color(0xFF11121A),
                                        ),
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
                            Row(
                                horizontalArrangement = Arrangement.spacedBy(8.dp),
                                modifier = Modifier.fillMaxWidth(),
                            ) {
                                OutlinedButton(
                                    onClick = { gpsSheetGroup = group },
                                    modifier = Modifier.weight(1f),
                                ) {
                                    Icon(Icons.Filled.LocationOn, null, Modifier.size(16.dp))
                                    Spacer(Modifier.size(4.dp))
                                    Text("Search Place", fontSize = 12.sp)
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
    }

    gpsSheetGroup?.let { group ->
        ModalBottomSheet(
            onDismissRequest = { gpsSheetGroup = null },
            containerColor = MirrormereColors.BgElevated,
        ) {
            GpsTagSheetContent(
                assetIds = group.assetIds,
                api = api,
                onTagged = { label ->
                    untaggedGroups = untaggedGroups.filterNot { it.groupKey == group.groupKey }
                    gpsSheetGroup = null
                    Toast.makeText(context, "Tagged ${group.photoCount} photos -> $label", Toast.LENGTH_SHORT).show()
                },
            )
        }
    }
}
