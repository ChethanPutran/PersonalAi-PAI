import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/tasks/task.dart';
import 'package:pai_mobile/ui/shell/pai_shell.dart';
import 'package:pai_mobile/ui/shell/pai_tab.dart';
import 'package:pai_mobile/ui/shell/tab_navigator.dart';
import 'package:pai_mobile/ui/tasks/task_detail_screen.dart';
import 'package:pai_mobile/ui/tasks/tasks_screen.dart';

import 'fakes.dart';
import 'golden_harness.dart';

/// The quiet task details against the TaskDetail / PhoneTaskDetail boards (a copy waiting to retry on desktop, a
/// finished summary on the phone), and how it opens: inside the tab, the sidebar and tab bar kept.
final _now = DateTime(2026, 11, 23, 14, 3, 16);

const _names = {'desk-linux': 'Desk Linux', 'home-server': 'Home server', 'server': 'PAI server'};

/// The TaskDetail board: copying a log to Desk Linux, the device did not answer, attempt 2 of 3 in 42 s.
Task retryingCopy() => Task(
  id: 'task_5d0b9e41',
  title: 'Copy syslog.1 to Desk Linux',
  type: 'transfer.send',
  status: TaskStatus.retrying,
  capability: 'transfer.send',
  deviceId: 'home-server',
  executorId: 'device',
  requestId: 'req_8c21e0',
  timeout: 60,
  maxRetries: 3,
  retryCount: 2,
  canPause: true,
  canCancel: true,
  parameters: const {'path': '/var/log/syslog.1', 'to_device': 'desk-linux', 'from_device': 'home-server'},
  createdAt: DateTime(2026, 11, 23, 14, 2, 11),
  startedAt: DateTime(2026, 11, 23, 14, 2, 12),
  error: 'DeviceTimeout: no result frame for invoke 7f3a within 60.0s (device home-server)',
  errorInfo: const TaskErrorInfo(
    code: 'device_timeout',
    kind: 'timeout',
    message: 'Device did not respond in 60s.',
    hint: 'Home server may be busy or asleep.',
    raw: 'DeviceTimeout: no result frame for invoke 7f3a within 60.0s (device home-server)',
  ),
  retry: TaskRetry(
    attempt: 2,
    maxAttempts: 3,
    nextRetryAt: _now.add(const Duration(seconds: 42)),
    lastError: 'Device did not respond in 60s.',
  ),
);

/// The PhoneTaskDetail board: a finished summary.
Task finishedSummary() => Task(
  id: 'task_q3',
  title: 'Summarize Q3 notes',
  type: 'document.summarize',
  status: TaskStatus.completed,
  capability: 'document.summarize',
  plugin: 'documents',
  deviceId: 'server',
  executorId: 'builtin',
  requestId: 'req_q3',
  parameters: const {'document': 'Q3 notes.pdf', 'length': 'short'},
  createdAt: DateTime(2026, 11, 23, 14, 1, 52),
  startedAt: DateTime(2026, 11, 23, 14, 1, 53),
  completedAt: DateTime(2026, 11, 23, 14, 2, 4),
  result: const TaskResult(success: true, output: {'sections': 6, 'summary': 'Revenue grew in two of three regions…'}),
);

class _Service extends FakeTaskService {
  _Service(super.items);
  final calls = <String>[];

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

Future<void> _frames(WidgetTester t, [int n = 4]) async {
  for (var i = 0; i < n; i++) {
    await t.pump(const Duration(milliseconds: 100));
  }
}

void main() {
  setUpAll(loadPaiFonts);

  Future<_Service> pump(WidgetTester t, Task task, Size size, ThemeMode mode, {String back = 'Activity'}) async {
    final service = _Service([task]);
    await pumpHud(
      t,
      _shell(
        TaskDetailScreen(
          initialTask: task,
          service: service,
          deviceName: (id) => _names[id],
          goal: 'Find the 3 largest logs on Home server and copy them to my desktop',
          backLabel: back,
          onOpenTimeline: (_) {},
        ),
      ),
      size: size,
      mode: mode,
      look: AppLook.quiet,
      now: _now,
    );
    await _frames(t);
    return service;
  }

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    testWidgets('task details, desktop, ${mode.name}', (t) async {
      await pump(t, retryingCopy(), const Size(1280, 800), mode, back: 'Request');
      expect(t.takeException(), isNull);
      await expectGolden(t, 'quiet_task_detail_desktop_${mode.name}');
    });
    testWidgets('task details, phone, ${mode.name}', (t) async {
      await pump(t, finishedSummary(), const Size(390, 844), mode);
      expect(t.takeException(), isNull);
      await expectGolden(t, 'quiet_task_detail_phone_${mode.name}');
    });
  }

  testWidgets('desktop: the retry, the device names, the countdown and the technical details', (t) async {
    await pump(t, retryingCopy(), const Size(1280, 800), ThemeMode.light);
    expect(find.text('RETRY 2 OF 3'), findsOneWidget);
    expect(find.text('Device did not respond in 60s.'), findsOneWidget);
    expect(
      find.text('Home server may be busy or asleep. PAI tries again by itself; the next attempt starts in 42 s.'),
      findsOneWidget,
    );
    // Device ids in the parameters read as the devices' names; the path stays as written.
    expect(
      find.descendant(of: find.byKey(const Key('task-param-to_device')), matching: find.text('Desk Linux')),
      findsOneWidget,
    );
    expect(find.byKey(const Key('task-error-raw')), findsNothing);
    await t.tap(find.byKey(const Key('task-technical')));
    await t.pump();
    expect(find.byKey(const Key('task-error-raw')), findsOneWidget);
    await t.tap(find.byKey(const Key('task-parameters-raw-toggle')));
    await t.pump();
    expect(find.byKey(const Key('task-parameters-raw')), findsOneWidget);
  });

  testWidgets('desktop: Pause and Cancel go to the server', (t) async {
    final service = await pump(t, retryingCopy(), const Size(1280, 800), ThemeMode.light);
    await t.tap(find.byKey(const Key('task-pause')));
    await _frames(t, 2);
    await t.tap(find.byKey(const Key('task-cancel')));
    await _frames(t, 2);
    expect(service.calls, ['pause task_5d0b9e41', 'cancel task_5d0b9e41']);
  });

  testWidgets('opening a task from Activity keeps the sidebar, and back returns to the list', (t) async {
    final task = finishedSummary();
    final service = _Service([task]);
    await pumpHud(
      t,
      _shell(
        PaiTabNavigator(
          active: true,
          child: TasksScreen(service: service, deviceName: (id) => _names[id]),
        ),
      ),
      size: const Size(1280, 800),
      look: AppLook.quiet,
      now: _now,
    );
    await _frames(t);
    await t.tap(find.byKey(const Key('activity-details')));
    await _frames(t, 6);
    expect(find.byKey(const Key('task-title')), findsOneWidget);
    expect(
      find.descendant(of: find.byKey(const Key('shell-content')), matching: find.byKey(const Key('task-title'))),
      findsOneWidget,
    );
    expect(find.text('Assistant'), findsWidgets); // the sidebar is still there
    await t.tap(find.byKey(const Key('task-back')));
    await _frames(t, 6);
    expect(find.byKey(const Key('task-title')), findsNothing);
    expect(find.byKey(const Key('activity-task-task_q3')), findsOneWidget);
  });
}
