package app.mirrormere.android.data.local

import androidx.paging.PagingSource
import androidx.room.Dao
import androidx.room.Insert
import androidx.room.OnConflictStrategy
import androidx.room.Query
import kotlinx.coroutines.flow.Flow

@Dao
interface AssetDao {
    @Query("SELECT * FROM cached_assets WHERE query_key = :queryKey ORDER BY sort_order ASC")
    fun pagingSource(queryKey: String): PagingSource<Int, AssetEntity>

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun upsertAll(items: List<AssetEntity>)

    @Insert(onConflict = OnConflictStrategy.IGNORE)
    suspend fun insertMissing(items: List<AssetEntity>)

    @Query("DELETE FROM cached_assets WHERE query_key = :queryKey")
    suspend fun clearByQueryKey(queryKey: String)

    @Query("DELETE FROM cached_assets")
    suspend fun clearAllAssets()

    @Query("SELECT COUNT(*) FROM cached_assets WHERE query_key = :queryKey")
    suspend fun countByQueryKey(queryKey: String): Int

    @Query("UPDATE cached_assets SET rating = :rating WHERE asset_id IN (:assetIds)")
    suspend fun updateRating(assetIds: List<Long>, rating: Int)

    @Query("UPDATE cached_assets SET flag = :flag WHERE asset_id IN (:assetIds)")
    suspend fun updateFlag(assetIds: List<Long>, flag: String)

    @Query("DELETE FROM cached_assets WHERE asset_id IN (:assetIds)")
    suspend fun deleteByAssetIds(assetIds: List<Long>)

    @Query("SELECT * FROM remote_keys WHERE query_key = :queryKey LIMIT 1")
    suspend fun getRemoteKey(queryKey: String): RemoteKeyEntity?

    @Query("SELECT total_count FROM remote_keys WHERE query_key = :queryKey LIMIT 1")
    fun observeTotalCount(queryKey: String): Flow<Int?>

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun upsertRemoteKey(key: RemoteKeyEntity)

    @Query("DELETE FROM remote_keys WHERE query_key = :queryKey")
    suspend fun clearRemoteKey(queryKey: String)

    @Query("DELETE FROM remote_keys")
    suspend fun clearAllRemoteKeys()
}
