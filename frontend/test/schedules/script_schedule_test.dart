// A script on a schedule (PAI-ORCH-045, 5.7): what the server sends, what the user reads before approving, the two
// versions line by line, its history by run, and the editor that changes only when it runs.
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/models/device.dart';
import 'package:pai_mobile/models/schedule.dart';
import 'package:pai_mobile/models/schedule_capability.dart';
import 'package:pai_mobile/models/scheduled_script.dart';
import 'package:pai_mobile/models/user.dart';
import 'package:pai_mobile/profile/profile_service.dart';
import 'package:pai_mobile/schedules/schedule_runs.dart';
import 'package:pai_mobile/schedules/script_versions.dart';
import 'package:pai_mobile/tasks/task.dart';
import 'package:pai_mobile/ui/schedules/schedule_editor_sheet.dart';
import 'package:pai_mobile/ui/schedules/schedule_history_screen.dart';
import 'package:pai_mobile/ui/schedules/scheduled_script_view.dart';
import 'package:pai_mobile/ui/schedules/schedules_screen.dart';
import 'package:pai_mobile/ui/tasks/task_detail_screen.dart';

import '../ui/fakes.dart';
import '../ui/golden_harness.dart';
import 'fakes.dart';

const _text = '''
def check():
    errors = server.grep_count("ERROR", "/data/pai/logs/app.log")
    if errors > 0:
        phone.notify("Server", f"{errors} errors")
''';

/// As the server sends it.
Map<String, dynamic> _json({
  String id = 'check',
  String title = 'Check',
  String text = _text,
  String created = '2026-11-20T08:00:00Z',
  bool approved = false,
  Object? parameters,
  String? said,
}) => {
  'id': id,
  'user_id': 'u1',
  'title': title,
  'kind': 'cron',
  'cron': '0 7 * * 1-5',
  'timezone': 'UTC',
  'capability': 'script.run',
  'target_device_id': 'srv',
  'parameters':
      parameters ??
      {
        'steps': [
          {
            'title': 'Counting ERROR in /data/pai/logs/app.log',
            'device': 'srv',
            'open': <String, String>{},
            'uses': <int>[],
          },
          {
            'title': 'Summarizing',
            'device': 'self',
            'open': {'text': 'found'},
            'uses': [1],
          },
          {
            'title': 'Only if errors > 0: Notifying: Server',
            'device': 'pixel-8',
            'open': {'message': "f'{errors} errors'"},
            'uses': [1, 2],
          },
          {'title': 'Notifying: Done', 'device': null, 'open': <String, String>{}, 'uses': <int>[]},
        ],
        'script': text,
      },
  'catch_up': 'once',
  'enabled': true,
  'created_at': created,
  'updated_at': created,
  'next_fire_at': '2026-11-24T07:00:00Z',
  'requires_consent': true,
  'consent': {'active': approved, 'expires_at': approved ? '2027-01-30T07:00:00Z' : null},
  'last_run_at': said == null ? null : '2026-11-23T07:00:00Z',
  'last_run_status': said == null ? null : 'ok',
  'last_run_said': said,
  'risk': 'medium',
};

Schedule _schedule({String? said, bool approved = false}) => Schedule.fromJson(_json(said: said, approved: approved));

Task _step(String id, String title, int minute, TaskStatus status, String run) => Task(
  id: id,
  title: title,
  status: status,
  createdAt: DateTime(2026, 11, 23, 7, minute),
  startedAt: DateTime(2026, 11, 23, 7, minute),
  completedAt: DateTime(2026, 11, 23, 7, minute, 2),
  error: status == TaskStatus.failed ? 'the file is gone' : null,
  metadata: {'schedule_run': run},
);

class _Api extends FakeSchedulesApi {
  _Api({super.items});
  int askedForActions = 0;

  @override
  Future<List<SchedulableCapability>> getSchedulableCapabilities() {
    askedForActions++;
    return super.getSchedulableCapabilities();
  }

  @override
  Future<List<Task>> getHistory(String scheduleId) async => [
    _step('b2', 'Notifying: Server', 11, TaskStatus.completed, 'second'),
    _step('b1', 'Counting ERROR', 10, TaskStatus.failed, 'second'),
    _step('a2', 'Notifying: Server', 1, TaskStatus.completed, 'first'),
    _step('a1', 'Counting ERROR', 0, TaskStatus.completed, 'first'),
  ];
}

