import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/tasks/request_timeline.dart';
import 'package:pai_mobile/tasks/task.dart';
import 'package:pai_mobile/tasks/task_events.dart';
import 'package:pai_mobile/ui/shell/pai_shell.dart';
import 'package:pai_mobile/ui/shell/pai_tab.dart';
import 'package:pai_mobile/ui/tasks/requests_screen.dart';

import '../tasks/helpers.dart' show FakeLiveFeed;
import 'fakes.dart';
import 'golden_harness.dart';

/// The quiet request timeline against the RequestTimeline / PhoneRequestTimeline boards: the request list beside
/// one request (stages, devices, run times, the next attempt), the phone's steps timeline, facts and controls.
final _now = DateTime(2026, 11, 23, 14, 3, 20);

const _names = {'desk-linux': 'Desk Linux', 'pixel-8': 'Pixel 8', 'home-server': 'Home server', 'server': 'PAI server'};

DateTime _at(int m, int s, [int ms = 0]) => DateTime(2026, 11, 23, 14, m, s, ms);

Task _task(
  String id,
  String step,
  String title,
  TaskStatus status, {
  int stage = 1,
  String request = 'r1',
  String device = 'home-server',
  String? capability,
  DateTime? started,
  DateTime? done,
  TaskRetry? retry,
  TaskErrorInfo? error,
}) => Task(
  id: id,
  title: title,
  type: capability ?? 'files.list',
  status: status,
  capability: capability,
  deviceId: device,
  requestId: request,
  stepId: step,
  stage: stage,
  createdAt: started ?? _at(2, 0),
  startedAt: started,
  completedAt: done,
  retry: retry,
  errorInfo: error,
  canPause: status == TaskStatus.running || status == TaskStatus.retrying,
);

/// The desktop board's request: find the largest logs, then copy them in a second stage.
List<Task> boardTasks() => [
  _task('t1', 'task_1', 'List /var/log', TaskStatus.completed, started: _at(2, 1), done: _at(2, 1, 800)),
  _task(
    't2',
    'task_2',
    'Pick the 3 largest',
    TaskStatus.completed,
    device: 'server',
    started: _at(2, 2),
    done: _at(2, 2, 12),
  ),
  _task(
    't3',
    'task_1',
    'Copy syslog.1 to Desk Linux',
    TaskStatus.retrying,
    stage: 2,
    started: _at(2, 12),
    retry: TaskRetry(
      attempt: 2,
      maxAttempts: 3,
      nextRetryAt: _now.add(const Duration(seconds: 42)),
      lastError: 'Device did not respond in 60s',
    ),
  ),
  _task('t4', 'task_2', 'Copy kern.log to Desk Linux', TaskStatus.queued, stage: 2),
  _task('t5', 'task_3', 'Reply', TaskStatus.queued, stage: 2, device: 'server'),
  // The phone board's request: the photo went, sending it is retrying.
  _task(
    'p1',
    'task_1',
    'Take a photo',
    TaskStatus.completed,
    request: 'r2',
    device: 'pixel-8',
    capability: 'camera.capture',
    started: _at(1, 0),
    done: _at(1, 1, 200),
  ),
  _task(
    'p2',
    'task_2',
    'Send to Desk Linux',
    TaskStatus.retrying,
    request: 'r2',
    device: 'pixel-8',
    capability: 'transfer.send',
    started: _at(1, 2),
    retry: TaskRetry(attempt: 1, maxAttempts: 3, nextRetryAt: _now.add(const Duration(seconds: 12))),
    error: const TaskErrorInfo(code: 'device_timeout', kind: 'timeout', message: 'Device did not answer'),
  ),
];

Map<String, dynamic> _timeline(String id) => switch (id) {
  'r1' => {
    'stages': [
      {
        'stage': 1,
        'title': 'Planned',
        'status': 'completed',
        'steps': [
          {'id': 'task_1', 'name': 'List /var/log', 'capability': 'files.list', 'status': 'completed'},
          {'id': 'task_2', 'name': 'Pick the 3 largest', 'capability': 'data.select', 'status': 'completed'},
        ],
      },
      {
        'stage': 2,
        'title': 'Planned the next stage',
        'status': 'executing',
        'steps': [
          {'id': 'task_1', 'name': 'Copy syslog.1 to Desk Linux', 'capability': 'transfer.send', 'status': 'running'},
          {'id': 'task_2', 'name': 'Copy kern.log to Desk Linux', 'capability': 'transfer.send', 'status': 'pending'},
          {'id': 'task_3', 'name': 'Reply', 'capability': 'chat.reply', 'status': 'pending'},
        ],
      },
    ],
  },
  _ => {
    'stages': [
      {
        'stage': 1,
        'title': 'Planned',
        'status': 'executing',
        'steps': [
          {'id': 'task_1', 'name': 'Take a photo', 'capability': 'camera.capture', 'status': 'completed'},
          {'id': 'task_2', 'name': 'Send to Desk Linux', 'capability': 'transfer.send', 'status': 'running'},
          {'id': 'task_3', 'name': 'Tell you it arrived', 'capability': 'chat.reply', 'status': 'pending'},
        ],
      },
    ],
  },
};

