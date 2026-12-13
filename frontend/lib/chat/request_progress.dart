import 'package:flutter/foundation.dart';

import 'chat_stream.dart';

enum ProgressState { running, ok, failed }

/// One line of a request's progress: a stage ("Understanding your request…") or a plan step ("Running web.search").
class ProgressEntry {
  ProgressEntry(this.text, this.state, {this.taskId});
  String text;
  ProgressState state;
  final String? taskId;
}

/// The ordered stages and tool steps of ONE chat request, built from the `status` and `step` events of
/// `POST /chat/stream` (the same data the web chat lists). The header shows [title]; the list is [entries].
class RequestProgress extends ChangeNotifier {
  final List<ProgressEntry> entries = [];
  final Map<String, ProgressEntry> _byTask = {};
  ProgressEntry? _last;
  String _title = 'Working…';
  bool _finished = false;
  bool _failed = false;

  String get title => _title;
  bool get finished => _finished;
  bool get failed => _failed;
  int get stepCount => _byTask.length;
  bool get isEmpty => entries.isEmpty;

  static String _tidy(String s) => s.replaceFirst(RegExp(r'\.{3}$'), '…');

  void _settle() {
    final l = _last;
    if (l != null && l.state == ProgressState.running) l.state = ProgressState.ok;
  }

  void note(String stage, String message) {
    if (_finished || message.isEmpty) return;
    _settle();
    final text = _tidy(message);
    _last = ProgressEntry(text, stage == 'failed' ? ProgressState.failed : ProgressState.running);
    entries.add(_last!);
    _title = text;
    notifyListeners();
  }

  void step(ChatStreamStep s) {
    if (_finished) return;
    final cap = s.capability.isEmpty ? 'task' : s.capability;
    final st = s.state;
    final ok = const ['completed', 'success', 'submitted'].contains(st);
    final bad = const ['failed', 'cancelled', 'error', 'skipped'].contains(st);
    var row = _byTask[s.taskId];
    if (row == null) {
      _settle();
      row = ProgressEntry('', ProgressState.running, taskId: s.taskId);
      _byTask[s.taskId] = row;
      entries.add(row);
    }
    row.text = st == 'running'
        ? 'Running $cap'
        : ok
        ? 'Finished $cap'
        : bad
        ? '${st == 'skipped' ? 'Skipped' : 'Failed'} $cap${s.error != null ? ' — ${s.error}' : ''}'
        : '$cap $st';
    row.state = ok
        ? ProgressState.ok
        : bad
        ? ProgressState.failed
        : ProgressState.running;
    if (st == 'running') _title = row.text;
    notifyListeners();
  }

  /// The request ended: nothing stays "running". [error] is a failure that has no step of its own.
  void finish({String? error, bool failed = false}) {
    if (_finished) return;
    _settle();
    for (final e in entries) {
      if (e.state == ProgressState.running) e.state = ProgressState.ok;
    }
    if (error != null) entries.add(ProgressEntry(error, ProgressState.failed));
    _failed = failed || error != null || entries.any((e) => e.state == ProgressState.failed && e.taskId == null);
    _finished = true;
    final n = stepCount;
    _title = '${_failed ? 'Failed' : 'Done'}${n > 0 ? ' · $n step${n > 1 ? 's' : ''}' : ''}';
    notifyListeners();
  }
}
