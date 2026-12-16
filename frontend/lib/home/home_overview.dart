import 'dart:async';

import 'package:flutter/foundation.dart';

import '../device/repositories/device_repository.dart';
import '../models/chat.dart';
import '../models/device.dart';
import '../models/schedule.dart';
import '../tasks/task.dart';
import '../tasks/task_event_stream.dart';
import '../tasks/task_events.dart';
import '../ui/theme/pai_clock.dart';

/// How many entries Home lists per section.
const int kHomeListLimit = 3;

/// What Home shows besides its input: running tasks, devices, recent conversations and what is scheduled next.
///
/// Every figure comes from a service the other tabs already use (task list and live feed, device repository, chat
/// sessions, schedules); nothing is computed or invented here. Each section loads on its own, so one failing source
/// leaves the others showing and is reported as that section's error.
class HomeOverview extends ChangeNotifier {
  /// Creates the overview from the sources it reads. [live] and [deviceRepository] are optional (no live feed: the
  /// task list is only as fresh as the last [refresh]).
  HomeOverview({
    required this.loadTasks,
    required this.loadSessions,
    required this.loadSchedules,
    this.live,
    this.deviceRepository,
    this.countWorkingAgents,
    this.countActiveWatches,
  });

  /// How many of the user's agents are working now (the phone's More page: "1 working"); null = not shown.
  final Future<int> Function()? countWorkingAgents;

  /// How many watches are active (More page); null = not shown.
  final Future<int> Function()? countActiveWatches;

  int? _workingAgents;
  int? _activeWatches;

  /// Agents working now, or null when unknown.
  int? get workingAgents => _workingAgents;

  /// Active watches, or null when unknown.
  int? get activeWatches => _activeWatches;

  /// The user's automations that are switched on.
  int get enabledSchedules => _schedules.where((s) => s.enabled).length;

  /// Reads the user's tasks.
  final Future<List<Task>> Function() loadTasks;

  /// Reads the user's chat sessions.
  final Future<List<ChatSessionSummary>> Function() loadSessions;

  /// Reads the user's schedules.
  final Future<List<Schedule>> Function() loadSchedules;

  /// The live task feed; running tasks follow it.
  final TaskLiveFeed? live;

  /// The device list with live presence.
  final DeviceRepository? deviceRepository;

  List<Task> _tasks = const [];
  List<ChatSessionSummary> _sessions = const [];
  List<Schedule> _schedules = const [];
  String? _tasksError;
  String? _sessionsError;
  String? _schedulesError;
  bool _loaded = false;
  StreamSubscription<TaskStreamEvent>? _liveSub;

  /// True once the first [refresh] has finished.
  bool get isLoaded => _loaded;

  /// Every task loaded, newest first (the app-wide search looks through them).
  List<Task> get allTasks => _tasks;

  /// Tasks that are running, queued, paused or retrying, newest first.
  List<Task> get activeTasks => [
    for (final task in _tasks)
      if (task.status.isActive) task,
  ];

  /// The other steps of [task]'s request (same request id), oldest first, [task] included. Empty when the task has no
  /// request id.
  List<Task> _stepsOf(Task task) {
    final rid = task.requestId;
    if (rid == null || rid.isEmpty) return const [];
    return [
      for (final t in _tasks)
        if (t.requestId == rid) t,
    ]..sort((a, b) => a.createdAt.compareTo(b.createdAt));
  }

  /// "Step 2 of 3": [task]'s place in its request and how many steps the request has so far, or null for a request of
  /// one step (or no request id).
  (int, int)? stepOf(Task task) {
    final steps = _stepsOf(task);
    if (steps.length < 2) return null;
    final i = steps.indexWhere((t) => t.id == task.id);
    return i < 0 ? null : (i + 1, steps.length);
  }

  /// Share of [task]'s request that is finished (0..1), or null for a one-step request.
  double? requestProgress(Task task) {
    final steps = _stepsOf(task);
    if (steps.length < 2) return null;
    return steps.where((t) => t.status.isTerminal).length / steps.length;
  }

  /// The step of the same request that [task] waits for: the latest earlier step that is still going.
  Task? waitsFor(Task task) {
    final steps = _stepsOf(task);
    final i = steps.indexWhere((t) => t.id == task.id);
    for (var j = i - 1; j >= 0; j--) {
      if (steps[j].status.isActive) return steps[j];
    }
    return null;
  }

