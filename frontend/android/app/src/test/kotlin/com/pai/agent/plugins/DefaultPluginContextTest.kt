package com.pai.agent.plugins

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Test

/** Each signed-in account has its own plugin storage; a name can never point outside its folder. */
class DefaultPluginContextTest {
    @Test
    fun eachAccountHasItsOwnFolderTheSameOneTheAppInstallsItsPluginsIn() {
        assertEquals("account_plugins/acct-a/camera", DefaultPluginContext.pluginFolder("acct-a", "camera"))
        assertEquals("account_plugins/acct-b/camera", DefaultPluginContext.pluginFolder("acct-b", "camera"))
        assertEquals("plugins/camera", DefaultPluginContext.pluginFolder(null, "camera"))
    }

    @Test(expected = IllegalArgumentException::class)
    fun anAccountIdThatLeavesItsFolderIsRefused() {
        DefaultPluginContext.pluginFolder("../acct", "camera")
    }

    @Test(expected = IllegalArgumentException::class)
    fun aPluginIdThatLeavesItsFolderIsRefused() {
        DefaultPluginContext.pluginFolder("acct-a", "a/b")
    }

    @Test
    fun safeSegments() {
        assertFalse(DefaultPluginContext.isSafeSegment(""))
        assertFalse(DefaultPluginContext.isSafeSegment(".."))
        assertFalse(DefaultPluginContext.isSafeSegment("a\\b"))
    }
}
