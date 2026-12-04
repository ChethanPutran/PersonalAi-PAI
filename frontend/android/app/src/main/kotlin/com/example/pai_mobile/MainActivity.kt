package com.example.pai_mobile

import android.content.Intent
import android.net.Uri
import android.provider.Settings
import com.pai.agent.bridge.PluginChannel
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
