package app.mirrormere.android.data.local

import androidx.room.ColumnInfo
import androidx.room.Entity
import androidx.room.PrimaryKey

@Entity(tableName = "remote_keys")
data class RemoteKeyEntity(
    @PrimaryKey
    @ColumnInfo(name = "query_key") val queryKey: String,
    @ColumnInfo(name = "next_cursor") val nextCursor: String?,
    @ColumnInfo(name = "total_count") val totalCount: Int = 0,
    @ColumnInfo(name = "next_sort_order") val nextSortOrder: Int = 0,
    @ColumnInfo(name = "last_updated_ms") val lastUpdatedMs: Long = 0L,
)
