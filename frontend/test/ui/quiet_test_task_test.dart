import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/plugins/models/device_plugin.dart';
import 'package:pai_mobile/plugins/models/plugin_capability.dart';
import 'package:pai_mobile/plugins/models/plugin_info.dart';
import 'package:pai_mobile/plugins/plugin_manager.dart';
import 'package:pai_mobile/plugins/plugin_registry.dart';
import 'package:pai_mobile/plugins/plugin_service.dart';
import 'package:pai_mobile/tasks/local_task.dart';
import 'package:pai_mobile/tasks/local_task_runner.dart';
import 'package:pai_mobile/ui/shell/pai_shell.dart';
import 'package:pai_mobile/ui/shell/pai_tab.dart';
import 'package:pai_mobile/ui/tasks/test_task_screen.dart';

import '../permissions/fakes.dart' show FakeDispatcher;
import 'golden_harness.dart';

/// The quiet Test task page against the TestTask / PhoneTestTask boards: the form in a pane (above the list on a
/// phone) and the test tasks with their state, run time and result; running and clearing go through LocalTaskRunner.
final _now = DateTime(2026, 11, 23, 14, 10);

PluginInfo _plugin(String id, String name) => PluginInfo(
  id: id,
  name: name,
  version: '1.0.0',
  type: PluginLanguage.native,
  runtimeKind: RuntimeKind.device,
  runtimeSpec: const PluginRuntimeSpec(kind: RuntimeKind.device, language: PluginLanguage.native, nativeModule: 'x'),
);

final _files = _plugin('files', 'Files');
final _notify = _plugin('notifications', 'Notifications');

PluginCapability _cap(String id) => PluginCapability(id: id, description: id, parameters: const {'type': 'object'});

class _Service implements PluginService {
  @override
  final registry = PluginRegistry()
    ..add(DevicePlugin(info: _files, capabilities: [_cap('files.list'), _cap('files.read')]))
    ..add(DevicePlugin(info: _notify, capabilities: [_cap('notification.send')]));
  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

class _Manager extends ChangeNotifier implements PluginManager {
  @override
  final PluginService service = _Service();
  @override
  List<PluginInfo> get plugins => [_files, _notify];
  @override
  bool isInstalled(String pluginId) => true;
  @override
  bool isEnabled(String pluginId) => true;
  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

class _Runner extends LocalTaskRunner {
  _Runner() : super(dispatcher: FakeDispatcher());
  final List<LocalTask> items = [
    LocalTask(
      id: 't1',
      capability: 'files.list',
      parameters: const {'path': '~/Documents'},
      createdAt: _now,
      status: LocalTaskStatus.completed,
      startedAt: _now.subtract(const Duration(milliseconds: 412)),
      endedAt: _now,
      result: {
        'entries': ['report.pdf', 'photo_1214.jpg', 'notes.md'],
        'count': 3,
      },
    ),
    LocalTask(
      id: 't2',
      capability: 'notification.send',
      parameters: const {'title': 'Hello'},
      createdAt: _now,
      status: LocalTaskStatus.running,
      startedAt: _now.subtract(const Duration(milliseconds: 3200)),
    ),
    LocalTask(
      id: 't3',
      capability: 'system.disk',
      parameters: const {},
      createdAt: _now,
      status: LocalTaskStatus.failed,
      startedAt: _now.subtract(const Duration(seconds: 60)),
      endedAt: _now,
      error: 'Device did not respond in 60s',
    ),
  ];
  final List<(String, Map<String, dynamic>)> enqueued = [];
  int cleared = 0;

  @override
  List<LocalTask> get tasks => List.unmodifiable(items);

  @override
  LocalTask enqueue({required String capability, Map<String, dynamic> parameters = const {}}) {
    enqueued.add((capability, parameters));
    return items.first;
  }

  @override
  void clearFinished() {
    cleared++;
    items.removeWhere((t) => t.isFinished);
    notifyListeners();
  }
}

/// The running task's progress bar never settles: pump a few frames instead.
Future<void> settle(WidgetTester t) async {
  for (var i = 0; i < 8; i++) {
    await t.pump(const Duration(milliseconds: 100));
  }
}

void main() {
  setUpAll(loadPaiFonts);

  Future<_Runner> pump(WidgetTester t, Size size, ThemeMode mode) async {
    final runner = _Runner();
    await pumpHud(
      t,
      PaiShell(
        index: PaiTab.test.index,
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
              child: TestTaskScreen(pluginManager: _Manager(), runner: runner),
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
    return runner;
  }

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    for (final (name, size) in [('desktop', const Size(1280, 800)), ('phone', const Size(390, 844))]) {
      testWidgets('test task, $name, ${mode.name}', (t) async {
        await pump(t, size, mode);
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_test_task_${name}_${mode.name}');
      });
    }
  }

  testWidgets('tasks show their state, run time and the newest result', (t) async {
    await pump(t, const Size(1280, 800), ThemeMode.light);
    expect(find.text('Completed · 412ms'), findsOneWidget);
    expect(find.text('Running · 3.2s'), findsOneWidget);
    expect(find.text('Failed · 60.0s'), findsOneWidget);
    expect(find.textContaining('photo_1214.jpg'), findsOneWidget);
    await t.tap(find.byKey(const Key('test-task-open-t3')));
    await t.pump();
    expect(find.text('Device did not respond in 60s'), findsOneWidget);
  });

  testWidgets('Create & Run Task enqueues the capability with the parsed parameters', (t) async {
    final runner = await pump(t, const Size(1280, 800), ThemeMode.light);
    await t.tap(find.byKey(const ValueKey('test-task-capability-null')));
    await settle(t);
    await t.tap(find.text('files.list · Files').last);
    await settle(t);
    await t.enterText(find.byKey(const Key('test-task-params')), '{"path": "~/Downloads"}');
    await t.tap(find.byKey(const Key('test-task-run')));
    await t.pump();
    expect(runner.enqueued, hasLength(1));
    expect(runner.enqueued.single.$1, 'files.list');
    expect(runner.enqueued.single.$2, {'path': '~/Downloads'});
  });

  testWidgets('bad JSON is refused before anything runs', (t) async {
    final runner = await pump(t, const Size(1280, 800), ThemeMode.light);
    await t.tap(find.byKey(const ValueKey('test-task-capability-null')));
    await settle(t);
    await t.tap(find.text('files.list · Files').last);
    await settle(t);
    await t.enterText(find.byKey(const Key('test-task-params')), '{nope');
    await t.tap(find.byKey(const Key('test-task-run')));
    await t.pump();
    expect(runner.enqueued, isEmpty);
    expect(find.textContaining('Invalid JSON'), findsOneWidget);
  });

  testWidgets('phone: Clear finished keeps only the running task', (t) async {
    final runner = await pump(t, const Size(390, 844), ThemeMode.light);
    await t.ensureVisible(find.byKey(const Key('test-task-clear')));
    await t.pump();
    await t.tap(find.byKey(const Key('test-task-clear')));
    await t.pump();
    expect(runner.cleared, 1);
    expect(find.byKey(const Key('test-task-t1')), findsNothing);
    expect(find.byKey(const Key('test-task-t2')), findsOneWidget);
  });
}
