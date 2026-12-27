package app.mirrormere.android.ui.screens

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.widget.Toast
import androidx.activity.compose.BackHandler
import androidx.browser.customtabs.CustomTabsIntent
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.pager.HorizontalPager
import androidx.compose.foundation.pager.rememberPagerState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.AutoAwesome
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.Info
import androidx.compose.material.icons.filled.Link
import androidx.compose.material.icons.filled.LocationOn
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.filled.Share
import androidx.compose.material.icons.filled.Star
import androidx.compose.material.icons.outlined.StarBorder
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.AssistChip
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.FileProvider
import app.mirrormere.android.data.api.ApiClientFactory
import app.mirrormere.android.data.api.MirrormereApi
import app.mirrormere.android.data.model.AssetDetail
import app.mirrormere.android.data.model.AssetPatchRequest
import app.mirrormere.android.data.model.AssetSummary
import app.mirrormere.android.data.model.DeleteAssetRequest
import app.mirrormere.android.data.model.GeoRecommendation
import app.mirrormere.android.data.model.GeoRecommendationsRequest
import app.mirrormere.android.data.model.GeoSearchResult
import app.mirrormere.android.data.model.GeoTagRequest
import app.mirrormere.android.data.model.ShareLinkCreateRequest
import app.mirrormere.android.ui.theme.MirrormereColors
import coil3.compose.AsyncImage
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request
import java.io.File