  /// Tasks that ended in the last [within] (done, failed or cancelled), newest first, at most [limit].
  List<Task> recentlyFinished({Duration within = const Duration(hours: 24), int limit = 5}) {
    final since = PaiClock.now().subtract(within);
    final done = [
      for (final t in _tasks)
        if (t.status.isTerminal && (t.completedAt ?? t.createdAt).isAfter(since)) t,
    ]..sort((a, b) => (b.completedAt ?? b.createdAt).compareTo(a.completedAt ?? a.createdAt));
    return done.take(limit).toList();
  }

  /// Every task the backend placed on device [deviceId], newest first.
  List<Task> tasksOn(String deviceId) => [
    for (final task in _tasks)
      if (task.deviceId == deviceId) task,
  ];

  /// The tasks on [deviceId] that are still going.
  List<Task> activeTasksOn(String deviceId) => [
    for (final task in tasksOn(deviceId))
      if (task.status.isActive) task,
  ];

  /// The latest conversations, most recent first.
  List<ChatSessionSummary> get recentSessions {
    final sorted = List<ChatSessionSummary>.of(_sessions)
      ..sort(
        (a, b) => (b.lastMessageAt ?? DateTime.fromMillisecondsSinceEpoch(0)).compareTo(
          a.lastMessageAt ?? DateTime.fromMillisecondsSinceEpoch(0),
        ),
      );
    return sorted.take(kHomeListLimit).toList();
  }

  /// Enabled schedules with a next run, soonest first.
  List<Schedule> get upcoming {
    final due = [
      for (final schedule in _schedules)
        if (schedule.enabled && schedule.nextFireAt != null) schedule,
    ]..sort((a, b) => a.nextFireAt!.compareTo(b.nextFireAt!));
    return due.take(kHomeListLimit).toList();
  }

  /// The user's devices (empty until the repository has loaded).
  List<DeviceInfo> get devices => deviceRepository?.devices ?? const [];

  /// The name of device [id], or null when it is not in the list.
  String? deviceName(String? id) {
    if (id == null) return null;
    for (final device in devices) {
      if (device.id == id) return device.name;
    }
    return null;
  }

  /// Why the task section could not load, or null.
  String? get tasksError => _tasksError;

  /// Why the conversation section could not load, or null.
  String? get sessionsError => _sessionsError;

  /// Why the schedule section could not load, or null.
  String? get schedulesError => _schedulesError;

  /// Loads every section and starts following the live task feed and the device list.
  Future<void> start() async {
    _liveSub ??= live?.events.listen(_onLive);
    deviceRepository?.addListener(notifyListeners);
    await refresh();
  }

  /// Reloads every section; a failure in one is kept as that section's error.
  Future<void> refresh() async {
    await Future.wait([
      _load<List<Task>>(loadTasks, (v) => _tasks = sortTasks(v), (e) => _tasksError = e),
      _load<List<ChatSessionSummary>>(loadSessions, (v) => _sessions = v, (e) => _sessionsError = e),
      _load<List<Schedule>>(loadSchedules, (v) => _schedules = v, (e) => _schedulesError = e),
      // Counts for the More page only: a failure leaves the count out, it is not an error anyone has to read.
      if (countWorkingAgents != null) _load<int>(countWorkingAgents!, (v) => _workingAgents = v, (_) {}),
      if (countActiveWatches != null) _load<int>(countActiveWatches!, (v) => _activeWatches = v, (_) {}),
    ]);
    _loaded = true;
    notifyListeners();
  }

  Future<void> _load<T>(Future<T> Function() read, void Function(T) store, void Function(String?) setError) async {
    try {
      store(await read());
      setError(null);
    } on Object catch (error) {
      debugPrint('[HomeOverview] could not load a section: $error');
      setError('Could not load this right now.');
    }
  }

  void _onLive(TaskStreamEvent event) {
    switch (event) {
      case TaskUpdated(:final task):
        _tasks = upsertTask(_tasks, task);
        notifyListeners();
      case TaskStreamResync():
        unawaited(
          _load<List<Task>>(
            loadTasks,
            (v) => _tasks = sortTasks(v),
            (e) => _tasksError = e,
          ).whenComplete(notifyListeners),
        );
      case TaskStreamReady():
        break;
    }
  }

  @override
  void dispose() {
    unawaited(_liveSub?.cancel());
    deviceRepository?.removeListener(notifyListeners);
    super.dispose();
  }
}
