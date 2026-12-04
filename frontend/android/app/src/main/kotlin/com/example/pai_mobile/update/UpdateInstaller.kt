package com.example.pai_mobile.update

import android.app.Activity
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageInfo
import android.content.pm.PackageInstaller
import android.content.pm.PackageManager
import android.net.ConnectivityManager
import android.net.Uri
import android.os.Build
import android.provider.Settings
import io.flutter.plugin.common.MethodCall
import io.flutter.plugin.common.MethodChannel
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import java.io.File
import java.io.FileInputStream
import java.security.MessageDigest

/**
 * Android half of the PAI self-update (Dart side: lib/updates/update_installer.dart, channel "pai/updater").
 *
 * Dart has already verified the signed manifest and the file's size + sha256. This class adds, natively:
 *  - the APK must be for THIS package, carry the signed versionCode, be newer than the installed one, and be
 *    signed by the same certificate (or one the installed app's rotation lineage allows) - checked BEFORE a
 *    session is created, with a plain message;
 *  - the bytes written into the PackageInstaller session are re-hashed while copying and compared with the signed
 *    sha256 and size before the session is committed;
 *  - the session is pinned to this app's package name (setAppPackageName).
 *
 * Silent installs are not possible for a sideloaded app: Android may still ask the user to confirm
 * (STATUS_PENDING_USER_ACTION), which is reported to Dart and the confirmation screen is launched.
 */
