// lib/device/resource_sharing.dart
//
// The owner's "Share resource usage" switch for THIS device (default ON). The value that counts is the one the
// backend returns; the reporter is told the same value so the next heartbeat obeys it at once.
import 'package:flutter/foundation.dart';

import '../core/api/api_client.dart';
import 'resource_reporter.dart';

class ResourceSharingApi {
  ResourceSharingApi(this.api);
  final ApiClient api;

  Future<bool> get(String deviceId) async =>
      _flag(await api.get('/devices/$deviceId/resource-reporting'));

  Future<bool> set(String deviceId, bool allow) async => _flag(
      await api.put('/devices/$deviceId/resource-reporting', {'allow_resource_reporting': allow}));

  static bool _flag(dynamic body) => body is Map && body['allow_resource_reporting'] == true;
}

class ResourceSharingController extends ChangeNotifier {
  ResourceSharingController({required this.api, required this.deviceId, required this.reporter});
  final ResourceSharingApi api;
  final String deviceId;
  final ResourceReporter reporter;

  bool _allowed = true; // default on until the backend has answered
  bool _saving = false;
  String? _error;

  bool get allowed => _allowed;
  bool get saving => _saving;
  String? get error => _error;

  Future<void> refresh() async {
    try {
      _allowed = await api.get(deviceId);
      reporter.enabled = _allowed;
    } catch (e) {
      debugPrint('[ResourceSharing] refresh failed: $e');
    }
    notifyListeners();
  }

  Future<void> set(bool allow) async {
    _saving = true;
    _error = null;
    notifyListeners();
    try {
      _allowed = await api.set(deviceId, allow);
      reporter.enabled = _allowed;
    } catch (e) {
      _error = "Couldn't save the setting. Check your connection and try again.";
      debugPrint('[ResourceSharing] save failed: $e');
    } finally {
      _saving = false;
      notifyListeners();
    }
  }
}
