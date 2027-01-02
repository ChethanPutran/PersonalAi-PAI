package com.pai.plugins.files

import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Test

class FilesPluginTest {
    @Test fun `declares the capabilities of the desktop files plugin and needs no Android permission`() {
        val p = FilesPlugin()
        assertEquals(setOf("files.list", "files.read", "files.write", "files.stat", "files.delete", "files.copy", "files.move",
            "files.grep", "files.grep_groups", "files.count"), p.capabilities.toSet())
        assertEquals(emptyList<String>(), p.permissions)
    }

    @Test fun `the camelCase names of older plans are still understood and the new names win`() {
        val merged = LegacyNames.apply(mapOf("maxBytes" to 10, "createDirs" to false, "create_dirs" to true, "path" to "a"))
        assertEquals(10, merged["max_bytes"]); assertEquals(true, merged["create_dirs"]); assertEquals("a", merged["path"])
        assertEquals(false, merged.containsKey("maxBytes")); assertEquals(false, merged.containsKey("createDirs"))
    }

    @Test fun `before attach it fails readably`() = runBlocking {
        val r = FilesPlugin().invoke("files.list", mapOf("path" to "."))
        assertEquals(false, r["ok"]); assertEquals("no_context_attached", r["error"])
    }

    @Test fun `binary is refused on Android, not ignored`() = runBlocking {
        val plugin = FilesPlugin()
        plugin.allFilesAccess = { true }
        plugin.build(mapOf("allowedPaths" to listOf(System.getProperty("java.io.tmpdir"))))
        val r = plugin.invoke("files.read", mapOf("path" to "x", "binary" to true))
        assertEquals(false, r["ok"]); assertEquals("unsupported_parameter", r["error"])
    }
}
