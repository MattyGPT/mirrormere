package app.mirrormere.android

import app.mirrormere.android.data.api.ApiClientFactory
import app.mirrormere.android.data.model.AskResponse
import app.mirrormere.android.data.model.AssetListResponse
import app.mirrormere.android.data.model.MapClustersResponse
import app.mirrormere.android.data.model.MobileCapabilities
import app.mirrormere.android.data.model.SuggestFoldersResponse
import app.mirrormere.android.data.model.TimelineBucketsResponse
import app.mirrormere.android.data.model.UntaggedGroupsResponse
import app.mirrormere.android.ui.components.latToTileY
import app.mirrormere.android.ui.components.lonToTileX
import app.mirrormere.android.ui.components.tileXToLon
import app.mirrormere.android.ui.components.tileYToLat
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ApiModelsTest {
    @Test
    fun parsesAssetListWithStarRatings() {
        val raw = """
            {
              "items": [
                {"id": 101, "filename": "DSC0101.JPG", "rating": 5, "flag": "pick", "grid_url": "/media/proxy/101/grid_640"},
                {"id": 102, "filename": "DSC0102.JPG", "rating": 0, "flag": "none", "grid_url": "/media/proxy/102/grid_640"}
              ],
              "next_cursor": "abc123",
              "total_count": 131554
            }
        """.trimIndent()
        val parsed = ApiClientFactory.json.decodeFromString<AssetListResponse>(raw)
        assertEquals(2, parsed.items.size)
        assertEquals(5, parsed.items[0].rating)
        assertEquals(0, parsed.items[1].rating)
        assertEquals(131554, parsed.totalCount)
    }

    @Test
    fun parsesMobileCapabilitiesAndStandbyFlag() {
        val raw = """{"app":"Mirrormere","version":"0.1.0","read_only":false,"upload_supported":true}"""
        val caps = ApiClientFactory.json.decodeFromString<MobileCapabilities>(raw)
        assertFalse(caps.readOnly)
        assertTrue(caps.uploadSupported)
    }

    @Test
    fun parsesUntaggedGpsGroupsResponse() {
        val raw = """
            {
              "total_untagged_assets": 45000,
              "ignored_count": 12,
              "groups": [
                {
                  "group_key": "2026-12-20|1|Concert|ILCE-7CR",
                  "capture_day": "2026-12-20",
                  "folder_name": "Concert",
                  "camera_model": "ILCE-7CR",
                  "photo_count": 8,
                  "asset_ids": [1, 2, 3],
                  "previews": []
                }
              ]
            }
        """.trimIndent()
        val parsed = ApiClientFactory.json.decodeFromString<UntaggedGroupsResponse>(raw)
        assertEquals(45000, parsed.totalUntaggedAssets)
        assertEquals(12, parsed.ignoredCount)
        assertEquals(listOf(1L, 2L, 3L), parsed.groups[0].assetIds)
    }

    @Test
    fun parsesMapClustersAskAndSmartFilingResponses() {
        val clusters = ApiClientFactory.json.decodeFromString<MapClustersResponse>(
            """{"clusters":[{"id":"c1","lat":40.44,"lon":-79.99,"count":42,"is_cluster":true,"bbox":[-80.1,40.3,-79.8,40.5],"place_label":"Pittsburgh"}],"total_in_viewport":42,"total_geotagged":80000}"""
        )
        assertEquals(80000, clusters.totalGeotagged)
        assertEquals(42, clusters.clusters[0].count)

        val buckets = ApiClientFactory.json.decodeFromString<TimelineBucketsResponse>(
            """{"buckets":[{"year":2026,"month":12,"count":512}]}"""
        )
        assertEquals(2026, buckets.buckets[0].year)

        val ask = ApiClientFactory.json.decodeFromString<AskResponse>(
            """{"answer":"Found 2 sunset photos.","provider_used":"cloud","cited_assets":[]}"""
        )
        assertTrue(ask.answer.contains("sunset"))

        val filing = ApiClientFactory.json.decodeFromString<SuggestFoldersResponse>(
            """{"target_library_id":1,"suggestions":[{"asset_id":5,"suggested_folder":"2026/Christmas","confidence":0.92,"reason":"Date + family match"}]}"""
        )
        assertEquals("2026/Christmas", filing.suggestions[0].suggestedFolder)
    }

    @Test
    fun webMercatorTileProjectionRoundTripsAccurately() {
        val lat = 40.4406
        val lon = -79.9959
        val z = 12.0
        val tx = lonToTileX(lon, z)
        val ty = latToTileY(lat, z)
        assertEquals(lon, tileXToLon(tx, z), 1e-6)
        assertEquals(lat, tileYToLat(ty, z), 1e-6)
    }
}
