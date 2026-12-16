import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/models/schedule.dart';
import 'package:pai_mobile/tasks/task.dart';
import 'package:pai_mobile/ui/schedules/schedule_history_screen.dart';
import 'package:pai_mobile/ui/shell/pai_shell.dart';
import 'package:pai_mobile/ui/shell/pai_tab.dart';

import '../schedules/fakes.dart';
import 'fakes.dart';
import 'golden_harness.dart';

/// The quiet automation history against the AutomationHistory / PhoneAutomationHistory boards: the runs with their
/// time, duration and outcome (a failed one opens in place), the standing approval beside them with Revoke, Edit and
/// Disable. The actions are the ones the Automations screen passes in.
final _now = DateTime(2026, 12, 16, 9, 0);

class _Api extends FakeSchedulesApi {
  _Api(Schedule s) : super(items: [s]);

  @override
  Future<List<Task>> getHistory(String scheduleId) async => [
    for (var i = 0; i < 6; i++)
      Task(
        id: 'run-$i',
        title: 'Copy backup',
        status: i == 2 ? TaskStatus.failed : TaskStatus.completed,
        createdAt: DateTime(2026, 12, 16 - i, 7, 30),
        startedAt: DateTime(2026, 12, 16 - i, 7, 30),
        completedAt: DateTime(2026, 12, 16 - i, 7, 30).add(Duration(milliseconds: i == 2 ? 1100 : 5800 + i * 100)),
        error: i == 2 ? 'Desk Linux was offline: transfer could not start' : null,
        errorInfo: i == 2
            ? const TaskErrorInfo(
                code: 'device_offline',
                kind: 'unavailable',
                message: 'The copy did not start because Desk Linux was offline.',
                hint: 'The next run tried again.',
              )
            : null,
      ),
  ];
}

Schedule _schedule() => makeSchedule(
  id: 'backup',
  title: 'Copy last night\'s backup to my laptop',
  capability: 'transfer.send',
  cron: '30 7 * * *',
  device: 'home-server',
  parameters: const {'path': '/data/pai/backups/latest.tar', 'to_device': 'Desk Linux'},
  consent: approvedUntil(DateTime(2027, 1, 15)),
  nextFireAt: DateTime(2026, 12, 17, 7, 30),
);

void main() {
  setUpAll(loadPaiFonts);

  Future<List<String>> pump(WidgetTester t, Size size, ThemeMode mode) async {
    final calls = <String>[];
    final s = _schedule();
    await pumpHud(
      t,
      PaiShell(
        index: PaiTab.reminders.index,
        onSelect: (_) {},
        onSignOut: () {},
        onHelp: () {},
        animateBackground: false,
        destinations: [for (final x in PaiTab.values) x.destination],
        body: Navigator(
          onDidRemovePage: (_) {},
          pages: [
            const MaterialPage<void>(child: SizedBox()),
            MaterialPage<void>(
              child: ScheduleHistoryScreen(
                schedule: s,
                scheduleService: _Api(s),
                taskService: FakeTaskService(const []),
                deviceLabel: 'Home server',
                onEdit: (x) async => calls.add('edit ${x.id}'),
                onToggle: (x) async => calls.add('toggle ${x.id}'),
                onApprove: (x) async => calls.add('approve ${x.id}'),
                onRevoke: (x) async => calls.add('revoke ${x.id}'),
              ),
            ),
          ],
        ),
      ),
      size: size,
      mode: mode,
      look: AppLook.quiet,
      now: _now,
    );
    for (var i = 0; i < 4; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    return calls;
  }

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    for (final (name, size) in [('desktop', const Size(1280, 800)), ('phone', const Size(390, 844))]) {
      testWidgets('automation history, $name, ${mode.name}', (t) async {
        await pump(t, size, mode);
        if (name == 'desktop') {
          await t.tap(find.byKey(const Key('history-run-run-2')));
          await t.pump(const Duration(milliseconds: 100));
        }
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_automation_history_${name}_${mode.name}');
      });
    }
  }

  testWidgets('desktop: counts, durations, a failed run opens with its reason', (t) async {
    await pump(t, const Size(1280, 800), ThemeMode.light);
    expect(find.text('Every day at 07:30 · on Home server'), findsOneWidget);
    expect(find.text('2026-12-16 07:30'), findsOneWidget);
    expect(find.text('5.8 s'), findsOneWidget);
    expect(find.text('Approved until Jan 15, 2027'), findsOneWidget);
    expect(find.text('path: /data/pai/backups/latest.tar\nto_device: Desk Linux'), findsOneWidget);
    await t.tap(find.byKey(const Key('history-run-run-2')));
    await t.pump(const Duration(milliseconds: 100));
    expect(find.textContaining('Desk Linux was offline. The next run tried again.'), findsOneWidget);
    expect(find.byKey(const Key('history-open-run-2')), findsOneWidget);
  });

  testWidgets('desktop: Revoke, Edit and Disable call the Automations actions', (t) async {
    final calls = await pump(t, const Size(1280, 800), ThemeMode.light);
    await t.tap(find.byKey(const Key('history-revoke')));
    await t.pump(const Duration(milliseconds: 100));
    await t.tap(find.byKey(const Key('history-edit')));
    await t.pump(const Duration(milliseconds: 100));
    await t.tap(find.byKey(const Key('history-toggle')));
    await t.pump(const Duration(milliseconds: 100));
    expect(calls, ['revoke backup', 'edit backup', 'toggle backup']);
  });

  testWidgets('phone: next run, last 30 days and the runs in plain words', (t) async {
    await pump(t, const Size(390, 844), ThemeMode.light);
    expect(find.text('Tomorrow, 07:30'), findsOneWidget);
    expect(find.text('6 ran, 1 failed'), findsOneWidget);
    expect(find.text('Today, 07:30'), findsOneWidget);
    expect(find.text('Yesterday, 07:30'), findsOneWidget);
    expect(find.text('Sent to Home server'), findsWidgets);
  });
}
