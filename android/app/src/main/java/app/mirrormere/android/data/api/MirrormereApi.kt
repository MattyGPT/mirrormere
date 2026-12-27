package app.mirrormere.android.data.api

import app.mirrormere.android.data.model.AssetDetail
import app.mirrormere.android.data.model.AssetListResponse
import app.mirrormere.android.data.model.AssetPatchRequest
import app.mirrormere.android.data.model.AssetSummary
import app.mirrormere.android.data.model.AuthStatusDto
import app.mirrormere.android.data.model.CheckHashesRequest
import app.mirrormere.android.data.model.CheckHashesResponse
import app.mirrormere.android.data.model.CreateTokenRequest
import app.mirrormere.android.data.model.CreatedTokenResponse
import app.mirrormere.android.data.model.DeleteAssetRequest
import app.mirrormere.android.data.model.GeoIgnoreRequest
import app.mirrormere.android.data.model.GeoRecommendationsRequest
import app.mirrormere.android.data.model.GeoRecommendationsResponse
import app.mirrormere.android.data.model.GeoSearchResponse
import app.mirrormere.android.data.model.GeoTagRequest
import app.mirrormere.android.data.model.GeoTagResponse
import app.mirrormere.android.data.model.InboxOverviewResponse
import app.mirrormere.android.data.model.LoginRequest
import app.mirrormere.android.data.model.LoginResponse
import app.mirrormere.android.data.model.MfaVerifyRequest
import app.mirrormere.android.data.model.MobileCapabilities
import app.mirrormere.android.data.model.MobileUploadResponse
import app.mirrormere.android.data.model.PeopleOverviewResponse
import app.mirrormere.android.data.model.SearchResponse
import app.mirrormere.android.data.model.ShareLinkCreateRequest
import app.mirrormere.android.data.model.ShareLinkOut
import app.mirrormere.android.data.model.UntaggedGroupsResponse
import okhttp3.RequestBody
import retrofit2.http.Body
import retrofit2.http.GET
import retrofit2.http.Header
import retrofit2.http.PATCH
import retrofit2.http.POST
import retrofit2.http.Path
import retrofit2.http.Query

interface MirrormereApi {
    @GET("api/mobile/capabilities")
    suspend fun getCapabilities(): MobileCapabilities

    @GET("api/auth/status")
    suspend fun getAuthStatus(): AuthStatusDto

    @POST("api/auth/login")
    suspend fun login(
        @Header("X-Mirrormere-CSRF") csrf: String,
        @Body payload: LoginRequest,
    ): LoginResponse

    @POST("api/auth/mfa/verify")
    suspend fun verifyMfa(
        @Header("X-Mirrormere-CSRF") csrf: String,
        @Body payload: MfaVerifyRequest,
    ): LoginResponse

    @POST("api/auth/tokens")
    suspend fun createDeviceToken(
        @Header("X-Mirrormere-CSRF") csrf: String,
        @Body payload: CreateTokenRequest,
    ): CreatedTokenResponse

    @GET("api/assets")
    suspend fun listAssets(
        @Query("cursor") cursor: String? = null,
        @Query("limit") limit: Int = 90,
        @Query("flag") flag: String? = null,
        @Query("min_rating") minRating: Int? = null,
        @Query("media_type") mediaType: String? = null,
        @Query("collapse_bursts") collapseBursts: Boolean = true,
    ): AssetListResponse

    @GET("api/assets/{id}")
    suspend fun getAssetDetail(@Path("id") assetId: Long): AssetDetail

    @PATCH("api/assets/{id}")
    suspend fun patchAsset(
        @Path("id") assetId: Long,
        @Body patch: AssetPatchRequest,
    ): AssetSummary

    @POST("api/assets/{id}/delete")
    suspend fun deleteAsset(
        @Path("id") assetId: Long,
        @Body payload: DeleteAssetRequest = DeleteAssetRequest(permanent = false),
    )

    @POST("api/assets/{id}/retag-vlm")
    suspend fun retagAssetVlm(@Path("id") assetId: Long)

    @GET("api/search")
    suspend fun search(
        @Query("q") query: String? = null,
        @Query("mode") mode: String = "hybrid",
        @Query("min_rating") minRating: Int? = null,
        @Query("media_type") mediaType: String? = null,
        @Query("exclude_clutter") excludeClutter: Boolean? = null,
        @Query("limit") limit: Int = 90,
        @Query("cursor") cursor: String? = null,
    ): SearchResponse

    @GET("api/people")
    suspend fun getPeopleOverview(): PeopleOverviewResponse

    @GET("api/people/{id}/assets")
    suspend fun getPersonAssets(
        @Path("id") personId: Long,
        @Query("limit") limit: Int = 90,
        @Query("cursor") cursor: String? = null,
    ): AssetListResponse

    @GET("api/geo/untagged-groups")
    suspend fun getUntaggedGroups(
        @Query("limit") limit: Int = 25,
        @Query("show_ignored") showIgnored: Boolean = false,
    ): UntaggedGroupsResponse

    @GET("api/geo/search")
    suspend fun searchPlaces(@Query("q") query: String): GeoSearchResponse

    @POST("api/geo/recommendations")
    suspend fun getGeoRecommendations(
        @Body payload: GeoRecommendationsRequest,
    ): GeoRecommendationsResponse

    @POST("api/geo/tag")
    suspend fun tagAssetsGeo(@Body payload: GeoTagRequest): GeoTagResponse

    @POST("api/geo/ignore")
    suspend fun ignoreUntagged(@Body payload: GeoIgnoreRequest)

    @GET("api/inbox/overview")
    suspend fun getInboxOverview(@Query("limit") limit: Int = 60): InboxOverviewResponse

    @POST("api/share/links")
    suspend fun createShareLink(@Body payload: ShareLinkCreateRequest): ShareLinkOut

    @POST("api/mobile/check-hashes")
    suspend fun checkHashes(@Body payload: CheckHashesRequest): CheckHashesResponse

    @POST("api/mobile/upload")
    suspend fun uploadMedia(
        @Header("X-Mirrormere-Filename") filename: String,
        @Header("X-Mirrormere-Sha256") sha256: String,
        @Header("X-Mirrormere-Captured-At") capturedAt: String?,
        @Body body: RequestBody,
    ): MobileUploadResponse
}
