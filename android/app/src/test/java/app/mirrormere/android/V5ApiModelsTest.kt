package app.mirrormere.android

import app.mirrormere.android.data.api.ApiClientFactory
import app.mirrormere.android.data.model.AssetDetail
import app.mirrormere.android.data.model.AssetIdsResponse
import app.mirrormere.android.data.model.AssetSummary
import app.mirrormere.android.data.model.BatchAssetPatchRequest
import app.mirrormere.android.data.model.BatchAssetPatchResponse
import app.mirrormere.android.data.model.FolderSearchResponse
import app.mirrormere.android.data.model.InboxOverviewResponse
import app.mirrormere.android.data.model.MobileCapabilities
import app.mirrormere.android.data.model.MoveAssetsRequest
import app.mirrormere.android.data.model.MoveAssetsResponse
import app.mirrormere.android.data.model.UntaggedGroupsResponse
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.encodeToString
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class V5ApiModelsTest {

    @Test
    fun parsesV5AssetSummaryAndAssetDetailMediaFields() {
        val summaryJson = """
            {
              "id": 501,
              "filename": "PXL_MOTION.JPG",
              "media_type": "photo",
              "rating": 4,
              "flag": "pick",
              "has_live_photo": false,
              "edit_proxy_rev": 7,
              "video_proxy_url": "/media/video-proxy/501",
              "has_motion_photo": true,
              "motion_video_url": "/media/motion-video/501",
              "micro_url": "/media/proxy/501/micro_320?v=7",
              "grid_url": "/media/proxy/501/grid_640?v=7"
            }
        """.trimIndent()
        val summary = ApiClientFactory.json.decodeFromString<AssetSummary>(summaryJson)
        assertEquals(7, summary.editProxyRev)
        assertEquals("/media/video-proxy/501", summary.videoProxyUrl)
        assertTrue(summary.hasMotionPhoto)
        assertEquals("/media/motion-video/501", summary.motionVideoUrl)

        val detailJson = """
            {
              "id": 502,
              "filename": "IMG_LIVE.HEIC",
              "media_type": "photo",
              "has_live_photo": true,
              "live_video_url": "/media/live-video/502",
              "has_motion_photo": false,
              "edit_proxy_rev": 2,
              "video_proxy_url": null,
              "loupe_url": "/media/proxy/502/loupe_2560?v=2",
              "original_url": "/media/original/502"
            }
        """.trimIndent()
        val detail = ApiClientFactory.json.decodeFromString<AssetDetail>(detailJson)
        assertTrue(detail.hasLivePhoto)
        assertEquals("/media/live-video/502", detail.liveVideoUrl)
        assertFalse(detail.hasMotionPhoto)
        assertEquals(2, detail.editProxyRev)
    }

    @Test
    fun parsesV5CapabilitiesFolderSearchMoveAndBatchPatchModels() {
        val caps = ApiClientFactory.json.decodeFromString<MobileCapabilities>(
            """{"app":"Mirrormere","version":"0.5.0","read_only":false,"upload_supported":true,"max_upload_bytes":524288000,"max_chunked_upload_bytes":17179869184,"chunk_size":8388608}""",
        )
        assertEquals(17179869184L, caps.maxChunkedUploadBytes)
        assertEquals(8388608, caps.chunkSize)

        val searchResp = ApiClientFactory.json.decodeFromString<FolderSearchResponse>(
            """
            {
              "query": "beach vacation",
              "total": 1,
              "used_semantic": true,
              "items": [
                {
                  "library_id": 1,
                  "library_name": "Main Photos",
                  "folder_path": "2025/Hawaii Coast",
                  "leaf_name": "Hawaii Coast",
                  "asset_count": 312,
                  "direct_count": 290,
                  "cover_asset_id": 88,
                  "cover_url": "/media/proxy/88/micro_320",
                  "score": 0.94,
                  "match_reason": "semantic"
                }
              ]
            }
            """.trimIndent(),
        )
        assertTrue(searchResp.usedSemantic)
        assertEquals(1, searchResp.items.size)
        assertEquals("2025/Hawaii Coast", searchResp.items[0].folderPath)
        assertEquals("semantic", searchResp.items[0].matchReason)

        val moveReqJson = ApiClientFactory.json.encodeToString(
            MoveAssetsRequest(
                assetIds = listOf(11L, 12L),
                targetLibraryId = 1,
                targetFolderPath = "2026/Summer",
                createFolder = true,
                moveCompanions = true,
            ),
        )
        assertTrue(moveReqJson.contains("\"asset_ids\":[11,12]"))
        assertTrue(moveReqJson.contains("\"target_folder_path\":\"2026/Summer\""))
        assertTrue(moveReqJson.contains("\"create_folder\":true"))
        assertTrue(moveReqJson.contains("\"move_companions\":true"))

        val moveResp = ApiClientFactory.json.decodeFromString<MoveAssetsResponse>(
            """{"moved_count":2,"skipped_count":0,"failed_count":0,"target_library_id":1,"target_folder_path":"2026/Summer","errors":[]}""",
        )
        assertEquals(2, moveResp.movedCount)

        val batchReqJson = ApiClientFactory.json.encodeToString(
            BatchAssetPatchRequest(assetIds = listOf(1L, 2L, 3L), rating = 5),
        )
        assertTrue(batchReqJson.contains("\"asset_ids\":[1,2,3]"))
        assertTrue(batchReqJson.contains("\"rating\":5"))
        assertFalse(batchReqJson.contains("\"flag\""))

        val batchResp = ApiClientFactory.json.decodeFromString<BatchAssetPatchResponse>(
            """{"updated_ids":[1,2,3],"updated_count":3,"rating":5}""",
        )
        assertEquals(3, batchResp.updatedCount)

        val idsResp = ApiClientFactory.json.decodeFromString<AssetIdsResponse>(
            """{"asset_ids":[10,20,30],"total_count":3,"truncated":false}""",
        )
        assertEquals(listOf(10L, 20L, 30L), idsResp.assetIds)
        assertFalse(idsResp.truncated)

        val inboxPaged = ApiClientFactory.json.decodeFromString<InboxOverviewResponse>(
            """{"total_items":350,"ignored_count":4,"groups":[],"has_more":true,"next_offset":120}""",
        )
        assertTrue(inboxPaged.hasMore)
        assertEquals(120, inboxPaged.nextOffset)

        val untaggedPaged = ApiClientFactory.json.decodeFromString<UntaggedGroupsResponse>(
            """{"total_untagged_assets":500,"ignored_count":1,"groups":[],"has_more":true,"next_offset":40}""",
        )
        assertTrue(untaggedPaged.hasMore)
        assertEquals(40, untaggedPaged.nextOffset)
    }

    @Test
    fun v5RetrofitEndpointsSendExactPathsAndPayloads() = runTest {
        val server = MockWebServer()
        server.start()
        try {
            val baseUrl = server.url("/").toString().trimEnd('/')
            val client = ApiClientFactory.buildOkHttpClient(
                serverUrlProvider = { baseUrl },
                bearerTokenProvider = { "mmt_v5_api_test_token" },
            )
            val api = ApiClientFactory.buildApi(baseUrl, client)

            server.enqueue(MockResponse().setBody("""{"query":"paris","items":[],"total":0,"used_semantic":true}"""))
            val folderRes = api.searchFolders(query = "paris", libraryId = 1, limit = 50)
            assertTrue(folderRes.usedSemantic)
            val searchReq = server.takeRequest()
            assertEquals("GET", searchReq.method)
            assertEquals("/api/folders/search?q=paris&library_id=1&limit=50", searchReq.path)

            server.enqueue(MockResponse().setBody("""{"moved_count":2,"skipped_count":0,"failed_count":0,"target_library_id":1,"target_folder_path":"2026/Paris"}"""))
            val moveRes = api.moveAssetsToFolder(
                MoveAssetsRequest(assetIds = listOf(10L, 11L), targetLibraryId = 1, targetFolderPath = "2026/Paris"),
            )
            assertEquals(2, moveRes.movedCount)
            val moveReq = server.takeRequest()
            assertEquals("POST", moveReq.method)
            assertEquals("/api/folders/move-assets", moveReq.path)

            server.enqueue(MockResponse().setBody("""{"updated_ids":[10,11],"updated_count":2,"rating":4}"""))
            val batchRes = api.batchPatchAssets(BatchAssetPatchRequest(assetIds = listOf(10L, 11L), rating = 4))
            assertEquals(2, batchRes.updatedCount)
            val batchReq = server.takeRequest()
            assertEquals("PATCH", batchReq.method)
            assertEquals("/api/assets/batch", batchReq.path)

            server.enqueue(MockResponse().setBody("""{"asset_ids":[10,11],"total_count":2,"truncated":false}"""))
            val idsRes = api.listAssetIds(limit = 500, year = 2026)
            assertEquals(2, idsRes.totalCount)
            val idsReq = server.takeRequest()
            assertEquals("GET", idsReq.method)
            assertEquals("/api/assets/ids?limit=500&year=2026&include_subfolders=true", idsReq.path)

            server.enqueue(MockResponse().setBody("""{"status":"aborted","session_id":"sid_abort_12345678"}"""))
            val abortRes = api.abortChunkedUpload("sid_abort_12345678")
            assertEquals("aborted", abortRes.status)
            val abortReq = server.takeRequest()
            assertEquals("DELETE", abortReq.method)
            assertEquals("/api/mobile/uploads/sid_abort_12345678", abortReq.path)
        } finally {
            server.shutdown()
        }
    }
}
