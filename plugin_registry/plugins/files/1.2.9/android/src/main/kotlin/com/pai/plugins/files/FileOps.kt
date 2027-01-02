package com.pai.plugins.files

import java.io.File
import java.nio.charset.CodingErrorAction
import java.nio.file.Files
import java.nio.file.StandardCopyOption

/** The file operations, on plain java.io so they are unit tested on the JVM. */
internal class FileOps(private val jail: FileJail) {

    companion object {
        const val DEFAULT_READ = 1L shl 20            // 1 MB
        const val MAX_READ = 10L shl 20               // 10 MB hard cap
        const val MAX_WRITE = 10L shl 20
        const val MAX_LIST = 5000
        const val MAX_SCAN = 100000        // entries looked at when sorting or filtering
    }

    private fun entry(f: File) = mapOf(
        "path" to f.path, "name" to f.name, "type" to if (f.isDirectory) "dir" else "file",
        "size" to if (f.isFile) f.length() else 0L, "modified_ms" to f.lastModified())

    /** One listed entry: [label] is the name in the folder, or the full path when the listing is recursive. */
    private class Row(val label: String, val name: String, val kind: String, val size: Long, val mtimeMs: Long)

    /**
     * Folder listing with the same parameters as the desktop and server files plugins (one contract, PAI-ORCH-034 4.7):
     * [query] filters (pattern, type, sizes, modified times) and sorts on the device, so "the 3 largest logs" is ONE call.
     * `entries` are the names (a path when recursive), `items` the same rows as objects, `details` one tab line each.
     */
    fun list(path: String, recursive: Boolean, limit: Int, query: ListQuery = ListQuery()): Map<String, Any?> {
        val dir = jail.resolve(path)
        if (!dir.isDirectory) throw FilesError("not_a_directory", "That is not a folder")
        val max = limit.coerceIn(1, MAX_LIST)
        // Without a sort or a bound the first `limit` entries (by name) are enough; with one every entry is looked at.
        val keepAll = query.sort != null || query.hasBounds
        val cap = if (keepAll) MAX_SCAN else max
        val rows = ArrayList<Row>()
        var truncated = false
        fun walk(d: File) {
            val children = d.listFiles()?.sortedBy { it.name } ?: return
            for (c in children) {
                if (truncated) return
                // Folders switched off in the settings (and links that lead out of the roots) are not shown at all.
                val canon = c.canonicalFile
                if (!jail.inside(canon)) continue
                val row = Row(if (recursive) c.path else c.name, c.name, if (c.isDirectory) "dir" else "file",
                    if (c.isFile) c.length() else 0L, c.lastModified())
                if (query.accepts(row.name, row.kind, row.size, row.mtimeMs)) {
                    if (rows.size >= cap) { truncated = true; return }
                    rows += row
                }
                if (recursive && c.isDirectory) walk(c)
            }
        }
        walk(dir)
        var shown: List<Row> = rows
        if (keepAll) {
            shown = query.sorted(rows, { it.name }, { it.kind }, { it.size }, { it.mtimeMs })
            if (shown.size > max) { shown = shown.take(max); truncated = true }
        }
        val details = StringBuilder()
        for (r in shown) details.append(r.label).append('\t').append(r.kind).append('\t').append(r.size).append('\t')
            .append(Times.iso(r.mtimeMs)).append('\n')
        return mapOf(
            "ok" to true, "path" to dir.path, "count" to shown.size, "truncated" to truncated,
            "entries" to shown.map { it.label },
            "details" to details.toString(),
            "items" to shown.map { mapOf("name" to it.label, "kind" to it.kind, "size" to it.size, "modified" to Times.iso(it.mtimeMs)) },
        )
    }

    /** A whole text file (up to [maxBytes]), or one part of it: see [readPart]. */
    fun read(path: String, maxBytes: Long, part: ReadPart = ReadPart()): Map<String, Any?> {
        val f = jail.resolve(path)
        if (!f.exists()) throw FilesError("not_found", "No such file")
        if (!f.isFile) throw FilesError("not_a_file", "That is a folder, not a file")
        val limit = maxBytes.coerceIn(1, MAX_READ)
        if (part.any) return readPart(f, limit, part)
        val size = f.length()
        val n = minOf(size, limit).toInt()
        val bytes = ByteArray(n)
        f.inputStream().use { var off = 0; while (off < n) { val r = it.read(bytes, off, n - off); if (r < 0) break; off += r } }
        // Decode as UTF-8 and refuse binary: sending raw bytes as "text" would be garbage to the assistant.
        val decoder = Charsets.UTF_8.newDecoder().onMalformedInput(CodingErrorAction.REPORT).onUnmappableCharacter(CodingErrorAction.REPORT)
        val text = try { decoder.decode(java.nio.ByteBuffer.wrap(bytes)).toString() } catch (e: Exception) {
            if (size > limit) String(bytes, Charsets.UTF_8) // a multi-byte char cut at the limit: keep what decodes
            else throw FilesError("not_text", "That file is not text")
        }
        // `content` is the contract's name (desktop and server); `text` is the pre-1.2.8 name, kept for one version.
        return mapOf("ok" to true, "path" to f.path, "content" to text, "text" to text, "size" to size,
            "truncated" to (size > limit))
    }

