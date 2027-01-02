package com.pai.plugins.files

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File

class FileSearchTest {
    @get:Rule val tmp = TemporaryFolder()
    private lateinit var root: File
    private lateinit var denied: File
    private lateinit var ops: FileOps

    @Before fun setUp() {
        root = tmp.newFolder("root")
        denied = File(root, "private").apply { mkdirs() }
        File(denied, "secret.log").writeText("ERROR secret\n")
        File(root, "app.log").writeText(
            "2027-01-02 11:00:00 ERROR disk quota exceeded for user 7\n" +
                "2027-01-02 11:00:01 INFO ok\n" +
                "2027-01-02 11:00:02 ERROR disk quota exceeded for user 12\n" +
                "2027-01-02 11:00:03 ERROR connection to 10.0.0.7:5432 refused",
        )
        File(root, "bin.dat").writeBytes(byteArrayOf(0, 69, 82, 82, 79, 82))
        ops = FileOps(FileJail(listOf(root), listOf(denied)))
    }

    private fun grep(params: Map<String, Any?>, group: Boolean = false, path: File = root) =
        ops.grep(path.path, SearchQuery.from(params), group)

    private fun code(block: () -> Unit): String =
        try { block(); fail("expected a FilesError"); "" } catch (e: FilesError) { e.code }

    @Test fun `each kind of line is told once with its number and its first and last time`() {
        val out = grep(mapOf("pattern" to "ERROR"), group = true)
        val log = File(root.canonicalFile, "app.log").path
        assertEquals(
            "$log: 3 matching lines, 2 kinds\n" +
                "  2 times, 2027-01-02 11:00:00 to 2027-01-02 11:00:02, first in line 1: ERROR disk quota exceeded for user 7\n" +
                "  once, 2027-01-02 11:00:03, first in line 4: ERROR connection to 10.0.0.7:5432 refused\n",
            out["text"],
        )
        assertEquals(2, out["kinds"])
        assertEquals(3L, out["total_matches"])
        assertEquals(true, out["complete"])
        assertEquals(false, out["truncated"])
        assertEquals(1, out["files_skipped"])            // the binary file
    }

    @Test fun `every match is counted also when only some are returned`() {
        val out = grep(mapOf("pattern" to "error|refused", "regex" to true, "ignore_case" to true, "max_matches" to 1, "context" to 1),
            path = File(root, "app.log"))
        assertEquals("app.log:1: 2027-01-02 11:00:00 ERROR disk quota exceeded for user 7\n" +
            "app.log:2- 2027-01-02 11:00:01 INFO ok\n--\n", out["text"])
        assertEquals(1L, out["matches"])
        assertEquals(3L, out["total_matches"])
        assertEquals(true, out["truncated"])
    }

    @Test fun `a folder that is switched off and a link out of the folder are never read`() {
        val outside = tmp.newFile("outside.log").apply { writeText("ERROR outside\n") }
        java.nio.file.Files.createSymbolicLink(File(root, "link.log").toPath(), outside.toPath())
        val text = grep(mapOf("pattern" to "ERROR"))["text"] as String
        assertFalse(text.contains("secret"))
        assertFalse(text.contains("outside"))
        assertEquals("path_not_allowed", code { grep(mapOf("pattern" to "x"), path = denied) })
        assertEquals("path_not_allowed", code { ops.count(File(denied, "secret.log").path) })
        assertEquals("path_not_allowed", code { ops.count(outside.path) })
    }

    @Test fun `a pattern that cannot be stopped or read is refused`() {
        assertEquals("pattern_too_slow", grep(mapOf("pattern" to "(a+)+$", "regex" to true))["error"])
        assertEquals("bad_parameter", code { grep(mapOf("pattern" to "(", "regex" to true)) })
        assertEquals("bad_parameter", code { grep(mapOf("pattern" to "")) })
        assertEquals("bad_parameter", code { grep(mapOf("pattern" to "x", "max_files" to "many")) })
        assertEquals("bad_parameter", code { grep(mapOf("pattern" to "x", "sort" to "colour")) })
        assertEquals("file_not_found", code { grep(mapOf("pattern" to "x"), path = File(root, "no.log")) })
    }

    @Test fun `lines are counted as wc does and a last line without an end`() {
        assertEquals(4L, ops.count("app.log")["lines"])
        assertEquals("file_not_found", code { ops.count(root.path) })
        assertTrue((ops.count("app.log")["size"] as Long) > 100)
    }
}
