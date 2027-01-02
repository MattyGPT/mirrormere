package app.mirrormere.android.data.paging

import androidx.paging.PagingSource
import androidx.paging.PagingState
import app.mirrormere.android.data.model.AssetSummary

data class CursorAssetPage(
    val items: List<AssetSummary>,
    val nextCursor: String?,
    val totalCount: Int = 0,
    val queryMs: Double? = null,
)

/**
 * Infinite keyset cursor PagingSource shared by Hybrid Search, People drill-down,
 * Collections/Albums drill-down, and Map co-located photo browsing (zero 90/120 caps).
 */
class CursorAssetPagingSource(
    private val fetchPage: suspend (cursor: String?, limit: Int) -> CursorAssetPage,
    private val onFirstPageMeta: ((totalCount: Int, queryMs: Double?) -> Unit)? = null,
) : PagingSource<String, AssetSummary>() {

    override fun getRefreshKey(state: PagingState<String, AssetSummary>): String? = null

    override suspend fun load(params: LoadParams<String>): LoadResult<String, AssetSummary> {
        return try {
            val cursor = params.key
            val limit = params.loadSize.coerceIn(30, 500)
            val page = fetchPage(cursor, limit)
            if (cursor == null) {
                onFirstPageMeta?.invoke(page.totalCount, page.queryMs)
            }
            val nextKey = page.nextCursor?.takeIf { it.isNotBlank() && page.items.isNotEmpty() }
            LoadResult.Page(
                data = page.items,
                prevKey = null,
                nextKey = nextKey,
            )
        } catch (e: Exception) {
            LoadResult.Error(e)
        }
    }
}

data class OffsetAssetPage(
    val items: List<AssetSummary>,
    val total: Int,
    val hasMore: Boolean,
    val nextOffset: Int?,
)

/**
 * Infinite offset PagingSource used by Folder browsing (`/api/folders/assets`),
 * eliminating the previous 120-item truncation cap.
 */
class OffsetAssetPagingSource(
    private val fetchPage: suspend (offset: Int, limit: Int) -> OffsetAssetPage,
    private val onTotalKnown: ((total: Int) -> Unit)? = null,
) : PagingSource<Int, AssetSummary>() {

    override fun getRefreshKey(state: PagingState<Int, AssetSummary>): Int? = null

    override suspend fun load(params: LoadParams<Int>): LoadResult<Int, AssetSummary> {
        return try {
            val offset = params.key ?: 0
            val limit = params.loadSize.coerceIn(30, 500)
            val page = fetchPage(offset, limit)
            if (offset == 0) {
                onTotalKnown?.invoke(page.total)
            }
            val computedNext = when {
                !page.hasMore || page.items.isEmpty() -> null
                page.nextOffset != null && page.nextOffset > offset -> page.nextOffset
                else -> offset + page.items.size
            }
            LoadResult.Page(
                data = page.items,
                prevKey = if (offset <= 0) null else (offset - limit).coerceAtLeast(0),
                nextKey = computedNext,
            )
        } catch (e: Exception) {
            LoadResult.Error(e)
        }
    }
}
