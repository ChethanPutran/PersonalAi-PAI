import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';

import 'desktop_files_guard.dart';

/// The plugin language as the native side expects it: `kotlin`, `native`, ...
///
/// Callers used to pass `PluginLanguage.kotlin.toString()`, which is `"PluginLanguage.kotlin"`; the Android
/// side matches `"kotlin"` exactly, so every Kotlin plugin fell through to the native `.so` loader and failed
/// with "bad ELF magic" on its `plugin.dex`.
String wireLanguage(String type) {
  final t = type.contains('.') ? type.split('.').last : type;
  return t.trim().toLowerCase();
}

class PluginRuntime {
  static const _tag = '[PluginRuntime]';
  static const _channel = MethodChannel('pai/plugin_runtime');

  /// The signed-in account, sent with every load: on Android a plugin's files and cache are that account's own
  /// (another account on this install never sees them). Null = no account scope (tests, older callers).
  final String? accountId;

  /// Checks run before a call reaches a native module, by module name (the Linux desktop's Files settings).
  final Map<String, InvokeGuard> invokeGuards;

  PluginRuntime({this.accountId, this.invokeGuards = const {}});

  // ---------------------------------------------------------------
  // Load / unload
  // ---------------------------------------------------------------

  Future<Map<String, dynamic>> loadNativeModule({
    required String nativeModule,
    required String artifactPath,
    required String entrypoint,
    required List<String> capabilities,
    required List<String> permissions,
    String type = 'native',
    Map<String, dynamic>? config,
  }) async {
    debugPrint('$_tag loadNativeModule:');
    debugPrint('$_tag   nativeModule = $nativeModule');
    debugPrint('$_tag   artifactPath = $artifactPath');
    debugPrint('$_tag   type         = $type');

    final module = nativeModule.trim();
    final artifact = artifactPath.trim();

    if (module.isEmpty) {
      return {'ok': false, 'code': 'INVALID_ARGS', 'error': 'nativeModule cannot be empty'};
    }

    if (artifact.isEmpty) {
      return {'ok': false, 'code': 'INVALID_ARGS', 'error': 'artifactPath cannot be empty'};
    }

    if (!await File(artifact).exists()) {
      return {'ok': false, 'code': 'ARTIFACT_NOT_FOUND', 'error': 'Native artifact does not exist: $artifact'};
    }

    try {
      final r = await _channel.invokeMethod<Map<dynamic, dynamic>>('loadNativeModule', {
        'nativeModule': nativeModule,
        'artifactPath': artifactPath,
        'entrypoint': entrypoint,
        'capabilities': capabilities,
        'permissions': permissions,
        'type': wireLanguage(type),
        // The plugin's settings (effective values); a plugin without settings ignores them.
        'config': ?config,
        'accountId': ?accountId,
      });

      final map = (r ?? const <dynamic, dynamic>{}).cast<String, dynamic>();
      if (map.isEmpty) {
        return {'ok': false, 'error': 'empty_response_from_native'};
      }

      // Normalise: Linux sends CSV, Android sends List.
      List<String> asList(dynamic v) {
        if (v == null) return const [];
        if (v is List) return List<String>.from(v);
        if (v is String) {
          return v.isEmpty ? const [] : v.split(',').map((s) => s.trim()).toList();
        }
        return const [];
      }

      if (map['denied'] != null) {
        map['denied'] = asList(map['denied']);
      }
      if (map['permissions'] != null) {
        map['permissions'] = asList(map['permissions']);
      }
      if (map['capabilities'] != null) {
        map['capabilities'] = asList(map['capabilities']);
      }
      if (map['denied'] != null) {
        map['denied'] = asList(map['denied']);
      }
      if (map['permissions'] != null) {
        map['permissions'] = asList(map['permissions']);
      }
      if (map['capabilities'] != null) {
        map['capabilities'] = asList(map['capabilities']);
      }
      // Surface pending as a distinct error so the caller can prompt + retry.
      if (map['error'] == 'permissions_pending') {
        return {
          'ok': false,
          'error': 'permissions_pending',
          'name': map['name'] ?? '',
          'pending': map['pending'] ?? '',
        };
      }

      debugPrint('$_tag loadNativeModule($nativeModule) → $map');
      return map;
    } on MissingPluginException catch (e) {
      debugPrint('$_tag loadNativeModule → MissingPluginException: $e');
      return {'ok': false, 'error': 'native_channel_missing'};
    } on PlatformException catch (e) {
      debugPrint(
        '$_tag loadNativeModule → PlatformException: '
        'code=${e.code} message=${e.message}',
      );
      return {'ok': false, 'error': e.message ?? 'platform_exception', 'code': e.code};
    } catch (e, st) {
      debugPrint('$_tag loadNativeModule → unexpected: $e');
      debugPrintStack(stackTrace: st);
      return {'ok': false, 'error': e.toString()};
    }
  }

