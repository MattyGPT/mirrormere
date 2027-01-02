package app.mirrormere.android.ui.viewmodel

import androidx.lifecycle.SavedStateHandle
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.createSavedStateHandle
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.CreationExtras
import androidx.paging.Pager
import androidx.paging.PagingConfig
import androidx.paging.PagingData
import androidx.paging.cachedIn
import app.mirrormere.android.MirrormereApp
import app.mirrormere.android.data.model.AssetSummary
import app.mirrormere.android.data.paging.CursorAssetPage
import app.mirrormere.android.data.paging.CursorAssetPagingSource
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.flatMapLatest
import kotlinx.coroutines.flow.flowOf

data class SearchParams(
    val query: String?,
    val fourPlusOnly: Boolean,
    val hideClutter: Boolean,
    val videosOnly: Boolean,
    val nonce: Long,
)

@OptIn(ExperimentalCoroutinesApi::class)
class SearchViewModel(
    private val savedStateHandle: SavedStateHandle,
    private val app: MirrormereApp,
) : ViewModel() {

    val query: StateFlow<String> = savedStateHandle.getStateFlow(KEY_QUERY, "")
    val fourPlusOnly: StateFlow<Boolean> = savedStateHandle.getStateFlow(KEY_FOUR_PLUS, false)
    val hideClutter: StateFlow<Boolean> = savedStateHandle.getStateFlow(KEY_HIDE_CLUTTER, false)
    val videosOnly: StateFlow<Boolean> = savedStateHandle.getStateFlow(KEY_VIDEOS_ONLY, false)
    val searchedOnce: StateFlow<Boolean> = savedStateHandle.getStateFlow(KEY_SEARCHED_ONCE, false)

    private val _totalCount = MutableStateFlow(0)
    val totalCount: StateFlow<Int> = _totalCount.asStateFlow()

    private val _queryMs = MutableStateFlow<Double?>(null)
    val queryMs: StateFlow<Double?> = _queryMs.asStateFlow()

    private val activeSearch = MutableStateFlow<SearchParams?>(
        if (savedStateHandle.get<Boolean>(KEY_SEARCHED_ONCE) == true) {
            SearchParams(
                query = savedStateHandle.get<String>(KEY_QUERY)?.trim()?.ifBlank { null },
                fourPlusOnly = savedStateHandle.get<Boolean>(KEY_FOUR_PLUS) ?: false,
                hideClutter = savedStateHandle.get<Boolean>(KEY_HIDE_CLUTTER) ?: false,
                videosOnly = savedStateHandle.get<Boolean>(KEY_VIDEOS_ONLY) ?: false,
                nonce = 0L,
            )
        } else {
            null
        },
    )

    val pagedResults: Flow<PagingData<AssetSummary>> = activeSearch
        .flatMapLatest { params ->
            if (params == null) {
                flowOf(PagingData.empty())
            } else {
                Pager(
                    config = PagingConfig(
                        pageSize = 120,
                        prefetchDistance = 36,
                        initialLoadSize = 120,
                        enablePlaceholders = false,
                    ),
                    pagingSourceFactory = {
                        CursorAssetPagingSource(
                            fetchPage = { cursor, limit ->
                                val res = app.getApi().search(
                                    query = params.query,
                                    mode = "hybrid",
                                    minRating = if (params.fourPlusOnly) 4 else null,
                                    mediaType = if (params.videosOnly) "video" else null,
                                    excludeClutter = if (params.hideClutter) true else null,
                                    limit = limit,
                                    cursor = cursor,
                                )
                                CursorAssetPage(
                                    items = res.items,
                                    nextCursor = res.nextCursor,
                                    totalCount = res.totalCount,
                                    queryMs = res.queryMs,
                                )
                            },
                            onFirstPageMeta = { total, ms ->
                                _totalCount.value = total
                                _queryMs.value = ms
                            },
                        )
                    },
                ).flow
            }
        }
        .cachedIn(viewModelScope)

    fun setQuery(value: String) {
        savedStateHandle[KEY_QUERY] = value
    }

    fun toggleFourPlus() {
        savedStateHandle[KEY_FOUR_PLUS] = !fourPlusOnly.value
    }

    fun toggleHideClutter() {
        savedStateHandle[KEY_HIDE_CLUTTER] = !hideClutter.value
    }

    fun toggleVideosOnly() {
        savedStateHandle[KEY_VIDEOS_ONLY] = !videosOnly.value
    }

    fun runSearch() {
        savedStateHandle[KEY_SEARCHED_ONCE] = true
        activeSearch.value = SearchParams(
            query = query.value.trim().ifBlank { null },
            fourPlusOnly = fourPlusOnly.value,
            hideClutter = hideClutter.value,
            videosOnly = videosOnly.value,
            nonce = System.nanoTime(),
        )
    }

    companion object {
        private const val KEY_QUERY = "search_query"
        private const val KEY_FOUR_PLUS = "search_four_plus"
        private const val KEY_HIDE_CLUTTER = "search_hide_clutter"
        private const val KEY_VIDEOS_ONLY = "search_videos_only"
        private const val KEY_SEARCHED_ONCE = "search_once"

        fun factory(app: MirrormereApp): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(
                    modelClass: Class<T>,
                    extras: CreationExtras,
                ): T {
                    return SearchViewModel(extras.createSavedStateHandle(), app) as T
                }
            }
    }
}
