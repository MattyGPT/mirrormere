package app.mirrormere.android.ui.screens

import android.content.ClipData
import android.content.ClipboardManager
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import android.widget.Toast
import androidx.activity.compose.BackHandler
import androidx.annotation.OptIn as AndroidOptIn
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.gestures.detectVerticalDragGestures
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
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.pager.HorizontalPager
import androidx.compose.foundation.pager.rememberPagerState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.AutoAwesome
import androidx.compose.material.icons.filled.CalendarToday
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.Download
import androidx.compose.material.icons.filled.Home
import androidx.compose.material.icons.filled.Info
import androidx.compose.material.icons.filled.Link
import androidx.compose.material.icons.filled.LocationOn
import androidx.compose.material.icons.filled.MotionPhotosOn
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.filled.Share
import androidx.compose.material.icons.filled.Star
import androidx.compose.material.icons.filled.Stop
import androidx.compose.material.icons.filled.Videocam
import androidx.compose.material.icons.outlined.StarBorder
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.AssistChip
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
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
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.core.content.FileProvider
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.media3.common.MediaItem
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.okhttp.OkHttpDataSource
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.DefaultMediaSourceFactory
import androidx.media3.ui.PlayerView
import app.mirrormere.android.data.api.ApiClientFactory
import app.mirrormere.android.data.api.MediaFileHelper
import app.mirrormere.android.data.api.MirrormereApi
import app.mirrormere.android.data.model.AssetDetail
import app.mirrormere.android.data.model.AssetSummary
import app.mirrormere.android.data.model.CloudApproveRequest
import app.mirrormere.android.data.model.CloudEstimateRequest
import app.mirrormere.android.data.model.CloudEstimateResponse
import app.mirrormere.android.data.model.DateSuggestion
import app.mirrormere.android.data.model.DateSuggestionsRequest
import app.mirrormere.android.data.model.GeoRecommendation
import app.mirrormere.android.data.model.GeoRecommendationsRequest
import app.mirrormere.android.data.model.GeoSearchResult
import app.mirrormere.android.data.model.GeoTagRequest
import app.mirrormere.android.data.model.SavedPlaceOut
import app.mirrormere.android.data.model.UpdateCaptureDateRequest
import app.mirrormere.android.ui.components.BeforeAfterSlider
import app.mirrormere.android.ui.components.InteractiveTileMap
import app.mirrormere.android.ui.theme.MirrormereColors
import app.mirrormere.android.ui.viewmodel.LoupeViewModel
import coil3.compose.AsyncImage
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request
import java.io.File

