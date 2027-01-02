package app.mirrormere.android.data.paging

import androidx.paging.ExperimentalPagingApi
import androidx.paging.LoadType
import androidx.paging.PagingState
import androidx.paging.RemoteMediator
import androidx.room.withTransaction
import app.mirrormere.android.data.api.MirrormereApi
import app.mirrormere.android.data.local.AssetEntity
import app.mirrormere.android.data.local.MirrormereDatabase
import app.mirrormere.android.data.local.RemoteKeyEntity
import app.mirrormere.android.data.local.toEntity
import app.mirrormere.android.data.model.AssetSummary

/**
 * Storage abstraction used by [TimelineRemoteMediator] so both Room SQLite in production
 * and pure-JVM fakes in unit tests share the exact same pagination and offline-cache logic.
 */
interface TimelineCacheStore {
    suspend fun getRemoteKey(queryKey: String): RemoteKeyEntity?
    suspend fun replacePage(
        queryKey: String,
        items: List<AssetEntity>,
        remoteKey: RemoteKeyEntity,
    )
    suspend fun appendPage(
        items: List<AssetEntity>,
        remoteKey: RemoteKeyEntity,
    )
}

class RoomTimelineCacheStore(
    private val database: MirrormereDatabase,
) : TimelineCacheStore {
    private val dao = database.assetDao()

    override suspend fun getRemoteKey(queryKey: String): RemoteKeyEntity? {
        return dao.getRemoteKey(queryKey)
    }

    override suspend fun replacePage(
        queryKey: String,
        items: List<AssetEntity>,
        remoteKey: RemoteKeyEntity,
    ) {
        database.withTransaction {
            dao.clearByQueryKey(queryKey)
            dao.clearRemoteKey(queryKey)
            if (items.isNotEmpty()) {
                dao.upsertAll(items)
            }
            dao.upsertRemoteKey(remoteKey)
        }
    }

    override suspend fun appendPage(
        items: List<AssetEntity>,
        remoteKey: RemoteKeyEntity,
    ) {
        database.withTransaction {
            if (items.isNotEmpty()) {
                dao.insertMissing(items)
            }
            dao.upsertRemoteKey(remoteKey)
        }
    }
}

data class TimelineQuerySpec(
    val filterKey: String = "ALL",
    val flag: String? = null,
    val minRating: Int? = null,
    val mediaType: String? = null,
    val year: Int? = null,
) {
    val queryKey: String
        get() = "timeline:$filterKey:${year ?: "all"}"
}

@OptIn(ExperimentalPagingApi::class)
class TimelineRemoteMediator(
    private val query: TimelineQuerySpec,
    private val api: MirrormereApi,
    private val cacheStore: TimelineCacheStore,
    private val nowMs: () -> Long = { System.currentTimeMillis() },
) : RemoteMediator<Int, AssetEntity>() {

    override suspend fun initialize(): InitializeAction {
        // Always attempt background refresh on launch so fresh edits & new photos appear;
        // Room still emits previously cached rows immediately even if offline!
        return InitializeAction.LAUNCH_INITIAL_REFRESH
    }

    override suspend fun load(
        loadType: LoadType,
        state: PagingState<Int, AssetEntity>,
    ): MediatorResult {
        return try {
            val cursor: String?
            val startSortOrder: Int

            when (loadType) {
                LoadType.REFRESH -> {
                    cursor = null
                    startSortOrder = 0
                }
                LoadType.PREPEND -> {
                    return MediatorResult.Success(endOfPaginationReached = true)
                }
                LoadType.APPEND -> {
                    val existingKey = cacheStore.getRemoteKey(query.queryKey)
                    val nextCursor = existingKey?.nextCursor
                    if (nextCursor.isNullOrBlank()) {
                        return MediatorResult.Success(endOfPaginationReached = true)
                    }
                    cursor = nextCursor
                    startSortOrder = existingKey.nextSortOrder
                }
            }

            val pageSize = state.config.pageSize.coerceIn(30, 500)
            val response = api.listAssets(
                cursor = cursor,
                limit = pageSize,
                flag = query.flag,
                minRating = query.minRating,
                mediaType = query.mediaType,
                year = query.year,
            )

            val timestamp = nowMs()
            val entities = response.items.mapIndexed { index, summary: AssetSummary ->
                summary.toEntity(
                    queryKey = query.queryKey,
                    sortOrder = startSortOrder + index,
                    cachedAtMs = timestamp,
                )
            }
            val remoteKey = RemoteKeyEntity(
                queryKey = query.queryKey,
                nextCursor = response.nextCursor,
                totalCount = response.totalCount,
                nextSortOrder = startSortOrder + entities.size,
                lastUpdatedMs = timestamp,
            )

            if (loadType == LoadType.REFRESH) {
                cacheStore.replacePage(
                    queryKey = query.queryKey,
                    items = entities,
                    remoteKey = remoteKey,
                )
            } else {
                cacheStore.appendPage(
                    items = entities,
                    remoteKey = remoteKey,
                )
            }

            val endReached = response.nextCursor.isNullOrBlank() || response.items.isEmpty()
            MediatorResult.Success(endOfPaginationReached = endReached)
        } catch (e: Exception) {
            // Returning Error keeps previously cached Room rows visible for offline browsing.
            MediatorResult.Error(e)
        }
    }
}
