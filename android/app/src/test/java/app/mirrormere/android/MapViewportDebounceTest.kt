package app.mirrormere.android

import app.mirrormere.android.data.model.MapClusterOut
import app.mirrormere.android.ui.components.ClusterTapAction
import app.mirrormere.android.ui.components.MAP_VIEWPORT_DEBOUNCE_MS
import app.mirrormere.android.ui.components.MapClusterBehavior
import app.mirrormere.android.ui.components.MapViewport
import app.mirrormere.android.ui.components.MapViewportDebouncer
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.delay
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class MapViewportDebounceTest {

    @Test
    fun debouncesRapidPanStormIntoSingleSettledFetchAfter300ms() = runTest {
        val fetched = mutableListOf<MapViewport>()
        val debouncer = MapViewportDebouncer(
            scope = this,
            debounceMs = MAP_VIEWPORT_DEBOUNCE_MS,
        ) { vp ->
            fetched.add(vp)
        }

        // Simulate a 120 req/sec drag storm (60 frames over 480ms, 8ms apart)
        for (i in 1..60) {
            debouncer.submit(
                MapViewport(
                    minLat = 39.0 + i * 0.01,
                    maxLat = 41.0 + i * 0.01,
                    minLon = -81.0,
                    maxLon = -79.0,
                    zoom = 7,
                ),
            )
            advanceTimeBy(8L)
        }

        // Still within 300ms of last pan frame -> ZERO fetches fired!
        assertEquals(0, fetched.size)

        // Advance past 300ms settle window -> EXACTLY ONE fetch for the final viewport!
        advanceTimeBy(MAP_VIEWPORT_DEBOUNCE_MS)
        runCurrent()
        assertEquals(1, fetched.size)
        assertEquals(39.60, fetched.single().minLat, 1e-6)
    }

    @Test
    fun cancelsInFlightFetchImmediatelyWhenUserPansAgain() = runTest {
        var startedCount = 0
        var cancelledCount = 0
        val completed = mutableListOf<Int>()

        val debouncer = MapViewportDebouncer(
            scope = this,
            debounceMs = MAP_VIEWPORT_DEBOUNCE_MS,
        ) { vp ->
            startedCount += 1
            try {
                // Simulate slow 500ms network call
                delay(500L)
                completed.add(vp.zoom)
            } catch (ce: CancellationException) {
                cancelledCount += 1
                throw ce
            }
        }

        // Submit viewport #1 (zoom 6) and wait 300ms so request #1 starts executing
        debouncer.submit(MapViewport(30.0, 45.0, -90.0, -70.0, zoom = 6))
        advanceTimeBy(MAP_VIEWPORT_DEBOUNCE_MS)
        runCurrent()
        assertEquals(1, startedCount)
        assertEquals(0, completed.size)

        // 100ms into the 500ms HTTP request, user zooms to level 9 -> MUST cancel request #1 immediately!
        advanceTimeBy(100L)
        debouncer.submit(MapViewport(39.0, 41.0, -81.0, -79.0, zoom = 9))
        runCurrent()
        assertEquals(1, cancelledCount)
        assertEquals(0, completed.size)

        // Wait 300ms debounce + 500ms fetch -> only zoom 9 completes!
        advanceTimeBy(MAP_VIEWPORT_DEBOUNCE_MS + 500L)
        runCurrent()
        assertEquals(2, startedCount)
        assertEquals(listOf(9), completed)
    }

    @Test
    fun clusterTapZoomsSmoothlyOnMultiPhotoClusterAndOpensPhotosWhenSingleOrZoomedIn() {
        val multiCluster = MapClusterOut(
            id = "cluster-5-10-20",
            lat = 40.4406,
            lon = -79.9959,
            count = 184,
            isCluster = true,
            bbox = listOf(40.1, 40.8, -80.4, -79.6),
            placeLabel = "Pittsburgh",
        )

        val lowZoomAction = MapClusterBehavior.decideTap(multiCluster, currentZoom = 5.0)
        assertTrue(
            "Expected ZoomIntoCluster for multi-photo cluster at zoom 5",
            lowZoomAction is ClusterTapAction.ZoomIntoCluster,
        )
        val zoomAction = lowZoomAction as ClusterTapAction.ZoomIntoCluster
        assertEquals(40.4406, zoomAction.targetLat, 1e-6)
        assertEquals(-79.9959, zoomAction.targetLon, 1e-6)
        assertTrue("Expected target zoom > 5.0, got ${zoomAction.targetZoom}", zoomAction.targetZoom > 6.5)

        // Already zoomed in at street level (>= 14) -> open co-located photos
        val highZoomAction = MapClusterBehavior.decideTap(multiCluster, currentZoom = 14.5)
        assertTrue(highZoomAction is ClusterTapAction.OpenPhotos)

        // Single photo pin at any zoom -> open directly
        val singlePin = MapClusterOut(
            id = "asset-99",
            lat = 40.4406,
            lon = -79.9959,
            count = 1,
            isCluster = false,
            assetId = 99L,
            bbox = listOf(40.4406, 40.4406, -79.9959, -79.9959),
            placeLabel = "Point State Park",
        )
        val singleAction = MapClusterBehavior.decideTap(singlePin, currentZoom = 6.0)
        assertTrue(singleAction is ClusterTapAction.OpenPhotos)
        assertEquals(99L, (singleAction as ClusterTapAction.OpenPhotos).cluster.assetId)
    }
}
