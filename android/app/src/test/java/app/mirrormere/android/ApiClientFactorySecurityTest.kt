package app.mirrormere.android

import app.mirrormere.android.data.api.ApiClientFactory
import app.mirrormere.android.data.model.CheckHashesRequest
import app.mirrormere.android.data.model.DeleteAssetRequest
import kotlinx.coroutines.test.runTest
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.Request
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import retrofit2.HttpException

class ApiClientFactorySecurityTest {

    @Test
    fun attachesBearerAndJsonAcceptOnlyOnSameOriginApiRequests() {
        val server = MockWebServer()
        server.start()
        try {
            server.enqueue(MockResponse().setBody("""{"items":[],"total_count":0}"""))
            val baseUrl = server.url("/").toString().trimEnd('/')
            val client = ApiClientFactory.buildOkHttpClient(
                serverUrlProvider = { baseUrl },
                bearerTokenProvider = { "mmt_super_secret_token_123456" },
            )

            client.newCall(Request.Builder().url("$baseUrl/api/assets").build()).execute().use { resp ->
                assertTrue(resp.isSuccessful)
            }

            val recorded = server.takeRequest()
            assertEquals("Bearer mmt_super_secret_token_123456", recorded.getHeader("Authorization"))
            assertEquals("application/json", recorded.getHeader("Accept"))
        } finally {
            server.shutdown()
        }
    }

    @Test
    fun attachesBearerButOmitsJsonAcceptOnMediaRequests() {
        val server = MockWebServer()
        server.start()
        try {
            server.enqueue(MockResponse().setHeader("Content-Type", "image/webp").setBody("WEBP"))
            server.enqueue(MockResponse().setHeader("Content-Type", "video/mp4").setBody("MP4"))
            val baseUrl = server.url("/").toString().trimEnd('/')
            val client = ApiClientFactory.buildOkHttpClient(
                serverUrlProvider = { baseUrl },
                bearerTokenProvider = { "mmt_media_token_123456" },
            )

            client.newCall(Request.Builder().url("$baseUrl/media/proxy/42/loupe_2560").build()).execute().use { resp ->
                assertTrue(resp.isSuccessful)
            }
            val proxyReq = server.takeRequest()
            assertEquals("Bearer mmt_media_token_123456", proxyReq.getHeader("Authorization"))
            assertNull(proxyReq.getHeader("Accept"))

            client.newCall(Request.Builder().url("$baseUrl/media/original/42").build()).execute().use { resp ->
                assertTrue(resp.isSuccessful)
            }
            val origReq = server.takeRequest()
            assertEquals("Bearer mmt_media_token_123456", origReq.getHeader("Authorization"))
            assertNull(origReq.getHeader("Accept"))
        } finally {
            server.shutdown()
        }
    }

    @Test
    fun neverSendsBearerTokenToDifferentOriginDirectlyOrViaRedirect() {
        val primary = MockWebServer()
        val thirdParty = MockWebServer()
        primary.start()
        thirdParty.start()
        try {
            val primaryBase = primary.url("/").toString().trimEnd('/')
            val thirdPartyBase = thirdParty.url("/").toString().trimEnd('/')

            // 1. Direct request to third-party origin (e.g., tile server or external URL)
            thirdParty.enqueue(MockResponse().setBody("tile-bytes"))
            val client = ApiClientFactory.buildOkHttpClient(
                serverUrlProvider = { primaryBase },
                bearerTokenProvider = { "mmt_never_leak_me_999999" },
            )

            client.newCall(Request.Builder().url("$thirdPartyBase/tiles/1/2/3.png").build()).execute().use { resp ->
                assertTrue(resp.isSuccessful)
            }
            val directThirdPartyReq = thirdParty.takeRequest()
            assertNull(directThirdPartyReq.getHeader("Authorization"))

            // 2. Cross-origin 302 redirect from primary server -> third-party server
            primary.enqueue(
                MockResponse()
                    .setResponseCode(302)
                    .setHeader("Location", "$thirdPartyBase/exfil"),
            )
            thirdParty.enqueue(MockResponse().setBody("redirected"))

            client.newCall(Request.Builder().url("$primaryBase/api/redirect-test").build()).execute().use { resp ->
                assertTrue(resp.isSuccessful)
            }

            val firstHop = primary.takeRequest()
            assertEquals("Bearer mmt_never_leak_me_999999", firstHop.getHeader("Authorization"))

            val redirectedHop = thirdParty.takeRequest()
            assertNull(
                "Bearer token must NEVER leak on cross-origin redirect",
                redirectedHop.getHeader("Authorization"),
            )
        } finally {
            primary.shutdown()
            thirdParty.shutdown()
        }
    }

