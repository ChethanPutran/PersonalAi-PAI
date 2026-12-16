import 'package:flutter/foundation.dart';

import 'chat_stream.dart';

/// Where a line of a request stands. [pending]: a planned step that has not started; [waiting]: a step waiting for
/// the user's approval.
enum ProgressState { pending, running, waiting, ok, failed }

/// One line of a request's progress: a stage ("Understanding your request…") or a plan step ("Read disk-policy.md").
class ProgressEntry {
  ProgressEntry(this.text, this.state, {this.taskId, this.title, this.capability, this.deviceName});
  String text;
  ProgressState state;
  final String? taskId;

  /// The step in words as the server sent it (null for a stage or an older server).
  String? title;
  String? capability;

  /// The device the step runs (or ran) on, by name, when known.
  String? deviceName;

  /// How long the step ran, once it finished (server time).
  Duration? duration;
  String? error;

  /// The step's own words: its title, else its capability id.
  String get label => title ?? capability ?? text;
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

  /// Steps that started (a planned step that never ran is not counted in "Done · N steps").
  int get stepCount => _byTask.values.where((e) => e.state != ProgressState.pending).length;
  bool get isEmpty => entries.isEmpty;

  /// The one device every step with a known device runs on, or null (none known, or several).
  String? get deviceName {
    final names = {
      for (final e in _byTask.values)
        if (e.deviceName != null) e.deviceName!,
    };
    return names.length == 1 ? names.single : null;
  }

  /// The steps a plan is about to run (`plan` event): each new one is listed as pending, in plan order, so the card
  /// shows what comes next. A step already seen keeps its state; a later frame (next stage, replacement) adds its own.
  void plan(ChatStreamPlan p) {
    if (_finished) return;
    var changed = false;
    for (final s in p.steps) {
      final known = _byTask[s.taskId];
      if (known != null) {
        known.title ??= s.title;
        known.deviceName ??= s.deviceName;
        continue;
      }
      final cap = s.capability.isEmpty ? null : s.capability;
      final row = ProgressEntry(
        s.title ?? cap ?? 'Step',
        ProgressState.pending,
        taskId: s.taskId,
        title: s.title,
        capability: cap,
        deviceName: s.deviceName,
      );
      _byTask[s.taskId] = row;
      entries.add(row);
      changed = true;
    }
    if (changed) notifyListeners();
  }

  /// A step waits for the user's approval ([waiting]), or that wait ended (it runs on, or is settled by its step event).
  void confirm(String taskId, {required bool waiting}) {
    final row = _byTask[taskId];
    if (_finished || row == null) return;
    if (waiting) {
      row.state = ProgressState.waiting;
    } else if (row.state == ProgressState.waiting) {
      row.state = ProgressState.running;
    } else {
      return;
    }
    notifyListeners();
  }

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
    if (s.capability.isNotEmpty) row.capability = s.capability;
    if (s.title != null) row.title = s.title;
    if (s.deviceName != null) row.deviceName = s.deviceName;
    if (s.durationMs != null) row.duration = Duration(milliseconds: s.durationMs!);
    row.error = s.error;
    // With a title the line is the title itself (the card's mark says running / done); without one, the old wording.
    final title = row.title;
    row.text = title != null
        ? (bad ? '$title${s.error != null ? ' — ${s.error}' : ''}' : title)
        : st == 'running'
        ? 'Running $cap'
        : ok
        ? 'Finished $cap'
        : bad
        ? '${st == 'skipped' ? 'Skipped' : 'Failed'} $cap${s.error != null ? ' — ${s.error}' : ''}'
        : '$cap $st';
    final wasWaiting = row.state == ProgressState.waiting;
    row.state = ok
        ? ProgressState.ok
        : bad
        ? ProgressState.failed
        : (wasWaiting && st == 'running')
        ? ProgressState.waiting
        : ProgressState.running;
    if (st == 'running') _title = row.text;
    notifyListeners();
  }

  /// The request ended: nothing stays "running". [error] is a failure that has no step of its own.
  void finish({String? error, bool failed = false}) {
    if (_finished) return;
    _settle();
    for (final e in entries) {
      // A step still running when the reply ended is settled as done (its event may land after the stream closed);
      // one that never started stays pending, and an unanswered approval stays waiting.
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