  Future<void> grantPermissions({required String nativeModule, required List<String> permissions}) async {
    await _channel.invokeMethod('grantPermissions', {'nativeModule': nativeModule, 'permissions': permissions});
  }

  Future<void> denyPermissions({required String nativeModule, required List<String> permissions}) async {
    await _channel.invokeMethod('denyPermissions', {'nativeModule': nativeModule, 'permissions': permissions});
  }

  /// Uninstall: forget every permission decision made for this plugin, so a reinstall asks again.
  /// Never throws (a platform without per-plugin decisions simply has nothing to forget).
  Future<void> forgetPermissions(String nativeModule) async {
    try {
      await _channel.invokeMethod('forgetPermissions', {'nativeModule': nativeModule});
      debugPrint('$_tag forgetPermissions($nativeModule) ok');
    } on MissingPluginException {
      // platform without a native permission store
    } on PlatformException catch (e) {
      debugPrint('$_tag forgetPermissions($nativeModule) error: code=${e.code} message=${e.message}');
    } catch (e) {
      debugPrint('$_tag forgetPermissions($nativeModule) unexpected: $e');
    }
  }

  Future<void> unloadNativeModule(String nativeModule) async {
    debugPrint('$_tag unloadNativeModule($nativeModule)');
    try {
      await _channel.invokeMethod('unloadNativeModule', {'nativeModule': nativeModule});
      debugPrint('$_tag unloadNativeModule($nativeModule) ok');
    } on PlatformException catch (e) {
      debugPrint(
        '$_tag unloadNativeModule($nativeModule) error: '
        'code=${e.code} message=${e.message}',
      );
    }
  }

  // PluginRuntime — replace body
  Future<String> getAbi() async {
    if (!Platform.isAndroid) {
      // Native platforms: read from Platform.operatingSystemVersion
      // if needed; on Linux/Windows desktop x86_64 is the norm.
      return Platform.version.contains('arm64') ? 'arm64' : 'x86_64';
    }
    try {
      return await _channel.invokeMethod<String>('getAbi') ?? 'unknown';
    } catch (e) {
      return 'unknown';
    }
  }

  // ---------------------------------------------------------------
  // Introspection
  // ---------------------------------------------------------------

  Future<bool> isModuleAvailable(String nativeModule) async {
    try {
      final r = await _channel.invokeMethod<bool>('isModuleAvailable', {'nativeModule': nativeModule});
      final result = r ?? false;
      debugPrint('$_tag isModuleAvailable($nativeModule) → $result');
      return result;
    } catch (e) {
      debugPrint('$_tag isModuleAvailable($nativeModule) error: $e');
      return false;
    }
  }

  Future<List<String>> listModules() async {
    try {
      final r = await _channel.invokeMethod<List<dynamic>>('listModules');
      final list = (r ?? const []).cast<String>();
      debugPrint('$_tag listModules() → $list');
      return list;
    } catch (e) {
      debugPrint('$_tag listModules() error: $e');
      return const [];
    }
  }

  // ---------------------------------------------------------------
  // Invoke
  // ---------------------------------------------------------------

  Future<Map<String, dynamic>> invoke({
    required String nativeModule,
    required String capability,
    Map<String, dynamic> parameters = const {},
  }) async {
    debugPrint('$_tag invoke:');
    debugPrint('$_tag   nativeModule = $nativeModule');
    debugPrint('$_tag   capability   = $capability');
    debugPrint('$_tag   parameters   = $parameters');

    try {
      final refused = await invokeGuards[nativeModule]?.call(capability, parameters);
      if (refused != null) return {...refused, 'capability': capability};
      final r = await _channel.invokeMethod<Map<dynamic, dynamic>>('invoke', {
        'nativeModule': nativeModule,
        'capability': capability,
        'parameters': parameters,
      });
      final out = (r ?? const {}).cast<String, dynamic>();
      debugPrint('$_tag invoke($capability) → $out');
      return out;
    } on MissingPluginException catch (e) {
      debugPrint('$_tag invoke($capability) → MissingPluginException: $e');
      return {'ok': 'false', 'error': 'native_channel_missing', 'capability': capability};
    } on PlatformException catch (e) {
      debugPrint('$_tag invoke($capability) → PlatformException:');
      debugPrint('$_tag   code    = ${e.code}');
      debugPrint('$_tag   message = ${e.message}');
      debugPrint('$_tag   details = ${e.details}');
      return {'ok': 'false', 'error': e.message ?? 'platform_exception', 'code': e.code, 'capability': capability};
    } catch (e, st) {
      debugPrint('$_tag invoke($capability) → unexpected: $e');
      debugPrintStack(stackTrace: st);
      return {'ok': 'false', 'error': e.toString(), 'capability': capability};
    }
  }

  Future<Map<String, dynamic>> debugRegistry() async {
    try {
      final r = await _channel.invokeMethod<Map<dynamic, dynamic>>('debugRegistry');
      return (r ?? const {}).cast<String, dynamic>();
    } catch (e) {
      debugPrint('$_tag debugRegistry error: $e');
      return {};
    }
  }