class _Profiles extends ProfileService {
  _Profiles() : super(api: fakeApi());
  @override
  Future<UserProfile> getProfile() async =>
      UserProfile(id: 'u1', email: 'you@example.com', isAdmin: false, createdAt: DateTime(2026, 3, 4));
  @override
  Future<List<DeviceInfo>> getDevices({required String userId, String? currentDeviceId}) async => [
    device('pixel-8', 'Pixel 8', 'android'),
    device('srv', 'Home server', 'linux'),
  ];
}

const _names = {'pixel-8': 'Pixel 8', 'srv': 'Home server'};
String _name(String id) => _names[id] ?? id;

Future<void> settle(WidgetTester t) async {
  for (var i = 0; i < 8; i++) {
    await t.pump(const Duration(milliseconds: 100));
  }
}

void main() {
  setUpAll(loadPaiFonts);

  group('what the server sends', () {
    test('steps, devices, the script and what it printed', () {
      final s = _schedule(said: 'two errors');
      final script = s.script!;
      expect(s.actionLabel, 'Script');
      expect(s.lastRunSaid, 'two errors');
      expect(script.text, _text);
      expect(script.steps.map((x) => x.device), ['srv', 'self', 'pixel-8', null]);
      expect(script.steps[2].open, {'message': "f'{errors} errors'"});
      expect(script.steps[2].uses, [1, 2]);
      expect(script.devices, ['srv', 'pixel-8']);
      expect(scriptDevicesLabel(script, _name), 'Home server, Pixel 8');
      expect(scriptDevicesLabel(const ScheduledScript(steps: [], text: ''), _name), 'PAI');
    });

    test('a script the server cannot read, and odd shapes', () {
      for (final parameters in [
        <String, dynamic>{},
        {'steps': 'x', 'script': null},
        {
          'steps': [1, 'Listing', <String, dynamic>{}],
        },
      ]) {
        final script = Schedule.fromJson(_json(parameters: parameters)).script!;
        expect(script.steps, isEmpty);
        expect(script.text, '');
      }
    });

    test('nothing else is a script', () => expect(makeSchedule().script, isNull));
  });

  group('two versions', () {
    test('line by line', () {
      expect(compareLines('a\nb\nc\n', 'a\nx\nc\nd'), [
        (LineChange.same, 'a'),
        (LineChange.removed, 'b'),
        (LineChange.added, 'x'),
        (LineChange.same, 'c'),
        (LineChange.added, 'd'),
      ]);
      expect(compareLines('a\n', 'a')!.single, (LineChange.same, 'a'));
      expect(compareLines('a\n' * (kMaxComparedLines + 1), 'a'), isNull);
    });

    test('the earlier one: the same title, or half of the lines; only older scripts', () {
      final now = _schedule();
      Schedule other(
        String id, {
        String title = 'Other',
        String text = 'x\ny',
        String created = '2026-11-01T08:00:00Z',
      }) => Schedule.fromJson(_json(id: id, title: title, text: text, created: created));
      final sameTitle = other('title', title: ' check');
      final alike = other('alike', text: _text.replaceFirst('> 0', '> 5'));
      final later = other('later', title: 'Check', text: _text, created: '2026-11-22T08:00:00Z');
      expect(earlierVersion(now, [now, later, other('no'), makeSchedule()]), isNull);
      expect(earlierVersion(now, [now, sameTitle])!.id, 'title');
      expect(earlierVersion(now, [sameTitle, alike])!.id, 'alike');
      expect(earlierVersion(makeSchedule(), [alike]), isNull);
    });
  });

  test('a run of several steps is one run: it failed when a step failed', () async {
    final runs = await _Api().getRuns('check');
    expect(runs.map((r) => r.task.status), [TaskStatus.failed, TaskStatus.completed]);
    expect(runs.first.task.id, 'b1');
    expect(runs.first.steps.map((t) => t.id), ['b1', 'b2']);
    expect(runs.first.task.completedAt, DateTime(2026, 11, 23, 7, 11, 2));
    Task alone(String id) => Task(id: id, title: id, status: TaskStatus.completed, createdAt: DateTime(2026, 11, 23));
    expect(ScheduleRun.of([alone('a'), alone('b')]), hasLength(2), reason: 'an older server does not mark runs');
  });

  test('where the limit cut the list, the oldest run is left out: it may miss the step that failed', () async {
    final full = await _Many(200).getRuns('check');
    expect(full, hasLength(49));
    expect(full.last.steps, hasLength(4));
    expect(await _Many(199).getRuns('check'), hasLength(50));
  });

  for (final look in AppLook.values.where((l) => l != AppLook.unknown)) {
    final hud = look == AppLook.hud;
    for (final mode in [ThemeMode.light, ThemeMode.dark]) {
      for (final (kind, size) in [('desktop', const Size(1280, 1400)), ('phone', const Size(390, 1600))]) {
        final how = '${look.name}, ${mode.name}, $kind';
        final phone = kind == 'phone';

        Future<_Api> list(WidgetTester t, List<Schedule> items) async {
          final api = _Api(items: items);
          await pumpHud(
            t,
            SchedulesScreen(service: api, taskService: FakeTaskService(const []), profileService: _Profiles()),
            size: size,
            mode: mode,
            look: look,
            now: kNow,
          );
          await settle(t);
          return api;
        }

        testWidgets('the approval says what it does, where, and shows the script ($how)', (t) async {
          final api = await list(t, [_schedule()]);
          if (hud) {
            await t.tap(find.text('APPROVE…'));
          } else if (phone) {
            await t.tap(find.byKey(const Key('automation-check')));
            await settle(t);
            await t.tap(find.byKey(const Key('history-approve')));
          } else {
            await t.tap(find.byKey(const Key('automation-approve')));
          }
          await settle(t);
          final dialog = find.byType(AlertDialog);
          Finder inside(Finder f) => find.descendant(of: dialog, matching: f);
          expect(inside(find.text('Script “Check”')), findsOneWidget);
          expect(inside(find.text('Home server, Pixel 8')), findsOneWidget);
          expect(inside(find.text('Counting ERROR in /data/pai/logs/app.log')), findsOneWidget);
          expect(inside(find.text('on Home server')), findsOneWidget);
          expect(inside(find.text('PAI itself · uses the result of step 1')), findsOneWidget);
          expect(inside(find.text('on Pixel 8 · uses the result of steps 1 and 2')), findsOneWidget);
          expect(inside(find.text("message: f'{errors} errors'")), findsOneWidget);
          expect(inside(find.text('wherever you are then')), findsOneWidget);
          expect(inside(find.text(_text.trimRight())), findsOneWidget, reason: 'the approval is for this text');
          expect(inside(find.byKey(const Key('script-changes'))), findsNothing);
          expect(t.takeException(), isNull);
          await t.tap(inside(find.text('Approve')));
          await settle(t);
          expect(api.approved, [('check', 30)]);
        });

        testWidgets('the history counts runs, opens the steps of one, and shows what it printed ($how)', (t) async {
          final s = _schedule(said: 'two errors', approved: true);
          await pumpHud(
            t,
            ScheduleHistoryScreen(
              schedule: s,
              scheduleService: _Api(items: [s]),
              taskService: FakeTaskService(const []),
              deviceLabel: 'Home server, Pixel 8',
              deviceName: _name,
            ),
            size: size,
            mode: mode,
            look: look,
            now: kNow,
          );
          await settle(t);
          expect(find.byKey(const Key('script-step-4')), findsOneWidget);
          expect(find.text('two errors'), findsOneWidget);
          expect(find.textContaining('steps: '), findsNothing, reason: 'never the raw parameters');
          expect(find.byKey(const Key('script-text')), findsNothing);
          await t.tap(find.byKey(const Key('script-toggle')));
          await settle(t);
          expect(find.text(_text.trimRight()), findsOneWidget);

          expect(find.byKey(const Key('run-steps-b1')), findsNothing);
          final run = hud ? find.text('2026-11-23 07:10') : find.byKey(const Key('history-run-b1'));
          await t.ensureVisible(run);
          await t.tap(run);
          await settle(t);
          expect(find.byKey(const Key('run-step-b1')), findsOneWidget);
          expect(find.byKey(const Key('history-run-b2')), findsNothing, reason: 'a step is no run');
          expect(t.takeException(), isNull);
          await t.ensureVisible(find.byKey(const Key('run-step-b2')));
          await t.tap(find.byKey(const Key('run-step-b2')));
          await settle(t);
          expect(t.widget<TaskDetailScreen>(find.byType(TaskDetailScreen)).initialTask.id, 'b2');
        });

        testWidgets('the editor changes when it runs and its title, and sends nothing else ($how)', (t) async {
          final api = _Api(items: [_schedule(approved: true)])..onUpdate = (id, payload) => _schedule(approved: true);
          await pumpHud(
            t,
            Scaffold(
              body: Builder(
                builder: (context) => TextButton(
                  onPressed: () => openScheduleEditor(
                    context,
                    service: api,
                    profileService: _Profiles(),
                    existing: api.items.single,
                  ),
                  child: const Text('open'),
                ),
              ),
            ),
            size: size,
            mode: mode,
            look: look,
            now: kNow,
          );
          await t.tap(find.text('open'));
          await settle(t);
          expect(find.text('Edit script'), findsOneWidget);
          expect(find.byKey(const Key('script-step-1')), findsOneWidget);
          expect(find.text(kScriptChangeHint), findsOneWidget);
          expect(find.text('This action is no longer available.'), findsNothing);
          expect(find.byKey(const Key('editor-kind')), findsNothing);
          expect(find.textContaining('Runs the script on Home server, Pixel 8'), findsOneWidget);
          await t.enterText(find.byType(TextField).first, 'Morning check');
          final save = hud ? find.text('SAVE CHANGES') : find.byKey(const Key('editor-save'));
          await t.ensureVisible(save);
          await t.tap(save);
          await settle(t);
          final sent = api.updated.single;
          expect(sent['title'], 'Morning check');
          expect(sent['cron'], isNotNull);
          expect([sent['capability'], sent['parameters'], sent['targetDeviceId']], [null, null, null]);
          expect(api.askedForActions, 0, reason: 'there is no action to choose');
          expect(t.takeException(), isNull);
        });
      }
    }

    testWidgets('an approval of a new version shows what changed, and that the old one still runs (${look.name})', (
      t,
    ) async {
      final old = Schedule.fromJson(
        _json(id: 'old', text: _text.replaceFirst('> 0', '> 5'), created: '2026-11-01T08:00:00Z', approved: true),
      );
      final api = _Api(items: [_schedule(), old]);
      await pumpHud(
        t,
        SchedulesScreen(service: api, taskService: FakeTaskService(const [])),
        size: const Size(1280, 1400),
        look: look,
        now: kNow,
      );
      await settle(t);
      await t.tap(hud ? find.text('APPROVE…') : find.byKey(const Key('automation-approve')));
      await settle(t);
      expect(find.text('Changed since “Check” of Nov 1, 2026'), findsOneWidget);
      expect(find.text('-     if errors > 5:'), findsOneWidget);
      expect(find.text('+     if errors > 0:'), findsOneWidget);
      expect(find.byKey(const Key('earlier-still-on')), findsOneWidget);
      expect(find.byKey(const Key('script-text')), findsNothing, reason: 'the changes stand for it');
      final show = find.descendant(of: find.byType(AlertDialog), matching: find.byKey(const Key('script-toggle')));
      await t.ensureVisible(show);
      await t.tap(show);
      await settle(t);
      expect(find.byKey(const Key('script-text')), findsOneWidget);
    });
  }

  testWidgets('the editor says what changed too, and works without the list', (t) async {
    final old = Schedule.fromJson(_json(id: 'old', text: 'def check():\n    pass', created: '2026-11-01T08:00:00Z'));
    for (final (api, changes) in [
      (_Api(items: [_schedule(), old]), findsOneWidget),
      (_NoList(), findsNothing),
    ]) {
      await pumpHud(
        t,
        Scaffold(
          body: ScheduleEditorSheet(key: UniqueKey(), service: api, existing: _schedule()),
        ),
        size: const Size(1000, 1600),
        now: kNow,
      );
      await settle(t);
      await t.tap(find.text('APPROVE…'));
      await settle(t);
      expect(find.byKey(const Key('script-changes')), changes);
      await t.tap(find.text('Cancel'));
      await settle(t);
      expect(api.approved, isEmpty);
    }
  });

  testWidgets('a script that cannot be read says so', (t) async {
    final s = Schedule.fromJson(_json(parameters: <String, dynamic>{}));
    await pumpHud(
      t,
      Scaffold(
        body: ScheduledScriptView(script: s.script!, deviceName: _name, said: '  '),
      ),
    );
    expect(find.text(kScriptUnreadable), findsOneWidget);
    expect(find.byKey(const Key('script-toggle')), findsNothing);
    expect(find.byKey(const Key('last-run-said')), findsNothing);
  });
}

/// [tasks] steps, four to a run, newest first.
class _Many extends FakeSchedulesApi {
  _Many(this.tasks);
  final int tasks;

  @override
  Future<List<Task>> getHistory(String scheduleId) async => [
    for (var i = 0; i < tasks; i++)
      Task(
        id: 't$i',
        title: 'Step',
        status: TaskStatus.completed,
        createdAt: DateTime(2026, 11, 23).subtract(Duration(minutes: i)),
        metadata: {'schedule_run': 'run-${i ~/ 4}'},
      ),
  ];
}

class _NoList extends _Api {
  @override
  Future<List<Schedule>> list() async => throw Exception('offline');
}
