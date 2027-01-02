package app.mirrormere.android.ui.components

import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.FastOutSlowInEasing
import androidx.compose.animation.core.tween
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.LocationOn
import androidx.compose.material.icons.filled.Remove
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableDoubleStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.mirrormere.android.data.api.ApiClientFactory
import app.mirrormere.android.data.model.MapClusterOut
import app.mirrormere.android.ui.theme.MirrormereColors
import coil3.compose.AsyncImage
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.atan
import kotlin.math.cos
import kotlin.math.floor
import kotlin.math.ln
import kotlin.math.pow
import kotlin.math.roundToInt
import kotlin.math.sinh
import kotlin.math.tan

private const val TILE_SIZE_DP = 256f
const val MAP_VIEWPORT_DEBOUNCE_MS = 300L
const val MAP_CLUSTER_EXPAND_MAX_ZOOM = 14.0

fun lonToTileX(lon: Double, zoom: Double): Double = ((lon + 180.0) / 360.0) * 2.0.pow(zoom)

fun latToTileY(lat: Double, zoom: Double): Double {
    val clamped = lat.coerceIn(-85.05112878, 85.05112878)
    val rad = Math.toRadians(clamped)
    return (1.0 - ln(tan(rad) + 1.0 / cos(rad)) / PI) / 2.0 * 2.0.pow(zoom)
}

fun tileXToLon(x: Double, zoom: Double): Double = (x / 2.0.pow(zoom)) * 360.0 - 180.0

fun tileYToLat(y: Double, zoom: Double): Double {
    val n = PI - 2.0 * PI * y / 2.0.pow(zoom)
    return Math.toDegrees(atan(sinh(n)))
}

data class MapViewport(
    val minLat: Double,
    val maxLat: Double,
    val minLon: Double,
    val maxLon: Double,
    val zoom: Int,
)

/**
 * Pure-Kotlin debouncer that collapses rapid 60/120Hz map pan/zoom events into a single
 * settled fetch after [debounceMs] AND immediately cancels any in-flight fetch coroutine
 * when the user pans or zooms again.
 */
class MapViewportDebouncer(
    private val scope: CoroutineScope,
    private val debounceMs: Long = MAP_VIEWPORT_DEBOUNCE_MS,
    private val onViewportSettled: suspend (MapViewport) -> Unit,
) {
    private var pendingJob: Job? = null
    private var lastViewport: MapViewport? = null

    fun submit(viewport: MapViewport) {
        if (viewport == lastViewport && pendingJob?.isActive == true) return
        lastViewport = viewport
        pendingJob?.cancel()
        pendingJob = scope.launch {
            delay(debounceMs)
            onViewportSettled(viewport)
        }
    }

    fun cancel() {
        pendingJob?.cancel()
        pendingJob = null
    }
}

sealed interface ClusterTapAction {
    data class ZoomIntoCluster(
        val targetLat: Double,
        val targetLon: Double,
        val targetZoom: Double,
    ) : ClusterTapAction

    data class OpenPhotos(val cluster: MapClusterOut) : ClusterTapAction
}

/**
 * Pure-Kotlin decision policy for tapping a map pin/cluster:
 * - Multi-photo cluster pins at zoom < 14 zoom smoothly into the cluster rather than
 *   opening an unexpected grid over wide geographic regions.
 * - Individual photo pins (or co-located pins already zoomed in >= 14) open the photo(s).
 */
object MapClusterBehavior {
    fun decideTap(cluster: MapClusterOut, currentZoom: Double): ClusterTapAction {
        val isMultiCluster = (cluster.isCluster || cluster.count > 1) && cluster.count > 1
        if (isMultiCluster && currentZoom < MAP_CLUSTER_EXPAND_MAX_ZOOM) {
            val spanTargetZoom = computeZoomForBbox(cluster.bbox, currentZoom)
            return ClusterTapAction.ZoomIntoCluster(
                targetLat = cluster.lat.coerceIn(-82.0, 82.0),
                targetLon = cluster.lon.coerceIn(-180.0, 180.0),
                targetZoom = spanTargetZoom,
            )
        }
        return ClusterTapAction.OpenPhotos(cluster)
    }

