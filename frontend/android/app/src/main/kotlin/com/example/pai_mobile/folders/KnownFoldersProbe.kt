package com.example.pai_mobile.folders

import android.content.Context
import android.os.Environment
import io.flutter.plugin.common.MethodCall
import io.flutter.plugin.common.MethodChannel
import java.io.File

/**
 * Tells the backend where this phone really keeps its public folders (Dart side: lib/device/known_folders_reporter.dart).
 * Layouts differ between makers and storage setups, so the backend must not guess `/storage/emulated/0/...`.
 * Platform calls only: no permission is requested and no directory is listed or created. A failing probe
 * leaves its entry out; the call never throws.
 */
class KnownFoldersProbe(private val context: Context) : MethodChannel.MethodCallHandler {

    companion object {
        const val CHANNEL = "pai/known_folders"

        // Names match the backend's KnownFolder enum (src/pai/files/models.py).
        private val PUBLIC_DIRS = mapOf(
            "downloads" to Environment.DIRECTORY_DOWNLOADS,
            "documents" to Environment.DIRECTORY_DOCUMENTS,
            "pictures" to Environment.DIRECTORY_PICTURES,
            "dcim" to Environment.DIRECTORY_DCIM,
            "music" to Environment.DIRECTORY_MUSIC,
            "videos" to Environment.DIRECTORY_MOVIES,
        )
    }

    override fun onMethodCall(call: MethodCall, result: MethodChannel.Result) {
        when (call.method) {
            "read" -> result.success(read())
            else -> result.notImplemented()
        }
    }

    private fun <T> safe(block: () -> T?): T? = try { block() } catch (_: Throwable) { null }

    @Suppress("DEPRECATION") // the public directories are still the way to name them for a path-based plugin
    private fun read(): Map<String, Any> {
        val folders = HashMap<String, String>()
        val primary = safe { Environment.getExternalStorageDirectory().absolutePath }
        if (primary != null) {
            folders["root"] = primary
            folders["home"] = primary
        }
        for ((name, dir) in PUBLIC_DIRS) {
            safe { Environment.getExternalStoragePublicDirectory(dir).absolutePath }?.let { folders[name] = it }
        }
        return mapOf("folders" to folders, "volumes" to otherVolumes(primary))
    }

    /** Roots of removable / secondary volumes: each app-specific dir path cut at `/Android/`, the primary skipped. */
    private fun otherVolumes(primary: String?): List<String> {
        val dirs: Array<File?> = safe { context.getExternalFilesDirs(null) } ?: return emptyList()
        val roots = LinkedHashSet<String>()
        for (d in dirs) {
            val path = d?.absolutePath ?: continue
            val cut = path.indexOf("/Android/")
            if (cut <= 0) continue
            val root = path.substring(0, cut)
            if (root != primary) roots.add(root)
        }
        return roots.toList()
    }
}
