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
    this.contextEnabled = false,
    this.contextSaved = false,
    this.contextNoted = false,
    this.contextLines = 20,
    this.processName,
  });

  final String id;
  final String name;
  final String deviceId;
  final String status; // active | finished | error | stopped | expired
  final String condition; // ok | stalled | finished | error | not_found | device_offline
  final String summary; // one plain sentence from the server
  final String? logPath; // the watched log file, when the watch has one
  final DateTime? createdAt;
  final bool contextEnabled; // keep the last lines of the log if the job fails (the owner's choice, off by default)
  final bool contextSaved; // lines were saved when it failed
  final bool contextNoted; // the device could not save them and said why
  final int contextLines;

  /// The watched process's name (`spec.process.name`), when the watch looks at one.
  final String? processName;

  bool get hasSavedContext => contextSaved || contextNoted;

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
    final ctx = raw['failure_context'];
    final lines = spec is Map && spec['context_lines'] is int ? spec['context_lines'] as int : 20;
    return WatchView(
      id: id,
      name: raw['name'] is String && (raw['name'] as String).isNotEmpty ? raw['name'] as String : 'Watch',
      deviceId: device,
      status: raw['status'] is String ? raw['status'] as String : 'active',
      condition: raw['condition'] is String ? raw['condition'] as String : 'ok',
      summary: raw['summary'] is String ? raw['summary'] as String : '',
      logPath: path,
      createdAt: raw['created_at'] is String ? DateTime.tryParse(raw['created_at'] as String) : null,
      contextEnabled: ctx is Map && ctx['enabled'] == true,
      contextSaved: ctx is Map && ctx['saved'] == true,
      contextNoted: ctx is Map && ctx['noted'] == true,
      contextLines: lines,
      processName: spec is Map && spec['process'] is Map && (spec['process'] as Map)['name'] is String
          ? (spec['process'] as Map)['name'] as String
          : null,
    );
  }
}

/// The last lines of a failed job's log that the device saved (redacted there, deleted by the server after a while).
@immutable
class FailureContext {
  const FailureContext({required this.lines, this.note, this.capturedAt, this.expiresAt});
  final List<String> lines;
  final String? note; // why nothing was saved, in the device's words
  final DateTime? capturedAt;
  final DateTime? expiresAt;

  static FailureContext parse(Object? raw) {
    if (raw is! Map) return const FailureContext(lines: []);
    DateTime? at(String k) => raw[k] is String ? DateTime.tryParse(raw[k] as String) : null;
    return FailureContext(
      lines: raw['lines'] is List
          ? [
              for (final l in raw['lines'] as List)
                if (l is String) l,
            ]
          : const [],
      note: raw['note'] is String && (raw['note'] as String).isNotEmpty ? raw['note'] as String : null,
      capturedAt: at('captured_at'),
      expiresAt: at('expires_at'),
    );
  }
}

/// What the screen needs from the backend (a fake in tests).
abstract class WatchApi {
  Future<List<WatchView>> list();
  Future<void> stop(String id);
  Future<void> remove(String id);

  /// The owner's switch: keep the last lines of this running job's log if it fails.
  Future<void> setFailureContext(String id, bool enabled);
  Future<FailureContext> failureContext(String id);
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

  @override
  Future<void> setFailureContext(String id, bool enabled) async {
    await api.put('/watches/$id/failure-context', {'enabled': enabled});
  }

  @override
  Future<FailureContext> failureContext(String id) async =>
      FailureContext.parse(await api.get('/watches/$id/failure-context'));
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
