import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/models/device.dart';
import 'package:pai_mobile/models/schedule.dart';
import 'package:pai_mobile/models/user.dart';
import 'package:pai_mobile/profile/profile_service.dart';
import 'package:pai_mobile/schedules/schedule_service.dart';
import 'package:pai_mobile/tasks/task.dart';
import 'package:pai_mobile/ui/schedules/schedules_screen.dart';
import 'package:pai_mobile/ui/shell/pai_shell.dart';
import 'package:pai_mobile/ui/shell/pai_tab.dart';

import '../schedules/fakes.dart';
import 'fakes.dart';
import 'golden_harness.dart';

/// The quiet Automations against the Automations / PhoneAutomations boards: rows with the next run and a switch, the
/// selected automation beside the list on desktop (repeat, time, device, missed runs, recent runs), "Next up" and the
/// latest runs on a phone. Every action is the HUD screen's (toggle, editor, approve, delete).
final _now = DateTime(2026, 11, 23, 14, 10); // a Monday

class _Profiles extends ProfileService {
  _Profiles() : super(api: fakeApi());
  @override
  Future<UserProfile> getProfile() async =>
      UserProfile(id: 'u1', email: 'you@example.com', isAdmin: false, createdAt: DateTime(2026, 3, 4));
  @override
  Future<List<DeviceInfo>> getDevices({required String userId, String? currentDeviceId}) async => [
    device('pixel-8', 'Pixel 8', 'android'),
    device('desk', 'Desk Linux', 'linux'),
    device('server', 'PAI server', 'linux'),
  ];
}

class _Api extends FakeSchedulesApi {
  _Api({super.items});
  final List<(String, bool)> toggled = [];
  final List<String> historyAsked = [];
  final List<String> ranNow = [];
  RunNowException? runNowError;

  @override
  Future<void> runNow(String id) async {
    ranNow.add(id);
    if (runNowError != null) throw runNowError!;
  }

  @override
  Future<List<Task>> getHistory(String scheduleId) async {
    historyAsked.add(scheduleId);
    return [
      for (var i = 0; i < 14; i++)
        Task(
          id: 'run-$i',
          title: 'Morning brief',
          status: i == 10 ? TaskStatus.failed : TaskStatus.completed,
          createdAt: DateTime(2026, 11, 9 + i, 8),
          error: i == 10 ? 'phone was offline' : null,
        ),
    ];
  }

  @override
  Future<Schedule> setEnabled(String id, bool enabled) async {
    toggled.add((id, enabled));
    return items.firstWhere((s) => s.id == id);
  }
}

Schedule _s(
  String id,
  String title,
  String cap,
  String cron,
  String device,
  DateTime next, {
  bool enabled = true,
  DateTime? lastRun,
  LastRunStatus? lastStatus,
  String? lastError,
}) => makeSchedule(
  id: id,
  title: title,
  capability: cap,
  cron: cron,
  device: device,
  enabled: enabled,
  nextFireAt: next,
  requiresConsent: false,
  lastRunAt: lastRun,
  lastRunStatus: lastStatus,
  lastRunError: lastError,
);

List<Schedule> _items() => [
  _s(
    'brief',
    'Morning brief',
    'notification.send',
    '0 8 * * 1-5',
    'pixel-8',
    DateTime(2026, 11, 24, 8),
    lastRun: DateTime(2026, 11, 23, 8),
    lastStatus: LastRunStatus.ok,
  ),
  _s(
    'photos',
    'Copy photos to desktop',
    'transfer.send',
    '0 22 * * *',
    'desk',
    DateTime(2026, 11, 23, 22),
    lastRun: DateTime(2026, 11, 22, 22),
    lastStatus: LastRunStatus.deviceOffline,
    lastError: 'Desk Linux was offline',
  ),
  _s(
    'plants',
    'Water the plants reminder',
    kReminderCapability,
    '30 18 * * 1,4',
    'pixel-8',
    DateTime(2026, 11, 26, 18, 30),
  ),
  _s('papers', 'New speech papers', 'web.search', '0 9 * * 1', 'server', DateTime(2026, 11, 30, 9), enabled: false),
  _s('report', 'Weekly report draft', 'document.create', '0 16 * * 5', 'server', DateTime(2026, 11, 27, 16)),
];

