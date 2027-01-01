import '../tasks/task.dart';

/// One firing of a schedule. A skill or a script has a task per step, anything else a single one.
class ScheduleRun {
  ScheduleRun._(this.steps) : task = _merged(steps);

  /// Its tasks in the order they were made.
  final List<Task> steps;

  /// The run as one task: how it ended and how long it took. Its id is that of the step that says most about it, the
  /// first one that failed, else the last.
  final Task task;

  static Task _merged(List<Task> steps) {
    if (steps.length == 1) return steps.single;
    Task? first(bool Function(TaskStatus) is_) => steps.where((t) => is_(t.status)).firstOrNull;
    final telling =
        first((s) => s == TaskStatus.failed) ??
        first((s) => !s.isTerminal) ??
        first((s) => s == TaskStatus.cancelled) ??
        steps.last;
    final started = steps.map((t) => t.startedAt).nonNulls;
    final ended = steps.map((t) => t.completedAt).nonNulls;
    return telling.copyWith(
      createdAt: steps.first.createdAt,
      startedAt: started.isEmpty ? null : started.reduce((a, b) => a.isBefore(b) ? a : b),
      completedAt: ended.isEmpty ? null : ended.reduce((a, b) => a.isAfter(b) ? a : b),
    );
  }

  /// The runs behind [tasks], newest first. The server marks the tasks of one run alike; one without a mark is a run.
  static List<ScheduleRun> of(List<Task> tasks) {
    final byRun = <String, List<Task>>{};
    for (final t in tasks) {
      (byRun[t.metadata['schedule_run']?.toString() ?? t.id] ??= []).add(t);
    }
    return [for (final steps in byRun.values) ScheduleRun._(steps..sort((a, b) => a.createdAt.compareTo(b.createdAt)))]
      ..sort((a, b) => b.task.createdAt.compareTo(a.task.createdAt));
  }
}