@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
fun LoupeScreen(
    viewModel: LoupeViewModel,
    api: MirrormereApi,
    okHttpClient: OkHttpClient,
    baseUrl: String,
    readOnly: Boolean,
    onClose: () -> Unit,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()

    val assets by viewModel.assets.collectAsStateWithLifecycle()
    val savedPage by viewModel.currentPage.collectAsStateWithLifecycle()
    val detailsById by viewModel.detailsById.collectAsStateWithLifecycle()
    val ratingOverrides by viewModel.ratingOverrides.collectAsStateWithLifecycle()
    val flagOverrides by viewModel.flagOverrides.collectAsStateWithLifecycle()
    val preferOriginalVideoById by viewModel.preferOriginalVideoById.collectAsStateWithLifecycle()
    val playingMotionAssetId by viewModel.playingMotionAssetId.collectAsStateWithLifecycle()

    if (assets.isEmpty()) {
        Box(
            contentAlignment = Alignment.Center,
            modifier = Modifier.fillMaxSize().background(Color.Black),
        ) {
            CircularProgressIndicator(color = MirrormereColors.Accent)
        }
        return
    }

    val pagerState = rememberPagerState(
        initialPage = savedPage.coerceIn(0, (assets.size - 1).coerceAtLeast(0)),
        pageCount = { assets.size },
    )
    val currentSummary = assets.getOrNull(pagerState.currentPage)
    val detail = currentSummary?.let { detailsById[it.id] }
    val currentRating = currentSummary?.let { ratingOverrides[it.id] ?: detail?.rating ?: it.rating } ?: 0
    val currentFlag = currentSummary?.let { flagOverrides[it.id] ?: detail?.flag ?: it.flag } ?: "none"

    var chromeVisible by remember { mutableStateOf(true) }
    var showInfoSheet by remember { mutableStateOf(false) }
    var showGpsSheet by remember { mutableStateOf(false) }
    var showDateSheet by remember { mutableStateOf(false) }
    var showNanoSheet by remember { mutableStateOf(false) }
    var confirmDelete by remember { mutableStateOf(false) }
    var busyAction by remember { mutableStateOf(false) }

    BackHandler(enabled = !showInfoSheet && !showGpsSheet && !showDateSheet && !showNanoSheet && !confirmDelete) {
        onClose()
    }

    LaunchedEffect(pagerState.currentPage, assets.size) {
        viewModel.onPageChanged(pagerState.currentPage)
    }

    fun showToast(msg: String) {
        Toast.makeText(context, msg, Toast.LENGTH_SHORT).show()
    }

    fun sharePhotoNatively(asset: AssetSummary) {
        scope.launch {
            busyAction = true
            try {
                val isVideo = asset.mediaType == "video"
                val rev = detail?.editProxyRev ?: asset.editProxyRev
                val url = if (isVideo) {
                    ApiClientFactory.resolveMediaUrl(baseUrl, detail?.originalUrl ?: "/media/original/${asset.id}")
                } else {
                    ApiClientFactory.resolveProxyUrl(
                        baseUrl,
                        detail?.loupeUrl ?: "/media/proxy/${asset.id}/loupe_2560",
                        rev,
                    )
                } ?: return@launch
                val (shareFile, mimeType) = withContext(Dispatchers.IO) {
                    val dir = File(context.cacheDir, "shared").apply { mkdirs() }
                    val req = Request.Builder().url(url).build()
                    okHttpClient.newCall(req).execute().use { resp ->
                        if (!resp.isSuccessful) error("Download failed (HTTP ${resp.code})")
                        val body = resp.body ?: error("Empty response body")
                        val mime = MediaFileHelper.inferMimeType(
                            contentTypeHeader = resp.header("Content-Type"),
                            filename = asset.filename,
                            isVideo = isVideo,
                        )
                        val fallbackExt = MediaFileHelper.extensionForMimeType(
                            mime,
                            fallbackExt = if (isVideo) "mp4" else "webp",
                        )
                        val safeName = MediaFileHelper.sanitizeFilename(
                            rawName = asset.filename,
                            fallbackBase = "media_${asset.id}",
                            fallbackExt = fallbackExt,
                        )
                        val alignedName = MediaFileHelper.alignFilenameExtension(safeName, mime)
                        val out = MediaFileHelper.resolveSafeChildFile(dir, "${asset.id}_$alignedName")
                        body.byteStream().use { input ->
                            out.outputStream().use { output -> input.copyTo(output) }
                        }
                        out to mime
                    }
                }
                val uri = FileProvider.getUriForFile(context, "${context.packageName}.fileprovider", shareFile)
                val intent = Intent(Intent.ACTION_SEND).apply {
                    type = mimeType
                    putExtra(Intent.EXTRA_STREAM, uri)
                    addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                }
                context.startActivity(Intent.createChooser(intent, "Share media"))
            } catch (e: Exception) {
                showToast("Share failed: ${ApiClientFactory.friendlyError(e)}")
            } finally {
                busyAction = false
            }
        }
    }

    fun saveToPhoneGallery(asset: AssetSummary) {
        scope.launch {
            busyAction = true
            showToast("Saving to phone gallery…")
            try {
                val isVideo = asset.mediaType == "video"
                val url = ApiClientFactory.resolveMediaUrl(
                    baseUrl,
                    detail?.originalUrl ?: detail?.loupeUrl ?: asset.gridUrl,
                ) ?: error("No media URL")
                val (savedFilename, savedFolder) = withContext(Dispatchers.IO) {
                    val req = Request.Builder().url(url).build()
                    okHttpClient.newCall(req).execute().use { resp ->
                        if (!resp.isSuccessful) error("Download failed (HTTP ${resp.code})")
                        val body = resp.body ?: error("Empty response body")
                        val mimeType = MediaFileHelper.inferMimeType(
                            contentTypeHeader = resp.header("Content-Type"),
                            filename = asset.filename,
                            isVideo = isVideo,
                        )
                        val fallbackExt = MediaFileHelper.extensionForMimeType(
                            mimeType,
                            fallbackExt = if (isVideo) "mp4" else "jpg",
                        )
                        val safeName = MediaFileHelper.sanitizeFilename(
                            rawName = asset.filename,
                            fallbackBase = "mirrormere_${asset.id}",
                            fallbackExt = fallbackExt,
                        )
                        val alignedFilename = MediaFileHelper.alignFilenameExtension(safeName, mimeType)

                        val primaryCollection = if (isVideo) {
                            MediaStore.Video.Media.EXTERNAL_CONTENT_URI
                        } else {
                            MediaStore.Images.Media.EXTERNAL_CONTENT_URI
                        }
                        val primaryDir = if (isVideo) {
                            Environment.DIRECTORY_MOVIES
                        } else {
                            Environment.DIRECTORY_PICTURES
                        }

                        fun buildValues(relativeDir: String): ContentValues = ContentValues().apply {
                            put(MediaStore.MediaColumns.DISPLAY_NAME, alignedFilename)
                            put(MediaStore.MediaColumns.MIME_TYPE, mimeType)
                            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                                put(MediaStore.MediaColumns.RELATIVE_PATH, "$relativeDir/Mirrormere")
                                put(MediaStore.MediaColumns.IS_PENDING, 1)
                            }
                        }

                        var usedDir = primaryDir
                        val targetUri = try {
                            context.contentResolver.insert(primaryCollection, buildValues(primaryDir))
                        } catch (_: IllegalArgumentException) {
                            // Some OEM MediaStore implementations reject niche RAW MIME types
                            // under Images; fall back cleanly to Downloads on Android Q+.
                            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                                usedDir = Environment.DIRECTORY_DOWNLOADS
                                context.contentResolver.insert(
                                    MediaStore.Downloads.EXTERNAL_CONTENT_URI,
                                    buildValues(Environment.DIRECTORY_DOWNLOADS),
                                )
                            } else {
                                null
                            }
                        } ?: error("Unable to create gallery entry")

                        try {
                            context.contentResolver.openOutputStream(targetUri)?.use { out ->
                                body.byteStream().use { input -> input.copyTo(out) }
                            } ?: error("Unable to open gallery output stream")
                            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                                val doneValues = ContentValues().apply {
                                    put(MediaStore.MediaColumns.IS_PENDING, 0)
                                }
                                context.contentResolver.update(targetUri, doneValues, null, null)
                            }
                        } catch (writeErr: Exception) {
                            runCatching { context.contentResolver.delete(targetUri, null, null) }
                            throw writeErr
                        }
                        alignedFilename to "$usedDir/Mirrormere"
                    }
                }
                showToast("Saved $savedFilename to $savedFolder")
            } catch (e: Exception) {
                showToast("Save failed: ${ApiClientFactory.friendlyError(e)}")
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
        // Full-Screen Swipeable Photo & Native ExoPlayer Video / Motion Photo Pager
        HorizontalPager(
            state = pagerState,
            modifier = Modifier.fillMaxSize(),
        ) { page ->
            val asset = assets[page]
            val isCurrentPage = page == pagerState.currentPage
            val pageDetail = detailsById[asset.id]
            val effectiveRev = pageDetail?.editProxyRev ?: asset.editProxyRev

            if (asset.mediaType == "video") {
                val proxyPath = pageDetail?.videoProxyUrl ?: asset.videoProxyUrl
                val originalPath = pageDetail?.originalUrl ?: "/media/original/${asset.id}"
                val preferOriginal = preferOriginalVideoById[asset.id] ?: false
                val selectedVideoPath = if (!preferOriginal && !proxyPath.isNullOrBlank()) {
                    proxyPath
                } else {
                    originalPath
                }
                val videoUrl = ApiClientFactory.resolveMediaUrl(
                    baseUrl,
                    if (isCurrentPage) selectedVideoPath else null,
                )
                val posterUrl = ApiClientFactory.resolveProxyUrl(
                    baseUrl,
                    asset.gridUrl ?: asset.microUrl,
                    effectiveRev,
                )
                Box(modifier = Modifier.fillMaxSize()) {
                    if (isCurrentPage && videoUrl != null) {
                        NativeVideoPlayer(
                            videoUrl = videoUrl,
                            okHttpClient = okHttpClient,
                            modifier = Modifier.fillMaxSize(),
                        )
                    } else if (posterUrl != null) {
                        AsyncImage(
                            model = posterUrl,
                            contentDescription = asset.filename,
                            contentScale = ContentScale.Fit,
                            modifier = Modifier.fillMaxSize(),
                        )
                    }

                    // 720p Faststart Proxy vs Original quality switcher pill
                    if (isCurrentPage && !proxyPath.isNullOrBlank() && chromeVisible) {
                        Row(
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(5.dp),
                            modifier = Modifier
                                .align(Alignment.TopEnd)
                                .statusBarsPadding()
                                .padding(top = 62.dp, end = 12.dp)
                                .clip(RoundedCornerShape(999.dp))
                                .background(Color.Black.copy(alpha = 0.72f))
                                .border(
                                    1.dp,
                                    if (preferOriginal) MirrormereColors.Warning else MirrormereColors.Accent,
                                    RoundedCornerShape(999.dp),
                                )
                                .clickable { viewModel.toggleVideoOriginal(asset.id) }
                                .padding(horizontal = 10.dp, vertical = 5.dp),
                        ) {
                            Icon(
                                imageVector = Icons.Filled.Videocam,
                                contentDescription = null,
                                tint = if (preferOriginal) MirrormereColors.Warning else MirrormereColors.Accent,
                                modifier = Modifier.size(14.dp),
                            )
                            Text(
                                text = if (preferOriginal) "Original · Switch to 720p" else "720p Proxy · Original",
                                color = Color.White,
                                fontSize = 11.sp,
                                fontWeight = FontWeight.SemiBold,
                            )
                        }
                    }
                }
            } else {
                var scale by remember(asset.id) { mutableFloatStateOf(1f) }
                var offset by remember(asset.id) { mutableStateOf(Offset.Zero) }
                var dismissDragY by remember(asset.id) { mutableFloatStateOf(0f) }

                val loupePath = if (isCurrentPage) pageDetail?.loupeUrl else null
                val imageUrl = ApiClientFactory.resolveProxyUrl(
                    baseUrl = baseUrl,
                    relativeOrAbsolute = loupePath ?: asset.gridUrl ?: asset.microUrl,
                    editProxyRev = effectiveRev,
                )

                val motionVideoPath = pageDetail?.motionVideoUrl ?: asset.motionVideoUrl
                val liveVideoPath = pageDetail?.liveVideoUrl
                val hasMotion = pageDetail?.hasMotionPhoto == true || asset.hasMotionPhoto || !motionVideoPath.isNullOrBlank()
                val hasLive = pageDetail?.hasLivePhoto == true || asset.hasLivePhoto || !liveVideoPath.isNullOrBlank()
                val playableMotionUrl = ApiClientFactory.resolveMediaUrl(baseUrl, motionVideoPath ?: liveVideoPath)
                val isPlayingMotion = isCurrentPage && playingMotionAssetId == asset.id && playableMotionUrl != null

                val activeMotionUrl = if (isPlayingMotion) playableMotionUrl else null

                Box(
                    contentAlignment = Alignment.Center,
                    modifier = Modifier.fillMaxSize(),
                ) {
                    if (activeMotionUrl != null) {
                        NativeVideoPlayer(
                            videoUrl = activeMotionUrl,
                            okHttpClient = okHttpClient,
                            loop = true,
                            showController = false,
                            modifier = Modifier
                                .fillMaxSize()
                                .clickable { viewModel.stopMotionPlayback() },
                        )
                    } else {
                        Box(
                            contentAlignment = Alignment.Center,
                            modifier = Modifier
                                .fillMaxSize()
                                .pointerInput(asset.id) {
                                    detectTapGestures(
                                        onTap = { chromeVisible = !chromeVisible },
                                        onDoubleTap = {
                                            if (scale > 1.1f) {
                                                scale = 1f
                                                offset = Offset.Zero
                                            } else {
                                                scale = 2.6f
                                            }
                                        },
                                    )
                                }
                                .pointerInput(asset.id, scale) {
                                    if (scale <= 1.05f) {
                                        detectVerticalDragGestures(
                                            onDragEnd = {
                                                if (dismissDragY > 180f) {
                                                    onClose()
                                                }
                                                dismissDragY = 0f
                                            },
                                            onDragCancel = { dismissDragY = 0f },
                                            onVerticalDrag = { _, dragAmount ->
                                                dismissDragY = (dismissDragY + dragAmount).coerceAtLeast(0f)
                                            },
                                        )
                                    }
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
                                            translationY = offset.y + dismissDragY,
                                            alpha = (1f - (dismissDragY / 600f)).coerceIn(0.4f, 1f),
                                        ),
                                )
                            }
                        }
                    }

                    // Crisp Motion / Live Photo interactive badge & ExoPlayer toggle
                    if (isCurrentPage && (hasMotion || hasLive) && playableMotionUrl != null && (chromeVisible || isPlayingMotion)) {
                        val badgeLabel = when {
                            isPlayingMotion -> "Stop ${if (hasMotion) "Motion" else "Live"}"
                            hasMotion -> "Motion"
                            else -> "Live"
                        }
                        Row(
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(5.dp),
                            modifier = Modifier
                                .align(Alignment.TopStart)
                                .statusBarsPadding()
                                .padding(top = 62.dp, start = 12.dp)
                                .clip(RoundedCornerShape(999.dp))
                                .background(
                                    if (isPlayingMotion) MirrormereColors.Accent else Color.Black.copy(alpha = 0.74f),
                                )
                                .border(
                                    1.dp,
                                    if (isPlayingMotion) MirrormereColors.Accent else Color.White.copy(alpha = 0.35f),
                                    RoundedCornerShape(999.dp),
                                )
                                .clickable { viewModel.toggleMotionPlayback(asset.id) }
                                .padding(horizontal = 10.dp, vertical = 5.dp),
                        ) {
                            Icon(
                                imageVector = when {
                                    isPlayingMotion -> Icons.Filled.Stop
                                    hasMotion -> Icons.Filled.MotionPhotosOn
                                    else -> Icons.Filled.PlayArrow
                                },
                                contentDescription = badgeLabel,
                                tint = if (isPlayingMotion) Color(0xFF11121A) else MirrormereColors.Warning,
                                modifier = Modifier.size(15.dp),
                            )
                            Text(
                                text = badgeLabel,
                                color = if (isPlayingMotion) Color(0xFF11121A) else Color.White,
                                fontSize = 11.sp,
                                fontWeight = FontWeight.Bold,
                            )
                        }
                    }
                }
            }
        }

        // Top Overlay Bar (with edge-to-edge status bar inset + single-tap immersion)
        AnimatedVisibility(
            visible = chromeVisible,
            enter = fadeIn(),
            exit = fadeOut(),
            modifier = Modifier.align(Alignment.TopCenter),
        ) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
                modifier = Modifier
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
                                color = Color.White.copy(alpha = 0.75f),
                                fontSize = 11.sp,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                        }
                    }
                }
                Row {
                    IconButton(onClick = { showInfoSheet = true }) {
                        Icon(Icons.Filled.Info, contentDescription = "Details", tint = Color.White)
                    }
                    if (!readOnly) {
                        IconButton(onClick = { showDateSheet = true }) {
                            Icon(Icons.Filled.CalendarToday, contentDescription = "Edit date", tint = Color.White, modifier = Modifier.size(19.dp))
                        }
                        IconButton(onClick = { showGpsSheet = true }) {
                            Icon(Icons.Filled.LocationOn, contentDescription = "Set GPS", tint = MirrormereColors.Accent)
                        }
                    }
                    IconButton(
                        enabled = !busyAction && currentSummary != null,
                        onClick = { currentSummary?.let { saveToPhoneGallery(it) } },
                    ) {
                        Icon(Icons.Filled.Download, contentDescription = "Save to gallery", tint = Color.White)
                    }
                    IconButton(
                        enabled = !busyAction && currentSummary != null,
                        onClick = { currentSummary?.let { sharePhotoNatively(it) } },
                    ) {
                        Icon(Icons.Filled.Share, contentDescription = "Share", tint = Color.White)
                    }
                }
            }
        }

        // Bottom Controls Bar (with edge-to-edge nav bar inset + single-tap immersion)
        AnimatedVisibility(
            visible = chromeVisible && currentSummary != null,
            enter = fadeIn(),
            exit = fadeOut(),
            modifier = Modifier.align(Alignment.BottomCenter),
        ) {
            if (currentSummary != null) {
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .background(Color.Black.copy(alpha = 0.80f))
                        .navigationBarsPadding()
                        .padding(horizontal = 10.dp, vertical = 8.dp),
                ) {
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween,
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        // Interactive 1..5 Star Rating Bar
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            for (star in 1..5) {
                                IconButton(
                                    enabled = !readOnly,
                                    onClick = {
                                        val next = if (currentRating == star) 0 else star
                                        viewModel.setRating(currentSummary.id, next) { err -> showToast(err) }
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

                        // Pick / Reject / Share Link / In-App Nano Banana AI / Trash
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            IconButton(
                                enabled = !readOnly,
                                onClick = {
                                    val next = if (currentFlag == "pick") "none" else "pick"
                                    viewModel.setFlag(currentSummary.id, next) { err -> showToast(err) }
                                },
                            ) {
                                Icon(
                                    Icons.Filled.Check,
                                    contentDescription = "Pick",
                                    tint = if (currentFlag == "pick") MirrormereColors.Success else Color.White.copy(alpha = 0.78f),
                                )
                            }
                            IconButton(
                                enabled = !readOnly,
                                onClick = {
                                    val next = if (currentFlag == "reject") "none" else "reject"
                                    viewModel.setFlag(currentSummary.id, next) { err -> showToast(err) }
                                },
                            ) {
                                Icon(
                                    Icons.Filled.Close,
                                    contentDescription = "Reject",
                                    tint = if (currentFlag == "reject") MirrormereColors.Danger else Color.White.copy(alpha = 0.78f),
                                )
                            }
                            IconButton(
                                enabled = !readOnly,
                                onClick = {
                                    viewModel.createShareLink(
                                        asset = currentSummary,
                                        baseUrl = baseUrl,
                                        onSuccess = { fullUrl ->
                                            val cm = context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                                            cm.setPrimaryClip(ClipData.newPlainText("Mirrormere Share Link", fullUrl))
                                            showToast("Share link copied!")
                                        },
                                        onError = { err -> showToast(err) },
                                    )
                                },
                            ) {
                                Icon(Icons.Filled.Link, contentDescription = "Copy Share Link", tint = Color.White.copy(alpha = 0.85f))
                            }
                            if (!readOnly && currentSummary.mediaType != "video") {
                                IconButton(onClick = { showNanoSheet = true }) {
                                    Icon(Icons.Filled.AutoAwesome, contentDescription = "Nano Banana AI Edit", tint = MirrormereColors.Warning)
                                }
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
                        viewModel.deleteAsset(
                            assetId = currentSummary.id,
                            onSuccess = {
                                showToast("Moved to Trash")
                                onClose()
                            },
                            onError = { err -> showToast(err) },
                        )
                    },
                ) { Text("Move to Trash", color = MirrormereColors.Danger) }
            },
            dismissButton = { TextButton(onClick = { confirmDelete = false }) { Text("Cancel") } },
        )
    }

    // Details Sheet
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
                currentSummary.capturedAt?.let {
                    Text("Captured: $it", fontSize = 12.sp, color = MirrormereColors.FgMuted)
                }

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
                            viewModel.retagVlm(currentSummary.id) { msg -> showToast(msg) }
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

    // Set GPS Dialog (full-screen so keyboard & map panning never fight a bottom sheet!)
    if (showGpsSheet && currentSummary != null) {
        GpsTagDialog(
            assetIds = listOf(currentSummary.id),
            api = api,
            baseUrl = baseUrl,
            initialLat = detail?.metadata?.gpsLat,
            initialLon = detail?.metadata?.gpsLon,
            onDismiss = { showGpsSheet = false },
            onTagged = { path ->
                showToast("GPS saved -> $path (EXIF queued)")
                showGpsSheet = false
                viewModel.notifyMetadataMutated(currentSummary.id)
            },
        )
    }

    // Edit Capture Date Sheet
    if (showDateSheet && currentSummary != null) {
        ModalBottomSheet(
            onDismissRequest = { showDateSheet = false },
            containerColor = MirrormereColors.BgElevated,
        ) {
            EditDateSheetContent(
                assetIds = listOf(currentSummary.id),
                initialDate = currentSummary.capturedAt,
                api = api,
                onUpdated = { newDate ->
                    showToast("Date updated -> $newDate (EXIF queued)")
                    showDateSheet = false
                    viewModel.notifyMetadataMutated(currentSummary.id)
                },
            )
        }
    }

    // In-App Nano Banana AI Edit + Before/After Split Slider Sheet
    if (showNanoSheet && currentSummary != null) {
        ModalBottomSheet(
            onDismissRequest = { showNanoSheet = false },
            containerColor = MirrormereColors.BgElevated,
        ) {
            NanoBananaEditSheet(
                asset = currentSummary,
                detail = detail,
                api = api,
                baseUrl = baseUrl,
                onFinished = { viewModel.notifyMetadataMutated(currentSummary.id) },
            )
        }
    }
}

