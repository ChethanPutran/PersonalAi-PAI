package com.pai.plugins.files

import java.io.File
import java.io.IOException
import java.io.RandomAccessFile
import java.util.Locale
import java.util.regex.PatternSyntaxException

/**
 * files.grep, files.grep_groups and files.count: a file of any size is searched here, on the phone, and only what was
 * found travels back. The results are the ones of the server and desktop plugins, so one plan reads the same anywhere.
 */
internal data class SearchQuery(
    val pattern: String,
    val regex: Boolean = false,
    val ignoreCase: Boolean = false,
    val context: Int = 0,
    val cap: Int = DEFAULT_MATCHES,
    val sort: String? = null,
    val order: String? = null,
    val maxFiles: Int? = null,
    val glob: String? = null,
) {
    val direction: String get() = order ?: if (sort == null || sort == "name") "asc" else "desc"

    init {
        if (pattern.isEmpty() || pattern.length > 200) bad("'pattern' is required (at most 200 characters).")
        if (sort != null && sort !in setOf("name", "size", "modified")) bad("'sort' must be name, size or modified.")
        if (direction !in setOf("asc", "desc")) bad("'order' must be asc or desc.")
    }

    companion object {
        const val DEFAULT_MATCHES = 200
        const val MAX_MATCHES = 1000

        private fun bad(message: String): Nothing = throw FilesError("bad_parameter", message)

        private fun whole(p: Map<String, Any?>, key: String, low: Int, high: Int, message: String): Int? {
            val value = p[key] ?: return null
            if (value is String && value.isEmpty()) return null
            val number = (value as? Number)?.toDouble()
            if (number == null || number != Math.floor(number)) bad(message)
            return number.toLong().coerceIn(low.toLong(), high.toLong()).toInt()
        }

        private fun flag(v: Any?): Boolean = v == true || (v as? String).equals("true", true)
        private fun text(v: Any?): String? = (v as? String)?.takeIf { it.isNotEmpty() }

        /** The typed parameters of files.grep and files.grep_groups. */
        fun from(p: Map<String, Any?>): SearchQuery {
            val numbers = "'context' and 'max_matches' must be whole numbers."
            return SearchQuery(
                pattern = p["pattern"] as? String ?: "",
                regex = flag(p["regex"]),
                ignoreCase = flag(p["ignore_case"]),
                context = whole(p, "context", 0, 5, numbers) ?: 0,
                cap = whole(p, "max_matches", 1, MAX_MATCHES, numbers) ?: DEFAULT_MATCHES,
                sort = text(p["sort"]),
                order = text(p["order"]),
                maxFiles = whole(p, "max_files", 1, 1000, "'max_files' must be a whole number."),
                glob = text(p["glob"]),
            )
        }
    }
}

/**
 * Plain words where the pattern is plain words (`a|b|c` is three of them), else a regular expression, which looks at
 * the start of a line only.
 */
