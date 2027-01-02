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

class FileOpsTest {
    @get:Rule val tmp = TemporaryFolder()
    private lateinit var root: File
    private lateinit var ops: FileOps

    @Before fun setUp() { root = tmp.newFolder("root"); ops = FileOps(FileJail(listOf(root))) }

    private fun code(block: () -> Unit): String =
        try { block(); fail("expected a FilesError"); "" } catch (e: FilesError) { e.code }

    @Test fun `relative and absolute paths resolve inside the root`() {
        ops.write("a.txt", "hi", false, true)
        assertEquals("hi", ops.read(File(root, "a.txt").absolutePath, 100)["text"])
        assertEquals("hi", ops.read("a.txt", 100)["text"])
    }

    @Test fun `paths that leave the root are refused everywhere`() {
        val outside = tmp.newFile("secret.txt").apply { writeText("x") }
        for (p in listOf("../secret.txt", outside.absolutePath, "/etc/passwd", "a/../../secret.txt", "")) {
            assertTrue(p, code { ops.read(p, 10) } in setOf("path_not_allowed", "bad_parameter"))
            assertTrue(p, code { ops.write(p, "x", false, true) } in setOf("path_not_allowed", "bad_parameter"))
            assertTrue(p, code { ops.delete(p, true) } in setOf("path_not_allowed", "bad_parameter"))
        }
        assertEquals("path_not_allowed", code { ops.copy("a", outside.absolutePath, true) })
        assertEquals("path_not_allowed", code { ops.move(outside.absolutePath, "b", true) })
        assertEquals("x", outside.readText())
    }

    @Test fun `a symlink out of the root cannot be followed`() {
        val outside = tmp.newFolder("outside"); File(outside, "s.txt").writeText("secret")
        java.nio.file.Files.createSymbolicLink(File(root, "link").toPath(), outside.toPath())
        assertEquals("path_not_allowed", code { ops.read("link/s.txt", 100) })
        ops.write("d/x.txt", "1", false, true)
        val listed = ops.list(".", true, 100)["entries"] as List<*>
        assertFalse(listed.any { it.toString().contains("s.txt") })   // recursion does not enter it
    }

    @Test fun `write is atomic, can append and refuses to create folders unasked`() {
        assertEquals("parent_missing", code { ops.write("new/dir/a.txt", "x", false, false) })
        ops.write("new/dir/a.txt", "one", false, true)
        ops.write("new/dir/a.txt", "two", true, true)
        assertEquals("onetwo", ops.read("new/dir/a.txt", 100)["text"])
        assertEquals(listOf("a.txt"), File(root, "new/dir").list()!!.toList())   // no leftover .part file
    }

    @Test fun `read caps the size, reports truncation and refuses binary`() {
        File(root, "big.txt").writeText("a".repeat(1000))
        val r = ops.read("big.txt", 100)
        assertEquals(100, (r["text"] as String).length); assertEquals(true, r["truncated"])
        File(root, "bin").writeBytes(byteArrayOf(0xff.toByte(), 0xfe.toByte(), 0, 1, 2, 3))
        assertEquals("not_text", code { ops.read("bin", 100) })
        assertEquals("not_found", code { ops.read("missing", 100) })
        assertEquals("not_a_file", code { ops.read(".", 100) })
    }

    @Test fun `list sorts, limits and flags truncation`() {
        for (n in listOf("b", "a", "c")) ops.write("$n.txt", n, false, true)
        val r = ops.list(".", false, 2)
        assertEquals(listOf("a.txt", "b.txt"), r["entries"])
        assertEquals(listOf("a.txt", "b.txt"), (r["items"] as List<*>).map { (it as Map<*, *>)["name"] })
        assertEquals(2, r["count"])
        assertEquals(true, r["truncated"])
        assertEquals("not_a_directory", code { ops.list("a.txt", false, 10) })
    }

    @Test fun `stat reports missing files without failing`() {
        assertEquals(false, ops.stat("nope")["exists"])
        ops.write("f.txt", "12345", false, true)
        val s = ops.stat("f.txt"); assertEquals(true, s["exists"]); assertEquals(5L, s["size"]); assertEquals("file", s["type"])
        assertEquals(true, s["is_file"]); assertEquals(false, s["is_dir"])
        assertTrue((s["modified"] as String).matches(Regex("""\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ""")))
        assertEquals(File(root, "f.txt").lastModified() / 1000, s["modified_epoch"])
        assertEquals(true, ops.stat(".")["is_dir"])
    }

    @Test fun `delete protects the root and non-empty folders`() {
        ops.write("d/a.txt", "x", false, true)
        assertEquals("path_not_allowed", code { ops.delete(".", true) })
        assertEquals("path_not_allowed", code { ops.delete(root.absolutePath, true) })
        assertEquals("not_empty", code { ops.delete("d", false) })
        ops.delete("d", true); assertFalse(File(root, "d").exists())
        assertEquals("not_found", code { ops.delete("d", true) })
    }

