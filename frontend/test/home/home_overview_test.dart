import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/device/repositories/device_repository.dart';
import 'package:pai_mobile/home/home_overview.dart';
import 'package:pai_mobile/models/chat.dart';
import 'package:pai_mobile/models/device.dart';
import 'package:pai_mobile/tasks/task.dart';
import 'package:pai_mobile/tasks/task_events.dart';

import '../tasks/helpers.dart';
import '../ui/fakes.dart';

class _Devices extends DeviceRepository {
  _Devices(this._list) : super(profileService: FakeProfileService());
  final List<DeviceInfo> _list;
  @override
  List<DeviceInfo> get devices => _list;
}

ChatSessionSummary _session(String id, int minutesAgo) => ChatSessionSummary(
  id: id,
  title: 'Chat $id',
  messageCount: 2,
  lastMessageAt: t0.subtract(Duration(minutes: minutesAgo)),
);

HomeOverview _overview({
  List<Task>? tasks,
  List<ChatSessionSummary>? sessions,
  Future<List<Task>> Function()? loadTasks,
  FakeLiveFeed? feed,
  DeviceRepository? devices,
}) => HomeOverview(
  loadTasks: loadTasks ?? () async => tasks ?? const [],
  loadSessions: () async => sessions ?? const [],
  loadSchedules: () async => sampleSchedules(),
  live: feed,
  deviceRepository: devices,
);

void main() {
  test('only tasks that are still going are listed, newest first', () async {
    final overview = _overview(
      tasks: [
        mk('done', status: TaskStatus.completed),
        mk('old', status: TaskStatus.running, ageMin: 30),
        mk('new', status: TaskStatus.queued, ageMin: 1),
        mk('bad', status: TaskStatus.failed),
        mk('wait', status: TaskStatus.paused, ageMin: 10),
      ],
    );
    await overview.refresh();
    expect(overview.activeTasks.map((t) => t.id), ['new', 'wait', 'old']);
  });

  test(
    'recent conversations are the latest few, and schedules only the enabled ones with a next run, soonest first',
    () async {
      final overview = _overview(sessions: [for (var i = 0; i < 5; i++) _session('s$i', i * 10)]);
      await overview.refresh();
      expect(overview.recentSessions.map((s) => s.id), ['s0', 's1', 's2']);
      expect(overview.recentSessions, hasLength(kHomeListLimit));
      // sampleSchedules: c (Jan 4), a (Jan 5), b (Jan 6); d is disabled.
      expect(overview.upcoming.map((s) => s.id), ['c', 'a', 'b']);
    },
  );

  test('one failing source is reported for its section and does not blank the others', () async {
    final overview = _overview(loadTasks: () async => throw StateError('boom'), sessions: [_session('s1', 1)]);
    await overview.refresh();
    expect(overview.tasksError, isNotNull);
    expect(overview.tasksError, isNot(contains('boom'))); // no raw exception text on screen
    expect(overview.sessionsError, isNull);
    expect(overview.recentSessions, hasLength(1));
    expect(overview.isLoaded, isTrue);
  });

  test('a later successful refresh clears the error', () async {
    var fail = true;
    final overview = _overview(loadTasks: () async => fail ? throw StateError('x') : [mk('a')]);
    await overview.refresh();
    expect(overview.tasksError, isNotNull);
    fail = false;
    await overview.refresh();
    expect(overview.tasksError, isNull);
    expect(overview.activeTasks, hasLength(1));
  });

  test('the live feed updates running tasks: a new one appears, a finished one leaves', () async {
    final feed = FakeLiveFeed();
    final overview = _overview(tasks: [mk('a')], feed: feed);
    await overview.start();
    var notified = 0;
    overview.addListener(() => notified++);

    feed.emit(updated(mk('b', ageMin: 1)));
    await Future<void>.delayed(Duration.zero);
    expect(overview.activeTasks.map((t) => t.id), ['a', 'b']);

    feed.emit(updated(mk('a', status: TaskStatus.completed)));
    await Future<void>.delayed(Duration.zero);
    expect(overview.activeTasks.map((t) => t.id), ['b']);
    expect(notified, 2);
    overview.dispose();
    await feed.close();
  });

  test('a resync reloads the task list once', () async {
    final feed = FakeLiveFeed();
    var calls = 0;
    final overview = _overview(
      loadTasks: () async {
        calls++;
        return [mk('a')];
      },
      feed: feed,
    );
    await overview.start();
    expect(calls, 1);
    feed.emit(const TaskStreamResync(reason: 'gap', latestSeq: 5));
    await Future<void>.delayed(Duration.zero);
    expect(calls, 2);
    overview.dispose();
    await feed.close();
  });

  test('a task is shown on the device it runs on, by the real device name', () {
    final overview = _overview(devices: _Devices([device('pixel-8', 'Pixel 8', 'android')]));
    expect(overview.deviceName('pixel-8'), 'Pixel 8');
    expect(overview.deviceName('unknown'), isNull);
    expect(overview.deviceName(null), isNull);
    overview.dispose();
  });
}
