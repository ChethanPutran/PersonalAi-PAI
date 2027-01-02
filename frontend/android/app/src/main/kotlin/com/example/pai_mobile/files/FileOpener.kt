package com.example.pai_mobile.files

import android.app.Activity
import android.content.ActivityNotFoundException
import android.content.Intent
import android.webkit.MimeTypeMap
import androidx.core.content.FileProvider
import io.flutter.plugin.common.MethodCall
import io.flutter.plugin.common.MethodChannel
import java.io.File

/**
 * Opens a document copy in the phone's own app for its type (Dart side: lib/documents/document_opener.dart,
 * PAI-FE-015). Only a file inside `<cacheDir>/pai_open/` is shared, as a FileProvider content URI with READ
 * permission for the app that opens it (never write, never a file:// path). Answers "opened", "no_app",
 * "not_allowed" or "failed"; the call never throws.
 */
class FileOpener(private val activity: Activity) : MethodChannel.MethodCallHandler {

    companion object {
        const val CHANNEL = "pai/open_file"
        const val FOLDER = "pai_open"
        private const val AUTHORITY_SUFFIX = ".pai_open"

        /** True when [file] really lies under [dir] (after resolving "..", links): nothing else is ever shared. */
        fun isInside(file: File, dir: File): Boolean {
            val f = try { file.canonicalPath } catch (_: Exception) { return false }
            val d = try { dir.canonicalPath } catch (_: Exception) { return false }
            return f.startsWith(d + File.separator)
        }

        /** The MIME type Android apps are offered the file as; unknown = a generic binary type. */
        fun mimeFor(extension: String, lookup: (String) -> String?): String =
            extension.lowercase().takeIf { it.isNotEmpty() }?.let(lookup) ?: "application/octet-stream"
    }

    override fun onMethodCall(call: MethodCall, result: MethodChannel.Result) {
        when (call.method) {
            "open" -> result.success(open(call.argument<String>("path")))
            else -> result.notImplemented()
        }
    }

    private fun open(path: String?): String {
        if (path.isNullOrEmpty()) return "failed"
        val file = File(path)
        if (!isInside(file, File(activity.cacheDir, FOLDER)) || !file.isFile) return "not_allowed"
        val uri = try {
            FileProvider.getUriForFile(activity, activity.packageName + AUTHORITY_SUFFIX, file)
        } catch (_: IllegalArgumentException) {
            return "not_allowed"
        }
        val mime = mimeFor(file.extension) { MimeTypeMap.getSingleton().getMimeTypeFromExtension(it) }
        val intent = Intent(Intent.ACTION_VIEW)
            .setDataAndType(uri, mime)
            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        return try {
            activity.startActivity(intent)
            "opened"
        } catch (_: ActivityNotFoundException) {
            "no_app"
        } catch (_: SecurityException) {
            "failed"
        }
    }
}