@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
fun LoupeScreen(
    assets: List<AssetSummary>,
    initialIndex: Int,
    api: MirrormereApi,
    okHttpClient: OkHttpClient,
    baseUrl: String,
    readOnly: Boolean,
    onClose: () -> Unit,
    onMutated: () -> Unit,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val pagerState = rememberPagerState(
        initialPage = initialIndex.coerceIn(0, (assets.size - 1).coerceAtLeast(0)),
        pageCount = { assets.size },
    )
    val currentSummary = assets.getOrNull(pagerState.currentPage)
    var detail by remember { mutableStateOf<AssetDetail?>(null) }
    var currentRating by remember { mutableIntStateOf(currentSummary?.rating ?: 0) }
    var currentFlag by remember { mutableStateOf(currentSummary?.flag ?: "none") }
    var showInfoSheet by remember { mutableStateOf(false) }
    var showGpsSheet by remember { mutableStateOf(false) }
    var confirmDelete by remember { mutableStateOf(false) }
    var busyAction by remember { mutableStateOf(false) }

    // Support Android system Back button & edge-swipe gesture to exit Loupe cleanly
    BackHandler(enabled = !showInfoSheet && !showGpsSheet && !confirmDelete) {
        onClose()
    }

    LaunchedEffect(currentSummary?.id) {
        if (currentSummary != null) {
            currentRating = currentSummary.rating
            currentFlag = currentSummary.flag
            detail = null
            try {
                val loaded = api.getAssetDetail(currentSummary.id)
                detail = loaded
                currentRating = loaded.rating
                currentFlag = loaded.flag
            } catch (_: Exception) {
            }
        }
    }

    fun showToast(msg: String) {
        Toast.makeText(context, msg, Toast.LENGTH_SHORT).show()
    }

    fun sharePhotoNatively(asset: AssetSummary) {
        scope.launch {
            busyAction = true
            try {
                val url = ApiClientFactory.resolveMediaUrl(
                    baseUrl,
                    detail?.loupeUrl ?: asset.gridUrl ?: asset.microUrl,
                ) ?: return@launch
                val shareFile = withContext(Dispatchers.IO) {
                    val dir = File(context.cacheDir, "shared").apply { mkdirs() }
                    val out = File(dir, asset.filename.ifBlank { "photo_${asset.id}.jpg" })
                    val req = Request.Builder().url(url).build()
                    okHttpClient.newCall(req).execute().use { resp ->
                        if (!resp.isSuccessful) error("Download failed (${resp.code})")
                        resp.body?.byteStream()?.use { input ->
                            out.outputStream().use { output -> input.copyTo(output) }
                        }
                    }
                    out
                }
                val uri = FileProvider.getUriForFile(
                    context,
                    "${context.packageName}.fileprovider",
                    shareFile,
                )
                val intent = Intent(Intent.ACTION_SEND).apply {
                    type = "image/*"
                    putExtra(Intent.EXTRA_STREAM, uri)
                    addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                }
                context.startActivity(Intent.createChooser(intent, "Share photo"))
            } catch (e: Exception) {
                showToast("Share failed: ${e.message}")
            } finally {
                busyAction = false
            }
        }
    }

    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(Color.Black),
    ) {
        // Full-Screen Swipeable + Pinch-to-Zoom Photo Pager
        HorizontalPager(
            state = pagerState,
            modifier = Modifier.fillMaxSize(),
        ) { page ->
            val asset = assets[page]
            var scale by remember(asset.id) { mutableFloatStateOf(1f) }
            var offset by remember(asset.id) { mutableStateOf(Offset.Zero) }

            val loupePath = if (page == pagerState.currentPage) detail?.loupeUrl else null
            val imageUrl = ApiClientFactory.resolveMediaUrl(
                baseUrl,
                loupePath ?: asset.gridUrl ?: asset.microUrl,
            )

            Box(
                contentAlignment = Alignment.Center,
                modifier = Modifier
                    .fillMaxSize()
                    .pointerInput(asset.id) {
                        detectTapGestures(
                            onDoubleTap = {
                                if (scale > 1.1f) {
                                    scale = 1f
                                    offset = Offset.Zero
                                } else {
                                    scale = 2.5f
                                }
                            },
                        )
                    }
                    .pointerInput(asset.id) {
                        detectTransformGestures { _, pan, zoom, _ ->
                            val nextScale = (scale * zoom).coerceIn(1f, 5f)
                            scale = nextScale
                            offset = if (nextScale > 1.05f) offset + pan else Offset.Zero
                        }
                    },
            ) {
                if (imageUrl != null) {
                    AsyncImage(
                        model = imageUrl,
                        contentDescription = asset.filename,
                        contentScale = ContentScale.Fit,
                        modifier = Modifier
                            .fillMaxSize()
                            .graphicsLayer(
                                scaleX = scale,
                                scaleY = scale,
                                translationX = offset.x,
                                translationY = offset.y,
                            ),
                    )
                }
            }
        }

        // Top Overlay Bar (respects Android 15 edge-to-edge status bar inset)
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
            modifier = Modifier
                .align(Alignment.TopCenter)
                .fillMaxWidth()
                .background(Color.Black.copy(alpha = 0.72f))
                .statusBarsPadding()
                .padding(horizontal = 6.dp, vertical = 6.dp),
        ) {
            Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.weight(1f)) {
                IconButton(onClick = onClose) {
                    Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back", tint = Color.White)
                }
                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        text = currentSummary?.filename ?: "",
                        color = Color.White,
                        fontSize = 14.sp,
                        fontWeight = FontWeight.Medium,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    val subtitle = detail?.locationShort ?: currentSummary?.locationShort ?: currentSummary?.capturedAt?.take(10)
                    if (!subtitle.isNullOrBlank()) {
                        Text(
                            text = subtitle,
                            color = Color.White.copy(alpha = 0.72f),
                            fontSize = 11.sp,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                }
            }
            Row {
                IconButton(onClick = { showInfoSheet = true }) {
                    Icon(Icons.Filled.Info, contentDescription = "Photo details", tint = Color.White)
                }
                if (!readOnly) {
                    IconButton(onClick = { showGpsSheet = true }) {
                        Icon(Icons.Filled.LocationOn, contentDescription = "Set GPS", tint = MirrormereColors.Accent)
                    }
                }
                IconButton(
                    enabled = !busyAction && currentSummary != null,
                    onClick = { currentSummary?.let { sharePhotoNatively(it) } },
                ) {
                    Icon(Icons.Filled.Share, contentDescription = "Share photo", tint = Color.White)
                }
            }
        }

        // Bottom Controls: Stars, Pick/Reject, Share Link, AI Studio, Trash (respects nav bar inset)
        if (currentSummary != null) {
            Column(
                modifier = Modifier
                    .align(Alignment.BottomCenter)
                    .fillMaxWidth()
                    .background(Color.Black.copy(alpha = 0.80f))
                    .navigationBarsPadding()
                    .padding(horizontal = 12.dp, vertical = 8.dp),
            ) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    // 1..5 Interactive Stars
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        for (star in 1..5) {
                            IconButton(
                                enabled = !readOnly,
                                onClick = {
                                    val next = if (currentRating == star) 0 else star
                                    currentRating = next
                                    scope.launch {
                                        try {
                                            api.patchAsset(currentSummary.id, AssetPatchRequest(rating = next))
                                            onMutated()
                                        } catch (e: Exception) {
                                            showToast("Rating failed: ${e.message}")
                                        }
                                    }
                                },
                                modifier = Modifier.size(34.dp),
                            ) {
                                Icon(
                                    imageVector = if (star <= currentRating) Icons.Filled.Star else Icons.Outlined.StarBorder,
                                    contentDescription = "$star stars",
                                    tint = if (star <= currentRating) MirrormereColors.StarGold else Color.White.copy(alpha = 0.55f),
                                    modifier = Modifier.size(20.dp),
                                )
                            }
                        }
                    }

                    // Pick / Reject / Link / AI Studio / Delete
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        IconButton(
                            enabled = !readOnly,
                            onClick = {
                                val next = if (currentFlag == "pick") "none" else "pick"
                                currentFlag = next
                                scope.launch {
                                    try {
                                        api.patchAsset(currentSummary.id, AssetPatchRequest(flag = next))
                                        onMutated()
                                    } catch (e: Exception) {
                                        showToast("Flag failed: ${e.message}")
                                    }
                                }
                            },
                        ) {
                            Icon(
                                Icons.Filled.Check,
                                contentDescription = "Pick",
                                tint = if (currentFlag == "pick") MirrormereColors.Success else Color.White.copy(alpha = 0.75f),
                            )
                        }
                        IconButton(
                            enabled = !readOnly,
                            onClick = {
                                val next = if (currentFlag == "reject") "none" else "reject"
                                currentFlag = next
                                scope.launch {
                                    try {
                                        api.patchAsset(currentSummary.id, AssetPatchRequest(flag = next))
                                        onMutated()
                                    } catch (e: Exception) {
                                        showToast("Flag failed: ${e.message}")
                                    }
                                }
                            },
                        ) {
                            Icon(
                                Icons.Filled.Close,
                                contentDescription = "Reject",
                                tint = if (currentFlag == "reject") MirrormereColors.Danger else Color.White.copy(alpha = 0.75f),
                            )
                        }
                        IconButton(
                            enabled = !readOnly,
                            onClick = {
                                scope.launch {
                                    try {
                                        val link = api.createShareLink(
                                            ShareLinkCreateRequest(
                                                title = currentSummary.filename.ifBlank { "Shared Photo" },
                                                assetIds = listOf(currentSummary.id),
                                            )
                                        )
                                        val fullUrl = ApiClientFactory.resolveMediaUrl(baseUrl, link.shareUrl) ?: link.shareUrl
                                        val cm = context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                                        cm.setPrimaryClip(ClipData.newPlainText("Mirrormere Share Link", fullUrl))
                                        showToast("Share link copied!")
                                    } catch (e: Exception) {
                                        showToast("Share link failed: ${e.message}")
                                    }
                                }
                            },
                        ) {
                            Icon(Icons.Filled.Link, contentDescription = "Copy Share Link", tint = Color.White.copy(alpha = 0.85f))
                        }
                        IconButton(
                            onClick = {
                                // Open full Mirrormere Web Darkroom & Nano Banana AI Studio in Chrome Custom Tab
                                val customTabs = CustomTabsIntent.Builder().build()
                                customTabs.launchUrl(context, Uri.parse(baseUrl))
                            },
                        ) {
                            Icon(Icons.Filled.AutoAwesome, contentDescription = "AI Studio & Edits", tint = MirrormereColors.Warning)
                        }
                        if (!readOnly) {
                            IconButton(onClick = { confirmDelete = true }) {
                                Icon(Icons.Filled.Delete, contentDescription = "Move to Trash", tint = MirrormereColors.Danger)
                            }
                        }
                    }
                }
            }
        }
    }

    // Confirm Delete Dialog
    if (confirmDelete && currentSummary != null) {
        AlertDialog(
            onDismissRequest = { confirmDelete = false },
            title = { Text("Move photo to Trash?") },
            text = { Text("${currentSummary.filename} will be moved to your desktop Trash on your home PC.") },
            confirmButton = {
                TextButton(
                    onClick = {
                        confirmDelete = false
                        scope.launch {
                            try {
                                api.deleteAsset(currentSummary.id, DeleteAssetRequest(permanent = false))
                                showToast("Moved to Trash")
                                onMutated()
                                onClose()
                            } catch (e: Exception) {
                                showToast("Delete failed: ${e.message}")
                            }
                        }
                    },
                ) { Text("Move to Trash", color = MirrormereColors.Danger) }
            },
            dismissButton = {
                TextButton(onClick = { confirmDelete = false }) { Text("Cancel") }
            },
        )
    }

    // Photo Details Bottom Sheet
    if (showInfoSheet && currentSummary != null) {
        ModalBottomSheet(
            onDismissRequest = { showInfoSheet = false },
            containerColor = MirrormereColors.BgElevated,
        ) {
            Column(
                verticalArrangement = Arrangement.spacedBy(10.dp),
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 20.dp, vertical = 10.dp)
                    .verticalScroll(rememberScrollState()),
            ) {
                Text(currentSummary.filename, fontSize = 16.sp, fontWeight = FontWeight.Bold, color = MirrormereColors.Fg)
                Text(currentSummary.relPath, fontSize = 11.sp, color = MirrormereColors.FgMuted)

                detail?.metadata?.let { m ->
                    val cam = listOfNotNull(m.cameraMake, m.cameraModel).joinToString(" ")
                    val exp = listOfNotNull(
                        m.focalLengthMm?.let { "${it.toInt()}mm" },
                        m.aperture?.let { "f/$it" },
                        m.shutterSpeed,
                        m.iso?.let { "ISO $it" },
                    ).joinToString(" · ")
                    if (cam.isNotBlank()) Text("Camera: $cam", fontSize = 12.sp, color = MirrormereColors.Fg)
                    if (exp.isNotBlank()) Text("Exposure: $exp", fontSize = 12.sp, color = MirrormereColors.FgMuted)
                    if (m.gpsLat != null && m.gpsLon != null) {
                        Text(
                            "GPS: %.5f, %.5f".format(m.gpsLat, m.gpsLon),
                            fontSize = 12.sp,
                            color = MirrormereColors.Accent,
                        )
                    }
                }

                detail?.vlm?.sceneSummary?.let { summary ->
                    Text("AI Summary", fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = MirrormereColors.Accent)
                    Text(summary, fontSize = 13.sp, color = MirrormereColors.Fg)
                }

                val tags = detail?.vlm?.tags.orEmpty()
                if (tags.isNotEmpty()) {
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        tags.take(15).forEach { tag ->
                            AssistChip(onClick = {}, label = { Text(tag, fontSize = 11.sp) })
                        }
                    }
                }

                val faces = detail?.faces?.mapNotNull { it.personName }?.distinct().orEmpty()
                if (faces.isNotEmpty()) {
                    Text("People: ${faces.joinToString(", ")}", fontSize = 12.sp, color = MirrormereColors.Fg)
                }

                if (!readOnly) {
                    OutlinedButton(
                        onClick = {
                            scope.launch {
                                try {
                                    api.retagAssetVlm(currentSummary.id)
                                    showToast("Queued for AI re-tagging")
                                } catch (e: Exception) {
                                    showToast("Failed: ${e.message}")
                                }
                            }
                        },
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Icon(Icons.Filled.AutoAwesome, null, Modifier.size(16.dp))
                        Spacer(Modifier.size(6.dp))
                        Text("Re-tag with AI")
                    }
                }
                Spacer(Modifier.height(24.dp))
            }
        }
    }

    // GPS Tagging Modal Bottom Sheet (Search Place + AI Recommendations + Background EXIF Write)
    if (showGpsSheet && currentSummary != null) {
        ModalBottomSheet(
            onDismissRequest = { showGpsSheet = false },
            containerColor = MirrormereColors.BgElevated,
        ) {
            GpsTagSheetContent(
                assetIds = listOf(currentSummary.id),
                api = api,
                onTagged = { path ->
                    showToast("GPS saved -> $path (EXIF queued in background)")
                    showGpsSheet = false
                    onMutated()
                },
            )
        }
    }
}

