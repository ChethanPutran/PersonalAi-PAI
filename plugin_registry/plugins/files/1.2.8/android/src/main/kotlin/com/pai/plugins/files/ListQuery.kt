package com.pai.plugins.files

import java.text.ParseException
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone

/** UTC timestamps as the desktop and server files plugins write and read them (java.time needs API 26; minSdk is 24). */
internal object Times {
    private fun format(pattern: String) = SimpleDateFormat(pattern, Locale.US).apply {
        timeZone = TimeZone.getTimeZone("UTC"); isLenient = false
    }

    /** `2026-12-01T10:30:00Z` for milliseconds since the epoch. */
    fun iso(ms: Long): String = format("yyyy-MM-dd'T'HH:mm:ss'Z'").format(Date(ms))

    /** Milliseconds since the epoch from epoch SECONDS (a number or digits), `2026-12-01`, or a date and time (UTC). */
    fun parse(value: Any?): Long? {
        if (value is Number) return (value.toDouble() * 1000).toLong()
        val text = (value as? String)?.trim()?.takeIf { it.isNotEmpty() } ?: return null
        if (Regex("""\d+(\.\d+)?""").matches(text)) return (text.toDouble() * 1000).toLong()
        for (pattern in listOf("yyyy-MM-dd'T'HH:mm:ss'Z'", "yyyy-MM-dd'T'HH:mm:ss", "yyyy-MM-dd HH:mm:ss", "yyyy-MM-dd")) {
            val fmt = format(pattern)
            val pos = java.text.ParsePosition(0)
            val date = try { fmt.parse(text, pos) } catch (e: ParseException) { null }
            if (date != null && pos.index == text.length) return date.time
        }
        return null
    }
}

/**
 * The filters and order of a `files.list` call, the same parameters as the desktop and server plugins (PAI-ORCH-034
 * 4.7): `sort` (name|size|modified|changed|type|extension), `order` (asc|desc; desc first for size and times),
 * `pattern` (a case-insensitive name glob such as `*.log`), `type` (any|file|dir), `min_size` / `max_size` (bytes) and
 * `modified_after` / `modified_before`. Android has no change time, so `changed` sorts by the modified time.
 */
