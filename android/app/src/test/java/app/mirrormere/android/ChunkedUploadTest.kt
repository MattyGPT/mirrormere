package app.mirrormere.android

import app.mirrormere.android.data.api.ApiClientFactory
import app.mirrormere.android.data.local.PersistedUploadSession
import app.mirrormere.android.data.local.UploadSessionStore
import app.mirrormere.android.sync.FileUploadByteSource
import app.mirrormere.android.sync.MediaUploadHelper
import kotlinx.coroutines.test.runTest
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import retrofit2.HttpException
import java.io.ByteArrayOutputStream
import java.io.File
import java.nio.file.Files
import java.util.concurrent.ConcurrentHashMap

class ChunkedUploadTest {

    private class InMemoryUploadSessionStore : UploadSessionStore {
        private val map = ConcurrentHashMap<String, PersistedUploadSession>()
        override suspend fun getSession(sessionKey: String): PersistedUploadSession? = map[sessionKey]
        override suspend fun saveSession(session: PersistedUploadSession) {
            map[session.sessionKey] = session
        }
        override suspend fun deleteSession(sessionKey: String) {
            map.remove(sessionKey)
        }
        fun size(): Int = map.size
    }

    private fun createTempPayload(sizeBytes: Int, seed: Int = 7): Pair<File, ByteArray> {
        val file = Files.createTempFile("mm_chunk_test_", ".mp4").toFile()
        val data = ByteArray(sizeBytes) { i -> ((i * 31 + seed) and 0xFF).toByte() }
        file.writeBytes(data)
        return file to data
    }

    @Test
    fun smallFileUsesSinglePostFastPath() = runTest {
        val (file, payload) = createTempPayload(sizeBytes = 2048)
        val server = MockWebServer()
        server.start()
        try {
            val baseUrl = server.url("/").toString().trimEnd('/')
            val client = ApiClientFactory.buildOkHttpClient(
                serverUrlProvider = { baseUrl },
                bearerTokenProvider = { "mmt_upload_test_token" },
            )
            val api = ApiClientFactory.buildApi(baseUrl, client)
            val sha = MediaUploadHelper.computeSha256(file)
            val store = InMemoryUploadSessionStore()

            server.enqueue(
                MockResponse().setBody(
                    """{"status":"uploaded","filename":"IMG_1.JPG","rel_path":"IMG_1.JPG","byte_size":2048,"sha256":"$sha"}""",
                ),
            )

            val progressEvents = mutableListOf<Pair<Long, Long>>()
            val resp = MediaUploadHelper.uploadSource(
                source = FileUploadByteSource(file, "image/jpeg"),
                api = api,
                filename = "IMG_1.JPG",
                sha256 = sha,
                capturedAtIso = "2026-12-25T10:00:00Z",
                sessionStore = store,
                chunkedThresholdBytes = MediaUploadHelper.CHUNKED_UPLOAD_THRESHOLD_BYTES,
                onProgress = { sent, total -> progressEvents.add(sent to total) },
            )

            assertEquals("uploaded", resp.status)
            assertEquals(1, server.requestCount)
            val req = server.takeRequest()
            assertEquals("POST", req.method)
            assertEquals("/api/mobile/upload", req.path)
            assertEquals("IMG_1.JPG", req.getHeader("X-Mirrormere-Filename"))
            assertEquals(sha, req.getHeader("X-Mirrormere-Sha256"))
            assertArrayEquals(payload, req.body.readByteArray())
            assertEquals(0, store.size())
            assertEquals(listOf(2048L to 2048L), progressEvents)
        } finally {
            server.shutdown()
            file.delete()
        }
    }