    @Test fun `copy and move do not overwrite unless asked and keep the content`() {
        ops.write("a.txt", "A", false, true); ops.write("b.txt", "B", false, true)
        assertEquals("destination_exists", code { ops.copy("a.txt", "b.txt", false) })
        ops.copy("a.txt", "b.txt", true); assertEquals("A", File(root, "b.txt").readText())
        ops.move("a.txt", "sub/c.txt", false)
        assertFalse(File(root, "a.txt").exists()); assertEquals("A", File(root, "sub/c.txt").readText())
        ops.write("dir/x.txt", "X", false, true)
        assertEquals("bad_parameter", code { ops.copy("dir", "dir/inner", false) })
        assertEquals("bad_parameter", code { ops.move("dir", "dir/inner", false) })
        assertEquals("path_not_allowed", code { ops.move(".", "z", true) })
    }

    @Test fun `list filters and sorts on the device like the desktop and server plugins`() {
        ops.write("small.log", "x", false, true)
        ops.write("big.log", "x".repeat(500), false, true)
        ops.write("mid.LOG", "x".repeat(50), false, true)
        ops.write("note.txt", "x".repeat(900), false, true)
        ops.write("sub/inner.log", "y", false, true)
        File(root, "small.log").setLastModified(1_000_000_000_000L)          // 2001-09-09
        val top = ops.list(".", false, 2, ListQuery(sort = "size", pattern = "*.log", type = "file"))
        assertEquals(listOf("big.log", "mid.LOG"), top["entries"])                 // pattern is case-insensitive, desc first
        assertEquals(true, top["truncated"])
        val items = top["items"] as List<*>
        assertEquals(500L, (items[0] as Map<*, *>)["size"]); assertEquals("file", (items[0] as Map<*, *>)["kind"])
        assertTrue((top["details"] as String).startsWith("big.log\tfile\t500\t"))
        assertEquals(listOf("sub"), ops.list(".", false, 10, ListQuery(type = "dir"))["entries"])
        assertEquals(listOf("big.log", "mid.LOG", "note.txt"),
            ops.list(".", false, 10, ListQuery(minSize = 10, maxSize = 900, sort = "name"))["entries"])
        assertEquals(listOf("small.log"),
            ops.list(".", false, 10, ListQuery(modifiedBeforeMs = Times.parse("2002-01-01")))["entries"])
        val recursive = ops.list(".", true, 10, ListQuery(pattern = "inner*")) ["entries"] as List<*>
        assertEquals(listOf(File(File(root, "sub").canonicalFile, "inner.log").path), recursive)
        assertEquals(listOf("big.log", "mid.LOG", "note.txt", "small.log", "sub"), ops.list(".", false, 10)["entries"])
    }

    @Test fun `list refuses malformed filters`() {
        assertEquals("bad_parameter", code { ListQuery.from(mapOf("sort" to "colour")) })
        assertEquals("bad_parameter", code { ListQuery.from(mapOf("order" to "up")) })
        assertEquals("bad_parameter", code { ListQuery.from(mapOf("type" to "link")) })
        assertEquals("bad_parameter", code { ListQuery.from(mapOf("min_size" to "big")) })
        assertEquals("bad_parameter", code { ListQuery.from(mapOf("modified_after" to "last tuesday")) })
        assertEquals(1_764_547_200_000L, Times.parse("2025-12-01"))
        assertEquals(1_764_585_000_000L, Times.parse("2025-12-01T10:30:00Z"))
        assertEquals(5_000L, Times.parse(5)); assertEquals(5_000L, Times.parse("5"))
        assertEquals("2025-12-01T10:30:00Z", Times.iso(1_764_585_000_000L))
        assertTrue(ListQuery.globToRegex("*.[ch]").matches("a.c")); assertFalse(ListQuery.globToRegex("*.[!ch]").matches("a.c"))
        assertTrue(ListQuery.globToRegex("a?.txt").matches("ab.txt")); assertFalse(ListQuery.globToRegex("a.txt").matches("abtxt"))
    }

    @Test fun `read returns content and reads parts of a big file`() {
        ops.write("log.txt", (1..10).joinToString("") { "line$it\n" }, false, true)
        val whole = ops.read("log.txt", 1000)
        assertEquals(whole["text"], whole["content"]); assertEquals(false, whole["truncated"])
        val tail = ops.read("log.txt", 1000, ReadPart(tail = 2))
        assertEquals("line9\nline10\n", tail["content"]); assertEquals(true, tail["part"]); assertEquals(13, tail["returned_bytes"])
        assertEquals("line1\nline2\n", ops.read("log.txt", 1000, ReadPart(head = 2))["content"])
        assertEquals("ne3", ops.read("log.txt", 1000, ReadPart(offset = 14, length = 3))["content"])
        val cut = ops.read("log.txt", 4, ReadPart(head = 3))
        assertEquals("line", cut["content"]); assertEquals(true, cut["truncated"])
        assertEquals("", ops.read("log.txt", 1000, ReadPart(tail = 0))["content"])
        assertEquals("bad_parameter", code { ops.read("log.txt", 1000, ReadPart(head = 1, tail = 1)) })
        assertEquals("bad_parameter", code { ReadPart.from(mapOf("head" to -1)) })
        File(root, "bin").writeBytes(byteArrayOf(65, 0, 66, 10))
        assertEquals("not_text", code { ops.read("bin", 100, ReadPart(head = 1)) })
    }
}
