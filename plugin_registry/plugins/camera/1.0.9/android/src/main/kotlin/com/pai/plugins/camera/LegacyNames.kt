package com.pai.plugins.camera

/**
 * Parameter names before 1.0.7 were camelCase. Plans made for an older version (and a model that remembers them) may
 * still send them, so each is accepted as an alias of its snake_case name. The snake_case name wins when both are sent.
 */
internal object LegacyNames {
    val ALIASES: Map<String, String> = mapOf(
        "outputPath" to "output_path",
        "maxDimension" to "max_dimension",
        "durationMs" to "duration_ms",
        "saveToGallery" to "save_to_gallery",
    )

    fun apply(params: Map<String, Any?>): Map<String, Any?> {
        val out = LinkedHashMap<String, Any?>()
        for ((key, value) in params) {
            val name = ALIASES[key] ?: key
            if (name == key || !params.containsKey(name)) out[name] = value
        }
        return out
    }
}