    /** Regular files under [root], by name, at most [MAX_SCAN]: no link is followed and a denied folder is not entered. */
    private fun filesUnder(root: File, glob: Regex?): List<File> {
        if (root.isFile) return listOf(root)
        val out = ArrayList<File>()
        val stack = ArrayDeque<File>().apply { add(root) }
        while (stack.isNotEmpty()) {
            val here = stack.removeLast()
            for (child in here.listFiles()?.sortedBy { it.name }.orEmpty()) {
                if (child.canonicalFile.path != File(here, child.name).path || !jail.inside(child)) continue
                if (child.isDirectory) stack.add(child)
                else if (child.isFile && (glob == null || glob.matches(child.name.lowercase()))) {
                    if (out.size >= MAX_SCAN) return out
                    out.add(child)
                }
            }
        }
        return out
    }

    /** files.grep and files.grep_groups ([group]): the search itself is in [FileSearch]. */
    fun grep(path: String, query: SearchQuery, group: Boolean): Map<String, Any?> {
        val root = jail.resolve(path)
        if (!root.exists()) throw FilesError("file_not_found", "That path does not exist.")
        val matcher = Matcher.of(query.pattern, query.regex, query.ignoreCase) ?: return mapOf(
            "ok" to false, "error" to "pattern_too_slow", "message" to "That regular expression takes too long to match.",
            "hint" to "Use a simpler pattern, or search for plain text (regex: false).")
        var files = filesUnder(root, query.glob?.let { ListQuery.globToRegex(it.lowercase()) })
        val descending = query.direction == "desc"
        if (query.sort == "size" || query.sort == "modified") {       // choose the files here: "the 3 largest logs" is one call
            val key: (File) -> Long = if (query.sort == "size") File::length else File::lastModified
            val byKey = if (descending) compareByDescending<File> { key(it) } else compareBy<File> { key(it) }
            files = files.sortedWith(byKey.thenBy { it.path })
        } else if (query.sort == "name" && descending) {
            files = files.sortedByDescending { it.path }
        }
        query.maxFiles?.let { files = files.take(it) }
        return FileSearch(files, root, query, matcher, group).run()
    }

    fun count(path: String): Map<String, Any?> {
        val f = jail.resolve(path)
        if (!f.isFile) throw FilesError("file_not_found", "That is not a file that exists.")
        return try { FileSearch.count(f) } catch (e: java.io.IOException) {
            throw FilesError("permission_denied", "PAI may not read that file.")
        }
    }

    /** `head` / `tail` lines or `offset` + `length` bytes of a file, never reading the rest (as files_server does). */
    private fun readPart(f: File, maxBytes: Long, part: ReadPart): Map<String, Any?> {
        if (part.conflicting) throw FilesError("bad_parameter", "Use only one of head, tail, or offset with length")
        val size = f.length()
        var data: ByteArray
        java.io.RandomAccessFile(f, "r").use { raf ->
            data = when {
                part.tail != null -> {
                    val tail = part.tail
                    var pos = size
                    var buf = ByteArray(0)
                    while (pos > 0 && buf.count { it == '\n'.code.toByte() } <= tail && buf.size < maxBytes) {
                        val step = minOf(65536L, pos).toInt()
                        pos -= step
                        val chunk = ByteArray(step)
                        raf.seek(pos); raf.readFully(chunk)
                        buf = chunk + buf
                    }
                    if (tail == 0) ByteArray(0) else lastLines(buf, tail)
                }
                part.head != null -> {
                    val out = java.io.ByteArrayOutputStream()
                    var lines = 0
                    // Whole lines, as files_server does: stop after the head-th line, or after the line that reached
                    // max_bytes (cut below and reported as truncated); a single line longer than that stops early.
                    while (lines < part.head) {
                        val b = raf.read()
                        if (b < 0) break
                        out.write(b)
                        if (b == '\n'.code) { lines++; if (out.size() >= maxBytes) break }
                        else if (out.size() > maxBytes) break
                    }
                    out.toByteArray()
                }
                else -> {
                    val start = minOf(part.offset ?: 0L, size)
                    val want = minOf(part.length ?: maxBytes, maxBytes, size - start).toInt()
                    val chunk = ByteArray(want)
                    raf.seek(start); raf.readFully(chunk)
                    chunk
                }
            }
        }
        val truncated = data.size > maxBytes
        if (truncated) data = if (part.tail != null) data.copyOfRange(data.size - maxBytes.toInt(), data.size) else data.copyOf(maxBytes.toInt())
        if (data.any { it == 0.toByte() }) throw FilesError("not_text", "That file is not text")
        val text = String(data, Charsets.UTF_8)
        return mapOf("ok" to true, "path" to f.path, "size" to size, "content" to text, "text" to text, "encoding" to "raw",
            "part" to true, "returned_bytes" to data.size, "truncated" to truncated)
    }