class _Service extends FakeTaskService {
  _Service(super.items);
  final calls = <String>[];

  @override
  Future<List<RequestSummary>> getRecentRequests() async => [
    RequestSummary(
      requestId: 'r1',
      goal: 'Find the 3 largest logs on Home server and copy them to my laptop',
      status: 'executing',
      createdAt: _at(2, 0),
    ),
    RequestSummary(
      requestId: 'r2',
      goal: 'Take a photo with my phone and send it to my laptop',
      status: 'executing',
      createdAt: _at(1, 0),
    ),
    const RequestSummary(
      requestId: 'r3',
      goal: "Search the web for today's top technology news and summarize it",
      status: 'completed',
    ),
    const RequestSummary(requestId: 'r4', goal: 'How much disk space is left on my server?', status: 'failed'),
  ];

  @override
  Future<RequestTimeline> getRequestTimeline(String requestId) async =>
      RequestTimeline.fromJson(requestId, _timeline(requestId)).joinTasks(items);

  @override
  Future<void> pause(String id) async => calls.add('pause $id');

  @override
  Future<void> cancel(String id) async => calls.add('cancel $id');
}

Widget _shell(Widget body) => PaiShell(
  index: PaiTab.tasks.index,
  onSelect: (_) {},
  onSignOut: () {},
  onHelp: () {},
  animateBackground: false,
  destinations: [for (final t in PaiTab.values) t == PaiTab.tasks ? t.destination.withBadge(1) : t.destination],
  body: body,
);

void main() {
  setUpAll(loadPaiFonts);

  Future<_Service> pump(WidgetTester t, String request, Size size, ThemeMode mode, {bool offline = false}) async {
    final service = _Service(boardTasks());
    final live = FakeLiveFeed();
    if (offline) live.setState(TaskStreamConnection.offline);
    addTearDown(live.close);
    await pumpHud(
      t,
      _shell(RequestsScreen(service: service, deviceName: (id) => _names[id], initialRequestId: request, live: live)),
      size: size,
      mode: mode,
      look: AppLook.quiet,
      now: _now,
    );
    for (var i = 0; i < 4; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    return service;
  }

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    testWidgets('request timeline, desktop, ${mode.name}', (t) async {
      await pump(t, 'r1', const Size(1280, 800), mode, offline: true);
      expect(t.takeException(), isNull);
      await expectGolden(t, 'quiet_request_timeline_desktop_${mode.name}');
    });
    testWidgets('request timeline, phone, ${mode.name}', (t) async {
      await pump(t, 'r2', const Size(390, 844), mode);
      expect(t.takeException(), isNull);
      await expectGolden(t, 'quiet_request_timeline_phone_${mode.name}');
    });
  }

  testWidgets('desktop: stages, devices, run times and the next attempt', (t) async {
    await pump(t, 'r1', const Size(1280, 800), ThemeMode.light, offline: true);
    expect(find.text('Planned'), findsOneWidget);
    expect(find.text('Stage 2'), findsOneWidget);
    expect(find.text('0.8 s'), findsOneWidget);
    expect(find.text('12 ms'), findsOneWidget);
    expect(find.text('on PAI server'), findsNWidgets(2));
    expect(find.text('Next attempt in 42 s'), findsOneWidget);
    expect(find.text('today 14:02 · running for 1 m 20 s'), findsOneWidget);
    expect(find.byKey(const Key('requests-offline')), findsOneWidget);
  });

  testWidgets('desktop: picking another request shows its steps', (t) async {
    await pump(t, 'r1', const Size(1280, 800), ThemeMode.light);
    await t.tap(find.byKey(const Key('request-r2')));
    for (var i = 0; i < 3; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    expect(find.byKey(const Key('request-detail-r2')), findsOneWidget);
    expect(find.text('Tell you it arrived'), findsOneWidget);
  });

  testWidgets('phone: the retry chip, the request facts, and Pause / Cancel reach the server', (t) async {
    final service = await pump(t, 'r2', const Size(390, 844), ThemeMode.light);
    expect(find.text('Retrying soon · 0:12'), findsOneWidget);
    expect(find.text('camera.capture · Pixel 8 · 1.2 s'), findsOneWidget);
    expect(find.text('Device did not answer'), findsOneWidget);
    await t.scrollUntilVisible(find.byKey(const Key('request-cancel')), 200);
    await t.tap(find.byKey(const Key('request-pause')));
    await t.pump();
    await t.tap(find.byKey(const Key('request-cancel')));
    await t.pump();
    expect(service.calls, ['pause p2', 'cancel p2']);
  });
}
