import 'package:flutter/foundation.dart';

import '../core/api/api_client.dart';
import 'app_look.dart';

/// Reads a stored look at start-up (so the first frame already has the right one).
typedef LookReader = Future<String?> Function();

/// Stores the look the server last answered.
typedef LookWriter = Future<void> Function(String wire);

/// Which look the app draws (design PAI-FE-011). The server decides (`appearance.look`); the app asks at start and
/// on resume (`GET /appearance`, public) and keeps the last answer, so a restart without a network keeps the look.
///
/// It only holds state: the app rebuilds its `MaterialApp` themes when it notifies.
class AppearanceService extends ChangeNotifier {
  /// Creates the service. [read]/[write] are the persistent store (SharedPreferences in the app, nothing in tests).
  AppearanceService({AppLook initial = AppLook.fallback, LookReader? read, LookWriter? write})
    : _look = initial,
      _read = read,
      _write = write;

  /// Path of the public endpoint, under the API prefix.
  static const String path = '/appearance';

  AppLook _look;
  final LookReader? _read;
  final LookWriter? _write;

  /// The look to draw (never [AppLook.unknown]).
  AppLook get look => _look.effective;

  /// Loads the stored look. Call once before the first frame; an unreadable store keeps the current look.
  Future<void> restore() async {
    final reader = _read;
    if (reader == null) return;
    try {
      _set(AppLook.fromWire(await reader()), persist: false);
    } on Exception catch (error) {
      debugPrint('[Appearance] stored look unreadable: $error');
    }
  }

  /// Asks the server which look to use. Offline or an error keeps the current look (and says so in the log).
  Future<void> refresh(ApiClient api) async {
    try {
      final body = await api.get(path);
      if (body is Map<String, dynamic>) {
        final wire = body['look'];
        _set(AppLook.fromWire(wire is String ? wire : null), persist: true);
      }
    } on Exception catch (error) {
      debugPrint('[Appearance] could not ask the server, keeping ${look.wire}: $error');
    }
  }

  void _set(AppLook value, {required bool persist}) {
    final changed = value.effective != _look.effective;
    _look = value;
    if (persist) {
      final writer = _write;
      if (writer != null) writer(value.wire).catchError((Object e) => debugPrint('[Appearance] not saved: $e'));
    }
    if (changed) notifyListeners();
  }
}
