package com.example.pai_mobile.files

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.nio.file.Files

class FileOpenerTest {

    @Test
    fun onlyFilesUnderTheOpenFolderAreShared() {
        val cache = Files.createTempDirectory("cache").toFile()
        val open = File(cache, FileOpener.FOLDER).apply { mkdirs() }
        val inside = File(File(open, "doc_1").apply { mkdirs() }, "a.pdf").apply { writeText("x") }
        assertTrue(FileOpener.isInside(inside, open))
        assertFalse(FileOpener.isInside(File(cache, "token"), open))
        assertFalse(FileOpener.isInside(File(open, "../token"), open))
        assertFalse(FileOpener.isInside(open, open)) // the folder itself is not a file in it
        assertFalse(FileOpener.isInside(File(cache, "pai_open_other/a.pdf"), open)) // a name that only starts the same
    }

    @Test
    fun unknownTypesAreOfferedAsGenericBinary() {
        val known = mapOf("pdf" to "application/pdf")
        assertEquals("application/pdf", FileOpener.mimeFor("PDF") { known[it] })
        assertEquals("application/octet-stream", FileOpener.mimeFor("xyz") { known[it] })
        assertEquals("application/octet-stream", FileOpener.mimeFor("") { known[it] })
    }
}