void main() {
  setUpAll(loadPaiFonts);

  Future<_Api> pump(WidgetTester t, Size size, ThemeMode mode) async {
    final api = _Api(items: _items());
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
              child: SchedulesScreen(
                service: api,
                taskService: FakeTaskService(const []),
                events: const Stream.empty(),
                profileService: _Profiles(),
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
    for (var i = 0; i < 5; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    return api;
  }

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    for (final (name, size) in [('desktop', const Size(1280, 800)), ('phone', const Size(390, 844))]) {
      testWidgets('automations, $name, ${mode.name}', (t) async {
        await pump(t, size, mode);
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_automations_${name}_${mode.name}');
      });
    }
  }

  testWidgets('rows say how each one repeats, where it runs and when it runs next', (t) async {
    await pump(t, const Size(1280, 800), ThemeMode.light);
    expect(find.text('Every weekday at 08:00 · Pixel 8'), findsOneWidget);
    expect(find.text('Every day at 22:00 · Desk Linux'), findsOneWidget);
    expect(find.text('Mon and Thu at 18:30 · Pixel 8'), findsOneWidget);
    expect(find.text('Tomorrow 08:00'), findsOneWidget);
    expect(find.text('Today 22:00'), findsOneWidget);
    expect(find.text('Thu 18:30'), findsOneWidget);
    expect(find.text('Off'), findsOneWidget);
  });

  testWidgets('the pane shows the selected automation and its recent runs', (t) async {
    final api = await pump(t, const Size(1280, 800), ThemeMode.light);
    expect(
      t
          .widget<Text>(
            find.descendant(of: find.byKey(const Key('automation-pane-title')), matching: find.byType(Text)),
          )
          .data,
      'Morning brief',
    );
    expect(find.textContaining('13 of the last 14 ran. One failed: phone was offline'), findsOneWidget);
    await t.tap(find.byKey(const Key('automation-photos')));
    await t.pump(const Duration(milliseconds: 200));
    expect(
      t
          .widget<Text>(
            find.descendant(of: find.byKey(const Key('automation-pane-title')), matching: find.byType(Text)),
          )
          .data,
      'Copy photos to desktop',
    );
    expect(api.historyAsked, containsAll(['brief', 'photos']));
  });

  testWidgets('the switch turns an automation off through the service', (t) async {
    final api = await pump(t, const Size(1280, 800), ThemeMode.light);
    await t.tap(find.byKey(const Key('automation-switch-brief')));
    await t.pump(const Duration(milliseconds: 200));
    expect(api.toggled, [('brief', false)]);
  });

  testWidgets('phone: next up, recent runs, and a row opens its history', (t) async {
    await pump(t, const Size(390, 844), ThemeMode.light);
    expect(find.byKey(const Key('automations-next-up')), findsOneWidget);
    expect(find.text('Today 22:00 · Desk Linux'), findsOneWidget);
    expect(find.text('Weekdays 08:00 · Pixel 8'), findsOneWidget);
    expect(find.text('Mondays 09:00 · paused'), findsOneWidget);
    await t.scrollUntilVisible(find.byKey(const Key('automation-run-photos')), 200);
    expect(find.text('Missed'), findsOneWidget);
    await t.scrollUntilVisible(find.byKey(const Key('automation-brief')), -200);
    await t.tap(find.byKey(const Key('automation-brief')));
    for (var i = 0; i < 10; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    expect(find.byKey(const Key('history-list')), findsOneWidget);
  });

  testWidgets('Run now asks the server for one run and says it started', (t) async {
    final api = await pump(t, const Size(1280, 800), ThemeMode.light);
    await t.tap(find.byKey(const Key('automation-run-now')));
    await t.pump(const Duration(milliseconds: 200));
    expect(api.ranNow, ['brief']);
    expect(find.text('Running "Morning brief" now. It shows in Recent runs when it ends.'), findsOneWidget);
  });

  testWidgets('Run now says why it did not run (approval first, device offline)', (t) async {
    final api = await pump(t, const Size(1280, 800), ThemeMode.light)
      ..runNowError = const RunNowException('needs_approval', 'Approve this automation to run on its own first.');
    await t.tap(find.byKey(const Key('automation-run-now')));
    await t.pump(const Duration(milliseconds: 200));
    expect(find.text('Approve it to run on its own first, then run it now.'), findsOneWidget);
    expect(api.approved, isEmpty, reason: 'Run now never approves anything');
    expect(
      const RunNowException('device_offline', '').words,
      'Its device is not connected. Try again when it is online.',
    );
  });

  testWidgets('phone: the history page runs it now', (t) async {
    final api = await pump(t, const Size(390, 844), ThemeMode.light);
    await t.tap(find.byKey(const Key('automation-brief')));
    for (var i = 0; i < 10; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    await t.scrollUntilVisible(find.byKey(const Key('history-run-now')), 300);
    await t.tap(find.byKey(const Key('history-run-now')));
    for (var i = 0; i < 4; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    expect(api.ranNow, ['brief']);
  });
}
