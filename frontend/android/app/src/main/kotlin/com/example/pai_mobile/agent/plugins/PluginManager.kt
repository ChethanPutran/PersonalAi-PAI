package com.pai.agent.plugins

import com.pai.agent.permissions.LocationSwitch
import com.pai.agent.permissions.PermissionManager
import com.pai.plugin.api.PluginModule

class PluginManager(
    private val registry: NativeModuleRegistry,
    private val permissionManager: PermissionManager,
    private val locationSwitch: LocationSwitch,
) {

    suspend fun invoke(
        nativeModule: String,
        capability: String,
        params: Map<String, Any?>,
    ): Map<String, Any?> {
        val m = registry.get(nativeModule)
            ?: return mapOf("ok" to false, "error" to "module_not_available")

        if (capability !in m.capabilities) {
            return mapOf("ok" to false, "error" to "capability_not_supported")
        }

        // Permissions might have been revoked since install. Refuse early —
        // calling native code without the OS grant leads to opaque crashes
        // inside AOSP (ACameraDevice returns garbage on some HALs).
        val missing = permissionManager.missing(m.permissions)
        if (missing.isNotEmpty()) {
            return mapOf(
                "ok" to false,
                "error" to "permission_not_granted",
                "missing" to missing,
            )
        }

        // Allowed to use the position, but the phone finds none while Location is off: ask to turn it on. After a "no" the
        // plugin still runs and says so itself ("location_off").
        if (LocationSwitch.PERMISSION in m.permissions) locationSwitch.ensureOn(userStarted = false)

        return try {
            m.invoke(capability, params)
        } catch (t: Throwable) {
            mapOf("ok" to false, "error" to (t.message ?: "unknown_error"))
        }
    }
}
