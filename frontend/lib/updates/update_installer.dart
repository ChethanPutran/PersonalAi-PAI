/// Dart side of the `pai/updater` MethodChannel (Kotlin: `update/UpdateInstaller.kt`).
///
/// Native does the Android-only parts: PackageInstaller, the signing-certificate check, metered-network check,
/// "install unknown apps" permission. Everything it is given has already been verified in Dart; native additionally
/// re-hashes the bytes it writes into the install session and refuses on a mismatch.
library;

import 'dart:async';

import 'package:flutter/services.dart';

import 'update_policy.dart';

enum InstallStatus { success, pendingUserAction, failure }

class InstallResult {
  const InstallResult(this.status, this.message, [this.code]);

  final InstallStatus status;
  final String message;

  /// Stable failure code from native: `signature_mismatch`, `version_mismatch`, `integrity`, `aborted`,
  /// `blocked`, `conflict`, `incompatible`, `invalid`, `storage`, `not_allowed`, `failure`, ...
  final String? code;

  factory InstallResult.fromMap(Map<Object?, Object?> m) {
    final s = m['status']?.toString();
    return InstallResult(
      s == 'success'
          ? InstallStatus.success
          : s == 'pending_user_action'
              ? InstallStatus.pendingUserAction
              : InstallStatus.failure,
      m['message']?.toString() ?? '',
      m['code']?.toString(),
    );
  }
}

class UpdateInstallerChannel {
  UpdateInstallerChannel([MethodChannel? channel]) : _channel = channel ?? const MethodChannel(channelName) {
    _channel.setMethodCallHandler(_onNativeCall);
  }

  static const String channelName = 'pai/updater';

  final MethodChannel _channel;
  final StreamController<InstallResult> _results = StreamController<InstallResult>.broadcast();

  /// Later install outcomes (after the user confirmed or refused, or the platform finished). The first outcome is
  /// also the return value of [installApk].
  Stream<InstallResult> get results => _results.stream;

  Future<dynamic> _onNativeCall(MethodCall call) async {
    if (call.method == 'installStatus' && call.arguments is Map) {
      _results.add(InstallResult.fromMap(call.arguments as Map<Object?, Object?>));
    }
    return null;
  }

  Future<int> installedVersionCode() async => (await _channel.invokeMethod<int>('installedVersionCode')) ?? 0;

  Future<String?> installedVersionName() => _channel.invokeMethod<String>('installedVersionName');

  /// The device's preferred architecture as used in manifests (`arm64`, `x86_64`, ...), from the primary ABI.
  Future<String> abi() async {
    final list = await _channel.invokeListMethod<String>('supportedAbis') ?? const <String>[];
    return list.isEmpty ? 'any' : archFromAbi(list.first);
  }

  Future<bool> isMetered() async => (await _channel.invokeMethod<bool>('isMetered')) ?? true;

  Future<bool> canRequestInstalls() async => (await _channel.invokeMethod<bool>('canRequestInstalls')) ?? false;

  /// Opens Android's "Install unknown apps" screen for PAI.
  Future<void> openInstallSettings() => _channel.invokeMethod<void>('openInstallSettings');

  /// Hands the verified APK to PackageInstaller. [sha256], [size] and [versionCode] let native re-check what it
  /// writes and what the APK says it is. Returns the first outcome; see [results] for later ones.
  Future<InstallResult> installApk({
    required String path,
    required String sha256,
    required int size,
    required int versionCode,
  }) async {
    try {
      final m = await _channel.invokeMapMethod<Object?, Object?>('installApk', {
        'path': path,
        'sha256': sha256,
        'size': size,
        'versionCode': versionCode,
      });
      if (m == null) return const InstallResult(InstallStatus.failure, 'The installer returned nothing.');
      return InstallResult.fromMap(m);
    } on PlatformException catch (e) {
      return InstallResult(InstallStatus.failure, e.message ?? 'The installer failed.', e.code);
    }
  }

  /// Re-opens the system confirmation screen of an install that is waiting for the user (false if none is).
  Future<bool> launchPendingInstall() async => (await _channel.invokeMethod<bool>('launchPendingInstall')) ?? false;

  void dispose() {
    _channel.setMethodCallHandler(null);
    _results.close();
  }
}