@Composable
fun GpsTagSheetContent(
    assetIds: List<Long>,
    api: MirrormereApi,
    onTagged: (String) -> Unit,
) {
    val scope = rememberCoroutineScope()
    var query by remember { mutableStateOf("") }
    var searchResults by remember { mutableStateOf<List<GeoSearchResult>>(emptyList()) }
    var recommendations by remember { mutableStateOf<List<GeoRecommendation>>(emptyList()) }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }

    LaunchedEffect(assetIds) {
        try {
            recommendations = api.getGeoRecommendations(GeoRecommendationsRequest(assetIds)).recommendations
        } catch (_: Exception) {
        }
    }

    fun applyGps(lat: Double, lon: Double, label: String) {
        scope.launch {
            busy = true
            error = null
            try {
                val res = api.tagAssetsGeo(
                    GeoTagRequest(
                        assetIds = assetIds,
                        lat = lat,
                        lon = lon,
                        placeName = label,
                        writeExif = true,
                        background = true,
                    )
                )
                onTagged(res.displayPath.ifBlank { label })
            } catch (e: Exception) {
                error = e.message ?: "GPS tagging failed"
            } finally {
                busy = false
            }
        }
    }

    Column(
        verticalArrangement = Arrangement.spacedBy(10.dp),
        modifier = Modifier
            .fillMaxWidth()
            .padding(horizontal = 20.dp, vertical = 8.dp)
            .verticalScroll(rememberScrollState()),
    ) {
        Text(
            text = "Set GPS Location (${assetIds.size} ${if (assetIds.size == 1) "photo" else "photos"})",
            fontSize = 16.sp,
            fontWeight = FontWeight.Bold,
            color = MirrormereColors.Fg,
        )

        if (error != null) {
            Text(error!!, color = MirrormereColors.Danger, fontSize = 12.sp)
        }

        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            modifier = Modifier.fillMaxWidth(),
        ) {
            OutlinedTextField(
                value = query,
                onValueChange = { query = it },
                label = { Text("Search address, city, or landmark") },
                singleLine = true,
                modifier = Modifier.weight(1f),
            )
            Button(
                enabled = !busy && query.trim().length >= 2,
                onClick = {
                    scope.launch {
                        busy = true
                        error = null
                        try {
                            searchResults = api.searchPlaces(query.trim()).results
                        } catch (e: Exception) {
                            error = e.message ?: "Search failed"
                        } finally {
                            busy = false
                        }
                    }
                },
                colors = ButtonDefaults.buttonColors(
                    containerColor = MirrormereColors.Accent,
                    contentColor = Color(0xFF11121A),
                ),
            ) {
                Icon(Icons.Filled.Search, contentDescription = "Search")
            }
        }

        if (busy) {
            CircularProgressIndicator(Modifier.size(22.dp), strokeWidth = 2.dp, color = MirrormereColors.Accent)
        }

        if (recommendations.isNotEmpty()) {
            Text("AI GPS Recommendations", fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = MirrormereColors.Accent)
            recommendations.take(4).forEach { rec ->
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(10.dp))
                        .background(MirrormereColors.Bg)
                        .clickable(enabled = !busy) { applyGps(rec.lat, rec.lon, rec.placeName) }
                        .padding(12.dp),
                ) {
                    Text(
                        "${rec.placeName} (${(rec.confidence * 100).toInt()}%)",
                        fontWeight = FontWeight.SemiBold,
                        color = MirrormereColors.Fg,
                        fontSize = 13.sp,
                    )
                    Text(rec.displayPath, color = MirrormereColors.FgMuted, fontSize = 11.sp)
                    if (rec.reason.isNotBlank()) {
                        Text(rec.reason, color = MirrormereColors.Success, fontSize = 11.sp)
                    }
                }
            }
        }

        if (searchResults.isNotEmpty()) {
            Text("Search Results", fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = MirrormereColors.FgMuted)
            searchResults.take(8).forEach { item ->
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(10.dp))
                        .background(MirrormereColors.Bg)
                        .clickable(enabled = !busy) { applyGps(item.lat, item.lon, item.name) }
                        .padding(12.dp),
                ) {
                    Text(item.name, fontWeight = FontWeight.SemiBold, color = MirrormereColors.Fg, fontSize = 13.sp)
                    Text(item.displayName, color = MirrormereColors.FgMuted, fontSize = 11.sp, maxLines = 2)
                }
            }
        }

        Spacer(Modifier.height(24.dp))
    }
}