@AndroidOptIn(UnstableApi::class)
@Composable
private fun NativeVideoPlayer(
    videoUrl: String,
    okHttpClient: OkHttpClient,
    modifier: Modifier = Modifier,
    loop: Boolean = false,
    showController: Boolean = true,
) {
    val context = LocalContext.current
    val exoPlayer = remember(videoUrl, loop) {
        val dataSourceFactory = OkHttpDataSource.Factory(okHttpClient)
        ExoPlayer.Builder(context)
            .setMediaSourceFactory(DefaultMediaSourceFactory(dataSourceFactory))
            .build()
            .apply {
                repeatMode = if (loop) Player.REPEAT_MODE_ONE else Player.REPEAT_MODE_OFF
                setMediaItem(MediaItem.fromUri(Uri.parse(videoUrl)))
                prepare()
                playWhenReady = true
            }
    }

    DisposableEffect(exoPlayer) {
        onDispose { exoPlayer.release() }
    }

    AndroidView(
        factory = { ctx ->
            PlayerView(ctx).apply {
                player = exoPlayer
                useController = showController
                setShowBuffering(PlayerView.SHOW_BUFFERING_WHEN_PLAYING)
            }
        },
        update = { view ->
            view.player = exoPlayer
            view.useController = showController
        },
        modifier = modifier,
    )
}

