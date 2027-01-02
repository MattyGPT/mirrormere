package app.mirrormere.android

import app.mirrormere.android.data.api.ApiClientFactory
import app.mirrormere.android.data.model.AskResponse
import app.mirrormere.android.data.model.AssetListResponse
import app.mirrormere.android.data.model.AssetPatchRequest
import app.mirrormere.android.data.model.CloudApproveRequest
import app.mirrormere.android.data.model.DeleteAssetRequest
import app.mirrormere.android.data.model.DeviceTokenListResponse
import app.mirrormere.android.data.model.GeoSearchResponse
import app.mirrormere.android.data.model.InboxIgnoreRequest
import app.mirrormere.android.data.model.InboxOverviewResponse
import app.mirrormere.android.data.model.MapClustersResponse
import app.mirrormere.android.data.model.MobileCapabilities
import app.mirrormere.android.data.model.SavedPlacesListResponse
import app.mirrormere.android.data.model.SuggestFoldersResponse
import app.mirrormere.android.data.model.TimelineBucketsResponse
import app.mirrormere.android.data.model.TrashAssetsRequest
import app.mirrormere.android.data.model.UntaggedGroupsResponse
import kotlinx.serialization.encodeToString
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
            """{"target_library_id":1,"existing_folders":["2026/Christmas","2026/Winter"],"suggestions":[{"asset_id":5,"suggested_folder":"2026/Christmas","confidence":0.92,"reason":"Date + family match","alternatives":[{"folder":"2026/Winter","confidence":0.6,"reason":"Same month"}]}]}"""
        )
        assertEquals("2026/Christmas", filing.suggestions[0].suggestedFolder)
        assertEquals(2, filing.existingFolders.size)
        assertEquals("2026/Winter", filing.suggestions[0].alternatives[0].folder)

        val inbox = ApiClientFactory.json.decodeFromString<InboxOverviewResponse>(
            """{"main_libraries":[{"id":1,"name":"Main Photos","role":"main","asset_count":100000}],"total_items":2,"ignored_count":17,"groups":[{"group_id":"g1","title":"Dec 26","date_label":"2026-12-26","location_label":"Pittsburgh","item_count":2,"items":[]}]}"""
        )
        assertEquals(1, inbox.mainLibraries[0].id)
        assertEquals(17, inbox.ignoredCount)
        assertEquals("Pittsburgh", inbox.groups[0].locationLabel)

        val ignoreJson = ApiClientFactory.json.encodeToString(
            InboxIgnoreRequest(assetIds = listOf(5L, 6L)),
        )
        assertTrue(ignoreJson.contains("\"asset_ids\":[5,6]"))

        val geoSearch = ApiClientFactory.json.decodeFromString<GeoSearchResponse>(
            """{"query":"Austin","online_used":true,"items":[{"display_name":"Austin, Travis County, Texas, USA","short_name":"Austin","subtitle":"Texas, United States","lat":30.2672,"lon":-97.7431,"source":"photon"}]}"""
        )
        assertEquals(1, geoSearch.items.size)
        assertEquals("Austin", geoSearch.items[0].name)
        assertEquals("Texas, United States", geoSearch.items[0].subtitle)

        val saved = ApiClientFactory.json.decodeFromString<SavedPlacesListResponse>(
            """{"items":[{"id":"home","name":"Home","lat":40.6,"lon":-80.0,"is_home":true}]}"""
        )
        assertTrue(saved.items[0].isHome)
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

    @Test
    fun encodesDefaultBooleanRequestFieldsAndOmitsNulls() {
        val trashJson = ApiClientFactory.json.encodeToString(
            TrashAssetsRequest(assetIds = listOf(10L, 20L), confirm = true),
        )
        assertTrue(trashJson.contains("\"confirm\":true"))

        val approveJson = ApiClientFactory.json.encodeToString(
            CloudApproveRequest(operationType = "distraction_cleanup", assetIds = listOf(42L)),
        )
        assertTrue(approveJson.contains("\"user_confirmed\":true"))
        assertTrue(approveJson.contains("\"output_resolution\":\"4K\""))

        val patchJson = ApiClientFactory.json.encodeToString(
            AssetPatchRequest(rating = 5),
        )
        assertTrue(patchJson.contains("\"rating\":5"))
        assertFalse(patchJson.contains("\"flag\""))
        assertFalse(patchJson.contains("\"user_caption\""))
    }

    @Test
    fun encodesDeleteAssetRequestMatchingBackendSchema() {
        val trashJson = ApiClientFactory.json.encodeToString(DeleteAssetRequest())
        assertTrue(trashJson.contains("\"confirm\":true"))
        assertTrue(trashJson.contains("\"mode\":\"trash\""))
        assertFalse(trashJson.contains("\"permanent\""))

        val permanentJson = ApiClientFactory.json.encodeToString(
            DeleteAssetRequest(confirm = true, mode = "permanent"),
        )
        assertTrue(permanentJson.contains("\"confirm\":true"))
        assertTrue(permanentJson.contains("\"mode\":\"permanent\""))
    }

    @Test
    fun parsesDeviceTokenListResponse() {
        val raw = """
            {
              "items": [
                {"id": 7, "name": "Pixel 9 (Android)", "token_prefix": "mmt_abc12345", "scopes": "full", "revoked": false},
                {"id": 8, "name": "Old Phone", "token_prefix": "mmt_old99999", "scopes": "read", "revoked": true}
              ]
            }
        """.trimIndent()
        val parsed = ApiClientFactory.json.decodeFromString<DeviceTokenListResponse>(raw)
        assertEquals(2, parsed.items.size)
        assertEquals(7, parsed.items[0].id)
        assertEquals("mmt_abc12345", parsed.items[0].tokenPrefix)
        assertFalse(parsed.items[0].revoked)
        assertTrue(parsed.items[1].revoked)
    }
}
