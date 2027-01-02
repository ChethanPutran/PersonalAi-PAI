package com.pai.plugins.computercontrol

/**
 * The success results whose field names follow the shared computer contract (plugin_registry/contracts/computer.json,
 * PAI-ORCH-034 4.7): `method`, `keys`, `amount`, `typed`, `count`. The names used before 1.0.5 (`via`, `key`, `steps`,
 * `typed_length`, `field_length`) are still returned for one version so older plans keep working; the manifest
 * declares only the contract's names. Pure functions, so the JVM tests check them.
 */
internal object Results {
    fun hit(id: String?, x: Int, y: Int, method: String): Map<String, Any?> =
        mapOf("ok" to true, "method" to method, "via" to method, "target" to mapOf("id" to id, "x" to x, "y" to y))

    fun typed(typed: Int, fieldLength: Int): Map<String, Any?> =
        mapOf("ok" to true, "typed" to typed, "method" to "set_text", "typed_length" to typed, "field_length" to fieldLength)

    fun key(name: String): Map<String, Any?> = mapOf("ok" to true, "keys" to name, "key" to name)

    fun scrolled(direction: String, steps: Int): Map<String, Any?> =
        mapOf("ok" to true, "direction" to direction, "amount" to steps, "steps" to steps)

    fun apps(apps: List<Map<String, Any?>>, total: Int): Map<String, Any?> =
        mapOf("ok" to true, "total" to total, "truncated" to (total > apps.size), "count" to apps.size, "apps" to apps)
}
