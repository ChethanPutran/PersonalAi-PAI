// lib/watch/watch_api.dart
//
// The backend's /watches API as the app's Watches screen uses it. Creating a watch is done by asking PAI
// ("tell me when my training finishes"); the app lists them, stops them and opens their log.
import 'package:flutter/foundation.dart';

import '../core/api/api_client.dart';

@immutable
class WatchView {
  const WatchView({
    required this.id,
    required this.name,
    required this.deviceId,
    required this.status,
    required this.condition,
    required this.summary,
    this.logPath,
    this.createdAt,
  });

  final String id;
  final String name;
  final String deviceId;
  final String status;       // active | finished | error | stopped | expired
  final String condition;    // ok | stalled | finished | error | not_found | device_offline
  final String summary;      // one plain sentence from the server
  final String? logPath;     // the watched log file, when the watch has one
  final DateTime? createdAt;

  bool get isRunning => status == 'active';

  /// Whether the card can offer "Show log": the watch must look at a log file.
  bool get hasLog => logPath != null && logPath!.isNotEmpty;

  /// Null when [raw] is not a usable watch (no id or device): such a row is dropped, never guessed at.
  static WatchView? tryParse(Object? raw) {
    if (raw is! Map) return null;
    final id = raw['id'], device = raw['device_id'];
    if (id is! String || id.isEmpty || device is! String || device.isEmpty) return null;
    final spec = raw['spec'];
    final log = spec is Map ? spec['log'] : null;
    final path = log is Map && log['path'] is String ? log['path'] as String : null;
    return WatchView(
      id: id,
      name: raw['name'] is String && (raw['name'] as String).isNotEmpty ? raw['name'] as String : 'Watch',
      deviceId: device,
      status: raw['status'] is String ? raw['status'] as String : 'active',
      condition: raw['condition'] is String ? raw['condition'] as String : 'ok',
      summary: raw['summary'] is String ? raw['summary'] as String : '',
      logPath: path,
      createdAt: raw['created_at'] is String ? DateTime.tryParse(raw['created_at'] as String) : null,
    );
  }
}

/// What the screen needs from the backend (a fake in tests).
abstract class WatchApi {
  Future<List<WatchView>> list();
  Future<void> stop(String id);
  Future<void> remove(String id);
}

class HttpWatchApi implements WatchApi {
  HttpWatchApi(this.api);
  final ApiClient api;

  @override
  Future<List<WatchView>> list() async {
    final raw = await api.get('/watches');
    final rows = raw is Map && raw['watches'] is List ? raw['watches'] as List : const [];
    return [for (final r in rows) ?WatchView.tryParse(r)];
  }

  @override
  Future<void> stop(String id) async {
    await api.post('/watches/$id/stop', {});
  }

  @override
  Future<void> remove(String id) async {
    await api.delete('/watches/$id');
  }
}

/// What "Show log" asks for: a live channel while the job runs, a snapshot of the end of the file once it is over.
({Map<String, dynamic> params, String title, bool live})? logRequestFor(WatchView w, {int lines = 200}) {
  if (!w.hasLog) return null;
  final name = w.logPath!.split('/').last;
  return (
    params: {'path': w.logPath, 'follow': w.isRunning, 'backlog_lines': lines},
    title: name.isEmpty ? 'Log' : name,
    live: w.isRunning,
  );
}