class UpdateInstaller(
    private val activity: Activity,
    private val scope: CoroutineScope,
    private val channel: MethodChannel,
) : MethodChannel.MethodCallHandler {

    companion object {
        const val CHANNEL = "pai/updater"
        private const val ACTION_STATUS = "com.example.pai_mobile.update.INSTALL_STATUS"
        private const val APK_NAME = "pai-update.apk"
    }

    private val context: Context = activity.applicationContext

    // Only touched on the main thread.
    private var receiver: BroadcastReceiver? = null
    private var activeSessionId = -1
    private var firstReply: MethodChannel.Result? = null
    private var pendingConfirm: Intent? = null
    private var installing = false

    // ---- channel -----------------------------------------------------------------------------------------------

    override fun onMethodCall(call: MethodCall, result: MethodChannel.Result) {
        try {
            when (call.method) {
                "installedVersionCode" -> result.success(versionCodeOf(installedInfo(0)))
                "installedVersionName" -> result.success(installedInfo(0).versionName)
                "supportedAbis" -> result.success(Build.SUPPORTED_ABIS.toList())
                "isMetered" -> result.success(isMetered())
                "canRequestInstalls" -> result.success(canInstall())
                "openInstallSettings" -> {
                    openInstallSettings()
                    result.success(null)
                }
                "installApk" -> installApk(call, result)
                "launchPendingInstall" -> result.success(launchPendingInstall())
                else -> result.notImplemented()
            }
        } catch (e: Exception) {
            result.error("failure", e.message ?: e.javaClass.simpleName, null)
        }
    }

    fun dispose() {
        unregister()
        channel.setMethodCallHandler(null)
    }

    // ---- small queries -------------------------------------------------------------------------------------------

    @Suppress("DEPRECATION")
    private fun installedInfo(extraFlags: Int): PackageInfo =
        context.packageManager.getPackageInfo(context.packageName, extraFlags)

    private fun versionCodeOf(info: PackageInfo): Long =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) info.longVersionCode else versionCodeLegacy(info)

    @Suppress("DEPRECATION")
    private fun versionCodeLegacy(info: PackageInfo): Long = info.versionCode.toLong()

    private fun isMetered(): Boolean {
        val cm = context.getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
        return cm.isActiveNetworkMetered
    }

    private fun canInstall(): Boolean =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) context.packageManager.canRequestPackageInstalls() else true

    private fun openInstallSettings() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val intent = Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:${context.packageName}"))
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        activity.startActivity(intent)
    }

    private fun launchPendingInstall(): Boolean {
        val pending = pendingConfirm ?: return false
        return try {
            val copy = Intent(pending)
            copy.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            activity.startActivity(copy)
            true
        } catch (e: Exception) {
            false
        }
    }

    // ---- result maps -------------------------------------------------------------------------------------------

    private fun map(status: String, message: String, code: String? = null): Map<String, Any?> =
        mapOf("status" to status, "message" to message, "code" to code)

    private fun failure(code: String, message: String) = map("failure", message, code)

    /** First outcome answers installApk; later ones are pushed to Dart as "installStatus". Main thread only. */
    private fun deliver(outcome: Map<String, Any?>) {
        val r = firstReply
        if (r != null) {
            firstReply = null
            r.success(outcome)
        } else {
            channel.invokeMethod("installStatus", outcome)
        }
    }

    // ---- install -------------------------------------------------------------------------------------------------

    private fun installApk(call: MethodCall, result: MethodChannel.Result) {
        val path = call.argument<String>("path")
        val sha256 = call.argument<String>("sha256")?.lowercase()
        val size = call.argument<Number>("size")?.toLong()
        val versionCode = call.argument<Number>("versionCode")?.toLong()
        if (path == null || sha256 == null || size == null || versionCode == null || size <= 0) {
            result.success(failure("invalid", "The install request is incomplete."))
            return
        }
        if (!canInstall()) {
            result.success(
                failure("not_allowed", "Allow PAI to install apps in Android settings (Install unknown apps), then try again.")
            )
            return
        }
        // A previous attempt that never reported back must not block a new one.
        if (installing) abandonActive()
        installing = true

        scope.launch(Dispatchers.IO) {
            var sessionId = -1
            var error: Map<String, Any?>? = null
            try {
                val file = File(path)
                error = precheck(file, size, versionCode)
                if (error == null) {
                    val staged = stage(file, sha256, size)
                    if (staged.first != null) error = staged.first else sessionId = staged.second
                }
            } catch (e: Exception) {
                error = failure("failure", "Could not prepare the update: ${e.message ?: e.javaClass.simpleName}")
            }
            val finalError = error
            val finalId = sessionId
            activity.runOnUiThread {
                if (finalError != null) {
                    installing = false
                    result.success(finalError)
                } else {
                    commit(finalId, result)
                }
            }
        }
    }

    /** The checks that can fail early with a clear message. Runs off the main thread. */
    @Suppress("DEPRECATION")
    private fun precheck(file: File, size: Long, expectedVersionCode: Long): Map<String, Any?>? {
        if (!file.isFile) return failure("invalid", "The downloaded update file is missing.")
        if (file.length() != size) return failure("integrity", "The downloaded update has the wrong size.")

        val flags = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            PackageManager.GET_SIGNING_CERTIFICATES
        } else {
            PackageManager.GET_SIGNATURES
        }
        val archive = context.packageManager.getPackageArchiveInfo(file.absolutePath, flags)
            ?: return failure("invalid", "The update file is not a readable Android package.")
        if (archive.packageName != context.packageName) {
            return failure("invalid", "The update file is for a different app (${archive.packageName}).")
        }
        val archiveCode = versionCodeOf(archive)
        if (archiveCode != expectedVersionCode) {
            return failure(
                "version_mismatch",
                "The update file says build $archiveCode but the signed release says build $expectedVersionCode."
            )
        }
        val installed = installedInfo(flags)
        if (archiveCode <= versionCodeOf(installed)) {
            return failure(
                "version_mismatch",
                "The update (build $archiveCode) is not newer than the installed app (build ${versionCodeOf(installed)}). " +
                    "Android does not allow installing an older build."
            )
        }
        val newSigners = currentSigners(archive)
        if (newSigners.isEmpty()) return failure("signature_mismatch", "The update file is not signed.")
        val oldSigners = currentSigners(installed)
        val sameSigners = newSigners == oldSigners
        val rotated = lineage(archive).containsAll(oldSigners)
        if (!sameSigners && !rotated) {
            return failure(
                "signature_mismatch",
                "The update is signed with a different certificate than the installed PAI, so Android would refuse it. " +
                    "It was not installed."
            )
        }
        return null
    }

    private fun sha256Hex(bytes: ByteArray): String =
        MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it) }

    @Suppress("DEPRECATION")
    private fun currentSigners(info: PackageInfo): Set<String> {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            val si = info.signingInfo ?: return emptySet()
            val sigs = si.apkContentsSigners ?: return emptySet()
            return sigs.map { sha256Hex(it.toByteArray()) }.toSet()
        }
        val sigs = info.signatures ?: return emptySet()
        return sigs.map { sha256Hex(it.toByteArray()) }.toSet()
    }

    /** Certificates of the signing-key rotation lineage (or just the current ones when there is none). */
    private fun lineage(info: PackageInfo): Set<String> {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            val si = info.signingInfo ?: return emptySet()
            if (si.hasPastSigningCertificates()) {
                val history = si.signingCertificateHistory ?: return emptySet()
                return history.map { sha256Hex(it.toByteArray()) }.toSet()
            }
        }
        return currentSigners(info)
    }

    /**
     * Copies [file] into a new PackageInstaller session while hashing it; the session is abandoned unless the bytes
     * are exactly the signed ones. Returns (error, sessionId).
     */
    private fun stage(file: File, expectedSha256: String, size: Long): Pair<Map<String, Any?>?, Int> {
        val installer = context.packageManager.packageInstaller
        val params = PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL)
        params.setAppPackageName(context.packageName)
        params.setSize(size)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            params.setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_NOT_REQUIRED)
        }
        val id = installer.createSession(params)
        var ok = false
        try {
            val session = installer.openSession(id)
            try {
                val md = MessageDigest.getInstance("SHA-256")
                var total = 0L
                FileInputStream(file).use { input ->
                    session.openWrite(APK_NAME, 0, size).use { out ->
                        val buf = ByteArray(64 * 1024)
                        while (true) {
                            val n = input.read(buf)
                            if (n < 0) break
                            total += n
                            if (total > size) throw IllegalStateException("the file is larger than the signed size")
                            md.update(buf, 0, n)
                            out.write(buf, 0, n)
                        }
                        out.flush()
                        session.fsync(out)
                    }
                }
                if (total != size) {
                    return Pair(failure("integrity", "The update file has the wrong size."), -1)
                }
                val actual = md.digest().joinToString("") { "%02x".format(it) }
                if (actual != expectedSha256) {
                    return Pair(failure("integrity", "The update file does not match the signed checksum."), -1)
                }
            } finally {
                session.close()
            }
            ok = true
            return Pair(null, id)
        } finally {
            if (!ok) {
                try {
                    installer.abandonSession(id)
                } catch (ignored: Exception) {
                }
            }
        }
    }

    /** Main thread. Registers the status receiver and commits the staged session. */
    private fun commit(sessionId: Int, result: MethodChannel.Result) {
        try {
            val installer = context.packageManager.packageInstaller
            val intent = Intent(ACTION_STATUS).setPackage(context.packageName)
            // PackageInstaller adds extras to this intent, so on Android 12+ the PendingIntent must be mutable.
            var flags = PendingIntent.FLAG_UPDATE_CURRENT
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) flags = flags or PendingIntent.FLAG_MUTABLE
            val pi = PendingIntent.getBroadcast(context, sessionId, intent, flags)

            activeSessionId = sessionId
            firstReply = result
            register()
            val session = installer.openSession(sessionId)
            try {
                session.commit(pi.intentSender)
            } finally {
                session.close()
            }
        } catch (e: Exception) {
            unregister()
            activeSessionId = -1
            firstReply = null
            installing = false
            try {
                context.packageManager.packageInstaller.abandonSession(sessionId)
            } catch (ignored: Exception) {
            }
            result.success(failure("failure", "Could not start the install: ${e.message ?: e.javaClass.simpleName}"))
        }
    }

    private fun register() {
        unregister()
        val r = object : BroadcastReceiver() {
            override fun onReceive(ctx: Context, intent: Intent) {
                onStatus(intent)
            }
        }
        receiver = r
        val filter = IntentFilter(ACTION_STATUS)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            context.registerReceiver(r, filter, Context.RECEIVER_NOT_EXPORTED)
        } else {
            context.registerReceiver(r, filter)
        }
    }

    private fun unregister() {
        val r = receiver ?: return
        receiver = null
        try {
            context.unregisterReceiver(r)
        } catch (ignored: Exception) {
        }
    }

    private fun abandonActive() {
        val id = activeSessionId
        unregister()
        activeSessionId = -1
        pendingConfirm = null
        firstReply = null
        installing = false
        if (id >= 0) {
            try {
                context.packageManager.packageInstaller.abandonSession(id)
            } catch (ignored: Exception) {
            }
        }
    }

    private fun finish() {
        unregister()
        activeSessionId = -1
        pendingConfirm = null
        installing = false
    }

    @Suppress("DEPRECATION")
    private fun confirmIntentOf(intent: Intent): Intent? =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            intent.getParcelableExtra(Intent.EXTRA_INTENT, Intent::class.java)
        } else {
            intent.getParcelableExtra<Intent>(Intent.EXTRA_INTENT)
        }

    private fun onStatus(intent: Intent) {
        val sid = intent.getIntExtra(PackageInstaller.EXTRA_SESSION_ID, -1)
        if (sid != activeSessionId) return // not ours (or a stale session)
        val status = intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE)
        val platformMessage = intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE) ?: ""

        when (status) {
            PackageInstaller.STATUS_PENDING_USER_ACTION -> {
                val confirm = confirmIntentOf(intent)
                pendingConfirm = confirm
                if (confirm != null) {
                    try {
                        val copy = Intent(confirm)
                        copy.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                        activity.startActivity(copy)
                    } catch (ignored: Exception) {
                        // Blocked (app in the background): Dart shows a button that calls launchPendingInstall.
                    }
                }
                deliver(map("pending_user_action", "Android needs you to confirm the update."))
            }
            PackageInstaller.STATUS_SUCCESS -> {
                finish()
                deliver(map("success", "Update installed."))
            }
            else -> {
                finish()
                val (code, message) = when (status) {
                    PackageInstaller.STATUS_FAILURE_ABORTED -> "aborted" to "The install was cancelled."
                    PackageInstaller.STATUS_FAILURE_BLOCKED -> "blocked" to
                        "Android blocked the install${suffix(platformMessage)}"
                    PackageInstaller.STATUS_FAILURE_CONFLICT -> "conflict" to
                        "The update conflicts with the installed app${suffix(platformMessage)}"
                    PackageInstaller.STATUS_FAILURE_INCOMPATIBLE -> "incompatible" to
                        "The update is not compatible with this device${suffix(platformMessage)}"
                    PackageInstaller.STATUS_FAILURE_INVALID -> "invalid" to
                        "Android says the update file is invalid${suffix(platformMessage)}"
                    PackageInstaller.STATUS_FAILURE_STORAGE -> "storage" to
                        "Not enough storage to install the update${suffix(platformMessage)}"
                    else -> "failure" to "The install failed${suffix(platformMessage)}"
                }
                deliver(failure(code, message))
            }
        }
    }

    private fun suffix(platformMessage: String): String =
        if (platformMessage.isBlank()) "." else ": $platformMessage"
}