internal class ListQuery(
    val sort: String? = null,
    order: String? = null,
    pattern: String? = null,
    val type: String? = null,
    val minSize: Long? = null,
    val maxSize: Long? = null,
    val modifiedAfterMs: Long? = null,
    val modifiedBeforeMs: Long? = null,
) {
    val order: String = order ?: if (sort in DESC_FIRST) "desc" else "asc"
    private val glob: Regex? = pattern?.let { globToRegex(it.lowercase()) }
    val hasBounds: Boolean get() = listOf(minSize, maxSize, modifiedAfterMs, modifiedBeforeMs).any { it != null }

    init {
        if (sort != null && sort !in SORT_KEYS) throw FilesError("bad_parameter", "sort must be one of ${SORT_KEYS.joinToString(", ")}")
        if (this.order !in setOf("asc", "desc")) throw FilesError("bad_parameter", "order must be asc or desc")
        if (type != null && type !in setOf("any", "file", "dir")) throw FilesError("bad_parameter", "type must be file, dir or any")
        if (pattern != null && (pattern.isBlank() || pattern.length > 200)) throw FilesError("bad_parameter", "pattern must be a short name pattern such as *.log")
    }

    fun accepts(name: String, kind: String, size: Long, mtimeMs: Long): Boolean {
        if (glob != null && !glob.matches(name.lowercase())) return false
        if ((type == "file" || type == "dir") && kind != type) return false
        if (minSize != null && size < minSize) return false
        if (maxSize != null && size > maxSize) return false
        if (modifiedAfterMs != null && mtimeMs < modifiedAfterMs) return false
        if (modifiedBeforeMs != null && mtimeMs > modifiedBeforeMs) return false
        return true
    }

    fun <T> sorted(rows: List<T>, name: (T) -> String, kind: (T) -> String, size: (T) -> Long, mtime: (T) -> Long): List<T> {
        val byName = compareBy<T> { name(it).lowercase() }
        val cmp: Comparator<T> = when (sort) {
            "extension" -> compareBy<T> { name(it).substringAfterLast('.', "").let { e -> if (e == name(it)) "" else e }.lowercase() }.then(byName)
            "type" -> compareBy(kind).then(byName)
            "size" -> compareBy(size).then(byName)
            "modified", "changed" -> compareBy(mtime).then(byName)
            else -> byName
        }
        return rows.sortedWith(if (order == "desc") cmp.reversed() else cmp)
    }

    companion object {
        val SORT_KEYS = listOf("name", "size", "modified", "changed", "type", "extension")
        private val DESC_FIRST = setOf("size", "modified", "changed")

        /** Reads the call's parameters; a malformed value is refused with `bad_parameter`, never guessed. */
        fun from(p: Map<String, Any?>): ListQuery {
            fun bytes(k: String): Long? = when (val v = p[k]) {
                null -> null
                is Number -> v.toLong()
                is String -> v.trim().toLongOrNull() ?: throw FilesError("bad_parameter", "$k must be a number of bytes")
                else -> throw FilesError("bad_parameter", "$k must be a number of bytes")
            }
            fun time(k: String): Long? = p[k]?.let {
                Times.parse(it) ?: throw FilesError("bad_parameter", "$k must be a date such as 2026-12-01, a date and time, or epoch seconds")
            }
            return ListQuery(
                sort = p["sort"] as? String, order = p["order"] as? String, pattern = p["pattern"] as? String,
                type = p["type"] as? String, minSize = bytes("min_size"), maxSize = bytes("max_size"),
                modifiedAfterMs = time("modified_after"), modifiedBeforeMs = time("modified_before"),
            )
        }

        /** fnmatch-style: `*`, `?`, `[seq]`, `[!seq]`; everything else literal. */
        fun globToRegex(glob: String): Regex {
            val sb = StringBuilder()
            var i = 0
            while (i < glob.length) {
                val c = glob[i]
                when {
                    c == '*' -> sb.append(".*")
                    c == '?' -> sb.append('.')
                    c == '[' && glob.indexOf(']', i + 2) > 0 -> {
                        val end = glob.indexOf(']', i + 2)
                        var body = glob.substring(i + 1, end)
                        val negate = body.startsWith("!")
                        if (negate) body = body.substring(1)
                        sb.append('[').append(if (negate) "^" else "").append(body.replace("\\", "\\\\").replace("[", "\\[")).append(']')
                        i = end
                    }
                    else -> sb.append(Regex.escape(c.toString()))
                }
                i++
            }
            return Regex(sb.toString(), setOf(RegexOption.DOT_MATCHES_ALL))
        }
    }
}

/** Which part of a file `files.read` returns: `head` / `tail` lines, or `offset` + `length` bytes (at most one). */
internal data class ReadPart(val head: Int? = null, val tail: Int? = null, val offset: Long? = null, val length: Long? = null) {
    val any: Boolean get() = head != null || tail != null || offset != null || length != null
    val conflicting: Boolean get() = listOf(head != null, tail != null, offset != null || length != null).count { it } > 1

    companion object {
        private const val MAX_LINES = 100000

        fun from(p: Map<String, Any?>): ReadPart {
            fun whole(k: String): Long? = when (val v = p[k]) {
                null -> null
                is Number -> v.toLong()
                is String -> v.trim().toLongOrNull() ?: throw FilesError("bad_parameter", "$k must be a whole number")
                else -> throw FilesError("bad_parameter", "$k must be a whole number")
            }?.also { if (it < 0) throw FilesError("bad_parameter", "$k cannot be negative") }
            return ReadPart(
                head = whole("head")?.coerceAtMost(MAX_LINES.toLong())?.toInt(),
                tail = whole("tail")?.coerceAtMost(MAX_LINES.toLong())?.toInt(),
                offset = whole("offset"), length = whole("length"),
            )
        }
    }
}
