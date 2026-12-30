// lib/device/known_folders_reporter.dart
//
// Tells the backend where THIS device keeps its folders (Downloads, Documents, ...) so a request that
// names a folder ("what is in my Downloads") is placed on the real path instead of a guess (PAI-PLG-015).
// Figures come from the Android `pai/known_folders` channel, or from [KnownFoldersReporter.readFolders] when the platform
// has its own reader (Linux: `linux_known_folders.dart`); on any other platform nothing is read or sent.
// Sends only when the report changed since the last success. Never throws into the UI.
import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../core/api/api_client.dart';

/// The body of `POST /devices/{id}/known-folders`.
@immutable
class KnownFoldersReport {
  const KnownFoldersReport({required this.folders, this.volumes = const []});

  /// Folder name (the backend's fixed set: home, downloads, documents, pictures, dcim, music, videos, root) -> absolute path.
  final Map<String, String> folders;

  /// Roots of secondary (removable) storage volumes.
  final List<String> volumes;

  bool get isEmpty => folders.isEmpty && volumes.isEmpty;

  Map<String, dynamic> toJson() => {'folders': folders, 'volumes': volumes};

  /// Stable text for "did it change": sorted keys, so map order never causes a resend.
  String get fingerprint {
    final names = folders.keys.toList()..sort();
    return jsonEncode({
      'f': [
        for (final n in names) [n, folders[n]],
      ],
      'v': ([...volumes]..sort()),
    });
  }

  /// Reads the channel answer; anything that is not a non-empty absolute path is dropped (the server re-checks).
  static KnownFoldersReport? fromChannel(Object? raw) {
    if (raw is! Map) return null;
    final f = raw['folders'];
    final v = raw['volumes'];
    final folders = <String, String>{};
    if (f is Map) {
      for (final e in f.entries) {
        final path = e.value;
        if (e.key is String && path is String && path.startsWith('/')) folders[e.key as String] = path;
      }
    }
    final volumes = <String>[
      if (v is List)
        for (final x in v)
          if (x is String && x.startsWith('/')) x,
    ];
    final out = KnownFoldersReport(folders: folders, volumes: volumes);
    return out.isEmpty ? null : out;
  }
}

/// Remembers the fingerprint of the last report the server accepted (survives restarts).
abstract class KnownFoldersStore {
  Future<String?> load();
  Future<void> save(String fingerprint);
}

class PrefsKnownFoldersStore implements KnownFoldersStore {
  PrefsKnownFoldersStore(this.deviceId);
  final String deviceId;
  // Per device id: a new registration must report again.
  String get _key => 'known_folders_sent.$deviceId';

  @override
  Future<String?> load() async => (await SharedPreferences.getInstance()).getString(_key);

  @override
  Future<void> save(String fingerprint) async =>
      (await SharedPreferences.getInstance()).setString(_key, fingerprint);
}

class KnownFoldersReporter {
  KnownFoldersReporter({
    required this.api,
    required this.deviceId,
    required this.store,
    MethodChannel? channel,
    bool? isAndroid,
    this.readFolders,
    this.attempts = 3,
    this.retryDelay = const Duration(seconds: 5),
    Future<void> Function(Duration)? sleep,
  }) : _channel = channel ?? const MethodChannel('pai/known_folders'),
       _isAndroid = isAndroid ?? (!kIsWeb && defaultTargetPlatform == TargetPlatform.android),
       _sleep = sleep ?? Future<void>.delayed;

  final ApiClient api;
  final String deviceId;
  final KnownFoldersStore store;
  final MethodChannel _channel;
  final bool _isAndroid;

  /// The platform's own reader, used instead of the Android channel.
  final Future<KnownFoldersReport?> Function()? readFolders;

  /// Tries per [report] call (bounded); a failure also leaves the next call free to retry.
  final int attempts;
  final Duration retryDelay;
  final Future<void> Function(Duration) _sleep;

  bool _running = false;

  /// Reads the folders and sends them when they differ from the last accepted report (or [force]).
  /// Returns true if a report was sent. Never throws.
  Future<bool> report({bool force = false}) async {
    if ((!_isAndroid && readFolders == null) || _running) return false;
    _running = true;
    try {
      final report = await _read();
      if (report == null) return false;
      final key = report.fingerprint;
      if (!force && key == await store.load()) return false;
      for (var i = 0; i < attempts; i++) {
        try {
          await api.post('/devices/$deviceId/known-folders', report.toJson());
          await store.save(key);
          return true;
        } catch (e) {
          debugPrint('[KnownFoldersReporter] attempt ${i + 1} failed: $e');
          if (i + 1 < attempts) await _sleep(retryDelay);
        }
      }
      return false;
    } catch (e) {
      debugPrint('[KnownFoldersReporter] report failed: $e');
      return false;
    } finally {
      _running = false;
    }
  }

  Future<KnownFoldersReport?> _read() async {
    try {
      final own = readFolders;
      if (own != null) return await own();
      return KnownFoldersReport.fromChannel(await _channel.invokeMethod<Object?>('read'));
    } on MissingPluginException {
      return null;
    } catch (e) {
      debugPrint('[KnownFoldersReporter] read failed: $e');
      return null;
    }
  }
}
