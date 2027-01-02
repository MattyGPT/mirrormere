package app.mirrormere.android.data.local

import androidx.room.ColumnInfo
import androidx.room.Dao
import androidx.room.Entity
import androidx.room.Insert
import androidx.room.OnConflictStrategy
import androidx.room.PrimaryKey
import androidx.room.Query

/**
 * Pure-Kotlin snapshot of an in-flight resumable chunked upload session so multi-GB
 * 4K videos resume from the server's `received_bytes` offset after interruption.
 */
data class PersistedUploadSession(
    val sessionKey: String,
    val sessionId: String,
    val filename: String,
    val sha256: String,
    val totalBytes: Long,
    val chunkSize: Int,
    val receivedBytes: Long = 0L,
    val updatedAtMs: Long = System.currentTimeMillis(),
)

interface UploadSessionStore {
    suspend fun getSession(sessionKey: String): PersistedUploadSession?
    suspend fun saveSession(session: PersistedUploadSession)
    suspend fun deleteSession(sessionKey: String)
}

@Entity(tableName = "upload_sessions")
data class UploadSessionEntity(
    @PrimaryKey
    @ColumnInfo(name = "session_key") val sessionKey: String,
    @ColumnInfo(name = "session_id") val sessionId: String,
    val filename: String,
    val sha256: String,
    @ColumnInfo(name = "total_bytes") val totalBytes: Long,
    @ColumnInfo(name = "chunk_size") val chunkSize: Int,
    @ColumnInfo(name = "received_bytes") val receivedBytes: Long = 0L,
    @ColumnInfo(name = "updated_at_ms") val updatedAtMs: Long = 0L,
)

fun UploadSessionEntity.toModel(): PersistedUploadSession = PersistedUploadSession(
    sessionKey = sessionKey,
    sessionId = sessionId,
    filename = filename,
    sha256 = sha256,
    totalBytes = totalBytes,
    chunkSize = chunkSize,
    receivedBytes = receivedBytes,
    updatedAtMs = updatedAtMs,
)

fun PersistedUploadSession.toEntity(): UploadSessionEntity = UploadSessionEntity(
    sessionKey = sessionKey,
    sessionId = sessionId,
    filename = filename,
    sha256 = sha256,
    totalBytes = totalBytes,
    chunkSize = chunkSize,
    receivedBytes = receivedBytes,
    updatedAtMs = updatedAtMs,
)

@Dao
interface UploadSessionDao {
    @Query("SELECT * FROM upload_sessions WHERE session_key = :sessionKey LIMIT 1")
    suspend fun getByKey(sessionKey: String): UploadSessionEntity?

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun upsert(entity: UploadSessionEntity)

    @Query("DELETE FROM upload_sessions WHERE session_key = :sessionKey")
    suspend fun deleteByKey(sessionKey: String)

    @Query("DELETE FROM upload_sessions")
    suspend fun clearAll()
}

class RoomUploadSessionStore(
    private val dao: UploadSessionDao,
) : UploadSessionStore {
    override suspend fun getSession(sessionKey: String): PersistedUploadSession? {
        return dao.getByKey(sessionKey)?.toModel()
    }

    override suspend fun saveSession(session: PersistedUploadSession) {
        dao.upsert(session.toEntity())
    }

    override suspend fun deleteSession(sessionKey: String) {
        dao.deleteByKey(sessionKey)
    }
}
