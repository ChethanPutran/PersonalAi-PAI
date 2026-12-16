import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/plugins/permissions/permission_models.dart';
import 'package:pai_mobile/tasks/request_timeline.dart';
import 'package:pai_mobile/tasks/task.dart';
import 'package:pai_mobile/ui/shell/pai_shell.dart';
import 'package:pai_mobile/ui/shell/pai_tab.dart';
import 'package:pai_mobile/ui/tasks/tasks_screen.dart';

import 'fakes.dart';
import 'golden_harness.dart';

/// The quiet Activity against the Activity / PhoneActivity boards, with the boards' sample tasks, and its actions:
/// filters, approve once / deny from the pane, the phone's approval cards.
final _now = DateTime(2026, 11, 23, 14, 10);

const _names = {'desk-linux': 'Desk Linux', 'pixel-8': 'Pixel 8', 'home-server': 'Home server', 'server': 'PAI server'};

List<Task> boardTasks() {
  DateTime ago(int minutes) => _now.subtract(Duration(minutes: minutes));
  return [
    Task(
      id: 'a1',
      title: 'Delete 4 old backups',
      status: TaskStatus.paused,
      capability: 'files.delete',
      deviceId: 'desk-linux',
      requestId: 'r1',
      createdAt: ago(2),
      confirmation: const ConfirmationRequest(
        capability: 'files.delete',
        deviceName: 'Desk Linux',
        allowedScopes: [ConfirmationScope.once, ConfirmationScope.session],
        parametersSummary: [ParamSummary(name: 'path', valuePreview: '/data/pai/backups/')],
        reason: 'It permanently deletes 4 files in /data/pai/backups on Desk Linux. High risk, so PAI asks every time.',
      ),
    ),
    Task(
      id: 'a2',
      title: 'Capture photo',
      status: TaskStatus.running,
      capability: 'camera.capture',
      deviceId: 'pixel-8',
      createdAt: ago(1),
      startedAt: ago(1),
    ),
    Task(
      id: 'a3',
      title: 'Record voice memo',
      status: TaskStatus.paused,
      capability: 'audio.record',
      deviceId: 'pixel-8',
      createdAt: ago(4),
    ),
    Task(
      id: 'a4',
      title: 'Sync files to laptop',
      status: TaskStatus.queued,
      capability: 'transfer.send',
      deviceId: 'desk-linux',
      createdAt: ago(1),
    ),
    Task(
      id: 'a5',
      title: 'Summarize Q3 notes.pdf',
      status: TaskStatus.completed,
      capability: 'document.summarize',
      deviceId: 'server',
      createdAt: ago(9),
      startedAt: ago(9),
      completedAt: DateTime(2026, 11, 23, 14, 2),
    ),
    Task(
      id: 'a6',
      title: 'Find the largest logs',
      status: TaskStatus.failed,
      capability: 'files.search',
      deviceId: 'home-server',
      createdAt: DateTime(2026, 11, 23, 11, 39),
      completedAt: DateTime(2026, 11, 23, 11, 40),
    ),
  ];
}

class _Service extends FakeTaskService {
  _Service(super.items);
  final calls = <String>[];

  @override
  Future<List<RequestSummary>> getRecentRequests() async => const [
    RequestSummary(requestId: 'r1', goal: 'Clean up the backups older than a month on my desktop.', status: 'running'),
  ];

  @override
  Future<void> confirm(String id, ConfirmationDecision decision) async =>
      calls.add('confirm $id ${decision.scope.name}');

  @override
  Future<void> deny(String id) async => calls.add('deny $id');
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

  Future<_Service> pump(WidgetTester t, Size size, ThemeMode mode) async {
    final service = _Service(boardTasks());
    await pumpHud(
      t,
      _shell(TasksScreen(service: service, deviceName: (id) => _names[id])),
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
    for (final (name, size) in [('desktop', const Size(1280, 800)), ('phone', const Size(390, 844))]) {
      testWidgets('activity, $name, ${mode.name}', (t) async {
        await pump(t, size, mode);
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_activity_${name}_${mode.name}');
      });
    }
  }

  testWidgets('desktop: the waiting task is selected first; Approve once sends a once-only approval', (t) async {
    final service = await pump(t, const Size(1280, 800), ThemeMode.light);
    expect(find.byKey(const Key('activity-pane-a1')), findsOneWidget);
    expect(find.text('“Clean up the backups older than a month on my desktop.”'), findsOneWidget);
    await t.tap(find.byKey(const Key('activity-approve-once')));
    await t.pump();
    expect(service.calls, ['confirm a1 once']);
  });

  testWidgets('desktop: filters narrow the list and show their counts', (t) async {
    await pump(t, const Size(1280, 800), ThemeMode.light);
    expect(find.bySemanticsLabel('Running, 3'), findsOneWidget);
    await t.tap(find.byKey(const Key('activity-filter-failed')));
    await t.pump();
    expect(find.byKey(const Key('activity-task-a6')), findsOneWidget);
    expect(find.byKey(const Key('activity-task-a2')), findsNothing);
  });

  testWidgets('phone: the approval is a card at the top, not a row; Review opens the approval sheet', (t) async {
    await pump(t, const Size(390, 844), ThemeMode.light);
    expect(find.text('Delete 4 old backups?'), findsOneWidget);
    expect(find.byKey(const Key('activity-task-a1')), findsNothing);
    await t.tap(find.text('Review'));
    for (var i = 0; i < 4; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    expect(find.text('Delete files on Desk Linux?'), findsOneWidget);
  });

  // The Approval / PhoneApproval boards: the full approval over Activity (a dialog on desktop, a sheet on phones).
  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    for (final (name, size, opener) in [
      ('desktop', const Size(1280, 800), 'More choices…'),
      ('phone', const Size(390, 844), 'Review'),
    ]) {
      testWidgets('approval, $name, ${mode.name}', (t) async {
        await pump(t, size, mode);
        await t.tap(find.text(opener));
        for (var i = 0; i < 6; i++) {
          await t.pump(const Duration(milliseconds: 100));
        }
        expect(find.byKey(const Key('confirm-allow')), findsOneWidget);
        await expectLater(
          find.byType(Overlay).first,
          matchesGoldenFile('../goldens/quiet_approval_${name}_${mode.name}.png'),
        );
      });
    }
  }
}
