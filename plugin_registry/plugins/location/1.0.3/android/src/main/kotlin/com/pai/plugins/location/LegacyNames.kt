package com.pai.plugins.location

/**
 * Parameter names before 1.0.3 were camelCase. Plans made for an older version (and a model that remembers them) may
 * still send them, so each is accepted as an alias of its snake_case name. The snake_case name wins when both are sent.
 */
internal object LegacyNames {
    val ALIASES: Map<String, String> = mapOf(
        "timeoutMs" to "timeout_ms",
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
