-keepattributes *Annotation*, Signature, InnerClasses, EnclosingMethod

# Kotlinx Serialization
-keep class app.mirrormere.android.data.model.** { *; }
-keepclassmembers class app.mirrormere.android.data.model.** {
    *** Companion;
    public *** serializer();
}
-keepclasseswithmembers class * {
    @kotlinx.serialization.Serializable <fields>;
}

# Retrofit / OkHttp
-keep interface app.mirrormere.android.data.api.MirrormereApi { *; }
-dontwarn okhttp3.**
-dontwarn okio.**
-dontwarn retrofit2.**
-dontwarn javax.annotation.**
-dontwarn org.codehaus.mojo.animal_sniffer.**

# Tink / EncryptedSharedPreferences
-dontwarn com.google.crypto.tink.**
-keep class com.google.crypto.tink.** { *; }

# Media3 ExoPlayer
-keep class androidx.media3.** { *; }
-dontwarn androidx.media3.**

# Room + Paging 3
-keep class * extends androidx.room.RoomDatabase
-keep @androidx.room.Entity class * { *; }
-keep class app.mirrormere.android.data.local.** { *; }
-dontwarn androidx.room.**
-dontwarn androidx.paging.**
