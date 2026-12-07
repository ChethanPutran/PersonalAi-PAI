// lib/channels/log_streaming.dart
//
// The owner's "Allow log streaming" switch for THIS device (Gate B, off by default). The value that counts is the one
// the backend returns, never the one we asked for; until it has answered the switch shows "off".
import 'package:flutter/foundation.dart';

import 'channel_api.dart';

class LogStreamingController extends ChangeNotifier {
  LogStreamingController({required this.api, required this.deviceId});
  final ChannelApi api;
  final String deviceId;

  bool _allowed = false;
  bool _known = false;
  bool _saving = false;
  String? _error;

  bool get allowed => _allowed;
  bool get known => _known;
  bool get saving => _saving;
  String? get error => _error;

  Future<void> refresh() async {
    try {
      _allowed = await api.logStreaming(deviceId);
      _known = true;
      _error = null;
    } catch (e) {
      debugPrint('[LogStreaming] refresh failed: $e');
    }
    notifyListeners();
  }

  Future<void> set(bool allow) async {
    _saving = true;
    _error = null;
    notifyListeners();
    try {
      _allowed = await api.setLogStreaming(deviceId, allow);
      _known = true;
    } catch (e) {
      _error = "Couldn't save the setting. Check your connection and try again.";
      debugPrint('[LogStreaming] save failed: $e');
    } finally {
      _saving = false;
      notifyListeners();
    }
  }
}