internal class Matcher private constructor(
    private val words: List<String>,
    private val rx: java.util.regex.Pattern?,
    private val ignoreCase: Boolean,
) {
    val plain: Boolean get() = words.isNotEmpty()

    fun matches(line: String): Boolean =
        if (rx != null) rx.matcher(line.take(LINE_MAX).trimEnd('\r')).find()
        else words.any { line.contains(it, ignoreCase) }

    /** Where the first word starts, -1 for a regular expression. */
    fun find(line: String): Int = words.map { line.indexOf(it, ignoreCase = ignoreCase) }.filter { it >= 0 }.minOrNull() ?: -1

    companion object {
        private const val LINE_MAX = 2000
        private val SPECIAL = "\\.^$*+?{}[]()".toSet()

        /** Null when the pattern repeats a repeat, such as (a+)+, which can take for ever and cannot be stopped. */
        fun of(pattern: String, regex: Boolean, ignoreCase: Boolean): Matcher? {
            val words = when {
                !regex -> listOf(pattern)
                pattern.none { it in SPECIAL } -> pattern.split('|').takeIf { parts -> parts.none { it.isEmpty() } }.orEmpty()
                else -> emptyList()
            }
            if (words.isNotEmpty()) return Matcher(words, null, ignoreCase)
            if (repeatsARepeat(pattern)) return null
            val flags = if (ignoreCase) java.util.regex.Pattern.CASE_INSENSITIVE or java.util.regex.Pattern.UNICODE_CASE else 0
            return try {
                Matcher(emptyList(), java.util.regex.Pattern.compile(pattern, flags), ignoreCase)
            } catch (e: PatternSyntaxException) {
                throw FilesError("bad_parameter", "'pattern' is not a valid regular expression.")
            }
        }

        private fun repeatsARepeat(pattern: String): Boolean {
            fun unbounded(i: Int): Boolean {
                val c = pattern.getOrNull(i) ?: return false
                if (c == '+' || c == '*') return true
                if (c != '{') return false
                val end = pattern.indexOf('}', i)
                return end > i + 1 && pattern[end - 1] == ','
            }
            val groups = ArrayList<Boolean>()
            var i = 0
            while (i < pattern.length) {
                val c = pattern[i]
                when {
                    c == '\\' -> i++
                    c == '[' -> {
                        i++
                        while (i < pattern.length && pattern[i] != ']') { if (pattern[i] == '\\') i++; i++ }
                    }
                    c == '(' -> groups.add(false)
                    c == ')' && groups.isNotEmpty() -> {
                        val repeats = groups.removeAt(groups.size - 1)
                        if (repeats && unbounded(i + 1)) return true
                        if (repeats && groups.isNotEmpty()) groups[groups.size - 1] = true
                    }
                    unbounded(i) && groups.isNotEmpty() -> groups[groups.size - 1] = true
                }
                i++
            }
            return false
        }
    }
}

/** Lines that are the same but for times, numbers and ids. */
private class Kind(val line: Long, val sample: String, val first: String) {
    var count = 0L
    var last = first

    fun told(shown: String): String {
        val times = if (count == 1L) "once" else "$count times"
        var whenText = if (first.isEmpty()) "" else ", $first"
        if (last.isNotEmpty() && last != first) whenText += " to $last"
        return "  $times$whenText, first in line $line: $shown\n"
    }
}

private class Hit(val line: Long, val offset: Long, val text: String)

/** What a search found in one file. */
private class Found(val file: File, val label: String) {
    var total = 0L                      // matching lines
    var others = 0L                     // lines of more kinds than are told apart
    val kept = ArrayList<Hit>()
    val kinds = LinkedHashMap<String, Kind>()

    fun addKind(line: Long, text: String) {
        val time = TIME.find(text)
        val whenText = time?.value.orEmpty()
        val rest = if (time != null) text.removeRange(time.range).trim() else text.trim()
        val key = VARIES.replace(rest, "#")
        var kind = kinds[key]
        if (kind == null) {
            if (kinds.size >= FileSearch.KINDS_MAX) { others++; return }
            kind = Kind(line, rest, whenText)
            kinds[key] = kind
        }
        kind.count++
        if (whenText.isNotEmpty()) kind.last = whenText
    }

    private companion object {
        val TIME = Regex(
            "\\d{4}-\\d\\d-\\d\\d[T ]\\d\\d:\\d\\d(?::\\d\\d(?:[.,]\\d{1,9})?)?(?:Z|[+-]\\d\\d:?\\d\\d)?" +  // 2027-01-02 11:43:00,120
                "|\\d\\d/[A-Z][a-z]{2}/\\d{4}:\\d\\d:\\d\\d:\\d\\d(?: [+-]\\d{4})?" +                  // 02/Jan/2027:11:43:00 +0530
                "|[A-Z][a-z]{2} [ \\d]\\d \\d\\d:\\d\\d:\\d\\d" +                                    // Jan  2 11:43:00
                "|\\d\\d:\\d\\d:\\d\\d(?:[.,]\\d{1,9})?",
        )
        val VARIES = Regex("0x[0-9a-fA-F]+|(?=[a-fA-F-]{0,40}\\d)[0-9a-fA-F][0-9a-fA-F-]{11,}|\\d+(?:[.:]\\d+)*")
    }
}

