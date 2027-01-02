package app.mirrormere.android.ui.viewmodel

import androidx.lifecycle.SavedStateHandle
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.createSavedStateHandle
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.CreationExtras
import androidx.paging.ExperimentalPagingApi
import androidx.paging.Pager
import androidx.paging.PagingConfig
import androidx.paging.PagingData
import androidx.paging.cachedIn
import androidx.paging.insertSeparators
import androidx.paging.map
import app.mirrormere.android.AssetMutationEvent
import app.mirrormere.android.MirrormereApp
import app.mirrormere.android.data.api.ApiClientFactory
import app.mirrormere.android.data.local.toSummary
import app.mirrormere.android.data.model.AddCollectionItemsRequest
import app.mirrormere.android.data.model.AssetSummary
import app.mirrormere.android.data.model.BatchAssetPatchRequest
import app.mirrormere.android.data.model.CollectionOut
import app.mirrormere.android.data.model.DeleteAssetRequest
import app.mirrormere.android.data.model.ShareLinkCreateRequest
import app.mirrormere.android.data.model.TimelineBucket
import app.mirrormere.android.data.paging.RoomTimelineCacheStore
import app.mirrormere.android.data.paging.TimelineQuerySpec
import app.mirrormere.android.data.paging.TimelineRemoteMediator
import app.mirrormere.android.ui.screens.TimelineFilter
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.flatMapLatest
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.launch

private val MONTH_NAMES = listOf(
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)

fun monthHeaderFor(capturedAt: String?): String {
    if (capturedAt.isNullOrBlank() || capturedAt.length < 7) return "Undated"
    val year = capturedAt.substring(0, 4)
    val m = capturedAt.substring(5, 7).toIntOrNull() ?: return year
    val monthName = MONTH_NAMES.getOrNull(m - 1) ?: return year
    return "$monthName $year"
}

sealed interface TimelineUiItem {
    data class Header(val key: String, val label: String) : TimelineUiItem
    data class Photo(val asset: AssetSummary) : TimelineUiItem
}