    /** The last [n] lines of [buf] (a line is kept with its newline). */
    private fun lastLines(buf: ByteArray, n: Int): ByteArray {
        val nl = '\n'.code.toByte()
        // Skip a final newline so it does not count as an empty last line, as Python's splitlines does.
        val end = buf.size
        var seen = 0
        var i = if (end > 0 && buf[end - 1] == nl) end - 2 else end - 1
        while (i >= 0) {
            if (buf[i] == nl) { seen++; if (seen == n) return buf.copyOfRange(i + 1, end) }
            i--
        }
        return buf
    }

    fun write(path: String, text: String, append: Boolean, createDirs: Boolean): Map<String, Any?> {
        jail.requireWritable()
        val f = jail.resolve(path)
        val bytes = text.toByteArray(Charsets.UTF_8)
        if (bytes.size > MAX_WRITE) throw FilesError("too_large", "That is too large to write in one go (10 MB limit)")
        if (f.isDirectory) throw FilesError("not_a_file", "That is a folder, not a file")
        val parent = f.parentFile ?: throw FilesError("path_not_allowed", "That path is not valid")
        if (!parent.exists()) {
            if (!createDirs) throw FilesError("parent_missing", "The folder does not exist (set create_dirs to create it)")
            if (!parent.mkdirs() && !parent.isDirectory) throw FilesError("write_failed", "The folder could not be created")
        }
        if (append) {
            f.appendBytes(bytes)
        } else {                                     // write beside, then rename: a crash never leaves half a file
            val tmp = File(parent, f.name + ".part")
            tmp.writeBytes(bytes)
            try { Files.move(tmp.toPath(), f.toPath(), StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE) }
            catch (e: Exception) { tmp.delete(); throw FilesError("write_failed", "The file could not be saved") }
        }
        return mapOf("ok" to true, "path" to f.path, "bytes_written" to bytes.size, "size" to f.length())
    }

    fun stat(path: String): Map<String, Any?> {
        val f = jail.resolve(path)
        if (!f.exists()) return mapOf("ok" to true, "path" to f.path, "exists" to false)
        // The contract's fields (desktop and server) plus the pre-1.2.8 ones from entry() (name, type, modified_ms).
        return entry(f) + mapOf("ok" to true, "exists" to true, "is_dir" to f.isDirectory, "is_file" to f.isFile,
            "modified" to Times.iso(f.lastModified()), "modified_epoch" to f.lastModified() / 1000)
    }

    fun delete(path: String, recursive: Boolean): Map<String, Any?> {
        jail.requireWritable()
        val f = jail.resolve(path)
        if (jail.isRoot(f)) throw FilesError("path_not_allowed", "An allowed folder itself cannot be deleted")
        if (!f.exists()) throw FilesError("not_found", "No such file")
        jail.requireNoDeniedInside(f)
        if (f.isDirectory) {
            if (!recursive && (f.list()?.isNotEmpty() == true)) throw FilesError("not_empty", "That folder is not empty (set recursive to delete it with everything in it)")
            if (!f.deleteRecursively()) throw FilesError("delete_failed", "The folder could not be deleted")
        } else if (!f.delete()) throw FilesError("delete_failed", "The file could not be deleted")
        return mapOf("ok" to true, "path" to f.path)
    }

    fun copy(source: String, destination: String, overwrite: Boolean): Map<String, Any?> {
        jail.requireWritable()
        val src = jail.resolve(source); val dst = jail.resolve(destination)
        if (!src.exists()) throw FilesError("not_found", "No such file")
        jail.requireNoDeniedInside(src)
        if (dst.exists() && !overwrite) throw FilesError("destination_exists", "The destination already exists (set overwrite to replace it)")
        if (src.isDirectory) {
            if (dst.canonicalPath.startsWith(src.canonicalPath + File.separator)) throw FilesError("bad_parameter", "A folder cannot be copied into itself")
            if (!src.copyRecursively(dst, overwrite)) throw FilesError("copy_failed", "The folder could not be copied")
        } else {
            dst.parentFile?.mkdirs()
            src.copyTo(dst, overwrite)
        }
        return mapOf("ok" to true, "source" to src.path, "destination" to dst.path)
    }

    fun move(source: String, destination: String, overwrite: Boolean): Map<String, Any?> {
        jail.requireWritable()
        val src = jail.resolve(source); val dst = jail.resolve(destination)
        if (jail.isRoot(src)) throw FilesError("path_not_allowed", "An allowed folder itself cannot be moved")
        if (!src.exists()) throw FilesError("not_found", "No such file")
        jail.requireNoDeniedInside(src)
        if (dst.exists() && !overwrite) throw FilesError("destination_exists", "The destination already exists (set overwrite to replace it)")
        if (src.isDirectory && dst.canonicalPath.startsWith(src.canonicalPath + File.separator)) throw FilesError("bad_parameter", "A folder cannot be moved into itself")
        dst.parentFile?.mkdirs()
        if (!src.renameTo(dst)) {
            if (src.isDirectory) { if (!src.copyRecursively(dst, overwrite)) throw FilesError("move_failed", "The folder could not be moved"); src.deleteRecursively() }
            else { src.copyTo(dst, overwrite); src.delete() }
        }
        return mapOf("ok" to true, "source" to src.path, "destination" to dst.path)
    }
}
