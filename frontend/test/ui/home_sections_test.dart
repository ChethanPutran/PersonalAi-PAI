import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/device/repositories/device_repository.dart';
import 'package:pai_mobile/home/home_overview.dart';
import 'package:pai_mobile/models/chat.dart';
import 'package:pai_mobile/models/device.dart';
import 'package:pai_mobile/tasks/task.dart';
import 'package:pai_mobile/ui/home/home_screen.dart';
import 'package:pai_mobile/ui/home/home_sections.dart';
import 'package:pai_mobile/ui/widgets/hud/hud.dart';

import '../tasks/helpers.dart';
import 'fakes.dart';
import 'golden_harness.dart';

class _Devices extends DeviceRepository {
  _Devices(this._list) : super(profileService: FakeProfileService());
  final List<DeviceInfo> _list;
  @override
  List<DeviceInfo> get devices => _list;
}

void main() {
  setUpAll(loadPaiFonts);

  Future<HomeOverview> open(
    WidgetTester t, {
    List<Task> tasks = const [],
    List<ChatSessionSummary> sessions = const [],
    bool tasksFail = false,
    List<DeviceInfo> devices = const [],
    ValueChanged<String>? onSession,
    List<String>? opened,
  }) async {
    final overview = HomeOverview(
      loadTasks: () async => tasksFail ? throw StateError('x') : tasks,
      loadSessions: () async => sessions,
      loadSchedules: () async => sampleSchedules(),
      deviceRepository: _Devices(devices),
    );
    addTearDown(overview.dispose);
    await overview.refresh();
    await pumpHud(
      t,
      HomeScreen(
        onSubmit: (_) {},
        overview: overview,
        onOpenSession: onSession,
        onOpenTasks: () => opened?.add('tasks'),
        onOpenDevices: () => opened?.add('devices'),
        onOpenSchedules: () => opened?.add('schedules'),
      ),
    );
    return overview;
  }

  Future<void> scrollTo(WidgetTester t, Finder f) =>
      t.scrollUntilVisible(f, 200, scrollable: find.byType(Scrollable).first);

  testWidgets('running tasks are listed with their real device and status', (t) async {
    await open(
      t,
      tasks: [mk('a', title: 'Capture photo')],
      devices: [device('pixel-8', 'Pixel 8', 'android')],
    );
    await scrollTo(t, find.text('Capture photo'));
    expect(find.text('Capture photo'), findsOneWidget);
    expect(find.text('on Pixel 8'), findsOneWidget);
    expect(find.text('RUNNING'), findsOneWidget);
  });

  testWidgets('empty sections say so, and finished tasks are not shown as running', (t) async {
    await open(
      t,
      tasks: [mk('done', status: TaskStatus.completed, title: 'Old job')],
    );
    await scrollTo(t, find.text('Nothing is running.'));
    expect(find.text('Nothing is running.'), findsOneWidget);
    expect(find.text('Old job'), findsNothing);
    expect(find.text('No conversations yet.'), findsOneWidget);
  });

  testWidgets('a section whose source failed says so instead of looking empty', (t) async {
    await open(t, tasksFail: true);
    await scrollTo(t, find.text('Could not load this right now.'));
    expect(find.text('Could not load this right now.'), findsOneWidget);
    expect(find.text('Nothing is running.'), findsNothing);
  });

  testWidgets('devices show online and offline from the repository, not hardcoded', (t) async {
    await open(t, devices: [device('a', 'Laptop', 'linux'), device('b', 'Phone', 'android', connected: false)]);
    await scrollTo(t, find.text('LAPTOP · ONLINE')); // pills draw their label in capitals
    expect(find.text('LAPTOP · ONLINE'), findsOneWidget);
    expect(find.text('PHONE · OFFLINE'), findsOneWidget);
    // The chip's own spoken label carries the state, so it is not conveyed by colour alone.
    Finder spoken(String label) => find.byWidgetPredicate((w) => w is Semantics && w.properties.label == label);
    expect(spoken('Status: Laptop · Online'), findsOneWidget);
    expect(spoken('Status: Phone · Offline'), findsOneWidget);
  });

  testWidgets('tapping a conversation opens that conversation; Open buttons go to their tab', (t) async {
    final opened = <String>[];
    final sessions = <String>[];
    await open(
      t,
      sessions: [ChatSessionSummary(id: 's9', title: 'Trip plan', messageCount: 4, lastMessageAt: t0)],
      onSession: sessions.add,
      opened: opened,
    );
    await scrollTo(t, find.text('Trip plan'));
    await t.tap(find.text('Trip plan'));
    expect(sessions, ['s9']);
    final openButton = find.widgetWithText(TextButton, 'Open').first;
    await t.ensureVisible(openButton);
    await t.tap(openButton);
    expect(opened, ['tasks']);
  });

  testWidgets('upcoming schedules show the soonest enabled one', (t) async {
    await open(t);
    await scrollTo(t, find.text('Drink water'));
    expect(find.text('Drink water'), findsOneWidget);
    expect(find.text('Weekly backup'), findsNothing); // disabled
  });

  testWidgets('the page fits a small phone and a wide window', (t) async {
    await open(t, tasks: [mk('a')], devices: [device('pixel-8', 'Pixel 8', 'android')]);
    expect(t.takeException(), isNull);
    final overview = HomeOverview(
      loadTasks: () async => [mk('a')],
      loadSessions: () async => const [],
      loadSchedules: () async => const [],
    );
    addTearDown(overview.dispose);
    await pumpHud(
      t,
      HomeScreen(onSubmit: (_) {}, overview: overview),
      size: const Size(320, 640),
    );
    expect(t.takeException(), isNull);
    await pumpHud(
      t,
      HomeScreen(onSubmit: (_) {}, overview: overview),
      size: const Size(1600, 1000),
    );
    expect(t.takeException(), isNull);
  });

  test('every still-going task status has a pill', () {
    for (final status in TaskStatus.values.where((s) => s.isActive)) {
      expect(() => homeTaskStatus(status), returnsNormally);
    }
    expect(homeTaskStatus(TaskStatus.running), HudStatus.running);
  });
}