@OptIn(ExperimentalPagingApi::class, ExperimentalCoroutinesApi::class)
class TimelineViewModel(
    private val savedStateHandle: SavedStateHandle,
    private val app: MirrormereApp,
) : ViewModel() {

    private val filterNameFlow: StateFlow<String> = savedStateHandle.getStateFlow(
        KEY_FILTER,
        TimelineFilter.ALL.name,
    )
    val filter: StateFlow<TimelineFilter> = filterNameFlow
        .map { raw -> TimelineFilter.entries.firstOrNull { it.name == raw } ?: TimelineFilter.ALL }
        .stateIn(viewModelScope, SharingStarted.Eagerly, TimelineFilter.ALL)

    val activeYear: StateFlow<Int?> = savedStateHandle.getStateFlow<Int?>(KEY_YEAR, null)
    val columns: StateFlow<Int> = savedStateHandle.getStateFlow(KEY_COLUMNS, 3)

    private val _buckets = MutableStateFlow<List<TimelineBucket>>(emptyList())
    val buckets: StateFlow<List<TimelineBucket>> = _buckets.asStateFlow()

    val years: StateFlow<List<Int>> = _buckets
        .map { list -> list.map { it.year }.distinct().sortedDescending() }
        .stateIn(viewModelScope, SharingStarted.WhileSubscribed(5_000), emptyList())

    private val _selectedIds = MutableStateFlow<Set<Long>>(emptySet())
    val selectedIds: StateFlow<Set<Long>> = _selectedIds.asStateFlow()

    private val _manualCollections = MutableStateFlow<List<CollectionOut>>(emptyList())
    val manualCollections: StateFlow<List<CollectionOut>> = _manualCollections.asStateFlow()

    private val querySpecFlow: Flow<TimelineQuerySpec> = combine(filter, activeYear) { f, yr ->
        TimelineQuerySpec(
            filterKey = f.name,
            flag = if (f == TimelineFilter.PICKS) "pick" else null,
            minRating = if (f == TimelineFilter.FOUR_PLUS) 4 else null,
            mediaType = if (f == TimelineFilter.VIDEOS) "video" else null,
            year = yr,
        )
    }

    val totalCount: StateFlow<Int> = querySpecFlow
        .flatMapLatest { spec ->
            app.getDatabase().assetDao().observeTotalCount(spec.queryKey).map { it ?: 0 }
        }
        .stateIn(viewModelScope, SharingStarted.WhileSubscribed(5_000), 0)

    val pagedItems: Flow<PagingData<TimelineUiItem>> = querySpecFlow
        .flatMapLatest { spec ->
            val db = app.getDatabase()
            Pager(
                config = PagingConfig(
                    pageSize = 120,
                    prefetchDistance = 36,
                    initialLoadSize = 120,
                    enablePlaceholders = false,
                ),
                remoteMediator = TimelineRemoteMediator(
                    query = spec,
                    api = app.getApi(),
                    cacheStore = RoomTimelineCacheStore(db),
                ),
                pagingSourceFactory = { db.assetDao().pagingSource(spec.queryKey) },
            ).flow.map { pagingData ->
                pagingData
                    .map<_, TimelineUiItem> { entity -> TimelineUiItem.Photo(entity.toSummary()) }
                    .insertSeparators { before, after ->
                        val afterPhoto = after as? TimelineUiItem.Photo ?: return@insertSeparators null
                        val afterLabel = monthHeaderFor(afterPhoto.asset.capturedAt)
                        val beforePhoto = before as? TimelineUiItem.Photo
                        if (beforePhoto == null) {
                            TimelineUiItem.Header("hdr:$afterLabel:${afterPhoto.asset.id}", afterLabel)
                        } else {
                            val beforeLabel = monthHeaderFor(beforePhoto.asset.capturedAt)
                            if (beforeLabel != afterLabel) {
                                TimelineUiItem.Header("hdr:$afterLabel:${afterPhoto.asset.id}", afterLabel)
                            } else {
                                null
                            }
                        }
                    }
            }
        }
        .cachedIn(viewModelScope)

    init {
        loadBuckets()
        viewModelScope.launch {
            app.mutationEvents.collect { event ->
                val dao = app.getDatabase().assetDao()
                when (event) {
                    is AssetMutationEvent.Rated -> {
                        if (event.assetIds.isNotEmpty()) dao.updateRating(event.assetIds, event.rating)
                    }
                    is AssetMutationEvent.Flagged -> {
                        if (event.assetIds.isNotEmpty()) dao.updateFlag(event.assetIds, event.flag)
                    }
                    is AssetMutationEvent.Deleted -> {
                        if (event.assetIds.isNotEmpty()) dao.deleteByAssetIds(event.assetIds)
                    }
                    AssetMutationEvent.MetadataChanged -> {
                        loadBuckets()
                    }
                }
            }
        }
    }

    fun loadBuckets() {
        viewModelScope.launch {
            try {
                _buckets.value = app.getApi().getTimelineBuckets().buckets
            } catch (_: Exception) {
            }
        }
    }

    fun setFilter(next: TimelineFilter) {
        savedStateHandle[KEY_FILTER] = next.name
    }

    fun setActiveYear(year: Int?) {
        savedStateHandle[KEY_YEAR] = year
    }

    fun toggleColumns() {
        savedStateHandle[KEY_COLUMNS] = if (columns.value == 3) 4 else 3
    }

    fun toggleSelection(assetId: Long) {
        _selectedIds.value = if (assetId in _selectedIds.value) {
            _selectedIds.value - assetId
        } else {
            _selectedIds.value + assetId
        }
    }

    fun clearSelection() {
        _selectedIds.value = emptySet()
    }

    fun bulkRateSelected(
        rating: Int,
        onComplete: (String) -> Unit,
    ) {
        val ids = _selectedIds.value.toList()
        if (ids.isEmpty()) return
        viewModelScope.launch {
            try {
                val res = app.getApi().batchPatchAssets(
                    BatchAssetPatchRequest(assetIds = ids, rating = rating),
                )
                val updated = res.updatedIds.ifEmpty { ids }
                app.getDatabase().assetDao().updateRating(updated, rating)
                app.emitAssetMutation(AssetMutationEvent.Rated(updated, rating))
                _selectedIds.value = emptySet()
                onComplete(if (rating == 0) "Cleared ratings" else "Rated ${updated.size} photos $rating ★")
            } catch (e: Exception) {
                onComplete("Rating failed: ${ApiClientFactory.friendlyError(e)}")
            }
        }
    }

    fun loadManualCollections(
        onLoaded: () -> Unit,
        onError: (String) -> Unit,
    ) {
        viewModelScope.launch {
            try {
                _manualCollections.value = app.getApi().getCollections("manual").items
                onLoaded()
            } catch (e: Exception) {
                onError("Failed to load collections: ${ApiClientFactory.friendlyError(e)}")
            }
        }
    }

    fun addSelectedToCollection(
        collection: CollectionOut,
        onComplete: (String) -> Unit,
    ) {
        val ids = _selectedIds.value.toList()
        if (ids.isEmpty()) return
        viewModelScope.launch {
            try {
                app.getApi().addCollectionItems(collection.id, AddCollectionItemsRequest(ids))
                _selectedIds.value = emptySet()
                onComplete("Added ${ids.size} photos to ${collection.name}")
            } catch (e: Exception) {
                onComplete("Failed: ${ApiClientFactory.friendlyError(e)}")
            }
        }
    }

    fun createShareLinkForSelected(
        baseUrl: String,
        onSuccess: (fullUrl: String, count: Int) -> Unit,
        onError: (String) -> Unit,
    ) {
        val ids = _selectedIds.value.toList()
        if (ids.isEmpty()) return
        viewModelScope.launch {
            try {
                val link = app.getApi().createShareLink(
                    ShareLinkCreateRequest(
                        title = "Shared Album (${ids.size} photos)",
                        assetIds = ids,
                    ),
                )
                val fullUrl = ApiClientFactory.resolveMediaUrl(baseUrl, link.shareUrl) ?: link.shareUrl
                _selectedIds.value = emptySet()
                onSuccess(fullUrl, ids.size)
            } catch (e: Exception) {
                onError("Share link failed: ${ApiClientFactory.friendlyError(e)}")
            }
        }
    }

    fun bulkTrashSelected(
        onComplete: (message: String, anySucceeded: Boolean) -> Unit,
    ) {
        val ids = _selectedIds.value.toList()
        if (ids.isEmpty()) return
        viewModelScope.launch {
            val succeededIds = mutableListOf<Long>()
            var failedCount = 0
            var firstError: String? = null
            for (id in ids) {
                try {
                    app.getApi().deleteAsset(id, DeleteAssetRequest(confirm = true, mode = "trash"))
                    succeededIds.add(id)
                } catch (e: Exception) {
                    failedCount += 1
                    if (firstError == null) {
                        firstError = ApiClientFactory.friendlyError(e)
                    }
                }
            }
            if (succeededIds.isNotEmpty()) {
                app.getDatabase().assetDao().deleteByAssetIds(succeededIds)
                app.emitAssetMutation(AssetMutationEvent.Deleted(succeededIds))
            }
            _selectedIds.value = _selectedIds.value - succeededIds.toSet()
            val msg = when {
                succeededIds.isEmpty() ->
                    "Move to Trash failed: ${firstError ?: "Unknown error"}"
                failedCount > 0 ->
                    "Moved ${succeededIds.size} of ${ids.size} items to Trash ($failedCount failed: ${firstError ?: "error"})"
                else ->
                    "Moved ${succeededIds.size} of ${ids.size} items to Trash"
            }
            onComplete(msg, succeededIds.isNotEmpty())
        }
    }

    companion object {
        private const val KEY_FILTER = "timeline_filter"
        private const val KEY_YEAR = "timeline_year"
        private const val KEY_COLUMNS = "timeline_columns"

        fun factory(app: MirrormereApp): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(
                    modelClass: Class<T>,
                    extras: CreationExtras,
                ): T {
                    return TimelineViewModel(extras.createSavedStateHandle(), app) as T
                }
            }
    }
}