@Composable
fun GpsTagDialog(
    assetIds: List<Long>,
    api: MirrormereApi,
    baseUrl: String,
    initialLat: Double? = null,
    initialLon: Double? = null,
    onDismiss: () -> Unit,
    onTagged: (String) -> Unit,
) {
    Dialog(
        onDismissRequest = onDismiss,
        properties = DialogProperties(
            usePlatformDefaultWidth = false,
            decorFitsSystemWindows = false,
        ),
    ) {
        Column(
            modifier = Modifier
                .fillMaxSize()
                .background(MirrormereColors.Bg)
                .statusBarsPadding()
                .navigationBarsPadding()
                .imePadding(),
        ) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
                modifier = Modifier
                    .fillMaxWidth()
                    .background(MirrormereColors.BgElevated)
                    .padding(horizontal = 6.dp, vertical = 8.dp),
            ) {
                IconButton(onClick = onDismiss) {
                    Icon(Icons.AutoMirrored.Filled.ArrowBack, "Close", tint = MirrormereColors.Fg)
                }
                Text(
                    text = "Set GPS Location (${assetIds.size} ${if (assetIds.size == 1) "photo" else "photos"})",
                    fontSize = 16.sp,
                    fontWeight = FontWeight.Bold,
                    color = MirrormereColors.Fg,
                    modifier = Modifier.weight(1f),
                )
                IconButton(onClick = onDismiss) {
                    Icon(Icons.Filled.Close, "Close", tint = MirrormereColors.FgMuted)
                }
            }
            GpsTagSheetContent(
                assetIds = assetIds,
                api = api,
                baseUrl = baseUrl,
                initialLat = initialLat,
                initialLon = initialLon,
                showHeader = false,
                onTagged = onTagged,
                modifier = Modifier.weight(1f).fillMaxWidth(),
            )
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
fun GpsTagSheetContent(
    assetIds: List<Long>,
    api: MirrormereApi,
    baseUrl: String,
    initialLat: Double? = null,
    initialLon: Double? = null,
    showHeader: Boolean = true,
    onTagged: (String) -> Unit,
    modifier: Modifier = Modifier,
) {
    val scope = rememberCoroutineScope()
    val keyboardController = LocalSoftwareKeyboardController.current
    var query by remember { mutableStateOf("") }
    var searchResults by remember { mutableStateOf<List<GeoSearchResult>>(emptyList()) }
    var hasSearched by remember { mutableStateOf(false) }
    var recommendations by remember { mutableStateOf<List<GeoRecommendation>>(emptyList()) }
    var savedPlaces by remember { mutableStateOf<List<SavedPlaceOut>>(emptyList()) }
    var pinLatLon by remember {
        mutableStateOf(if (initialLat != null && initialLon != null) initialLat to initialLon else null)
    }
    var pinLabel by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }

    LaunchedEffect(assetIds) {
        launch {
            try {
                savedPlaces = api.getSavedPlaces().items
            } catch (_: Exception) {
            }
        }
        try {
            recommendations = api.getGeoRecommendations(GeoRecommendationsRequest(assetIds)).recommendations
            if (pinLatLon == null && recommendations.isNotEmpty()) {
                val top = recommendations.first()
                pinLatLon = top.lat to top.lon
                pinLabel = top.placeName
            }
        } catch (_: Exception) {
        }
    }

    fun runSearch() {
        val trimmed = query.trim()
        if (busy || trimmed.length < 2) return
        keyboardController?.hide()
        scope.launch {
            busy = true
            error = null
            hasSearched = true
            try {
                searchResults = api.searchPlaces(trimmed).items
            } catch (e: Exception) {
                error = ApiClientFactory.friendlyError(e)
            } finally {
                busy = false
            }
        }
    }

    fun applyGps(lat: Double, lon: Double, label: String?) {
        keyboardController?.hide()
        scope.launch {
            busy = true
            error = null
            try {
                val res = api.tagAssetsGeo(
                    GeoTagRequest(
                        assetIds = assetIds,
                        lat = lat,
                        lon = lon,
                        placeName = label?.takeIf { it.isNotBlank() },
                        writeExif = true,
                        background = true,
                    )
                )
                onTagged(res.displayPath.ifBlank { label ?: "%.4f, %.4f".format(lat, lon) })
            } catch (e: Exception) {
                error = ApiClientFactory.friendlyError(e)
            } finally {
                busy = false
            }
        }
    }

    Column(
        verticalArrangement = Arrangement.spacedBy(10.dp),
        modifier = modifier
            .fillMaxWidth()
            .padding(horizontal = 16.dp, vertical = 10.dp)
            .verticalScroll(rememberScrollState()),
    ) {
        if (showHeader) {
            Text(
                text = "Set GPS Location (${assetIds.size} ${if (assetIds.size == 1) "photo" else "photos"})",
                fontSize = 16.sp,
                fontWeight = FontWeight.Bold,
                color = MirrormereColors.Fg,
            )
        }

        // Saved Places quick chips (e.g., Home)
        if (savedPlaces.isNotEmpty()) {
            FlowRow(
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                savedPlaces.forEach { place ->
                    AssistChip(
                        onClick = { applyGps(place.lat, place.lon, place.name) },
                        leadingIcon = {
                            Icon(
                                if (place.isHome) Icons.Filled.Home else Icons.Filled.LocationOn,
                                null,
                                tint = MirrormereColors.Accent,
                                modifier = Modifier.size(16.dp),
                            )
                        },
                        label = { Text(place.name, fontSize = 12.sp) },
                    )
                }
            }
        }

        // Place / Business / Address Search right at top for instant visibility
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            modifier = Modifier.fillMaxWidth(),
        ) {
            OutlinedTextField(
                value = query,
                onValueChange = {
                    query = it
                    if (it.isBlank()) {
                        searchResults = emptyList()
                        hasSearched = false
                    }
                },
                label = { Text("Search address, city, or business") },
                singleLine = true,
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                keyboardActions = KeyboardActions(onSearch = { runSearch() }),
                modifier = Modifier.weight(1f),
            )
            Button(
                enabled = !busy && query.trim().length >= 2,
                onClick = { runSearch() },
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

        if (error != null) {
            Text(error!!, color = MirrormereColors.Danger, fontSize = 12.sp)
        }

        // Immediate Search Results right under the search bar
        if (searchResults.isNotEmpty()) {
            Text(
                "Search Results (${searchResults.size})",
                fontSize = 12.sp,
                fontWeight = FontWeight.SemiBold,
                color = MirrormereColors.Accent,
            )
            searchResults.take(8).forEach { item ->
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(10.dp))
                        .background(MirrormereColors.Bg)
                        .border(1.dp, MirrormereColors.Border, RoundedCornerShape(10.dp))
                        .clickable(enabled = !busy) {
                            pinLatLon = item.lat to item.lon
                            pinLabel = item.name
                        }
                        .padding(horizontal = 12.dp, vertical = 10.dp),
                ) {
                    Column(modifier = Modifier.weight(1f).padding(end = 8.dp)) {
                        Text(item.name, fontWeight = FontWeight.SemiBold, color = MirrormereColors.Fg, fontSize = 13.sp)
                        Text(
                            item.subtitle.ifBlank { item.displayName },
                            color = MirrormereColors.FgMuted,
                            fontSize = 11.sp,
                            maxLines = 2,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                    TextButton(
                        enabled = !busy,
                        onClick = { applyGps(item.lat, item.lon, item.name) },
                    ) {
                        Text("Tag", color = MirrormereColors.Success, fontWeight = FontWeight.SemiBold, fontSize = 12.sp)
                    }
                }
            }
        } else if (hasSearched && !busy && error == null) {
            Text(
                "No matching places found for \"${query.trim()}\". Try a broader city or street name, or tap the map below.",
                color = MirrormereColors.FgMuted,
                fontSize = 12.sp,
            )
        }

        // Interactive Tap-to-Pin Map
        InteractiveTileMap(
            baseUrl = baseUrl,
            initialLat = pinLatLon?.first ?: 40.4406,
            initialLon = pinLatLon?.second ?: -79.9959,
            initialZoom = if (pinLatLon != null) 13.0 else 9.0,
            pinLatLon = pinLatLon,
            onTapCoordinate = { lat, lon ->
                pinLatLon = lat to lon
                pinLabel = ""
            },
            modifier = Modifier
                .fillMaxWidth()
                .height(210.dp)
                .clip(RoundedCornerShape(12.dp))
                .border(1.dp, MirrormereColors.Border, RoundedCornerShape(12.dp)),
        )

        if (pinLatLon != null) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
                modifier = Modifier.fillMaxWidth(),
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        text = pinLabel.ifBlank { "Tapped Map Pin" },
                        fontSize = 12.sp,
                        fontWeight = FontWeight.SemiBold,
                        color = MirrormereColors.Fg,
                    )
                    Text(
                        text = "%.5f, %.5f".format(pinLatLon!!.first, pinLatLon!!.second),
                        fontSize = 11.sp,
                        color = MirrormereColors.Accent,
                    )
                }
                Button(
                    enabled = !busy,
                    onClick = { applyGps(pinLatLon!!.first, pinLatLon!!.second, pinLabel) },
                    colors = ButtonDefaults.buttonColors(
                        containerColor = MirrormereColors.Accent,
                        contentColor = Color(0xFF11121A),
                    ),
                ) {
                    Text("Save Pin", fontWeight = FontWeight.SemiBold, fontSize = 12.sp)
                }
            }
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

        Spacer(Modifier.height(24.dp))
    }
}

