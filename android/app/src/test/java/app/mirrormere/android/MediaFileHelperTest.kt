package app.mirrormere.android

import app.mirrormere.android.data.api.MediaFileHelper
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.nio.file.Files

class MediaFileHelperTest {

    @Test
    fun sanitizeFilenameBlocksPathTraversalAndUnsafeCharacters() {
        assertEquals(
            "passwd.jpg",
            MediaFileHelper.sanitizeFilename("../../../etc/passwd", "photo_1", "jpg"),
        )
        assertEquals(
            "secret.png",
            MediaFileHelper.sanitizeFilename("..\\..\\windows\\secret.png", "photo_2", "jpg"),
        )
        assertEquals(
            "IMG_001.JPG",
            MediaFileHelper.sanitizeFilename("2026/Vacation/IMG_001.JPG", "photo_3", "jpg"),
        )
        assertEquals(
            "photo_4.webp",
            MediaFileHelper.sanitizeFilename("..", "photo_4", "webp"),
        )
        assertEquals(
            "photo_5.webp",
            MediaFileHelper.sanitizeFilename("   ", "photo_5", "webp"),
        )
        assertEquals(
            "photo_6.jpg",
            MediaFileHelper.sanitizeFilename("....", "photo_6", "jpg"),
        )
        val nulStripped = MediaFileHelper.sanitizeFilename("evil\u0000name.jpg", "photo_7", "jpg")
        assertFalse(nulStripped.contains('\u0000'))
        assertEquals("evilname.jpg", nulStripped)
    }

    @Test
    fun resolveSafeChildFileRejectsEscapingNames() {
        val tempDir = Files.createTempDirectory("mm_share_test").toFile()
        try {
            val safe = MediaFileHelper.resolveSafeChildFile(tempDir, "42_IMG_001.webp")
            assertEquals(File(tempDir.canonicalFile, "42_IMG_001.webp"), safe)

            var blockedTraversal = false
            try {
                MediaFileHelper.resolveSafeChildFile(tempDir, "../escape.jpg")
            } catch (_: SecurityException) {
                blockedTraversal = true
            }
            assertTrue("Expected SecurityException for ../escape.jpg", blockedTraversal)

            var blockedDotDot = false
            try {
                MediaFileHelper.resolveSafeChildFile(tempDir, "..")
            } catch (_: SecurityException) {
                blockedDotDot = true
            }
            assertTrue("Expected SecurityException for ..", blockedDotDot)
        } finally {
            tempDir.deleteRecursively()
        }
    }

    @Test
    fun infersTrueMimeTypeFromContentTypeAndExtensions() {
        assertEquals("image/webp", MediaFileHelper.inferMimeType("image/webp", "DSC0123.ARW", false))
        assertEquals("image/png", MediaFileHelper.inferMimeType("image/png; charset=binary", "shot.jpg", false))
        assertEquals("image/jpeg", MediaFileHelper.inferMimeType("image/jpg", "IMG_1.JPG", false))
        assertEquals("image/heic", MediaFileHelper.inferMimeType("application/octet-stream", "IMG_1234.HEIC", false))
        assertEquals("image/x-adobe-dng", MediaFileHelper.inferMimeType(null, "RAW_001.DNG", false))
        assertEquals("image/x-sony-arw", MediaFileHelper.inferMimeType(null, "DSC01234.ARW", false))
        assertEquals("image/x-canon-cr3", MediaFileHelper.inferMimeType(null, "IMG_9999.CR3", false))
        assertEquals("image/png", MediaFileHelper.inferMimeType(null, "diagram.png", false))
        assertEquals("video/quicktime", MediaFileHelper.inferMimeType(null, "clip.MOV", true))
        assertEquals("video/mp4", MediaFileHelper.inferMimeType(null, "unknown_video", true))
        assertEquals("image/jpeg", MediaFileHelper.inferMimeType(null, "unknown_photo", false))
    }

    @Test
    fun alignsFilenameExtensionToMatchActualDownloadedBytes() {
        assertEquals(
            "DSC0123.webp",
            MediaFileHelper.alignFilenameExtension("DSC0123.ARW", "image/webp"),
        )
        assertEquals(
            "IMG_001.webp",
            MediaFileHelper.alignFilenameExtension("IMG_001.JPG", "image/webp"),
        )
        assertEquals(
            "IMG_001.JPG",
            MediaFileHelper.alignFilenameExtension("IMG_001.JPG", "image/jpeg"),
        )
        assertEquals(
            "screen.png",
            MediaFileHelper.alignFilenameExtension("screen.png", "image/png"),
        )
        assertEquals(
            "clip.mov",
            MediaFileHelper.alignFilenameExtension("clip.mov", "video/quicktime"),
        )
        assertEquals(
            "clip.mp4",
            MediaFileHelper.alignFilenameExtension("clip.mov", "video/mp4"),
        )
    }
}