  // ---------------------------------------------------------------
  // Permissions
  // ---------------------------------------------------------------

  Future<Map<String, dynamic>> requestPermissions({
    required String nativeModule,
    required List<String> permissions,
  }) async {
    debugPrint(
      '$_tag requestPermissions('
      'nativeModule=$nativeModule, permissions=$permissions)',
    );

    try {
      final r = await _channel.invokeMethod<Map<dynamic, dynamic>>('requestPermissions', {
        'nativeModule': nativeModule,
        'permissions': permissions,
      });
      final out = (r ?? const {}).cast<String, dynamic>();
      debugPrint('$_tag requestPermissions → $out');
      return out;
    } on PlatformException catch (e) {
      debugPrint(
        '$_tag requestPermissions error: '
        'code=${e.code} message=${e.message}',
      );
      return {'ok': false, 'error': e.message ?? 'platform_exception'};
    } catch (e) {
      debugPrint('$_tag requestPermissions unexpected: $e');
      return {'ok': 'false', 'error': e.toString()};
    }
  }

  /// Android: offers to turn the phone's Location on when it is off (the system's own box, or a notification while PAI
  /// is in the background). True when it is on afterwards. Other platforms have no such switch: false, never throws.
  Future<bool> turnOnLocation() async {
    try {
      return await _channel.invokeMethod<bool>('turnOnLocation') ?? false;
    } on MissingPluginException {
      return false;
    } on PlatformException catch (e) {
      debugPrint('$_tag turnOnLocation error: code=${e.code} message=${e.message}');
      return false;
    }
  }

  /// Computer control on Android needs PAI's Accessibility Service, which only the user can switch on in
  /// Android Settings. `enabled`: switched on; `connected`: running, so plugins can use it. Null when the
  /// platform has no such service (every non-Android platform) or the native side cannot answer.
  Future<({bool enabled, bool connected})?> accessibilityStatus() async {
    try {
      final r = await _channel.invokeMethod<Map<dynamic, dynamic>>('accessibilityStatus');
      if (r == null) return null;
      return (enabled: r['enabled'] == true, connected: r['connected'] == true);
    } on MissingPluginException {
      return null;
    } on PlatformException {
      return null;
    } catch (_) {
      return null;
    }
  }

  /// Opens Android's Accessibility settings, where the user turns the service on. False when it could not open.
  Future<bool> openAccessibilitySettings() async {
    try {
      return await _channel.invokeMethod<bool>('openAccessibilitySettings') ?? false;
    } catch (_) {
      return false;
    }
  }

  /// Pushes new settings to a loaded plugin. False when the module is not loaded, the plugin takes no
  /// settings, or this platform has no such call (the settings then apply at the next load).
  Future<bool> configurePlugin(String nativeModule, Map<String, dynamic> config) async {
    try {
      final r = await _channel.invokeMethod<Map<dynamic, dynamic>>('configurePlugin', {
        'nativeModule': nativeModule,
        'config': config,
      });
      return r != null && r['ok'] == true;
    } on MissingPluginException {
      return false;
    } on PlatformException {
      return false;
    } catch (_) {
      return false;
    }
  }

  /// Android "All files access" (needed for shared folders such as Pictures). Null when unknown / not Android.
  Future<bool?> allFilesAccessGranted() async {
    try {
      final r = await _channel.invokeMethod<Map<dynamic, dynamic>>('allFilesAccessStatus');
      if (r == null) return null;
      return r['granted'] == true;
    } catch (_) {
      return null;
    }
  }

  /// Is the phone on a charger right now? Null when unknown / not Android.
  Future<bool?> isCharging() async {
    try {
      return await _channel.invokeMethod<bool>('isCharging');
    } catch (_) {
      return null;
    }
  }

  /// Opens Android's "All files access" screen for PAI. False when it could not open.
  Future<bool> openAllFilesAccessSettings() async {
    try {
      return await _channel.invokeMethod<bool>('openAllFilesAccessSettings') ?? false;
    } catch (_) {
      return false;
    }
  }

  /// What the user has ALREADY decided on this device, without asking: {permission: granted|denied|pending}.
  ///
  /// Returns null when this platform cannot answer without prompting (Android asks on request; no native
  /// method yet): the caller must then treat every permission as unknown, never as granted or denied.
  ///
  /// Decisions belong to ONE plugin ([nativeModule]): what the user allowed the camera plugin says nothing
  /// about the files plugin.
  Future<Map<String, String>?> permissionStatus(String nativeModule, List<String> permissions) async {
    try {
      final r = await _channel.invokeMethod<Map<dynamic, dynamic>>('permissionStatus', {
        'nativeModule': nativeModule,
        'permissions': permissions,
      });
      if (r == null) return null;
      return {for (final e in r.entries) e.key.toString(): e.value.toString()};
    } on MissingPluginException {
      return null;
    } on PlatformException {
      return null;
    } catch (_) {
      return null;
    }
  }
}
