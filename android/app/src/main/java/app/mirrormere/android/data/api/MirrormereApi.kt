package app.mirrormere.android.data.api

import app.mirrormere.android.data.model.AddCollectionItemsRequest
import app.mirrormere.android.data.model.AskRequest
import app.mirrormere.android.data.model.AskResponse
import app.mirrormere.android.data.model.AssetDetail
import app.mirrormere.android.data.model.AssetIdsResponse
import app.mirrormere.android.data.model.AssetListResponse
import app.mirrormere.android.data.model.AssetPatchRequest
import app.mirrormere.android.data.model.AssetSummary
import app.mirrormere.android.data.model.AuthStatusDto
import app.mirrormere.android.data.model.BatchAssetPatchRequest
import app.mirrormere.android.data.model.BatchAssetPatchResponse
import app.mirrormere.android.data.model.CheckHashesRequest
import app.mirrormere.android.data.model.CheckHashesResponse
import app.mirrormere.android.data.model.ChunkedUploadAbortResponse
import app.mirrormere.android.data.model.ChunkedUploadCompleteRequest
import app.mirrormere.android.data.model.ChunkedUploadInitRequest
import app.mirrormere.android.data.model.ChunkedUploadInitResponse
import app.mirrormere.android.data.model.ChunkedUploadStatusResponse
import app.mirrormere.android.data.model.CloudApprovalOut
import app.mirrormere.android.data.model.CloudApprovalResultResponse
import app.mirrormere.android.data.model.CloudApproveRequest
import app.mirrormere.android.data.model.CloudEstimateRequest
import app.mirrormere.android.data.model.CloudEstimateResponse
import app.mirrormere.android.data.model.CollectionListResponse
import app.mirrormere.android.data.model.CreateTokenRequest
import app.mirrormere.android.data.model.CreatedTokenResponse
import app.mirrormere.android.data.model.DateSuggestionsRequest
import app.mirrormere.android.data.model.DateSuggestionsResponse
import app.mirrormere.android.data.model.DeleteAssetRequest
import app.mirrormere.android.data.model.DeviceTokenListResponse
import app.mirrormere.android.data.model.FileAssetsRequest
import app.mirrormere.android.data.model.FileAssetsResponse
import app.mirrormere.android.data.model.FolderAssetsResponse
import app.mirrormere.android.data.model.FolderSearchResponse
import app.mirrormere.android.data.model.FolderTreeResponse
import app.mirrormere.android.data.model.GeoIgnoreRequest
import app.mirrormere.android.data.model.GeoRecommendationsRequest
import app.mirrormere.android.data.model.GeoRecommendationsResponse
import app.mirrormere.android.data.model.GeoSearchResponse
import app.mirrormere.android.data.model.GeoTagRequest
import app.mirrormere.android.data.model.GeoTagResponse
import app.mirrormere.android.data.model.InboxIgnoreRequest
import app.mirrormere.android.data.model.InboxIgnoreResponse
import app.mirrormere.android.data.model.InboxOverviewResponse
import app.mirrormere.android.data.model.LoginRequest
import app.mirrormere.android.data.model.LoginResponse
import app.mirrormere.android.data.model.MapClustersResponse
import app.mirrormere.android.data.model.MfaVerifyRequest
import app.mirrormere.android.data.model.MobileCapabilities
import app.mirrormere.android.data.model.MobileUploadResponse
import app.mirrormere.android.data.model.MoveAssetsRequest
import app.mirrormere.android.data.model.MoveAssetsResponse
import app.mirrormere.android.data.model.OnThisDayResponse
import app.mirrormere.android.data.model.PeopleOverviewResponse
import app.mirrormere.android.data.model.SavedPlacesListResponse
import app.mirrormere.android.data.model.SearchResponse
import app.mirrormere.android.data.model.ShareLinkCreateRequest
import app.mirrormere.android.data.model.ShareLinkOut
import app.mirrormere.android.data.model.SuggestFoldersRequest
import app.mirrormere.android.data.model.SuggestFoldersResponse
import app.mirrormere.android.data.model.TimelineBucketsResponse
import app.mirrormere.android.data.model.TrashAssetsRequest
import app.mirrormere.android.data.model.TrashAssetsResponse
import app.mirrormere.android.data.model.UntaggedGroupsResponse
import app.mirrormere.android.data.model.UpdateCaptureDateRequest
import app.mirrormere.android.data.model.UpdateCaptureDateResponse
import okhttp3.RequestBody
import retrofit2.http.Body
import retrofit2.http.DELETE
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

    @GET("api/auth/tokens")
    suspend fun listDeviceTokens(): DeviceTokenListResponse

    @POST("api/auth/tokens")
    suspend fun createDeviceToken(
        @Header("X-Mirrormere-CSRF") csrf: String,
        @Body payload: CreateTokenRequest,
    ): CreatedTokenResponse

    @DELETE("api/auth/tokens/{id}")
    suspend fun revokeDeviceToken(@Path("id") tokenId: Int)

    // --- Assets & Timeline ---

    @GET("api/assets")
    suspend fun listAssets(
        @Query("cursor") cursor: String? = null,
        @Query("limit") limit: Int = 90,
        @Query("flag") flag: String? = null,
        @Query("min_rating") minRating: Int? = null,
        @Query("media_type") mediaType: String? = null,
        @Query("year") year: Int? = null,
        @Query("month") month: Int? = null,
        @Query("collapse_bursts") collapseBursts: Boolean = true,
    ): AssetListResponse

    @GET("api/assets/timeline-buckets")
    suspend fun getTimelineBuckets(): TimelineBucketsResponse

    @GET("api/assets/ids")
    suspend fun listAssetIds(
        @Query("limit") limit: Int = 10_000,
        @Query("library_id") libraryId: Int? = null,
        @Query("media_type") mediaType: String? = null,
        @Query("min_rating") minRating: Int? = null,
        @Query("flag") flag: String? = null,
        @Query("year") year: Int? = null,
        @Query("month") month: Int? = null,
        @Query("folder_path") folderPath: String? = null,
        @Query("include_subfolders") includeSubfolders: Boolean = true,
        @Query("collection_id") collectionId: Long? = null,
    ): AssetIdsResponse

    @PATCH("api/assets/batch")
    suspend fun batchPatchAssets(
        @Body payload: BatchAssetPatchRequest,
    ): BatchAssetPatchResponse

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
        @Body payload: DeleteAssetRequest = DeleteAssetRequest(confirm = true, mode = "trash"),
    )

    @POST("api/assets/{id}/retag-vlm")
    suspend fun retagAssetVlm(@Path("id") assetId: Long)

    // --- Search ---

    @GET("api/search")
    suspend fun search(
        @Query("q") query: String? = null,
        @Query("mode") mode: String = "hybrid",
        @Query("min_rating") minRating: Int? = null,
        @Query("media_type") mediaType: String? = null,
        @Query("exclude_clutter") excludeClutter: Boolean? = null,
        @Query("bbox") bbox: String? = null,
        @Query("limit") limit: Int = 90,
        @Query("cursor") cursor: String? = null,
    ): SearchResponse

    // --- People ---

    @GET("api/people")
    suspend fun getPeopleOverview(): PeopleOverviewResponse

    @GET("api/people/{id}/assets")
    suspend fun getPersonAssets(
        @Path("id") personId: Long,
        @Query("limit") limit: Int = 120,
        @Query("cursor") cursor: String? = null,
    ): AssetListResponse

    // --- Map, GPS & Dates ---

    @GET("api/map/clusters")
    suspend fun getMapClusters(
        @Query("min_lat") minLat: Double,
        @Query("max_lat") maxLat: Double,
        @Query("min_lon") minLon: Double,
        @Query("max_lon") maxLon: Double,
        @Query("zoom") zoom: Int,
    ): MapClustersResponse

    @GET("api/geo/untagged-groups")
    suspend fun getUntaggedGroups(
        @Query("limit") limit: Int = 40,
        @Query("offset") offset: Int = 0,
        @Query("show_ignored") showIgnored: Boolean = false,
    ): UntaggedGroupsResponse

    @GET("api/geo/search")
    suspend fun searchPlaces(@Query("q") query: String): GeoSearchResponse

    @GET("api/geo/saved-places")
    suspend fun getSavedPlaces(): SavedPlacesListResponse

    @POST("api/geo/recommendations")
    suspend fun getGeoRecommendations(
        @Body payload: GeoRecommendationsRequest,
    ): GeoRecommendationsResponse

    @POST("api/geo/tag")
    suspend fun tagAssetsGeo(@Body payload: GeoTagRequest): GeoTagResponse

    @POST("api/geo/ignore")
    suspend fun ignoreUntagged(@Body payload: GeoIgnoreRequest)

    @POST("api/geo/date-suggestions")
    suspend fun getDateSuggestions(
        @Body payload: DateSuggestionsRequest,
    ): DateSuggestionsResponse

    @POST("api/geo/date")
    suspend fun updateCaptureDate(
        @Body payload: UpdateCaptureDateRequest,
    ): UpdateCaptureDateResponse

    // --- Folders, Collections, Trips & Memories ---

    @GET("api/folders/tree")
    suspend fun getFolderTree(): FolderTreeResponse

    @GET("api/folders/search")
    suspend fun searchFolders(
        @Query("q") query: String,
        @Query("library_id") libraryId: Int? = null,
        @Query("limit") limit: Int = 50,
    ): FolderSearchResponse

    @GET("api/folders/assets")
    suspend fun getFolderAssets(
        @Query("library_id") libraryId: Int,
        @Query("folder_path") folderPath: String = "",
        @Query("include_subfolders") includeSubfolders: Boolean = false,
        @Query("limit") limit: Int = 120,
        @Query("offset") offset: Int = 0,
    ): FolderAssetsResponse

    @POST("api/folders/move-assets")
    suspend fun moveAssetsToFolder(
        @Body payload: MoveAssetsRequest,
    ): MoveAssetsResponse

    @GET("api/collections")
    suspend fun getCollections(@Query("kind") kind: String? = null): CollectionListResponse

    @GET("api/collections/{id}/assets")
    suspend fun getCollectionAssets(
        @Path("id") collectionId: Long,
        @Query("limit") limit: Int = 120,
        @Query("cursor") cursor: String? = null,
    ): AssetListResponse

    @POST("api/collections/{id}/items")
    suspend fun addCollectionItems(
        @Path("id") collectionId: Long,
        @Body payload: AddCollectionItemsRequest,
    )

    @GET("api/memories/on-this-day")
    suspend fun getOnThisDay(): OnThisDayResponse

    // --- Inbox & Smart Filing ---

    @GET("api/inbox/items")
    suspend fun getInboxOverview(
        @Query("limit") limit: Int = 120,
        @Query("offset") offset: Int = 0,
        @Query("show_ignored") showIgnored: Boolean = false,
    ): InboxOverviewResponse

    @POST("api/inbox/ignore")
    suspend fun ignoreInboxAssets(
        @Body payload: InboxIgnoreRequest,
    ): InboxIgnoreResponse

    @POST("api/inbox/unignore")
    suspend fun unignoreInboxAssets(
        @Body payload: InboxIgnoreRequest,
    ): InboxIgnoreResponse

    @POST("api/inbox/suggest-folders")
    suspend fun suggestInboxFolders(
        @Body payload: SuggestFoldersRequest,
    ): SuggestFoldersResponse

    @POST("api/inbox/file")
    suspend fun fileInboxAssets(
        @Body payload: FileAssetsRequest,
    ): FileAssetsResponse

    @POST("api/inbox/trash")
    suspend fun trashInboxAssets(
        @Body payload: TrashAssetsRequest,
    ): TrashAssetsResponse

    // --- Ask Mirrormere & Cloud Nano Banana AI ---

    @POST("api/ask")
    suspend fun askMirrormere(@Body payload: AskRequest): AskResponse

    @POST("api/cloud/estimate")
    suspend fun estimateCloud(@Body payload: CloudEstimateRequest): CloudEstimateResponse

    @POST("api/cloud/approve")
    suspend fun approveCloud(@Body payload: CloudApproveRequest): CloudApprovalOut

    @GET("api/cloud/approvals/{id}/result")
    suspend fun getCloudApprovalResult(@Path("id") approvalId: Long): CloudApprovalResultResponse

    // --- Sharing & Mobile Upload ---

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

    @POST("api/mobile/uploads/init")
    suspend fun initChunkedUpload(
        @Body payload: ChunkedUploadInitRequest,
    ): ChunkedUploadInitResponse

    @GET("api/mobile/uploads/{session_id}")
    suspend fun getChunkedUploadStatus(
        @Path("session_id") sessionId: String,
    ): ChunkedUploadStatusResponse

    @PATCH("api/mobile/uploads/{session_id}")
    suspend fun uploadChunk(
        @Path("session_id") sessionId: String,
        @Query("offset") offset: Long,
        @Header("X-Upload-Offset") offsetHeader: Long = offset,
        @Body body: RequestBody,
    ): ChunkedUploadStatusResponse

    @POST("api/mobile/uploads/{session_id}/complete")
    suspend fun completeChunkedUpload(
        @Path("session_id") sessionId: String,
        @Body payload: ChunkedUploadCompleteRequest = ChunkedUploadCompleteRequest(),
    ): MobileUploadResponse

    @DELETE("api/mobile/uploads/{session_id}")
    suspend fun abortChunkedUpload(
        @Path("session_id") sessionId: String,
    ): ChunkedUploadAbortResponse
}
