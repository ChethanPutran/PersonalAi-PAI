package com.pai.agent.plugins

object DynamicLoader {
    init {
        System.loadLibrary("pai_agent_host")
    }

    /** Returned by [nativeCreateModule] for a library that is not plugin C ABI 2 (an ABI 1 library lacks the version symbol). */
    const val ABI_UNSUPPORTED = -2L

    /** A module handle (> 0), 0 when the library could not be loaded, [ABI_UNSUPPORTED] for another ABI. */
    external fun nativeCreateModule(path: String): Long
    external fun nativeDestroyModule(handle: Long)
}