import 'package:flutter/foundation.dart';

import '../skills/skill_checklist.dart';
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

  /// How long the line took, once it finished (server time): a step's own run time, or for a stage line the time
  /// from it to the next event of the request.
  Duration? duration;
  String? error;

  /// When the line started, in milliseconds since the server received the request (null from an older server).
  int? startedMs;

  /// What a finished step produced ("12 entries"), shown under it like a coding agent's tool result. Server-built
  /// from the output's shape; null for a stage line, a failed step or an older server.
  String? summary;

  /// The step's own words: its title, else its capability id.
  String get label => title ?? capability ?? text;
}

/// A duration as the progress lists show it: "0.8 s", "12 s", "3 min".
String progressDurationLabel(Duration d) {
  final ms = d.inMilliseconds;
  if (ms < 10000) return '${(ms / 1000).toStringAsFixed(1)} s';
  if (ms < 60000) return '${(ms / 1000).round()} s';
  return '${(ms / 60000).round()} min';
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
  Duration? _total;

  /// The skill this request runs, step by step; null for an ordinary request.
  SkillChecklist? get skill => _skill;
  SkillChecklist? _skill;

  /// A skill run started (a resumed run sends its steps again, as they stand).
  void skillStarted(SkillChecklist checklist) {
    if (_finished) return;
    _skill = checklist;
    notifyListeners();
  }

  /// A step of the running skill changed.
  void skillStep(SkillChecklistStep step) {
    if (_finished || _skill == null) return;
    _skill!.update(step);
    notifyListeners();
  }

  /// The running skill stopped at a checkpoint.
  void skillWaiting(SkillCheckpoint checkpoint) {
    if (_finished || _skill == null) return;
    _skill!.checkpoint = checkpoint;
    notifyListeners();
  }

  String get title => _title;

  /// The whole request's server time, once it finished (null from an older server or before the end).
  Duration? get total => _total;
  bool get finished => _finished;
  bool get failed => _failed;

  /// Steps that started (a planned step that never ran is not counted in "Done · N steps").
  int get stepCount => _byTask.values.where((e) => e.state != ProgressState.pending).length;
  bool get isEmpty => entries.isEmpty && _skill == null;

  /// Work a skill cannot repeat, or no work at all (the server refuses the same families).
  static const _notRepeatable = ['chat.', 'plan.', 'agent.', 'schedule.'];

  /// Whether "Save as skill" makes sense: an ordinary request that finished, worked, and did something repeatable.
  bool get canBecomeSkill {
    if (!_finished || _failed || _skill != null) return false;
    final done = _byTask.values.where((e) => !(e.capability ?? '').startsWith('chat.')).toList();
    return done.isNotEmpty &&
        done.every(
          (e) => e.state == ProgressState.ok && e.capability != null && !_notRepeatable.any(e.capability!.startsWith),
        );
  }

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

  static const _redundantOnceListed = {'planned', 'executing'};

  static String _tidy(String s) => s.replaceFirst(RegExp(r'\.{3}$'), '…');

  /// The stage line still running ends at [atMs] (the next event's server time): it is done, and took from its own
  /// start to then.
  void _settle([int? atMs]) {
    final l = _last;
    if (l == null || l.state != ProgressState.running) return;
    l.state = ProgressState.ok;
    final from = l.startedMs;
    if (atMs != null && from != null && atMs >= from) l.duration = Duration(milliseconds: atMs - from);
  }

  void note(String stage, String message, {int? elapsedMs}) {
    if (_finished || message.isEmpty) return;
    final text = _tidy(message);
    // Once the steps are listed, "Plan ready: 2 steps" and "Running 2 tool tasks" say nothing the list does not:
    // they only move the title (as the web feed does).
    if (_byTask.isNotEmpty && _redundantOnceListed.contains(stage)) {
      _title = text;
      notifyListeners();
      return;
    }
    _settle(elapsedMs);
    _last = ProgressEntry(text, stage == 'failed' ? ProgressState.failed : ProgressState.running)
      ..startedMs = elapsedMs;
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
      _settle(s.elapsedMs);
      row = ProgressEntry('', ProgressState.running, taskId: s.taskId);
      _byTask[s.taskId] = row;
      entries.add(row);
    } else if (row.startedMs == null && row.state == ProgressState.pending) {
      _settle(s.elapsedMs); // a planned step starting ends the stage line before it, as a new one does
    }
    if (st == 'not_needed') {
      // The plan's script did not come to this step: it stays muted, as one that never started.
      row
        ..title = s.title ?? row.title
        ..state = ProgressState.pending
        ..text = '${s.title ?? row.title ?? cap} · not needed';
      notifyListeners();
      return;
    }
    if (st == 'running') row.startedMs ??= s.elapsedMs;
    if (s.capability.isNotEmpty) row.capability = s.capability;
    if (s.title != null) row.title = s.title;
    if (s.deviceName != null) row.deviceName = s.deviceName;
    if (s.durationMs != null) {
      row.duration = Duration(milliseconds: s.durationMs!);
    } else if (st != 'running' && s.elapsedMs != null && row.startedMs != null && s.elapsedMs! >= row.startedMs!) {
      row.duration = Duration(milliseconds: s.elapsedMs! - row.startedMs!); // no run time of its own: start to end
    }
    row.error = s.error;
    row.summary = ok ? s.summary : null;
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

  /// The request ended: nothing stays "running". [error] is a failure that has no step of its own; [totalMs] is the
  /// server's time for the whole request (the `done` event's `elapsed_ms`), shown in the title.
  void finish({String? error, bool failed = false, int? totalMs}) {
    if (_finished) return;
    _settle(totalMs);
    if (totalMs != null) _total = Duration(milliseconds: totalMs);
    for (final e in entries) {
      // A step still running when the reply ended is settled as done (its event may land after the stream closed);
      // one that never started stays pending, and an unanswered approval stays waiting.
      if (e.state == ProgressState.running) e.state = ProgressState.ok;
    }
    if (error != null) entries.add(ProgressEntry(error, ProgressState.failed));
    _failed = failed || error != null || entries.any((e) => e.state == ProgressState.failed && e.taskId == null);
    _finished = true;
    final n = stepCount;
    final t = _total;
    _title =
        '${_failed ? 'Failed' : 'Done'}${n > 0 ? ' · $n step${n > 1 ? 's' : ''}' : ''}'
        '${t != null ? ' · ${progressDurationLabel(t)}' : ''}';
    notifyListeners();
  }
}
