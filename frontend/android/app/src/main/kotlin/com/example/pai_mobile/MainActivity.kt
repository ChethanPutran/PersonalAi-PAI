package com.example.pai_mobile

import android.content.Intent
import android.net.Uri
import android.provider.Settings
import com.pai.agent.accessibility.OverlayApproval
import com.pai.agent.accessibility.OverlayHub
import com.pai.agent.accessibility.OverlayState
import com.pai.agent.accessibility.OverlayVoice
import com.pai.agent.bridge.PluginChannel
import com.example.pai_mobile.files.FileOpener
import com.example.pai_mobile.folders.KnownFoldersProbe
import com.example.pai_mobile.resources.ResourceProbe
import com.example.pai_mobile.update.UpdateInstaller
import com.example.pai_mobile.voice.VoiceCallBridge
import com.example.pai_mobile.voice.VoiceCallService
import com.example.pai_mobile.wake.WakeBridge
import com.example.pai_mobile.wake.WakeWordService
import androidx.lifecycle.Lifecycle
import com.pai.agent.permissions.LocationSwitch
import com.pai.agent.permissions.PermissionManager
import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.MethodChannel
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob

class MainActivity : FlutterActivity() {

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private lateinit var permissionManager: PermissionManager
    private lateinit var locationSwitch: LocationSwitch
    private var updateInstaller: UpdateInstaller? = null

    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)

        permissionManager = PermissionManager(this)
        locationSwitch = LocationSwitch(this) { lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED) }

        val channel = MethodChannel(
            flutterEngine.dartExecutor.binaryMessenger,
            PluginChannel.CHANNEL,
        )
        channel.setMethodCallHandler(
            PluginChannel(this, scope, permissionManager, locationSwitch)
        )

        // Floating-button bridge: Flutter pushes what to show; the service sends the user's taps back.
        val overlay = MethodChannel(flutterEngine.dartExecutor.binaryMessenger, OverlayHub.CHANNEL)
        overlay.setMethodCallHandler { call, result ->
            when (call.method) {
                "setState" -> {
                    val a = call.argument<Map<String, Any?>>("approval")
                    OverlayHub.update(
                        OverlayState(
                            agentId = call.argument<String>("agentId"),
                            status = call.argument<String>("status") ?: "",
                            agentActive = call.argument<Boolean>("agentActive") ?: false,
                            approval = a?.let {
                                OverlayApproval(
                                    taskId = it["taskId"] as? String ?: return@let null,
                                    title = it["title"] as? String ?: "",
                                    detail = it["detail"] as? String ?: "",
                                    risk = it["risk"] as? String ?: "high",
                                    scopes = (it["scopes"] as? String)?.split(",")?.filter { x -> x.isNotBlank() } ?: listOf("once"),
                                    agentTools = (it["agentTools"] as? String) == "true",
                                )
                            },
                        )
                    )
                    result.success(null)
                }
                "setEnabled" -> {
                    OverlayHub.setEnabled(this, call.argument<Boolean>("enabled") ?: true)
                    result.success(null)
                }
                "isEnabled" -> result.success(OverlayHub.isEnabled(this))
                // A wake-word voice turn running in the background: the panel shows it (null/absent = none).
                "setVoice" -> {
                    val phase = call.argument<String>("phase")
                    OverlayHub.setVoice(
                        if (phase == null) null
                        else OverlayVoice(phase, call.argument<String>("heard") ?: "")
                    )
                    result.success(null)
                }
                else -> result.notImplemented()
            }
        }
        OverlayHub.channel = overlay
        // Wake word: the foreground microphone service (Dart side: lib/services/voice/wake/wake_background.dart)
        val wake = MethodChannel(flutterEngine.dartExecutor.binaryMessenger, WakeWordService.CHANNEL)
        wake.setMethodCallHandler { call, result ->
            when (call.method) {
                "start" -> {
                    try {
                        WakeWordService.start(applicationContext, call.argument<String>("text") ?: "Listening for your wake word")
                        result.success(true)
                    } catch (e: Exception) { result.success(false) }
                }
                "update" -> { WakeWordService.update(applicationContext, call.argument<String>("text") ?: ""); result.success(null) }
                "stop" -> { WakeWordService.stop(applicationContext); result.success(null) }
                "running" -> result.success(WakeWordService.running)
                else -> result.notImplemented()
            }
        }
        WakeBridge.channel = wake
        // A voice call that outlives its screen: microphone service, notification, bubble over other apps
        // (Dart side: lib/services/voice/voice_call.dart)
        val voiceCall = MethodChannel(flutterEngine.dartExecutor.binaryMessenger, VoiceCallService.CHANNEL)
        voiceCall.setMethodCallHandler { call, result ->
            when (call.method) {
                "start" -> {
                    try {
                        VoiceCallService.start(applicationContext, call.argument<String>("text") ?: "Listening")
                        result.success(true)
                    } catch (e: Exception) { result.success(false) }
                }
                "update" -> {
                    VoiceCallService.update(
                        applicationContext,
                        call.argument<String>("text") ?: "",
                        call.argument<String>("phase") ?: "listening",
                    )
                    result.success(null)
                }
                "stop" -> { VoiceCallService.stop(applicationContext); result.success(null) }
                "showBubble" -> { VoiceCallService.showBubble(applicationContext); result.success(null) }
                "hideBubble" -> { VoiceCallService.hideBubble(applicationContext); result.success(null) }
                "showApproval" -> result.success(
                    VoiceCallService.showApproval(applicationContext, call.arguments<Map<String, Any?>>() ?: emptyMap())
                )
                "hideApproval" -> { VoiceCallService.hideApproval(applicationContext); result.success(null) }
                "canDrawOverlays" -> result.success(VoiceCallService.canDrawOverlays(applicationContext))
                "requestOverlay" -> {
                    try {
                        startActivity(
                            Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:$packageName"))
                        )
                    } catch (e: Exception) {}
                    result.success(null)
                }
                else -> result.notImplemented()
            }
        }
        VoiceCallBridge.channel = voiceCall
        // Resource figures for the backend (Dart side: lib/device/resource_reporter.dart)
        MethodChannel(flutterEngine.dartExecutor.binaryMessenger, ResourceProbe.CHANNEL)
            .setMethodCallHandler(ResourceProbe(applicationContext))
        // Where this phone keeps its public folders, for the backend's folder-name resolver
        // (Dart side: lib/device/known_folders_reporter.dart)
        MethodChannel(flutterEngine.dartExecutor.binaryMessenger, KnownFoldersProbe.CHANNEL)
            .setMethodCallHandler(KnownFoldersProbe(applicationContext))
        // Opening a document in the phone's own app (Dart side: lib/documents/document_opener.dart)
        MethodChannel(flutterEngine.dartExecutor.binaryMessenger, FileOpener.CHANNEL)
            .setMethodCallHandler(FileOpener(this))
        // App self-update (PackageInstaller): Dart side is lib/updates/update_installer.dart
        val updateChannel = MethodChannel(
            flutterEngine.dartExecutor.binaryMessenger,
            UpdateInstaller.CHANNEL,
        )
        updateInstaller?.dispose()
        updateInstaller = UpdateInstaller(this, scope, updateChannel).also {
            updateChannel.setMethodCallHandler(it)
        }
    }

    /** The call notification or the call bubble was tapped: show the voice screen of the running call. */
    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        if (intent.getBooleanExtra(VoiceCallService.EXTRA_OPEN_VOICE, false)) {
            intent.removeExtra(VoiceCallService.EXTRA_OPEN_VOICE)
            VoiceCallBridge.channel?.invokeMethod("open", null)
        }
    }

    override fun cleanUpFlutterEngine(flutterEngine: FlutterEngine) {
        VoiceCallBridge.channel = null
        WakeBridge.channel = null
        OverlayHub.setVoice(null)
        OverlayHub.channel = null          // the engine is going away: the panel falls back to "Open PAI"
        super.cleanUpFlutterEngine(flutterEngine)
    }

    override fun onDestroy() {
        updateInstaller?.dispose()
        updateInstaller = null
        super.onDestroy()
    }

    @Deprecated("FlutterActivity has no activity result API")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        @Suppress("DEPRECATION")
        super.onActivityResult(requestCode, resultCode, data)
        if (::locationSwitch.isInitialized) locationSwitch.onActivityResult(requestCode)
    }

    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<out String>,
        grantResults: IntArray,
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        permissionManager.onRequestPermissionsResult(
            requestCode, permissions, grantResults,
        )
    }
}
