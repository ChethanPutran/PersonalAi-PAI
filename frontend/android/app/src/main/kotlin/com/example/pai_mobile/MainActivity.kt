package com.example.pai_mobile

import android.content.Intent
import android.net.Uri
import android.provider.Settings
import com.pai.agent.accessibility.OverlayApproval
import com.pai.agent.accessibility.OverlayHub
import com.pai.agent.accessibility.OverlayState
import com.pai.agent.bridge.PluginChannel
import com.example.pai_mobile.resources.ResourceProbe
import com.example.pai_mobile.update.UpdateInstaller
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
    private var updateInstaller: UpdateInstaller? = null

    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)

        permissionManager = PermissionManager(this)

        val channel = MethodChannel(
            flutterEngine.dartExecutor.binaryMessenger,
            PluginChannel.CHANNEL,
        )
        channel.setMethodCallHandler(
            PluginChannel(this, scope, permissionManager)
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
                else -> result.notImplemented()
            }
        }
        OverlayHub.channel = overlay
        // Resource figures for the backend (Dart side: lib/device/resource_reporter.dart)
        MethodChannel(flutterEngine.dartExecutor.binaryMessenger, ResourceProbe.CHANNEL)
            .setMethodCallHandler(ResourceProbe(applicationContext))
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

    override fun cleanUpFlutterEngine(flutterEngine: FlutterEngine) {
        OverlayHub.channel = null          // the engine is going away: the panel falls back to "Open PAI"
        super.cleanUpFlutterEngine(flutterEngine)
    }

    override fun onDestroy() {
        updateInstaller?.dispose()
        updateInstaller = null
        super.onDestroy()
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
