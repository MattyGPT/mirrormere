package app.mirrormere.android

import app.mirrormere.android.data.api.ApiClientFactory
import app.mirrormere.android.data.model.AssetListResponse
import app.mirrormere.android.data.model.MobileCapabilities
import app.mirrormere.android.data.model.UntaggedGroupsResponse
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
                {
                  "id": 101,
                  "filename": "DSC0101.JPG",
                  "rating": 5,
                  "flag": "pick",
                  "grid_url": "/media/proxy/101/grid_640"
                },
                {
                  "id": 102,
                  "filename": "DSC0102.JPG",
                  "rating": 0,
                  "flag": "none",
                  "grid_url": "/media/proxy/102/grid_640"
                }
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
        assertEquals(
            "https://mirrormere.app/media/proxy/101/grid_640",
            ApiClientFactory.resolveMediaUrl("https://mirrormere.app/", parsed.items[0].gridUrl),
        )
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
        assertEquals(1, parsed.groups.size)
        assertEquals(listOf(1L, 2L, 3L), parsed.groups[0].assetIds)
    }
}
