package app.mirrormere.android

import androidx.paging.ExperimentalPagingApi
import androidx.paging.LoadType
import androidx.paging.PagingConfig
import androidx.paging.PagingSource
import androidx.paging.PagingState
import androidx.paging.RemoteMediator
import app.mirrormere.android.data.api.ApiClientFactory
import app.mirrormere.android.data.local.AssetEntity
import app.mirrormere.android.data.local.RemoteKeyEntity
import app.mirrormere.android.data.local.toEntity
import app.mirrormere.android.data.local.toSummary
import app.mirrormere.android.data.model.AssetSummary
import app.mirrormere.android.data.model.InboxEventGroup
import app.mirrormere.android.data.model.InboxItem
import app.mirrormere.android.data.paging.CursorAssetPage
import app.mirrormere.android.data.paging.CursorAssetPagingSource
import app.mirrormere.android.data.paging.OffsetAssetPage
import app.mirrormere.android.data.paging.OffsetAssetPagingSource
import app.mirrormere.android.data.paging.TimelineCacheStore
import app.mirrormere.android.data.paging.TimelineQuerySpec
import app.mirrormere.android.data.paging.TimelineRemoteMediator
import app.mirrormere.android.ui.viewmodel.mergeInboxGroups
import kotlinx.coroutines.test.runTest
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class TimelineCacheAndPagingTest {

    private class FakeTimelineCacheStore : TimelineCacheStore {
        val itemsByQuery = mutableMapOf<String, MutableList<AssetEntity>>()
        val keysByQuery = mutableMapOf<String, RemoteKeyEntity>()

        override suspend fun getRemoteKey(queryKey: String): RemoteKeyEntity? = keysByQuery[queryKey]

        override suspend fun replacePage(
            queryKey: String,
            items: List<AssetEntity>,
            remoteKey: RemoteKeyEntity,
        ) {
            itemsByQuery[queryKey] = items.toMutableList()
            keysByQuery[queryKey] = remoteKey
        }

        override suspend fun appendPage(
            items: List<AssetEntity>,
            remoteKey: RemoteKeyEntity,
        ) {
            val list = itemsByQuery.getOrPut(remoteKey.queryKey) { mutableListOf() }
            val existingIds = list.mapTo(HashSet()) { it.assetId }
            list.addAll(items.filter { it.assetId !in existingIds })
            keysByQuery[remoteKey.queryKey] = remoteKey
        }
    }

    @Test
    fun assetEntityRoundTripPreservesAllV5Fields() {
        val original = AssetSummary(
            id = 4201L,
            libraryId = 2,
            relPath = "2026/Trips/PXL_20260704.JPG",
            filename = "PXL_20260704.JPG",
            mediaType = "photo",
            width = 4080,
            height = 3072,
            aspectRatio = 1.328f,
            capturedAt = "2026-07-04T20:15:00Z",
            rating = 5,
            flag = "pick",
            hasLivePhoto = false,
            hasRawPair = true,
            locationShort = "Pittsburgh, PA",
            sceneSummary = "Fireworks over river",
            microUrl = "/media/proxy/4201/micro_320?v=4",
            gridUrl = "/media/proxy/4201/grid_640?v=4",
            durationSec = null,
            burstCount = 3,
            editProxyRev = 4,
            videoProxyUrl = "/media/video-proxy/4201",
            hasMotionPhoto = true,
            motionVideoUrl = "/media/motion-video/4201",
        )

        val entity = original.toEntity(queryKey = "timeline:ALL:all", sortOrder = 17, cachedAtMs = 999_000L)
        assertEquals("timeline:ALL:all", entity.queryKey)
        assertEquals(17, entity.sortOrder)
        assertEquals(4, entity.editProxyRev)
        assertTrue(entity.hasMotionPhoto)
        assertEquals("/media/motion-video/4201", entity.motionVideoUrl)
        assertEquals("/media/video-proxy/4201", entity.videoProxyUrl)

        val roundTripped = entity.toSummary()
        assertEquals(original, roundTripped)
    }

    @Test
    fun proxyUrlCacheBustingAppendsRevOnlyWhenPositiveAndAvoidsDuplicates() {
        val base = "https://mirrormere.app"

        // Rev 0 -> untouched
        assertEquals(
            "https://mirrormere.app/media/proxy/10/grid_640",
            ApiClientFactory.resolveProxyUrl(base, "/media/proxy/10/grid_640", editProxyRev = 0),
        )
        // Rev > 0 on bare path -> appends ?rev=N
        assertEquals(
            "https://mirrormere.app/media/proxy/10/grid_640?rev=3",
            ApiClientFactory.resolveProxyUrl(base, "/media/proxy/10/grid_640", editProxyRev = 3),
        )
        // Rev > 0 on path already carrying ?v=3 -> appends &rev=3 preserving ?v=3
        assertEquals(
            "https://mirrormere.app/media/proxy/10/grid_640?v=3&rev=3",
            ApiClientFactory.resolveProxyUrl(base, "/media/proxy/10/grid_640?v=3", editProxyRev = 3),
        )
        // Already carrying ?rev=3 -> idempotent
        assertEquals(
            "https://mirrormere.app/media/proxy/10/grid_640?rev=3",
            ApiClientFactory.resolveProxyUrl(base, "/media/proxy/10/grid_640?rev=3", editProxyRev = 3),
        )
        // Null/blank -> null
        assertNull(ApiClientFactory.resolveProxyUrl(base, null, editProxyRev = 5))
        assertNull(ApiClientFactory.resolveProxyUrl(base, "  ", editProxyRev = 5))
    }

    @OptIn(ExperimentalPagingApi::class)
    @Test
    fun timelineRemoteMediatorRefreshesAppendsAndPreservesCacheWhenOffline() = runTest {
        val server = MockWebServer()
        server.start()
        try {
            val baseUrl = server.url("/").toString().trimEnd('/')
            val client = ApiClientFactory.buildOkHttpClient(
                serverUrlProvider = { baseUrl },
                bearerTokenProvider = { "mmt_paging_token" },
            )
            val api = ApiClientFactory.buildApi(baseUrl, client)
            val store = FakeTimelineCacheStore()
            val spec = TimelineQuerySpec(filterKey = "PICKS", flag = "pick", year = 2026)
            val mediator = TimelineRemoteMediator(spec, api, store, nowMs = { 123_456L })
            val pagingState = PagingState<Int, AssetEntity>(
                pages = emptyList(),
                anchorPosition = null,
                config = PagingConfig(pageSize = 60),
                leadingPlaceholderCount = 0,
            )

            // 1. REFRESH page 1
            server.enqueue(
                MockResponse().setBody(
                    """
                    {
                      "items": [
                        {"id": 1001, "filename": "A.JPG", "flag": "pick", "edit_proxy_rev": 2, "grid_url": "/media/proxy/1001/grid_640"},
                        {"id": 1002, "filename": "B.JPG", "flag": "pick", "has_motion_photo": true, "motion_video_url": "/media/motion-video/1002"}
                      ],
                      "next_cursor": "cursor_page_2",
                      "total_count": 250
                    }
                    """.trimIndent(),
                ),
            )
            val refreshRes = mediator.load(LoadType.REFRESH, pagingState)
            assertTrue(refreshRes is RemoteMediator.MediatorResult.Success)
            assertFalse((refreshRes as RemoteMediator.MediatorResult.Success).endOfPaginationReached)
            assertEquals(2, store.itemsByQuery[spec.queryKey]?.size)
            assertEquals("cursor_page_2", store.keysByQuery[spec.queryKey]?.nextCursor)
            assertEquals(250, store.keysByQuery[spec.queryKey]?.totalCount)

            val req1 = server.takeRequest()
            assertTrue(req1.path!!.contains("flag=pick"))
            assertTrue(req1.path!!.contains("year=2026"))

            // 2. APPEND page 2 (final page)
            server.enqueue(
                MockResponse().setBody(
                    """
                    {
                      "items": [
                        {"id": 1003, "filename": "C.JPG", "flag": "pick"}
                      ],
                      "next_cursor": null,
                      "total_count": 250
                    }
                    """.trimIndent(),
                ),
            )
            val appendRes = mediator.load(LoadType.APPEND, pagingState)
            assertTrue(appendRes is RemoteMediator.MediatorResult.Success)
            assertTrue((appendRes as RemoteMediator.MediatorResult.Success).endOfPaginationReached)
            val cached = store.itemsByQuery[spec.queryKey]!!
            assertEquals(listOf(1001L, 1002L, 1003L), cached.map { it.assetId })
            assertEquals(listOf(0, 1, 2), cached.map { it.sortOrder })

            val req2 = server.takeRequest()
            assertTrue(req2.path!!.contains("cursor=cursor_page_2"))

            // 3. Offline error during subsequent REFRESH preserves cached rows!
            server.enqueue(MockResponse().setResponseCode(503).setBody("""{"detail":"Offline"}"""))
            val offlineRes = mediator.load(LoadType.REFRESH, pagingState)
            assertTrue(offlineRes is RemoteMediator.MediatorResult.Error)
            assertEquals(
                "Offline refresh error must keep cached rows intact",
                listOf(1001L, 1002L, 1003L),
                store.itemsByQuery[spec.queryKey]?.map { it.assetId },
            )
        } finally {
            server.shutdown()
        }
    }

    @Test
    fun cursorAndOffsetPagingSourcesPaginateBeyond120ItemsWithoutTruncation() = runTest {
        var firstMetaTotal = -1
        var firstMetaMs: Double? = null
        val cursorSource = CursorAssetPagingSource(
            fetchPage = { cursor, _ ->
                when (cursor) {
                    null -> CursorAssetPage(
                        items = (1L..120L).map { AssetSummary(id = it, filename = "P$it.JPG") },
                        nextCursor = "c2",
                        totalCount = 260,
                        queryMs = 14.5,
                    )
                    "c2" -> CursorAssetPage(
                        items = (121L..240L).map { AssetSummary(id = it, filename = "P$it.JPG") },
                        nextCursor = "c3",
                        totalCount = 260,
                    )
                    else -> CursorAssetPage(
                        items = (241L..260L).map { AssetSummary(id = it, filename = "P$it.JPG") },
                        nextCursor = null,
                        totalCount = 260,
                    )
                }
            },
            onFirstPageMeta = { total, ms ->
                firstMetaTotal = total
                firstMetaMs = ms
            },
        )

        val collectedCursorIds = mutableListOf<Long>()
        var nextKey: String? = null
        var first = true
        while (first || nextKey != null) {
            first = false
            val res = cursorSource.load(
                PagingSource.LoadParams.Refresh(key = nextKey, loadSize = 120, placeholdersEnabled = false),
            ) as PagingSource.LoadResult.Page
            collectedCursorIds.addAll(res.data.map { it.id })
            nextKey = res.nextKey
        }
        assertEquals(260, collectedCursorIds.size)
        assertEquals(260, firstMetaTotal)
        assertEquals(14.5, firstMetaMs!!, 0.01)

        // Offset paging source for Folders (> 120 items)
        val offsetSource = OffsetAssetPagingSource(
            fetchPage = { offset, limit ->
                val total = 250
                val end = minOf(offset + limit, total)
                val items = ((offset + 1)..end).map { AssetSummary(id = it.toLong(), filename = "F$it.JPG") }
                OffsetAssetPage(
                    items = items,
                    total = total,
                    hasMore = end < total,
                    nextOffset = if (end < total) end else null,
                )
            },
        )
        val collectedOffsetIds = mutableListOf<Long>()
        var nextOffset: Int? = 0
        while (nextOffset != null) {
            val res = offsetSource.load(
                PagingSource.LoadParams.Append(key = nextOffset, loadSize = 120, placeholdersEnabled = false),
            ) as PagingSource.LoadResult.Page
            collectedOffsetIds.addAll(res.data.map { it.id })
            nextOffset = res.nextKey
        }
        assertEquals(250, collectedOffsetIds.size)
        assertEquals(250L, collectedOffsetIds.last())
    }

    @Test
    fun mergeInboxGroupsCoalescesSplitGroupsWithoutDuplicates() {
        val page1 = listOf(
            InboxEventGroup(
                groupId = "2026-12-25",
                title = "Dec 25",
                itemCount = 3,
                items = listOf(
                    InboxItem(asset = AssetSummary(id = 1L)),
                    InboxItem(asset = AssetSummary(id = 2L)),
                ),
            ),
        )
        val page2 = listOf(
            InboxEventGroup(
                groupId = "2026-12-25",
                title = "Dec 25",
                itemCount = 3,
                items = listOf(
                    InboxItem(asset = AssetSummary(id = 2L)), // overlap duplicate
                    InboxItem(asset = AssetSummary(id = 3L)),
                ),
            ),
            InboxEventGroup(
                groupId = "2026-12-24",
                title = "Dec 24",
                itemCount = 1,
                items = listOf(InboxItem(asset = AssetSummary(id = 4L))),
            ),
        )

        val merged = mergeInboxGroups(page1, page2)
        assertEquals(2, merged.size)
        assertEquals(listOf(1L, 2L, 3L), merged[0].items.map { it.asset.id })
        assertEquals(listOf(4L), merged[1].items.map { it.asset.id })
    }
}