    @Test
    fun originMatcherRejectsSchemeDowngradeHostAndPortMismatches() {
        val server = "https://mirrormere.app"
        assertTrue(ApiClientFactory.isSameServerOrigin("https://mirrormere.app/api/assets".toHttpUrl(), server))
        assertTrue(ApiClientFactory.isSameServerOrigin("https://MIRRORMERE.APP/media/proxy/1/grid_640".toHttpUrl(), server))
        assertFalse(ApiClientFactory.isSameServerOrigin("http://mirrormere.app/api/assets".toHttpUrl(), server))
        assertFalse(ApiClientFactory.isSameServerOrigin("https://evil.mirrormere.app/api/assets".toHttpUrl(), server))
        assertFalse(ApiClientFactory.isSameServerOrigin("https://mirrormere.app:8443/api/assets".toHttpUrl(), server))
        assertFalse(ApiClientFactory.isSameServerOrigin("https://tile.openstreetmap.org/0/0/0.png".toHttpUrl(), server))
        assertFalse(ApiClientFactory.isSameServerOrigin("https://mirrormere.app/api/assets".toHttpUrl(), ""))
    }

    @Test
    fun deleteAssetEndpointSendsConfirmAndModeAndSurfacesErrors() = runTest {
        val server = MockWebServer()
        server.start()
        try {
            val baseUrl = server.url("/").toString().trimEnd('/')
            val client = ApiClientFactory.buildOkHttpClient(
                serverUrlProvider = { baseUrl },
                bearerTokenProvider = { "mmt_delete_test_token_12345" },
            )
            val api = ApiClientFactory.buildApi(baseUrl, client)

            server.enqueue(MockResponse().setResponseCode(200).setBody("""{"asset_id":42,"mode":"trash"}"""))
            api.deleteAsset(42L, DeleteAssetRequest(confirm = true, mode = "trash"))

            val deleteReq = server.takeRequest()
            assertEquals("POST", deleteReq.method)
            assertEquals("/api/assets/42/delete", deleteReq.path)
            val body = deleteReq.body.readUtf8()
            assertTrue("Expected confirm=true in body: $body", body.contains("\"confirm\":true"))
            assertTrue("Expected mode=trash in body: $body", body.contains("\"mode\":\"trash\""))
            assertFalse("Must not send legacy permanent field: $body", body.contains("\"permanent\""))

            // Verify HTTP 400 surfaces friendly backend detail instead of being swallowed
            server.enqueue(
                MockResponse()
                    .setResponseCode(400)
                    .setBody("""{"detail":"Explicit confirm=true is required to delete an asset from disk"}"""),
            )
            var thrown: Throwable? = null
            try {
                api.deleteAsset(99L, DeleteAssetRequest(confirm = false, mode = "trash"))
            } catch (e: HttpException) {
                thrown = e
            }
            assertTrue(thrown is HttpException)
            assertEquals(
                "Explicit confirm=true is required to delete an asset from disk",
                ApiClientFactory.friendlyError(thrown!!),
            )
        } finally {
            server.shutdown()
        }
    }

    @Test
    fun revokeTokenAndCheckHashesEndpointsWorkOverRetrofit() = runTest {
        val server = MockWebServer()
        server.start()
        try {
            val baseUrl = server.url("/").toString().trimEnd('/')
            val client = ApiClientFactory.buildOkHttpClient(
                serverUrlProvider = { baseUrl },
                bearerTokenProvider = { "mmt_signout_token_12345678" },
            )
            val api = ApiClientFactory.buildApi(baseUrl, client)

            server.enqueue(
                MockResponse().setBody("""{"existing":["aaaa"],"missing":["bbbb"]}"""),
            )
            val check = api.checkHashes(CheckHashesRequest(listOf("aaaa", "bbbb")))
            assertEquals(listOf("aaaa"), check.existing)
            assertEquals(listOf("bbbb"), check.missing)
            val checkReq = server.takeRequest()
            assertEquals("/api/mobile/check-hashes", checkReq.path)

            server.enqueue(MockResponse().setResponseCode(200).setBody("""{"revoked":true}"""))
            api.revokeDeviceToken(17)
            val revokeReq = server.takeRequest()
            assertEquals("DELETE", revokeReq.method)
            assertEquals("/api/auth/tokens/17", revokeReq.path)
            assertEquals("Bearer mmt_signout_token_12345678", revokeReq.getHeader("Authorization"))
        } finally {
            server.shutdown()
        }
    }
}
