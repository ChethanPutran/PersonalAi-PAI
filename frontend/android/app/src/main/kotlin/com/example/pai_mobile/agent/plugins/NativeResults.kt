package com.pai.agent.plugins

import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.security.MessageDigest
import java.security.SecureRandom

/**
 * Typed JSON in and out of a native plugin (plugin C ABI v2, design PAI-PLG-016).
 *
 * The plugin returns one JSON object plus binary blobs; the blobs never travel inside the JSON. [BlobStore] writes
 * each one to a private file and [NativeResults.finish] replaces every `{"$blob": "<name>"}` of the result by a
 * descriptor `{blob, mime_type, size, sha256, path}`, the same shape the Linux app and `pai-device` produce.
 */
object NativeResults {
    const val MAX_BLOBS_PER_RESULT = 4
    const val MAX_BLOB_BYTES = 8 * 1024 * 1024
    const val MAX_RESULT_BLOB_BYTES = 16 * 1024 * 1024
    const val MAX_RESULT_JSON_BYTES = 4 * 1024 * 1024
    const val BLOB_REF_KEY = "\$blob"

    private val BLOB_NAME = Regex("[a-z0-9_]{1,32}")

    fun failure(code: String, message: String): Map<String, Any?> =
        mapOf("ok" to false, "error" to code, "message" to message)

    /** The parameters as the one JSON object the plugin receives (numbers, booleans, lists and maps keep their types). */
    fun toJson(params: Map<String, Any?>): String = JSONObject(params).toString()

    /** JSON text to plain Kotlin values: Map, List, String, Boolean, Int/Long, Double, null. */
    fun parse(json: String): Map<String, Any?>? =
        try {
            fromJson(JSONObject(json)) as Map<String, Any?>
        } catch (e: org.json.JSONException) {
            null
        }

    private fun fromJson(v: Any?): Any? = when (v) {
        null, JSONObject.NULL -> null
        is JSONObject -> v.keys().asSequence().associateWith { fromJson(v.get(it)) }
        is JSONArray -> (0 until v.length()).map { fromJson(v.get(it)) }
        else -> v
    }

    /**
     * Turns what the JNI layer returned into the result the app hands on: parsed JSON with blob references replaced.
     * Never throws: a result that breaks the contract becomes a `device_error` failure.
     */
    fun finish(
        json: String,
        names: Array<String>,
        mimeTypes: Array<String>,
        data: Array<ByteArray>,
        store: BlobStore?,
    ): Map<String, Any?> {
        if (json.length > MAX_RESULT_JSON_BYTES) return failure("result_too_large", "The plugin returned more data than a result may carry")
        val result = parse(json) ?: return failure("device_error", "The plugin did not return a result object")
        if (result["ok"] == false) return result
        val blobs = names.indices.map { RawBlob(names[it], mimeTypes[it], data[it]) }
        if (blobs.isEmpty() && store == null) return replaceRefs(result, emptyMap()) as Map<String, Any?>
        if (store == null) return failure("device_error", "This device has no folder for binary plugin results")
        return try {
            @Suppress("UNCHECKED_CAST")
            store.attach(result, blobs) as Map<String, Any?>
        } catch (e: BlobException) {
            failure(e.code, e.message ?: e.code)
        }
    }

    fun replaceRefs(value: Any?, descriptors: Map<String, Map<String, Any?>>): Any? = when (value) {
        is Map<*, *> -> {
            val ref = value[BLOB_REF_KEY]
            if (value.size == 1 && ref is String) {
                descriptors[ref] ?: throw BlobException("device_error", "The result refers to a blob that was not attached: $ref")
            } else {
                value.entries.associate { (k, v) -> k.toString() to replaceRefs(v, descriptors) }
            }
        }
        is List<*> -> value.map { replaceRefs(it, descriptors) }
        else -> value
    }

    fun checkBlobs(blobs: List<RawBlob>) {
        if (blobs.size > MAX_BLOBS_PER_RESULT) throw BlobException("blob_too_large", "A result may carry at most $MAX_BLOBS_PER_RESULT blobs")
        var total = 0L
        val seen = HashSet<String>()
        for (b in blobs) {
            total += b.data.size
            if (b.data.size > MAX_BLOB_BYTES || total > MAX_RESULT_BLOB_BYTES)
                throw BlobException("blob_too_large", "The data is bigger than the ${MAX_BLOB_BYTES / (1024 * 1024)} MiB a result may carry")
            if (!BLOB_NAME.matches(b.name) || !seen.add(b.name))
                throw BlobException("device_error", "The plugin returned a bad or repeated blob name")
        }
    }
}

class RawBlob(val name: String, val mimeType: String, val data: ByteArray)

class BlobException(val code: String, message: String) : Exception(message)

/** A private, bounded folder of blob files: files older than 24 h and anything over 256 MiB are removed on every write. */
class BlobStore(
    private val root: File,
    private val maxAgeMs: Long = 24L * 3600 * 1000,
    private val maxBytes: Long = 256L * 1024 * 1024,
    private val clock: () -> Long = System::currentTimeMillis,
) {
    private val random = SecureRandom()
    private val mime = Regex("[a-z0-9][a-z0-9.+-]{0,60}/[a-z0-9][a-z0-9.+-]{0,60}")
    private val extensions = mapOf(
        "image/png" to "png", "image/jpeg" to "jpg", "image/webp" to "webp", "image/gif" to "gif",
        "audio/wav" to "wav", "audio/mpeg" to "mp3", "video/mp4" to "mp4", "text/plain" to "txt",
        "application/json" to "json", "application/pdf" to "pdf",
    )

    init {
        root.mkdirs()
    }

    /** Stores [blobs] and returns [result] with every blob reference replaced by its descriptor. */
    fun attach(result: Map<String, Any?>, blobs: List<RawBlob>): Any? {
        NativeResults.checkBlobs(blobs)
        if (blobs.isEmpty()) return NativeResults.replaceRefs(result, emptyMap())
        prune()
        val descriptors = blobs.associate { it.name to put(it) }
        return NativeResults.replaceRefs(result, descriptors)
    }

    private fun put(b: RawBlob): Map<String, Any?> {
        val type = b.mimeType.lowercase().let { if (mime.matches(it)) it else "application/octet-stream" }
        val id = ByteArray(8).also { random.nextBytes(it) }.joinToString("") { "%02x".format(it) }
        val file = File(root, "blob_$id.${extensions[type] ?: "bin"}")
        file.writeBytes(b.data)
        file.setReadable(false, false)
        file.setReadable(true, true)
        file.setWritable(false, false)
        file.setWritable(true, true)
        val sha = MessageDigest.getInstance("SHA-256").digest(b.data).joinToString("") { "%02x".format(it) }
        return mapOf("blob" to b.name, "mime_type" to type, "size" to b.data.size, "sha256" to sha, "path" to file.absolutePath)
    }

    fun prune() {
        val now = clock()
        val files = (root.listFiles { f -> f.name.startsWith("blob_") } ?: emptyArray()).toMutableList()
        files.filter { now - it.lastModified() > maxAgeMs }.forEach { it.delete(); files.remove(it) }
        var total = files.sumOf { it.length() }
        for (f in files.sortedBy { it.lastModified() }) {
            if (total <= maxBytes) break
            total -= f.length()
            f.delete()
        }
    }
}
