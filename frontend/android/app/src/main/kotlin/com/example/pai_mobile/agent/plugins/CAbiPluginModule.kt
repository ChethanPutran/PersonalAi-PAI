package com.pai.agent.plugins

import com.pai.plugin.api.PluginModule      
import com.pai.plugin.api.PluginContext     

/**
 * A native plugin library that speaks the plugin C ABI v2 (typed JSON in and out, blobs beside the JSON; PAI-PLG-016).
 * [blobs] is where its binary results are stored as files.
 */
class CAbiPluginModule(
    private val handle: Long,
    private val blobs: BlobStore? = null,
) : PluginModule {

    @Volatile private var destroyed = false

    init {
        System.loadLibrary("pai_agent_host")
    }

    override val name: String get() = nativeName(handle)

    override val capabilities: List<String>
        get() = if (destroyed) emptyList() else nativeCapabilities(handle).toList()

    override val permissions: List<String>
        get() = if (destroyed) emptyList() else nativePermissions(handle).toList()

    override suspend fun invoke(
        capability: String,
        params: Map<String, Any?>,
    ): Map<String, Any?> {
        if (destroyed) return NativeResults.failure("module_unloaded", "The plugin was unloaded")
        val reply = nativeInvoke(handle, capability, NativeResults.toJson(params))
        @Suppress("UNCHECKED_CAST")
        return NativeResults.finish(
            reply[0] as String,
            reply[1] as Array<String>,
            reply[2] as Array<String>,
            reply[3] as Array<ByteArray>,
            blobs,
        )
    }

    @Synchronized
    override fun destroy() {
        if (destroyed) return
        destroyed = true
        DynamicLoader.nativeDestroyModule(handle)
    }

    private external fun nativeName(handle: Long): String
    private external fun nativeCapabilities(handle: Long): Array<String>
    private external fun nativePermissions(handle: Long): Array<String>
    /** Object[]{ resultJson, blobNames, blobMimeTypes, blobData } (see native_loader.cpp). */
    private external fun nativeInvoke(
        handle: Long,
        capability: String,
        paramsJson: String,
    ): Array<Any?>
}
