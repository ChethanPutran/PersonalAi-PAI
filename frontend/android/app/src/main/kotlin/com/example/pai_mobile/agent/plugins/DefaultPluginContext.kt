package com.pai.agent.plugins

import android.content.Context
import com.pai.plugin.api.PluginContext
import java.io.File

/**
 * Storage of one loaded plugin. With an [accountId] (the signed-in account, sent by the app) the plugin's files and
 * cache are that account's own (`account_plugins/<account>/<plugin>`), the same per-account folder the app installs
 * the account's plugins in: another account on this install never sees them (camera captures, files plugin
 * folder ...). Without one: the shared `plugins/<plugin>` of app versions before per-account storage.
 */
class DefaultPluginContext(
    override val appContext: Context,
    override val pluginId: String,
    override val pluginVersion: String,
    accountId: String? = null,
) : PluginContext {
    private val folder: String = pluginFolder(accountId, pluginId)

    override val cacheDir: File =
        File(appContext.cacheDir, folder).apply { mkdirs() }
    override val filesDir: File =
        File(appContext.filesDir, folder).apply { mkdirs() }

    companion object {
        /** Relative folder of [pluginId]'s storage; refuses names that could leave their folder. */
        fun pluginFolder(accountId: String?, pluginId: String): String {
            require(isSafeSegment(pluginId)) { "invalid plugin id" }
            if (accountId == null) return "plugins/$pluginId"
            require(isSafeSegment(accountId)) { "invalid account id" }
            return "account_plugins/$accountId/$pluginId"
        }

        fun isSafeSegment(s: String): Boolean =
            s.isNotEmpty() && s != "." && s != ".." && !s.contains('/') && !s.contains('\\') && !s.contains('\u0000')
    }
}
