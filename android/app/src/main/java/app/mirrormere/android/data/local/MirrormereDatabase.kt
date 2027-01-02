package app.mirrormere.android.data.local

import android.content.Context
import androidx.room.Database
import androidx.room.Room
import androidx.room.RoomDatabase

@Database(
    entities = [
        AssetEntity::class,
        RemoteKeyEntity::class,
        UploadSessionEntity::class,
    ],
    version = 1,
    exportSchema = false,
)
abstract class MirrormereDatabase : RoomDatabase() {
    abstract fun assetDao(): AssetDao
    abstract fun uploadSessionDao(): UploadSessionDao

    companion object {
        private const val DB_NAME = "mirrormere_cache_v5.db"

        @Volatile
        private var instance: MirrormereDatabase? = null

        fun getInstance(context: Context): MirrormereDatabase {
            return instance ?: synchronized(this) {
                instance ?: Room.databaseBuilder(
                    context.applicationContext,
                    MirrormereDatabase::class.java,
                    DB_NAME,
                )
                    .fallbackToDestructiveMigration()
                    .build()
                    .also { instance = it }
            }
        }
    }
}