/** One search through files of any size. Every matching line is counted; only some are kept. */
internal class FileSearch(
    private val files: List<File>,
    private val root: File,
    private val query: SearchQuery,
    private val matcher: Matcher,
    private val group: Boolean,
) {
    private val found = ArrayList<Found>()
    private var kept = 0
    private var scanned = 0
    private var skipped = 0
    private var unread = 0
    private var bytes = 0L
    private var complete = true
    private val started = System.nanoTime()

    private fun isOver(): Boolean {
        // few files: each gets its part, whatever the first ones hold
        val full = files.size > SHARED_FILES && kept >= query.cap && !group
        return System.nanoTime() - started > (if (full) FULL_SECONDS else BUDGET_SECONDS) * 1_000_000_000L
    }

    fun run(): Map<String, Any?> {
        for (file in files) {
            if (isOver()) { complete = false; break }
            try {
                if (isBinary(file)) skipped++ else search(file)
            } catch (e: IOException) {
                skipped++
                unread++
            }
        }
        return result()
    }

    private fun isBinary(file: File): Boolean {
        val head = ByteArray(4096)
        val got = file.inputStream().use { it.read(head) }
        return (0 until got).any { head[it] == 0.toByte() }
    }

    private fun search(file: File) {
        val one = Found(file, if (root.isDirectory) file.path else file.name)
        val room = if (files.size <= SHARED_FILES) query.cap else query.cap - kept
        val size = file.length()
        var read = 0L
        scanned++
        try {
            forEachLine(file, { offset, number, line ->
                if (matcher.matches(line)) {
                    one.total++
                    val text = line.trimEnd('\r')
                    if (group) one.addKind(number, text)
                    else if (one.kept.size < room) one.kept.add(Hit(number, offset, text))
                }
            }) { done ->
                bytes += done - read
                read = done
                if (isOver() && done < size) { complete = false; false } else true
            }
        } finally {
            kept += one.kept.size
            if (one.total > 0) found.add(one)
        }
    }

    // A long line is cut around the match; for a regular expression its start is kept.
    private fun shown(line: String): String {
        if (line.length <= SHOWN_MAX) return line
        val at = if (matcher.plain) matcher.find(line) else -1
        var start = if (at >= 0) (at - SHOWN_MAX / 4).coerceIn(0, line.length - SHOWN_MAX) else 0
        if (start > 0 && line[start].isLowSurrogate()) start--
        var end = start + SHOWN_MAX
        if (end < line.length && line[end].isLowSurrogate()) end--
        return (if (start > 0) "..." else "") + line.substring(start, end) + (if (end < line.length) "..." else "")
    }

    // The lines before and after the line that starts at `offset`.
    private fun around(file: File, offset: Long): Pair<List<String>, List<String>> {
        val context = query.context
        val from = maxOf(0L, offset - context.toLong() * 2000)
        RandomAccessFile(file, "r").use { raf ->
            val head = ByteArray((offset - from).toInt())
            raf.seek(from)
            raf.readFully(head)
            // what follows the last line end is the start of the match itself
            val before = if (head.isEmpty()) emptyList() else
                String(head, Charsets.UTF_8).split('\n').dropLast(1).takeLast(context).map { it.trimEnd('\r') }
            // the match itself and the lines after it, however long the match is
            val rest = java.io.ByteArrayOutputStream()
            val chunk = ByteArray(4096)
            var ends = 0
            raf.seek(offset)
            while (ends <= context && rest.size() < LONGEST_LINE) {
                val got = raf.read(chunk)
                if (got < 0) break
                for (i in 0 until got) if (chunk[i] == '\n'.code.toByte()) ends++
                rest.write(chunk, 0, got)
            }
            var lines = rest.toString("UTF-8").split('\n')
            if (lines.isNotEmpty() && lines.last().isEmpty()) lines = lines.dropLast(1)
            return before to lines.drop(1).take(context).map { it.trimEnd('\r') }
        }
    }

    // One piece of text per match: its line and the context lines no earlier match has shown.
    private fun hitBlocks(one: Found): List<String> {
        val marked = one.kept.mapTo(HashSet()) { it.line }
        var last = 0L                   // the last line already written: the matches are in the order of the file
        return one.kept.map { hit ->
            val (before, after) = if (query.context > 0) around(one.file, hit.offset) else emptyList<String>() to emptyList()
            var number = hit.line - before.size
            val block = StringBuilder()
            for (line in before + hit.text + after) {
                if (number > last) {
                    last = number
                    block.append(one.label).append(':').append(number).append(if (number in marked) ':' else '-')
                        .append(' ').append(shown(line)).append('\n')
                }
                number++
            }
            if (query.context > 0) block.append("--\n")
            block.toString()
        }
    }

    // One piece of text per kind of line, the most frequent first. The first one starts with the name of the file.
    private fun kindBlocks(one: Found): List<String> {
        val told = one.kinds.values.sortedByDescending { it.count }.map { it.told(shown(it.sample)) }
        if (told.isEmpty()) return told
        val number = if (one.others > 0) "more than $KINDS_MAX kinds" else if (told.size == 1) "1 kind" else "${told.size} kinds"
        val lines = if (one.total == 1L) "1 matching line" else "${one.total} matching lines"
        return listOf("${one.label}: $lines, $number\n" + told.first()) + told.drop(1)
    }

    // How many matches of each file are returned: one from every file in turn, until `cap` or the text limit.
    private fun share(groups: List<List<String>>, cap: Int): IntArray {
        val taken = IntArray(groups.size)
        val open = groups.indices.filter { groups[it].isNotEmpty() }.toMutableList()
        var left = cap
        var room = TEXT_MAX
        while (open.isNotEmpty()) {
            for (n in open.toList()) {
                val size = groups[n][taken[n]].toByteArray(Charsets.UTF_8).size
                if (left == 0 || size > room) return taken
                taken[n]++
                left--
                room -= size
                if (taken[n] == groups[n].size) open.remove(n)
            }
        }
        return taken
    }

    // What was not searched, for the user. Empty when everything was.
    private fun note(): String {
        val said = ArrayList<String>()
        if (!complete) {
            said.add("Not everything was searched: ${amount(bytes)} of ${amount(files.sumOf { it.length() })}, " +
                "$scanned of ${files.size} files, then the time was up.")
        }
        if (unread > 0) said.add("$unread ${if (unread == 1) "file" else "files"} could not be read.")
        return said.joinToString(" ")
    }

    private fun result(): Map<String, Any?> {
        val groups = found.map { if (group) kindBlocks(it) else hitBlocks(it) }
        val taken = share(groups, if (group) SearchQuery.MAX_MATCHES else query.cap)
        val text = StringBuilder()
        var shownAll = true
        found.forEachIndexed { i, one ->
            for (n in 0 until taken[i]) text.append(groups[i][n])
            if (group && taken[i] > 0 && (taken[i] < groups[i].size || one.others > 0)) text.append("  and lines of more kinds\n")
            shownAll = shownAll && taken[i] == groups[i].size && one.others == 0L
        }
        val total = found.sumOf { it.total }
        val matches = if (group) total else taken.sum().toLong()
        val whole = complete && unread == 0
        val note = note()
        return mapOf(
            "ok" to true, "path" to root.path, "matches" to matches, "total_matches" to total, "complete" to whole,
            "files_with_matches" to found.size, "files_scanned" to scanned, "files_skipped" to skipped,
            "truncated" to (!whole || !shownAll || matches < total),
            "searched" to files.take(50).joinToString("") { it.path + "\n" },
            "bytes_searched" to bytes, "text" to text.toString(),
        ) + (if (note.isEmpty()) emptyMap() else mapOf("note" to note)) +
            (if (group) mapOf("kinds" to found.sumOf { it.kinds.size }) else emptyMap())
    }

    companion object {
        const val KINDS_MAX = 1000                  // kinds of lines told apart in one file; more are only counted
        private const val BUDGET_SECONDS = 40L      // a file has no size limit, a search has this time
        private const val FULL_SECONDS = 15L        // a folder of many files, when as many matches as asked for were found
        private const val SHOWN_MAX = 400           // characters of a line that are returned
        private const val TEXT_MAX = 28_000         // bytes of text returned: a summary step reads 30 000 characters of it
        private const val SHARED_FILES = 20         // up to this many files share the result fairly
        private const val BLOCK_BYTES = 1 shl 20
        private const val LONGEST_LINE = 8 shl 20   // a longer one is looked at in pieces

        /** `17.3 MB` */
        fun amount(size: Long): String {
            if (size < 1000) return "$size bytes"
            var value = size / 1000.0
            var unit = "KB"
            if (value >= 1000) { value /= 1000; unit = "MB" }
            if (value >= 1000) { value /= 1000; unit = "GB" }
            return String.format(Locale.US, "%.1f %s", value, unit)
        }

        /**
         * The lines of a file: [line] gets (offset, number from 1, text); [more] is asked after each block whether to go
         * on. A line longer than [LONGEST_LINE] arrives in pieces that have the same number.
         */
        private fun forEachLine(file: File, line: (Long, Long, String) -> Unit, more: (Long) -> Boolean) {
            file.inputStream().use { input ->
                var buffer = ByteArray(BLOCK_BYTES)
                var held = 0            // bytes of a line that has not ended yet
                var offset = 0L         // of buffer[0] in the file
                var number = 1L
                while (true) {
                    if (held == buffer.size && buffer.size < LONGEST_LINE) buffer = buffer.copyOf(buffer.size * 2)
                    val got = input.read(buffer, held, buffer.size - held)
                    val end = held + maxOf(got, 0)
                    var at = 0
                    for (i in held until end) {
                        if (buffer[i] != '\n'.code.toByte()) continue
                        line(offset + at, number, String(buffer, at, i - at, Charsets.UTF_8))
                        number++
                        at = i + 1
                    }
                    held = end - at
                    if (held > 0 && (got < 0 || held >= LONGEST_LINE)) {
                        line(offset + at, number, String(buffer, at, held, Charsets.UTF_8))
                        at += held
                        held = 0
                    }
                    System.arraycopy(buffer, at, buffer, 0, held)
                    offset += at
                    if (!more(offset) || got < 0) return
                }
            }
        }

        /** The number of lines of a file of any size, as `wc -l` counts them, and a last line without an end. */
        fun count(file: File): Map<String, Any?> {
            val started = System.nanoTime()
            val block = ByteArray(BLOCK_BYTES)
            var lines = 0L
            var size = 0L
            var last = '\n'.code.toByte()
            file.inputStream().use { input ->
                while (true) {
                    val got = input.read(block)
                    if (got < 0) break
                    if (got == 0) continue
                    for (i in 0 until got) if (block[i] == '\n'.code.toByte()) lines++
                    size += got
                    last = block[got - 1]
                    if (System.nanoTime() - started > BUDGET_SECONDS * 1_000_000_000L && size < file.length()) {
                        throw FilesError("too_slow", "Counting the lines takes too long: ${amount(size)} were read in $BUDGET_SECONDS seconds.")
                    }
                }
            }
            if (last != '\n'.code.toByte()) lines++
            return mapOf("ok" to true, "path" to file.path, "lines" to lines, "size" to size)
        }
    }
}