    @Test
    fun largeFileUploadsInChunksAndResumesFromServerOffsetAfterFailure() = runTest {
        // 3 chunks of 1024 bytes + 1 final chunk of 500 bytes = 3572 bytes total
        val totalSize = 3572
        val chunkSize = 1024
        val threshold = 2000L
        val (file, originalBytes) = createTempPayload(sizeBytes = totalSize, seed = 42)
        val server = MockWebServer()
        server.start()
        try {
            val baseUrl = server.url("/").toString().trimEnd('/')
            val client = ApiClientFactory.buildOkHttpClient(
                serverUrlProvider = { baseUrl },
                bearerTokenProvider = { "mmt_chunk_resume_token" },
            )
            val api = ApiClientFactory.buildApi(baseUrl, client)
            val sha = MediaUploadHelper.computeSha256(file)
            val store = InMemoryUploadSessionStore()
            val sessionId = "sess_4k_video_abcdef123456"

            // --- Attempt 1: init succeeds, chunk 0 (0..1024) succeeds, chunk 1 fails with 503 ---
            server.enqueue(
                MockResponse().setBody(
                    """{"status":"initialized","session_id":"$sessionId","library_id":1,"filename":"VID_4K.MP4","total_bytes":$totalSize,"received_bytes":0,"chunk_size":$chunkSize}""",
                ),
            )
            server.enqueue(
                MockResponse().setBody(
                    """{"status":"uploading","session_id":"$sessionId","filename":"VID_4K.MP4","received_bytes":1024,"total_bytes":$totalSize,"remaining_bytes":2548,"complete":false}""",
                ),
            )
            server.enqueue(
                MockResponse().setResponseCode(503).setBody("""{"detail":"Temporary network drop"}"""),
            )

            var caught: Throwable? = null
            try {
                MediaUploadHelper.uploadSource(
                    source = FileUploadByteSource(file, "video/mp4"),
                    api = api,
                    filename = "VID_4K.MP4",
                    sha256 = sha,
                    capturedAtIso = "2026-12-26T18:30:00Z",
                    sessionStore = store,
                    chunkSizeBytes = chunkSize,
                    chunkedThresholdBytes = threshold,
                )
            } catch (e: HttpException) {
                caught = e
            }
            assertNotNull("Expected 503 exception on interrupted attempt 1", caught)

            // Verify session was persisted at offset 1024 for resume!
            val key = MediaUploadHelper.sessionKeyFor(sha, totalSize.toLong(), "VID_4K.MP4")
            val persisted = store.getSession(key)
            assertNotNull(persisted)
            assertEquals(sessionId, persisted!!.sessionId)
            assertEquals(1024L, persisted.receivedBytes)

            val assembled = ByteArrayOutputStream()
            val initReq = server.takeRequest()
            assertEquals("POST", initReq.method)
            assertEquals("/api/mobile/uploads/init", initReq.path)

            val patch0 = server.takeRequest()
            assertEquals("PATCH", patch0.method)
            assertEquals("/api/mobile/uploads/$sessionId?offset=0", patch0.path)
            assertEquals("0", patch0.getHeader("X-Upload-Offset"))
            assembled.write(patch0.body.readByteArray())

            val failedPatch1 = server.takeRequest()
            assertEquals("PATCH", failedPatch1.method)
            assertEquals("/api/mobile/uploads/$sessionId?offset=1024", failedPatch1.path)

            // --- Attempt 2 (Resume): GET status -> server reports received_bytes=1024 -> PATCH 1024, 2048, 3072 -> complete ---
            server.enqueue(
                MockResponse().setBody(
                    """{"status":"uploading","session_id":"$sessionId","filename":"VID_4K.MP4","received_bytes":1024,"total_bytes":$totalSize,"remaining_bytes":2548,"complete":false}""",
                ),
            )
            server.enqueue(
                MockResponse().setBody(
                    """{"status":"uploading","session_id":"$sessionId","filename":"VID_4K.MP4","received_bytes":2048,"total_bytes":$totalSize,"remaining_bytes":1524,"complete":false}""",
                ),
            )
            server.enqueue(
                MockResponse().setBody(
                    """{"status":"uploading","session_id":"$sessionId","filename":"VID_4K.MP4","received_bytes":3072,"total_bytes":$totalSize,"remaining_bytes":500,"complete":false}""",
                ),
            )
            server.enqueue(
                MockResponse().setBody(
                    """{"status":"uploading","session_id":"$sessionId","filename":"VID_4K.MP4","received_bytes":$totalSize,"total_bytes":$totalSize,"remaining_bytes":0,"complete":true}""",
                ),
            )
            server.enqueue(
                MockResponse().setBody(
                    """{"status":"uploaded","session_id":"$sessionId","library_id":1,"filename":"VID_4K.MP4","rel_path":"VID_4K.MP4","byte_size":$totalSize,"sha256":"$sha"}""",
                ),
            )

            val progressOffsets = mutableListOf<Long>()
            val completed = MediaUploadHelper.uploadSource(
                source = FileUploadByteSource(file, "video/mp4"),
                api = api,
                filename = "VID_4K.MP4",
                sha256 = sha,
                capturedAtIso = "2026-12-26T18:30:00Z",
                sessionStore = store,
                chunkSizeBytes = chunkSize,
                chunkedThresholdBytes = threshold,
                onProgress = { sent, _ -> progressOffsets.add(sent) },
            )

            assertEquals("uploaded", completed.status)
            assertEquals(totalSize.toLong(), completed.byteSize)
            assertEquals(sha, completed.sha256)
            assertNull("Persisted session should be removed after completion", store.getSession(key))

            val statusReq = server.takeRequest()
            assertEquals("GET", statusReq.method)
            assertEquals("/api/mobile/uploads/$sessionId", statusReq.path)

            val patch1 = server.takeRequest()
            assertEquals("/api/mobile/uploads/$sessionId?offset=1024", patch1.path)
            assembled.write(patch1.body.readByteArray())

            val patch2 = server.takeRequest()
            assertEquals("/api/mobile/uploads/$sessionId?offset=2048", patch2.path)
            assembled.write(patch2.body.readByteArray())

            val patch3 = server.takeRequest()
            assertEquals("/api/mobile/uploads/$sessionId?offset=3072", patch3.path)
            assembled.write(patch3.body.readByteArray())

            val completeReq = server.takeRequest()
            assertEquals("POST", completeReq.method)
            assertEquals("/api/mobile/uploads/$sessionId/complete", completeReq.path)
            assertTrue(completeReq.body.readUtf8().contains(sha))

            // Verify byte-for-byte identity across interrupted + resumed chunks!
            assertArrayEquals(originalBytes, assembled.toByteArray())
            assertEquals(listOf(1024L, 2048L, 3072L, 3572L, 3572L), progressOffsets)
        } finally {
            server.shutdown()
            file.delete()
        }
    }

