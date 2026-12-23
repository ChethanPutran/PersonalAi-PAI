import 'dart:io';

import 'package:shared_preferences/shared_preferences.dart';

import '../core/api/api_client.dart';
import '../core/app_version.dart';
import '../models/device.dart';

/// Features this app reports at registration (`metadata.features`).
const List<String> kDeviceFeatures = ['transfer.pause'];

class DeviceRegistration {
  final ApiClient api;

  /// The signed-in account. Each account on this install keeps its OWN device id (`device_id@<account>`): with one
  /// shared id, a second account was given a new device by the backend (it never hands one account's device to
  /// another) and the app saved that id over the first account's, so the first account came back to yet another
  /// new device and lost its plugins. Null = the shared key (tests, older callers).
  final String? accountId;

  DeviceRegistration(this.api, {this.accountId});

  /// The key app versions before per-account ids used for every account.
  static const sharedKey = 'device_id';

  String get _key => accountId == null ? sharedKey : 'device_id@$accountId';

  /// Set by [register]: true when this account had no id of its own, the shared id of an older app version was
  /// sent, and the backend answered with that same id, i.e. the device (and the plugins installed for it on this
  /// install) belongs to this account. Only then may the caller move the shared plugins and settings to it.
  bool adoptedSharedDevice = false;

  String? _sentSharedId;

  // -----------------------------------------------------------------
  // Payload
  // -----------------------------------------------------------------

  Future<Map<String, dynamic>> createRegistrationPayload() async {
    final prefs = await SharedPreferences.getInstance();
    _sentSharedId = null;
    var existingId = prefs.getString(_key);
    if ((existingId == null || existingId.isEmpty) && accountId != null) {
      // First sign-in of this account since per-account ids: offer the shared id; the backend keeps it only if the
      // device is this account's (otherwise it registers a new device for this account and the shared id stays).
      existingId = prefs.getString(sharedKey);
      if (existingId != null && existingId.isNotEmpty) _sentSharedId = existingId;
    }

    final payload = <String, dynamic>{
      'device': {
        'name': 'PAI ${Platform.localHostname}',
        'device_type': _deviceType(),
        'app_version': kAppVersion,
        'runtime_version': '1.0.0',
        'platform': _platform(),
        'platform_version': Platform.operatingSystemVersion,
        'os_version': Platform.operatingSystemVersion,
        'architecture': _architecture(),
        'hostname': Platform.localHostname,
        'capabilities': [],
        // What this app understands beyond the base protocol: the server pauses a transfer only on a device
        // that lists "transfer.pause" (an older app would take the paused answer for a failure).
        'metadata': {'features': kDeviceFeatures},
      },
    };

    // Send the existing device_id so the backend can update that row
    // instead of minting a new one on every launch.
    if (existingId != null && existingId.isNotEmpty) {
      payload['device_id'] = existingId;
    }

    return payload;
  }

  // -----------------------------------------------------------------
  // Register
  // -----------------------------------------------------------------

  Future<DeviceInfo> register() async {
    final payload = await createRegistrationPayload();

    final response = await api.post('/devices/register', payload);

    if (response == null) {
      throw Exception('Device registration failed: empty response');
    }

    final deviceId = response['device_id']?.toString();
    if (deviceId == null || deviceId.isEmpty) {
      throw Exception('Device registration failed: backend did not return device_id');
    }

    final deviceJson = response['device'];
    late final DeviceInfo device;

    if (deviceJson is Map) {
      final json = Map<String, dynamic>.from(deviceJson);
      json['id'] = deviceId;
      device = DeviceInfo.fromJson(json);
    } else {
      device = DeviceInfo(
        id: deviceId,
        name: 'PAI ${Platform.localHostname}',
        deviceType: _deviceType(),
        status: 'online',
        appVersion: '1.0.0',
        runtimeVersion: '1.0.0',
        platform: _platform(),
        platformVersion: Platform.operatingSystemVersion,
        osVersion: Platform.operatingSystemVersion,
        architecture: _architecture(),
        hostname: Platform.localHostname,
        capabilities: const [],
      );
    }

    final prefs = await SharedPreferences.getInstance();
    await prefs.setString(_key, deviceId);
    adoptedSharedDevice = _sentSharedId != null && _sentSharedId == deviceId;
    if (adoptedSharedDevice) {
      // The owner took it over: no other account may offer it again.
      await prefs.remove(sharedKey);
    }

    return device;
  }

  // -----------------------------------------------------------------
  // Local storage helpers
  // -----------------------------------------------------------------

  Future<String?> getStoredDeviceId() async {
    final prefs = await SharedPreferences.getInstance();
    return prefs.getString(_key);
  }

  Future<void> clearDeviceId() async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.remove(_key);
  }

  // -----------------------------------------------------------------
  // Platform helpers
  // -----------------------------------------------------------------

  String _platform() {
    if (Platform.isAndroid) return 'android';
    if (Platform.isLinux) return 'linux';
    if (Platform.isWindows) return 'windows';
    if (Platform.isMacOS) return 'macos';
    if (Platform.isIOS) return 'ios';
    return 'unknown';
  }

  String _deviceType() {
    if (Platform.isAndroid || Platform.isIOS) return 'mobile';
    if (Platform.isLinux || Platform.isWindows || Platform.isMacOS) return 'desktop';
    return 'unknown';
  }

  String _architecture() {
    if (Platform.isAndroid) return 'arm64-v8a';
    if (Platform.isLinux || Platform.isWindows || Platform.isMacOS) return 'x86_64';
    return 'unknown';
  }
}