@Composable
private fun EditDateSheetContent(
    assetIds: List<Long>,
    initialDate: String?,
    api: MirrormereApi,
    onUpdated: (String) -> Unit,
) {
    val scope = rememberCoroutineScope()
    var dateInput by remember {
        mutableStateOf(initialDate?.take(16)?.replace("T", " ") ?: "2026-01-01 12:00")
    }
    var suggestions by remember { mutableStateOf<List<DateSuggestion>>(emptyList()) }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }

    LaunchedEffect(assetIds) {
        try {
            suggestions = api.getDateSuggestions(DateSuggestionsRequest(assetIds)).suggestions
        } catch (_: Exception) {
        }
    }

    fun saveDate(isoOrRaw: String) {
        scope.launch {
            busy = true
            error = null
            try {
                val normalized = isoOrRaw.trim().replace(" ", "T").let {
                    if (it.length == 10) "${it}T12:00:00Z"
                    else if (it.length == 16) "${it}:00Z"
                    else if (!it.endsWith("Z") && !it.contains("+")) "${it}Z"
                    else it
                }
                val res = api.updateCaptureDate(
                    UpdateCaptureDateRequest(
                        assetIds = assetIds,
                        capturedAt = normalized,
                        writeExif = true,
                        syncFileMtime = true,
                        background = true,
                    )
                )
                onUpdated(res.capturedAt.take(10))
            } catch (e: Exception) {
                error = e.message ?: "Failed to update date"
            } finally {
                busy = false
            }
        }
    }

    fun shiftDate(amount: Int, unit: String) {
        scope.launch {
            busy = true
            error = null
            try {
                val res = api.updateCaptureDate(
                    UpdateCaptureDateRequest(
                        assetIds = assetIds,
                        mode = "shift",
                        shiftAmount = amount,
                        shiftUnit = unit,
                        writeExif = true,
                        syncFileMtime = true,
                        background = true,
                    )
                )
                onUpdated(res.capturedAt.take(10))
            } catch (e: Exception) {
                error = e.message ?: "Failed to shift date"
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
        Text("Edit Capture Date", fontSize = 16.sp, fontWeight = FontWeight.Bold, color = MirrormereColors.Fg)
        if (error != null) Text(error!!, color = MirrormereColors.Danger, fontSize = 12.sp)

        if (suggestions.isNotEmpty()) {
            Text("Smart Date Suggestions", fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = MirrormereColors.Accent)
            suggestions.take(4).forEach { s ->
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(8.dp))
                        .background(MirrormereColors.Bg)
                        .clickable(enabled = !busy) { saveDate(s.capturedAt) }
                        .padding(12.dp),
                ) {
                    Column(modifier = Modifier.weight(1f)) {
                        Text(s.capturedAt.take(10), fontWeight = FontWeight.SemiBold, color = MirrormereColors.Fg)
                        Text(s.label, fontSize = 11.sp, color = MirrormereColors.FgMuted)
                    }
                    Text("Use", color = MirrormereColors.Accent, fontSize = 12.sp, fontWeight = FontWeight.SemiBold)
                }
            }
        }

        OutlinedTextField(
            value = dateInput,
            onValueChange = { dateInput = it },
            label = { Text("Date & Time (YYYY-MM-DD HH:MM)") },
            singleLine = true,
            modifier = Modifier.fillMaxWidth(),
        )
        Button(
            enabled = !busy && dateInput.trim().length >= 10,
            onClick = { saveDate(dateInput) },
            colors = ButtonDefaults.buttonColors(
                containerColor = MirrormereColors.Accent,
                contentColor = Color(0xFF11121A),
            ),
            modifier = Modifier.fillMaxWidth(),
        ) {
            Text("Save Date & Queue EXIF Write", fontWeight = FontWeight.SemiBold)
        }

        Text(
            "Quick Shift (Timezone / Clock Fix)",
            fontSize = 12.sp,
            fontWeight = FontWeight.SemiBold,
            color = MirrormereColors.FgMuted,
        )
        Row(
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            modifier = Modifier.fillMaxWidth(),
        ) {
            listOf(
                Triple("-1h", -1, "hours"),
                Triple("+1h", 1, "hours"),
                Triple("-1d", -1, "days"),
                Triple("+1d", 1, "days"),
            ).forEach { (label, amount, unit) ->
                Box(
                    contentAlignment = Alignment.Center,
                    modifier = Modifier
                        .weight(1f)
                        .clip(RoundedCornerShape(8.dp))
                        .background(MirrormereColors.Bg)
                        .border(1.dp, MirrormereColors.Border, RoundedCornerShape(8.dp))
                        .clickable(enabled = !busy) { shiftDate(amount, unit) }
                        .padding(vertical = 8.dp),
                ) {
                    Text(label, fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = MirrormereColors.Accent)
                }
            }
        }
        Spacer(Modifier.height(24.dp))
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun NanoBananaEditSheet(
    asset: AssetSummary,
    detail: AssetDetail?,
    api: MirrormereApi,
    baseUrl: String,
    onFinished: () -> Unit,
) {
    val scope = rememberCoroutineScope()
    val presets = listOf(
        "Enhance lighting, dynamic range, and natural color balance while preserving realistic skin tones.",
        "Cleanly remove background distractions, clutter, and stray people while keeping the main subject untouched.",
        "Restore sharpness, reduce noise, and gently warm golden-hour tones.",
    )
    var selectedPreset by remember { mutableIntStateOf(0) }
    var customPrompt by remember { mutableStateOf(presets[0]) }
    var estimate by remember { mutableStateOf<CloudEstimateResponse?>(null) }
    var generating by remember { mutableStateOf(false) }
    var statusText by remember { mutableStateOf<String?>(null) }
    var variantUrl by remember { mutableStateOf<String?>(null) }
    var error by remember { mutableStateOf<String?>(null) }

    val beforeUrl = ApiClientFactory.resolveProxyUrl(
        baseUrl,
        detail?.loupeUrl ?: asset.gridUrl ?: asset.microUrl,
        detail?.editProxyRev ?: asset.editProxyRev,
    )

    LaunchedEffect(asset.id) {
        try {
            estimate = api.estimateCloud(
                CloudEstimateRequest(
                    operationType = "cloud_cleanup_nano",
                    assetIds = listOf(asset.id),
                    instruction = customPrompt,
                    instructionPrompt = customPrompt,
                    outputResolution = "4K",
                )
            )
        } catch (_: Exception) {
        }
    }

    Column(
        verticalArrangement = Arrangement.spacedBy(10.dp),
        modifier = Modifier
            .fillMaxWidth()
            .padding(horizontal = 18.dp, vertical = 8.dp)
            .verticalScroll(rememberScrollState()),
    ) {
        Text("Nano Banana 3 AI Edit (4K)", fontSize = 16.sp, fontWeight = FontWeight.Bold, color = MirrormereColors.Fg)

        if (variantUrl != null && beforeUrl != null) {
            BeforeAfterSlider(
                beforeUrl = beforeUrl,
                afterUrl = variantUrl!!,
                modifier = Modifier.fillMaxWidth().height(320.dp),
            )
            Text(
                text = "Saved as a non-destructive AI variant in your library! Drag the slider to compare.",
                fontSize = 12.sp,
                color = MirrormereColors.Success,
            )
        } else {
            FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                listOf("Enhance", "Cleanup", "Restore").forEachIndexed { idx, label ->
                    FilterChip(
                        selected = selectedPreset == idx,
                        onClick = {
                            selectedPreset = idx
                            customPrompt = presets[idx]
                        },
                        label = { Text(label, fontSize = 12.sp) },
                    )
                }
            }

            OutlinedTextField(
                value = customPrompt,
                onValueChange = { customPrompt = it },
                label = { Text("Edit instruction") },
                minLines = 2,
                maxLines = 4,
                modifier = Modifier.fillMaxWidth(),
            )

            estimate?.let { est ->
                Text(
                    text = "Model: ${est.modelId} · Est. cost: $%.4f (EXIF stripped before upload)".format(est.estimatedCostUsd),
                    fontSize = 11.sp,
                    color = MirrormereColors.FgMuted,
                )
            }

            if (error != null) Text(error!!, color = MirrormereColors.Danger, fontSize = 12.sp)
            if (statusText != null) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    CircularProgressIndicator(Modifier.size(18.dp), strokeWidth = 2.dp, color = MirrormereColors.Warning)
                    Text(statusText!!, fontSize = 12.sp, color = MirrormereColors.Warning)
                }
            }

            Button(
                enabled = !generating && customPrompt.isNotBlank(),
                onClick = {
                    scope.launch {
                        generating = true
                        error = null
                        statusText = "Submitting to Nano Banana 3…"
                        try {
                            val approved = api.approveCloud(
                                CloudApproveRequest(
                                    operationType = "cloud_cleanup_nano",
                                    assetIds = listOf(asset.id),
                                    instruction = customPrompt.trim(),
                                    instructionPrompt = customPrompt.trim(),
                                    outputResolution = "4K",
                                    userConfirmed = true,
                                    syncExecute = false,
                                )
                            )
                            val directUrl = approved.variantUrl
                            if (!directUrl.isNullOrBlank()) {
                                variantUrl = ApiClientFactory.resolveMediaUrl(baseUrl, directUrl)
                                statusText = null
                                onFinished()
                            } else {
                                statusText = "Generating 4K AI edit…"
                                var done = false
                                for (attempt in 1..45) {
                                    delay(2000)
                                    val poll = api.getCloudApprovalResult(approved.approvalId)
                                    if (poll.status == "succeeded") {
                                        val vUrl = poll.result?.variantUrl
                                        if (!vUrl.isNullOrBlank()) {
                                            variantUrl = ApiClientFactory.resolveMediaUrl(baseUrl, vUrl)
                                            onFinished()
                                        }
                                        statusText = null
                                        done = true
                                        break
                                    } else if (poll.status == "failed") {
                                        error = poll.error ?: "AI edit failed"
                                        statusText = null
                                        done = true
                                        break
                                    }
                                }
                                if (!done) {
                                    statusText = "Still generating in background — check Loupe shortly."
                                }
                            }
                        } catch (e: Exception) {
                            error = e.message ?: "Failed to launch AI edit"
                            statusText = null
                        } finally {
                            generating = false
                        }
                    }
                },
                colors = ButtonDefaults.buttonColors(
                    containerColor = MirrormereColors.Warning,
                    contentColor = Color(0xFF11121A),
                ),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Icon(Icons.Filled.AutoAwesome, null, Modifier.size(16.dp))
                Spacer(Modifier.size(6.dp))
                Text("Generate 4K AI Edit", fontWeight = FontWeight.SemiBold)
            }
        }
        Spacer(Modifier.height(24.dp))
    }
}
