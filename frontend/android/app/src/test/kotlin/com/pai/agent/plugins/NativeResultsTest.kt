package com.pai.agent.plugins

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.security.MessageDigest

/** Plugin C ABI v2 result handling (PAI-PLG-016): typed JSON, blobs stored as files and replaced by descriptors. */
class NativeResultsTest {
    @get:Rule
    val tmp = TemporaryFolder()

    private fun store() = BlobStore(File(tmp.root, "blobs"))

    @Test
    fun `parameters keep their types as JSON`() {
        val json = NativeResults.toJson(mapOf("n" to 3, "f" to 1.5, "yes" to true, "list" to listOf(1, "a"), "nested" to mapOf("a" to 1)))
        val back = NativeResults.parse(json)!!
        assertEquals(3, back["n"])
        assertEquals(1.5, back["f"])
        assertEquals(true, back["yes"])
        assertEquals(listOf(1, "a"), back["list"])
        assertEquals(mapOf("a" to 1), back["nested"])
    }

    @Test
    fun `a typed result is returned as it is`() {
        val r = NativeResults.finish("""{"ok":true,"count":5,"names":["a"],"x":null}""", emptyArray(), emptyArray(), emptyArray(), store())
        assertEquals(true, r["ok"])
        assertEquals(5, r["count"])
        assertNull(r["x"])
    }

    @Test
    fun `a blob is stored and its reference replaced by a descriptor`() {
        val bytes = byteArrayOf(0, 1, 2, -1)
        val r = NativeResults.finish(
            """{"ok":true,"image":{"${'$'}blob":"frame"}}""", arrayOf("frame"), arrayOf("image/png"), arrayOf(bytes), store(),
        )
        @Suppress("UNCHECKED_CAST")
        val d = r["image"] as Map<String, Any?>
        assertEquals("frame", d["blob"])
        assertEquals("image/png", d["mime_type"])
        assertEquals(4, d["size"])
        assertEquals(MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it) }, d["sha256"])
        val file = File(d["path"] as String)
        assertTrue(file.name.endsWith(".png"))
        assertTrue(file.readBytes().contentEquals(bytes))
    }

    @Test
    fun `a reference to a blob that was not returned is a device error`() {
        val r = NativeResults.finish("""{"ok":true,"image":{"${'$'}blob":"nowhere"}}""", emptyArray(), emptyArray(), emptyArray(), store())
        assertEquals(false, r["ok"])
        assertEquals("device_error", r["error"])
    }

    @Test
    fun `a blob over the cap is refused`() {
        val big = ByteArray(NativeResults.MAX_BLOB_BYTES + 1)
        val r = NativeResults.finish("""{"ok":true,"d":{"${'$'}blob":"p"}}""", arrayOf("p"), arrayOf("application/octet-stream"), arrayOf(big), store())
        assertEquals("blob_too_large", r["error"])
        assertFalse(File(tmp.root, "blobs").listFiles()!!.any { it.name.startsWith("blob_") })
    }

    @Test
    fun `a failure result is passed on untouched`() {
        val r = NativeResults.finish("""{"ok":false,"error":"bad_parameter","message":"no"}""", emptyArray(), emptyArray(), emptyArray(), store())
        assertEquals("bad_parameter", r["error"])
    }

    @Test
    fun `text that is not JSON becomes a device error`() {
        assertEquals("device_error", NativeResults.finish("nope", emptyArray(), emptyArray(), emptyArray(), store())["error"])
    }

    @Test
    fun `old blob files are removed`() {
        var now = 1_000_000_000L
        val s = BlobStore(File(tmp.root, "b2"), maxAgeMs = 1000, clock = { now })
        val old = File(tmp.root, "b2/blob_old.bin").apply { writeBytes(byteArrayOf(1)); setLastModified(now - 5000) }
        s.prune()
        assertFalse(old.exists())
    }
}
