package app.mirrormere.android

import app.mirrormere.android.sync.CameraBackupBatchPlanner
import app.mirrormere.android.sync.CameraBackupState
import app.mirrormere.android.sync.MediaStoreCandidate
import app.mirrormere.android.sync.ScanSlot
import app.mirrormere.android.sync.StreamSyncCursor
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class CameraBackupPlannerTest {

    private fun image(id: Long, modifiedSec: Long, relPath: String = "DCIM/Camera/", isPending: Boolean = false) =
        MediaStoreCandidate(
            id = id,
            filename = "IMG_$id.JPG",
            dateTakenMs = modifiedSec * 1000L,
            dateAddedSec = modifiedSec,
            dateModifiedSec = modifiedSec,
            relativePath = relPath,
            isPending = isPending,
        )

    private fun video(id: Long, modifiedSec: Long, relPath: String = "DCIM/Camera/", isPending: Boolean = false) =
        MediaStoreCandidate(
            id = id,
            filename = "VID_$id.MP4",
            dateTakenMs = modifiedSec * 1000L,
            dateAddedSec = modifiedSec,
            dateModifiedSec = modifiedSec,
            relativePath = relPath,
            isPending = isPending,
        )

    @Test
    fun syncsImagesAndVideosIndependentlyWithoutStarvationOr60PhotoCeiling() {
        val allImages = (1L..300L).map { image(id = it, modifiedSec = 1_700_000_000L + it) }
        val allVideos = (1L..75L).map { video(id = it, modifiedSec = 1_700_000_000L + it) }

        var state = CameraBackupState()

        // Run 1: processes 200 images AND 50 videos independently (zero starvation!)
        val imgBatch1 = CameraBackupBatchPlanner.selectBatch(
            allImages.asSequence(),
            state.images,
            CameraBackupBatchPlanner.MAX_IMAGES_PER_RUN,
        )
        val vidBatch1 = CameraBackupBatchPlanner.selectBatch(
            allVideos.asSequence(),
            state.videos,
            CameraBackupBatchPlanner.MAX_VIDEOS_PER_RUN,
        )

        assertEquals(200, imgBatch1.items.size)
        assertTrue(imgBatch1.hasMore)
        assertEquals(50, vidBatch1.items.size)
        assertTrue(vidBatch1.hasMore)

        state = state.copy(
            images = CameraBackupBatchPlanner.advanceCursor(
                state.images,
                imgBatch1.slots,
                imgBatch1.items.map { it.id }.toSet(),
            ),
            videos = CameraBackupBatchPlanner.advanceCursor(
                state.videos,
                vidBatch1.slots,
                vidBatch1.items.map { it.id }.toSet(),
            ),
        )
        assertEquals(200L, state.images.lastMediaId)
        assertEquals(50L, state.videos.lastMediaId)
        assertTrue(state.images.syncedAfterWatermark.isEmpty())
        assertTrue(state.videos.syncedAfterWatermark.isEmpty())

        // Run 2: picks remaining 100 images + 25 videos without re-hashing Run 1 items
        val imgBatch2 = CameraBackupBatchPlanner.selectBatch(
            allImages.asSequence(),
            state.images,
            CameraBackupBatchPlanner.MAX_IMAGES_PER_RUN,
        )
        val vidBatch2 = CameraBackupBatchPlanner.selectBatch(
            allVideos.asSequence(),
            state.videos,
            CameraBackupBatchPlanner.MAX_VIDEOS_PER_RUN,
        )

        assertEquals(100, imgBatch2.items.size)
        assertEquals(201L, imgBatch2.items.first().id)
        assertEquals(300L, imgBatch2.items.last().id)
        assertFalse(imgBatch2.hasMore)

        assertEquals(25, vidBatch2.items.size)
        assertEquals(51L, vidBatch2.items.first().id)
        assertEquals(75L, vidBatch2.items.last().id)
        assertFalse(vidBatch2.hasMore)

        state = state.copy(
            images = CameraBackupBatchPlanner.advanceCursor(
                state.images,
                imgBatch2.slots,
                imgBatch2.items.map { it.id }.toSet(),
            ),
            videos = CameraBackupBatchPlanner.advanceCursor(
                state.videos,
                vidBatch2.slots,
                vidBatch2.items.map { it.id }.toSet(),
            ),
        )

        // Run 3: entire camera roll synced -> 0 candidates to hash
        val imgBatch3 = CameraBackupBatchPlanner.selectBatch(allImages.asSequence(), state.images, 200)
        val vidBatch3 = CameraBackupBatchPlanner.selectBatch(allVideos.asSequence(), state.videos, 50)
        assertTrue(imgBatch3.items.isEmpty())
        assertTrue(vidBatch3.items.isEmpty())
    }

    @Test
    fun transientFailureDoesNotRehashLaterSucceededItemsAndAdvancesOnceRecovered() {
        val items = (1L..6L).map { image(id = it, modifiedSec = 1_700_000_000L + it) }
        var cursor = StreamSyncCursor()

        // Run 1: item #2 fails transiently, #1 and #3..#6 succeed
        val batch1 = CameraBackupBatchPlanner.selectBatch(items.asSequence(), cursor, 200)
        val succeededRun1 = setOf(1L, 3L, 4L, 5L, 6L)
        cursor = CameraBackupBatchPlanner.advanceCursor(cursor, batch1.slots, succeededRun1)

        // Watermark stops at #1; #3..#6 are tracked so they won't be re-hashed on Run 2
        assertEquals(1L, cursor.lastMediaId)
        assertEquals(setOf(3L, 4L, 5L, 6L), cursor.syncedAfterWatermark.keys)

        // Run 2: only #2 (plus a newly taken #7) are selected for hashing; #3..#6 are skipped!
        val itemsRun2 = items + image(id = 7L, modifiedSec = 1_700_000_007L)
        val batch2 = CameraBackupBatchPlanner.selectBatch(itemsRun2.asSequence(), cursor, 200)
        assertEquals(listOf(2L, 7L), batch2.items.map { it.id })

        // Once #2 and #7 succeed, watermark leaps all the way to #7 and prunes syncedAfterWatermark
        cursor = CameraBackupBatchPlanner.advanceCursor(cursor, batch2.slots, setOf(2L, 7L))
        assertEquals(7L, cursor.lastMediaId)
        assertEquals(1_700_000_007L, cursor.lastDateModified)
        assertTrue(cursor.syncedAfterWatermark.isEmpty())
    }

    @Test
    fun handlesSameSecondBurstTieBreakingEditsPendingAndFolderFiltering() {
        // Burst of 3 photos sharing exact same dateModified second, plus non-DCIM screenshot
        val items = listOf(
            image(id = 10L, modifiedSec = 1_700_001_000L, relPath = "Pictures/Screenshots/"),
            image(id = 11L, modifiedSec = 1_700_001_000L, relPath = "DCIM/Camera/"),
            image(id = 12L, modifiedSec = 1_700_001_000L, relPath = "DCIM/Camera/"),
            image(id = 13L, modifiedSec = 1_700_001_000L, relPath = "DCIM/Camera/", isPending = true),
            image(id = 14L, modifiedSec = 1_700_001_001L, relPath = "DCIM/Camera/"),
        )

        val batch1 = CameraBackupBatchPlanner.selectBatch(items.asSequence(), StreamSyncCursor(), 200)
        // Screenshot #10 ignored; pending #13 deferred; #11, #12, #14 selected
        assertEquals(listOf(11L, 12L, 14L), batch1.items.map { it.id })

        // Watermark stops at #12 (before pending #13); #14 recorded as synced after watermark
        val cursor1 = CameraBackupBatchPlanner.advanceCursor(
            StreamSyncCursor(),
            batch1.slots,
            setOf(11L, 12L, 14L),
        )
        assertEquals(12L, cursor1.lastMediaId)
        assertEquals(mapOf(14L to 1_700_001_001L), cursor1.syncedAfterWatermark)

        // Next run: #13 finishes writing (isPending=false) AND #11 is edited (higher dateModified)
        val itemsRun2 = listOf(
            image(id = 12L, modifiedSec = 1_700_001_000L),
            image(id = 13L, modifiedSec = 1_700_001_000L, isPending = false),
            image(id = 14L, modifiedSec = 1_700_001_001L),
            image(id = 11L, modifiedSec = 1_700_002_000L),
        )
        val batch2 = CameraBackupBatchPlanner.selectBatch(itemsRun2.asSequence(), cursor1, 200)
        assertEquals(listOf(13L, 11L), batch2.items.map { it.id })
    }

    @Test
    fun chunkSlotsAndStateSerializationRoundTrip() {
        val slots = (1L..125L).map { ScanSlot.ToProcess(image(it, 1_700_000_000L + it)) }
        val chunks = CameraBackupBatchPlanner.chunkSlots(slots, chunkSize = 50)
        assertEquals(3, chunks.size)
        assertEquals(50, chunks[0].size)
        assertEquals(50, chunks[1].size)
        assertEquals(25, chunks[2].size)

        val state = CameraBackupState(
            images = StreamSyncCursor(1_700_000_200L, 200L, mapOf(205L to 1_700_000_205L)),
            videos = StreamSyncCursor(1_700_000_050L, 50L, emptyMap()),
        )
        val encoded = CameraBackupBatchPlanner.encodeState(state)
        val decoded = CameraBackupBatchPlanner.decodeState(encoded)
        assertEquals(state, decoded)
        assertEquals(CameraBackupState(), CameraBackupBatchPlanner.decodeState("{invalid json"))
    }
}