    @Test
    fun chunkedUploadHandles409OffsetConflictAnd404ExpiredSessionAndDuplicateInit() = runTest {
        val totalSize = 2500
        val chunkSize = 1024
        val threshold = 1000L
        val (file, _) = createTempPayload(sizeBytes = totalSize, seed = 99)
        val server = MockWebServer()
        server.start()
        try {
            val baseUrl = server.url("/").toString().trimEnd('/')
            val client = ApiClientFactory.buildOkHttpClient(
                serverUrlProvider = { baseUrl },
                bearerTokenProvider = { "mmt_conflict_test_token" },
            )
            val api = ApiClientFactory.buildApi(baseUrl, client)
            val sha = MediaUploadHelper.computeSha256(file)
            val store = InMemoryUploadSessionStore()
            val key = MediaUploadHelper.sessionKeyFor(sha, totalSize.toLong(), "CLIP.MP4")

            // Seed a stale expired session -> server returns 404 -> falls back to init -> duplicate short-circuit!
            store.saveSession(
                PersistedUploadSession(
                    sessionKey = key,
                    sessionId = "expired_session_12345678",
                    filename = "CLIP.MP4",
                    sha256 = sha,
                    totalBytes = totalSize.toLong(),
                    chunkSize = chunkSize,
                    receivedBytes = 1024L,
                ),
            )
            server.enqueue(MockResponse().setResponseCode(404).setBody("""{"detail":"Session not found"}"""))
            server.enqueue(
                MockResponse().setBody(
                    """{"status":"duplicate","asset_id":777,"rel_path":"2026/CLIP.MP4","sha256":"$sha"}""",
                ),
            )

            val dupResp = MediaUploadHelper.uploadSource(
                source = FileUploadByteSource(file, "video/mp4"),
                api = api,
                filename = "CLIP.MP4",
                sha256 = sha,
                sessionStore = store,
                chunkSizeBytes = chunkSize,
                chunkedThresholdBytes = threshold,
            )
            assertEquals("duplicate", dupResp.status)
            assertEquals(777L, dupResp.assetId)
            assertNull(store.getSession(key))
            assertEquals(2, server.requestCount)
            server.takeRequest() // GET 404
            server.takeRequest() // POST init duplicate

            // Now verify 409 offset resync: init -> PATCH(0) returns 409 -> GET reports 1024 -> PATCH(1024) -> PATCH(2048) -> complete
            val sid = "sess_conflict_resync_1234"
            server.enqueue(
                MockResponse().setBody(
                    """{"status":"initialized","session_id":"$sid","total_bytes":$totalSize,"received_bytes":0,"chunk_size":$chunkSize}""",
                ),
            )
            server.enqueue(
                MockResponse().setResponseCode(409)
                    .setHeader("X-Upload-Offset", "1024")
                    .setBody("""{"detail":"Offset mismatch"}"""),
            )
            server.enqueue(
                MockResponse().setBody(
                    """{"status":"uploading","session_id":"$sid","received_bytes":1024,"total_bytes":$totalSize,"remaining_bytes":1476,"complete":false}""",
                ),
            )
            server.enqueue(
                MockResponse().setBody(
                    """{"status":"uploading","session_id":"$sid","received_bytes":2048,"total_bytes":$totalSize,"remaining_bytes":452,"complete":false}""",
                ),
            )
            server.enqueue(
                MockResponse().setBody(
                    """{"status":"uploading","session_id":"$sid","received_bytes":$totalSize,"total_bytes":$totalSize,"remaining_bytes":0,"complete":true}""",
                ),
            )
            server.enqueue(
                MockResponse().setBody(
                    """{"status":"uploaded","session_id":"$sid","filename":"CLIP.MP4","byte_size":$totalSize,"sha256":"$sha"}""",
                ),
            )

            val resynced = MediaUploadHelper.uploadSource(
                source = FileUploadByteSource(file, "video/mp4"),
                api = api,
                filename = "CLIP.MP4",
                sha256 = sha,
                sessionStore = store,
                chunkSizeBytes = chunkSize,
                chunkedThresholdBytes = threshold,
            )
            assertEquals("uploaded", resynced.status)
            assertNull(store.getSession(key))
        } finally {
            server.shutdown()
            file.delete()
        }
    }
}