    private fun computeZoomForBbox(bbox: List<Double>, currentZoom: Double): Double {
        val defaultStep = (currentZoom + 2.5).coerceAtMost(15.0)
        if (bbox.size != 4) return defaultStep
        // Backend `map_ocr.py` returns bbox as [min_lat, max_lat, min_lon, max_lon]
        val latSpan = abs(bbox[1] - bbox[0])
        val lonSpan = abs(bbox[3] - bbox[2])
        val maxSpan = maxOf(latSpan, lonSpan)
        if (maxSpan <= 1e-5) {
            return maxOf(defaultStep, 14.5).coerceAtMost(16.0)
        }
        val fitted = (ln(360.0 / (maxSpan * 2.2)) / ln(2.0)).coerceIn(currentZoom + 1.5, 16.0)
        return maxOf(fitted, currentZoom + 1.8).coerceAtMost(16.0)
    }
}

/**
 * Pure Jetpack Compose slippy Web Mercator tile map powered by Mirrormere's own
 * `/api/geo/tiles/{style}/{z}/{x}/{y}` proxy (zero API keys, uses Coil 3 disk cache).
 * Supports pan, pinch-to-zoom, 300ms viewport debouncing, smooth animated cluster zoom,
 * map style switcher (Dark / Streets / Satellite), and tap-to-place GPS pin.
 */
