package app.mirrormere.android.ui.viewmodel

import androidx.lifecycle.SavedStateHandle
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.createSavedStateHandle
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.CreationExtras
import app.mirrormere.android.AssetMutationEvent
import app.mirrormere.android.MirrormereApp
import app.mirrormere.android.data.api.ApiClientFactory
import app.mirrormere.android.data.model.AssetDetail
import app.mirrormere.android.data.model.AssetPatchRequest
import app.mirrormere.android.data.model.AssetSummary
import app.mirrormere.android.data.model.DeleteAssetRequest
import app.mirrormere.android.data.model.ShareLinkCreateRequest
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch

class LoupeViewModel(
    private val savedStateHandle: SavedStateHandle,
    private val app: MirrormereApp,
) : ViewModel() {

    val sessionId: Long = savedStateHandle.get<Long>(ARG_SESSION_ID) ?: -1L
    val initialIndex: Int = savedStateHandle.get<Int>(ARG_INITIAL_INDEX) ?: 0
    val initialAssetId: Long = savedStateHandle.get<Long>(ARG_INITIAL_ASSET_ID) ?: -1L

    private val _assets = MutableStateFlow<List<AssetSummary>>(
        app.loupeSessionStore.getSession(sessionId).orEmpty(),
    )
    val assets: StateFlow<List<AssetSummary>> = _assets.asStateFlow()

    val currentPage: StateFlow<Int> = savedStateHandle.getStateFlow(
        KEY_CURRENT_PAGE,
        initialIndex.coerceAtLeast(0),
    )

    private val _detailsById = MutableStateFlow<Map<Long, AssetDetail>>(emptyMap())
    val detailsById: StateFlow<Map<Long, AssetDetail>> = _detailsById.asStateFlow()

    private val _ratingOverrides = MutableStateFlow<Map<Long, Int>>(emptyMap())
    val ratingOverrides: StateFlow<Map<Long, Int>> = _ratingOverrides.asStateFlow()

    private val _flagOverrides = MutableStateFlow<Map<Long, String>>(emptyMap())
    val flagOverrides: StateFlow<Map<Long, String>> = _flagOverrides.asStateFlow()

    /** Per-video streaming quality preference: false = 720p faststart proxy (default), true = Original. */
    private val _preferOriginalVideoById = MutableStateFlow<Map<Long, Boolean>>(emptyMap())
    val preferOriginalVideoById: StateFlow<Map<Long, Boolean>> = _preferOriginalVideoById.asStateFlow()

    /** Per-asset Motion/Live Photo ExoPlayer active toggle. */
    private val _playingMotionAssetId = MutableStateFlow<Long?>(null)
    val playingMotionAssetId: StateFlow<Long?> = _playingMotionAssetId.asStateFlow()

    init {
        if (_assets.value.isEmpty() && initialAssetId > 0L) {
            // Process-death recovery: fetch the single asset from server via SavedStateHandle assetId
            viewModelScope.launch {
                try {
                    val d = app.getApi().getAssetDetail(initialAssetId)
                    _detailsById.value = _detailsById.value + (d.id to d)
                    _assets.value = listOf(
                        AssetSummary(
                            id = d.id,
                            libraryId = d.libraryId,
                            relPath = d.relPath,
                            filename = d.filename,
                            mediaType = d.mediaType,
                            width = d.width,
                            height = d.height,
                            capturedAt = d.capturedAt,
                            rating = d.rating,
                            flag = d.flag,
                            hasLivePhoto = d.hasLivePhoto,
                            hasRawPair = d.hasRawPair,
                            locationShort = d.locationShort,
                            microUrl = d.microUrl,
                            gridUrl = d.gridUrl,
                            editProxyRev = d.editProxyRev,
                            videoProxyUrl = d.videoProxyUrl,
                            hasMotionPhoto = d.hasMotionPhoto,
                            motionVideoUrl = d.motionVideoUrl,
                        ),
                    )
                    savedStateHandle[KEY_CURRENT_PAGE] = 0
                } catch (_: Exception) {
                }
            }
        }
    }

    fun onPageChanged(page: Int) {
        savedStateHandle[KEY_CURRENT_PAGE] = page
        // Stop any playing Motion/Live clip cleanly when swiping to another photo
        _playingMotionAssetId.value = null
        val asset = _assets.value.getOrNull(page) ?: return
        loadAssetDetail(asset.id)
    }

    fun loadAssetDetail(assetId: Long, force: Boolean = false) {
        if (!force && assetId in _detailsById.value) return
        viewModelScope.launch {
            try {
                val loaded = app.getApi().getAssetDetail(assetId)
                _detailsById.value = _detailsById.value + (assetId to loaded)
                _ratingOverrides.value = _ratingOverrides.value + (assetId to loaded.rating)
                _flagOverrides.value = _flagOverrides.value + (assetId to loaded.flag)
            } catch (_: Exception) {
            }
        }
    }

    fun toggleVideoOriginal(assetId: Long) {
        val current = _preferOriginalVideoById.value[assetId] ?: false
        _preferOriginalVideoById.value = _preferOriginalVideoById.value + (assetId to !current)
    }

    fun toggleMotionPlayback(assetId: Long) {
        _playingMotionAssetId.value = if (_playingMotionAssetId.value == assetId) null else assetId
    }

    fun stopMotionPlayback() {
        _playingMotionAssetId.value = null
    }

    fun setRating(
        assetId: Long,
        rating: Int,
        onError: (String) -> Unit,
    ) {
        _ratingOverrides.value = _ratingOverrides.value + (assetId to rating)
        viewModelScope.launch {
            try {
                app.getApi().patchAsset(assetId, AssetPatchRequest(rating = rating))
                app.getDatabase().assetDao().updateRating(listOf(assetId), rating)
                app.emitAssetMutation(AssetMutationEvent.Rated(listOf(assetId), rating))
            } catch (e: Exception) {
                onError("Rating failed: ${ApiClientFactory.friendlyError(e)}")
            }
        }
    }

    fun setFlag(
        assetId: Long,
        flag: String,
        onError: (String) -> Unit,
    ) {
        _flagOverrides.value = _flagOverrides.value + (assetId to flag)
        viewModelScope.launch {
            try {
                app.getApi().patchAsset(assetId, AssetPatchRequest(flag = flag))
                app.getDatabase().assetDao().updateFlag(listOf(assetId), flag)
                app.emitAssetMutation(AssetMutationEvent.Flagged(listOf(assetId), flag))
            } catch (e: Exception) {
                onError("Flag failed: ${ApiClientFactory.friendlyError(e)}")
            }
        }
    }

    fun createShareLink(
        asset: AssetSummary,
        baseUrl: String,
        onSuccess: (String) -> Unit,
        onError: (String) -> Unit,
    ) {
        viewModelScope.launch {
            try {
                val link = app.getApi().createShareLink(
                    ShareLinkCreateRequest(
                        title = asset.filename.ifBlank { "Shared Photo" },
                        assetIds = listOf(asset.id),
                    ),
                )
                val fullUrl = ApiClientFactory.resolveMediaUrl(baseUrl, link.shareUrl) ?: link.shareUrl
                onSuccess(fullUrl)
            } catch (e: Exception) {
                onError("Share link failed: ${ApiClientFactory.friendlyError(e)}")
            }
        }
    }

    fun deleteAsset(
        assetId: Long,
        onSuccess: () -> Unit,
        onError: (String) -> Unit,
    ) {
        viewModelScope.launch {
            try {
                app.getApi().deleteAsset(assetId, DeleteAssetRequest(confirm = true, mode = "trash"))
                app.getDatabase().assetDao().deleteByAssetIds(listOf(assetId))
                app.emitAssetMutation(AssetMutationEvent.Deleted(listOf(assetId)))
                onSuccess()
            } catch (e: Exception) {
                onError("Delete failed: ${ApiClientFactory.friendlyError(e)}")
            }
        }
    }

    fun retagVlm(
        assetId: Long,
        onDone: (String) -> Unit,
    ) {
        viewModelScope.launch {
            try {
                app.getApi().retagAssetVlm(assetId)
                onDone("Queued for AI re-tagging")
            } catch (e: Exception) {
                onDone("Failed: ${ApiClientFactory.friendlyError(e)}")
            }
        }
    }

    fun notifyMetadataMutated(assetId: Long) {
        loadAssetDetail(assetId, force = true)
        app.emitAssetMutation(AssetMutationEvent.MetadataChanged)
    }

    companion object {
        const val ARG_SESSION_ID = "sessionId"
        const val ARG_INITIAL_INDEX = "initialIndex"
        const val ARG_INITIAL_ASSET_ID = "initialAssetId"
        private const val KEY_CURRENT_PAGE = "loupe_current_page"

        fun factory(app: MirrormereApp): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(
                    modelClass: Class<T>,
                    extras: CreationExtras,
                ): T {
                    return LoupeViewModel(extras.createSavedStateHandle(), app) as T
                }
            }
    }
}