@Composable
fun InteractiveTileMap(
    baseUrl: String,
    initialLat: Double = 40.4406,
    initialLon: Double = -79.9959,
    initialZoom: Double = 10.0,
    clusters: List<MapClusterOut> = emptyList(),
    pinLatLon: Pair<Double, Double>? = null,
    onTapCoordinate: ((Double, Double) -> Unit)? = null,
    onClusterClick: ((MapClusterOut) -> Unit)? = null,
    onViewportChanged: ((MapViewport) -> Unit)? = null,
    modifier: Modifier = Modifier,
) {
    val scope = rememberCoroutineScope()
    var centerLat by remember(initialLat, initialLon) { mutableDoubleStateOf(initialLat) }
    var centerLon by remember(initialLat, initialLon) { mutableDoubleStateOf(initialLon) }
    var zoom by remember(initialZoom) { mutableDoubleStateOf(initialZoom.coerceIn(2.0, 17.0)) }
    var mapStyle by remember { mutableStateOf("dark") } // "dark" | "streets" | "satellite"
    var cameraAnimJob by remember { mutableStateOf<Job?>(null) }

    fun animateCameraTo(targetLat: Double, targetLon: Double, targetZoom: Double) {
        cameraAnimJob?.cancel()
        val startLat = centerLat
        val startLon = centerLon
        val startZoom = zoom
        val clampedLat = targetLat.coerceIn(-82.0, 82.0)
        val clampedZoom = targetZoom.coerceIn(2.0, 17.0)
        cameraAnimJob = scope.launch {
            val anim = Animatable(0f)
            anim.animateTo(
                targetValue = 1f,
                animationSpec = tween(durationMillis = 280, easing = FastOutSlowInEasing),
            ) {
                val t = value.toDouble()
                centerLat = startLat + (clampedLat - startLat) * t
                centerLon = startLon + (targetLon - startLon) * t
                zoom = startZoom + (clampedZoom - startZoom) * t
            }
        }
    }

    val density = LocalDensity.current
    val tilePx = with(density) { TILE_SIZE_DP.dp.toPx() }

    BoxWithConstraints(
        modifier = modifier
            .clipToBounds()
            .background(Color(0xFF14161F)),
    ) {
        val widthPx = with(density) { maxWidth.toPx() }
        val heightPx = with(density) { maxHeight.toPx() }

        val zInt = zoom.roundToInt().coerceIn(2, 17)
        val scaleFactor = 2.0.pow(zoom - zInt)
        val renderedTilePx = (tilePx * scaleFactor).toFloat()
        val maxTileIndex = (1 shl zInt) - 1

        val centerTileX = lonToTileX(centerLon, zInt.toDouble())
        val centerTileY = latToTileY(centerLat, zInt.toDouble())

        // Debounce viewport notifications by 300ms so dragging/pinching never triggers a 120 req/s storm
        LaunchedEffect(centerLat, centerLon, zInt, widthPx, heightPx) {
            if (onViewportChanged != null && widthPx > 0f && heightPx > 0f) {
                delay(MAP_VIEWPORT_DEBOUNCE_MS)
                val halfCols = (widthPx / 2.0) / renderedTilePx
                val halfRows = (heightPx / 2.0) / renderedTilePx
                val minLon = tileXToLon(centerTileX - halfCols, zInt.toDouble()).coerceIn(-180.0, 180.0)
                val maxLon = tileXToLon(centerTileX + halfCols, zInt.toDouble()).coerceIn(-180.0, 180.0)
                val maxLat = tileYToLat(centerTileY - halfRows, zInt.toDouble()).coerceIn(-85.0, 85.0)
                val minLat = tileYToLat(centerTileY + halfRows, zInt.toDouble()).coerceIn(-85.0, 85.0)
                onViewportChanged(MapViewport(minLat, maxLat, minLon, maxLon, zInt))
            }
        }

        // Gesture Layer (Pan + Pinch-Zoom + Tap to Place Pin)
        Box(
            modifier = Modifier
                .fillMaxSize()
                .pointerInput(zInt, renderedTilePx) {
                    detectTransformGestures { _, pan, gestureZoom, _ ->
                        cameraAnimJob?.cancel()
                        val nextZoom = (zoom + ln(gestureZoom.toDouble()) / ln(2.0)).coerceIn(2.0, 17.0)
                        val curX = lonToTileX(centerLon, zoom) - pan.x / tilePx
                        val curY = latToTileY(centerLat, zoom) - pan.y / tilePx
                        centerLon = ((tileXToLon(curX, zoom) + 540.0) % 360.0) - 180.0
                        centerLat = tileYToLat(curY, zoom).coerceIn(-82.0, 82.0)
                        zoom = nextZoom
                    }
                }
                .pointerInput(centerLat, centerLon, zInt, renderedTilePx, widthPx, heightPx) {
                    if (onTapCoordinate != null) {
                        detectTapGestures { offset ->
                            val tappedX = centerTileX + (offset.x - widthPx / 2.0) / renderedTilePx
                            val tappedY = centerTileY + (offset.y - heightPx / 2.0) / renderedTilePx
                            val lat = tileYToLat(tappedY, zInt.toDouble()).coerceIn(-85.0, 85.0)
                            val lon = ((tileXToLon(tappedX, zInt.toDouble()) + 540.0) % 360.0) - 180.0
                            onTapCoordinate(lat, lon)
                        }
                    }
                },
        ) {
            // Compute visible tile grid
            val halfCols = (widthPx / 2.0 / renderedTilePx) + 1.0
            val halfRows = (heightPx / 2.0 / renderedTilePx) + 1.0
            val startX = floor(centerTileX - halfCols).toInt()
            val endX = floor(centerTileX + halfCols).toInt()
            val startY = floor(centerTileY - halfRows).toInt().coerceAtLeast(0)
            val endY = floor(centerTileY + halfRows).toInt().coerceAtMost(maxTileIndex)

            val tileSizeDp = with(density) { renderedTilePx.toDp() }
            val numTiles = 1 shl zInt

            for (tx in startX..endX) {
                val wrappedX = ((tx % numTiles) + numTiles) % numTiles
                for (ty in startY..endY) {
                    val leftPx = (widthPx / 2.0 + (tx - centerTileX) * renderedTilePx).roundToInt()
                    val topPx = (heightPx / 2.0 + (ty - centerTileY) * renderedTilePx).roundToInt()
                    val tileUrl = ApiClientFactory.resolveMediaUrl(
                        baseUrl,
                        "/api/geo/tiles/$mapStyle/$zInt/$wrappedX/$ty",
                    )
                    if (tileUrl != null) {
                        AsyncImage(
                            model = tileUrl,
                            contentDescription = null,
                            contentScale = ContentScale.FillBounds,
                            modifier = Modifier
                                .offset { IntOffset(leftPx, topPx) }
                                .size(tileSizeDp),
                        )
                    }
                }
            }

            // Photo Clusters Overlay
            clusters.forEach { cluster ->
                val cx = lonToTileX(cluster.lon, zInt.toDouble())
                val cy = latToTileY(cluster.lat, zInt.toDouble())
                val px = (widthPx / 2.0 + (cx - centerTileX) * renderedTilePx).roundToInt()
                val py = (heightPx / 2.0 + (cy - centerTileY) * renderedTilePx).roundToInt()

                if (px in -60..(widthPx.toInt() + 60) && py in -60..(heightPx.toInt() + 60)) {
                    val coverUrl = ApiClientFactory.resolveMediaUrl(baseUrl, cluster.coverMicroUrl)
                    val markerSize = if (cluster.count > 100) 48.dp else if (cluster.count > 10) 42.dp else 36.dp
                    val markerHalfPx = with(density) { (markerSize / 2).toPx().roundToInt() }

                    Box(
                        modifier = Modifier
                            .offset { IntOffset(px - markerHalfPx, py - markerHalfPx) }
                            .clickable {
                                when (val action = MapClusterBehavior.decideTap(cluster, zoom)) {
                                    is ClusterTapAction.ZoomIntoCluster -> {
                                        animateCameraTo(
                                            targetLat = action.targetLat,
                                            targetLon = action.targetLon,
                                            targetZoom = action.targetZoom,
                                        )
                                    }
                                    is ClusterTapAction.OpenPhotos -> {
                                        onClusterClick?.invoke(action.cluster)
                                    }
                                }
                            },
                    ) {
                        Box(
                            modifier = Modifier
                                .size(markerSize)
                                .clip(RoundedCornerShape(10.dp))
                                .background(MirrormereColors.BgElevated)
                                .border(2.dp, MirrormereColors.Accent, RoundedCornerShape(10.dp)),
                        ) {
                            if (coverUrl != null) {
                                AsyncImage(
                                    model = coverUrl,
                                    contentDescription = cluster.placeLabel,
                                    contentScale = ContentScale.Crop,
                                    modifier = Modifier.fillMaxSize(),
                                )
                            }
                        }
                        if (cluster.count > 1) {
                            Box(
                                contentAlignment = Alignment.Center,
                                modifier = Modifier
                                    .align(Alignment.TopEnd)
                                    .offset(x = 6.dp, y = (-6).dp)
                                    .clip(RoundedCornerShape(999.dp))
                                    .background(MirrormereColors.Accent)
                                    .padding(horizontal = 5.dp, vertical = 1.dp),
                            ) {
                                Text(
                                    text = if (cluster.count > 999) "${cluster.count / 1000}k" else "${cluster.count}",
                                    color = Color(0xFF11121A),
                                    fontSize = 10.sp,
                                    fontWeight = FontWeight.Bold,
                                )
                            }
                        }
                    }
                }
            }

            // Active Dropped GPS Pin
            pinLatLon?.let { (plat, plon) ->
                val px = (widthPx / 2.0 + (lonToTileX(plon, zInt.toDouble()) - centerTileX) * renderedTilePx).roundToInt()
                val py = (heightPx / 2.0 + (latToTileY(plat, zInt.toDouble()) - centerTileY) * renderedTilePx).roundToInt()
                val pinHalf = with(density) { 18.dp.toPx().roundToInt() }
                val pinHeight = with(density) { 36.dp.toPx().roundToInt() }
                Icon(
                    imageVector = Icons.Filled.LocationOn,
                    contentDescription = "Selected GPS Pin",
                    tint = MirrormereColors.Accent,
                    modifier = Modifier
                        .offset { IntOffset(px - pinHalf, py - pinHeight) }
                        .size(36.dp),
                )
            }
        }

        // Top-Left Map Style Pills (Dark / Streets / Satellite)
        Row(
            horizontalArrangement = Arrangement.spacedBy(4.dp),
            modifier = Modifier
                .align(Alignment.TopStart)
                .padding(8.dp)
                .clip(RoundedCornerShape(8.dp))
                .background(Color.Black.copy(alpha = 0.72f))
                .padding(3.dp),
        ) {
            listOf("dark" to "Dark", "streets" to "Streets", "satellite" to "Sat").forEach { (id, label) ->
                val active = mapStyle == id
                Text(
                    text = label,
                    fontSize = 11.sp,
                    fontWeight = if (active) FontWeight.Bold else FontWeight.Medium,
                    color = if (active) Color(0xFF11121A) else Color.White,
                    modifier = Modifier
                        .clip(RoundedCornerShape(6.dp))
                        .background(if (active) MirrormereColors.Accent else Color.Transparent)
                        .clickable { mapStyle = id }
                        .padding(horizontal = 8.dp, vertical = 4.dp),
                )
            }
        }

        // Bottom-Right Zoom Controls
        Column(
            verticalArrangement = Arrangement.spacedBy(4.dp),
            modifier = Modifier
                .align(Alignment.BottomEnd)
                .padding(8.dp),
        ) {
            IconButton(
                onClick = { animateCameraTo(centerLat, centerLon, (zoom + 1.5).coerceAtMost(17.0)) },
                modifier = Modifier
                    .size(34.dp)
                    .clip(CircleShape)
                    .background(Color.Black.copy(alpha = 0.75f)),
            ) {
                Icon(Icons.Filled.Add, "Zoom in", tint = Color.White, modifier = Modifier.size(18.dp))
            }
            IconButton(
                onClick = { animateCameraTo(centerLat, centerLon, (zoom - 1.5).coerceAtLeast(2.0)) },
                modifier = Modifier
                    .size(34.dp)
                    .clip(CircleShape)
                    .background(Color.Black.copy(alpha = 0.75f)),
            ) {
                Icon(Icons.Filled.Remove, "Zoom out", tint = Color.White, modifier = Modifier.size(18.dp))
            }
        }
    }
}
