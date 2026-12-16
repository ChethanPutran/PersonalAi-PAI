import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/documents/uploads_api.dart';
import 'package:pai_mobile/models/device.dart';
import 'package:pai_mobile/notes/notes_api.dart';
import 'package:pai_mobile/plugins/permissions/permission_models.dart';
import 'package:pai_mobile/tasks/task.dart';
import 'package:pai_mobile/ui/search/pai_search.dart';
import 'package:pai_mobile/ui/search/quiet_search.dart';
import 'package:pai_mobile/ui/shell/pai_shell.dart';
import 'package:pai_mobile/ui/shell/pai_tab.dart';

import 'golden_harness.dart';

/// The quiet look's app-wide search (boards Search / PhoneSearch): Ctrl K or the sidebar field opens it over the
/// content area, Esc closes it, results are grouped Tasks / Notes / Files / Devices, arrows and Enter open one.

DeviceInfo _device(String id, String name, {bool connected = true}) => DeviceInfo(
  id: id,
  name: name,
  appVersion: '1.0.0',
  runtimeVersion: '3.11',
  platform: 'linux',
  osVersion: '1',
  architecture: 'x86_64',
  deviceType: 'desktop',
  status: connected ? 'online' : 'offline',
  connected: connected,
);

final _devices = [_device('desk-linux', 'Desk Linux'), _device('home-server', 'Home server', connected: false)];

List<Task> _tasks() => [
  Task(
    id: 't1',
    title: 'Delete 4 old backups',
    status: TaskStatus.running,
    capability: 'files.delete',
    deviceId: 'desk-linux',
    createdAt: testNow,
    confirmation: const ConfirmationRequest(capability: 'files.delete'),
  ),
  Task(
    id: 't2',
    title: 'Capture photo',
    status: TaskStatus.running,
    capability: 'camera.capture',
    deviceId: 'desk-linux',
    createdAt: testNow,
  ),
];

PaiSearch _search(List<PaiSearchResult> opened, {List<String> pages = const []}) => PaiSearch(
  tasks: _tasks,
  devices: () => _devices,
  notes: () async => const [
    NoteView(id: 'n1', title: 'Backup checklist', body: 'Before deleting anything'),
    NoteView(id: 'n2', title: 'Groceries', body: 'milk'),
  ],
  documents: () async => const [UploadedDoc(id: 'd1', filename: 'backups.csv', size: 2300, status: 'uploaded')],
  pages: pages,
  onOpen: opened.add,
);

Future<void> _pumpShell(WidgetTester t, PaiSearch search, {Size size = const Size(1280, 800), ThemeMode? mode}) =>
    pumpHud(
      t,
      PaiShell(
        index: PaiTab.home.index,
        onSelect: (_) {},
        onSignOut: () {},
        animateBackground: false,
        destinations: [for (final tab in PaiTab.values) tab.destination],
        search: search,
        body: const Center(child: Text('home body')),
      ),
      size: size,
      mode: mode ?? ThemeMode.light,
      look: AppLook.quiet,
    );

Future<void> _ctrlK(WidgetTester t) async {
  await t.sendKeyDownEvent(LogicalKeyboardKey.controlLeft);
  await t.sendKeyEvent(LogicalKeyboardKey.keyK);
  await t.sendKeyUpEvent(LogicalKeyboardKey.controlLeft);
  await t.pump();
}

void main() {
  setUpAll(loadPaiFonts);

  group('PaiSearch', () {
    test('finds by every word, groups in order, nothing for an empty query', () async {
      final s = _search([], pages: ['Home', 'Transfers']);
      await s.prepare();
      expect(s.query('  '), isEmpty);
      final r = s.query('backup');
      expect(r.map((x) => x.kind), [PaiSearchKind.task, PaiSearchKind.note, PaiSearchKind.file]);
      expect(r.first.subtitle, 'Waiting for approval · Desk Linux');
      expect(r[2].subtitle, 'Document · 2 KB');
      expect(s.query('old delete').single.id, 't1');
      expect(s.query('home').map((x) => x.kind), [PaiSearchKind.device, PaiSearchKind.page]);
      expect(s.query('home server').single.subtitle, 'Offline');
    });

    test('a source that fails adds nothing', () async {
      final s = PaiSearch(
        tasks: () => const [],
        devices: () => const [],
        notes: () async => throw Exception('403 notes_plugin_disabled'),
        onOpen: (_) {},
      );
      await s.prepare();
      expect(s.query('anything'), isEmpty);
    });
  });

  group('desktop', () {
    testWidgets('Ctrl K opens the search over the content, Esc closes it', (t) async {
      await _pumpShell(t, _search([]));
      expect(find.byKey(const Key('shell-search')), findsNothing);
      await _ctrlK(t);
      expect(find.byKey(const Key('shell-search')), findsOneWidget);
      expect(find.text('Esc to close'), findsOneWidget);
      await t.sendKeyEvent(LogicalKeyboardKey.escape);
      await t.pump();
      expect(find.byKey(const Key('shell-search')), findsNothing);
      expect(find.text('home body'), findsOneWidget);
    });

    testWidgets('the sidebar field opens it too', (t) async {
      await _pumpShell(t, _search([]));
      await t.tap(find.byKey(const Key('sidebar-search')));
      await t.pump();
      expect(find.byKey(const Key('shell-search')), findsOneWidget);
    });

    testWidgets('typing filters; arrows move the highlight and Enter opens it', (t) async {
      final opened = <PaiSearchResult>[];
      await _pumpShell(t, _search(opened));
      await _ctrlK(t);
      await t.pump();
      expect(find.textContaining('Type to look through'), findsOneWidget);
      await t.enterText(find.byKey(const Key('search-field')), 'backup');
      await t.pump();
      expect(find.text('Tasks'), findsOneWidget);
      expect(find.text('Notes'), findsWidgets);
      expect(find.text('Backup checklist'), findsOneWidget);
      expect(find.text('Groceries'), findsNothing);
      // The first press shows the highlight on the first result, the second moves it to the note.
      await t.sendKeyEvent(LogicalKeyboardKey.arrowDown);
      await t.sendKeyEvent(LogicalKeyboardKey.arrowDown);
      await t.pump();
      await t.testTextInput.receiveAction(TextInputAction.search);
      await t.pump();
      expect(opened.single.id, 'n1');
      expect(find.byKey(const Key('shell-search')), findsNothing, reason: 'opening a result closes the search');
    });

    testWidgets('a click opens the result; no match says so', (t) async {
      final opened = <PaiSearchResult>[];
      await _pumpShell(t, _search(opened));
      await _ctrlK(t);
      await t.enterText(find.byKey(const Key('search-field')), 'zebra');
      await t.pump();
      expect(find.byKey(const Key('search-no-results')), findsOneWidget);
      expect(find.text('Nothing matches "zebra".'), findsOneWidget);
      await t.enterText(find.byKey(const Key('search-field')), 'desk');
      await t.pump();
      await t.tap(find.byKey(const Key('search-result-device-desk-linux')));
      await t.pump();
      expect(opened.single.kind, PaiSearchKind.device);
    });

    testWidgets('without a search the sidebar field still narrows the list (HUD-era behaviour kept)', (t) async {
      await pumpHud(
        t,
        PaiShell(
          index: 0,
          onSelect: (_) {},
          onSignOut: () {},
          animateBackground: false,
          destinations: [for (final tab in PaiTab.values) tab.destination],
          body: const SizedBox(),
        ),
        size: const Size(1280, 800),
        look: AppLook.quiet,
      );
      await _ctrlK(t);
      expect(find.byKey(const Key('shell-search')), findsNothing);
    });
  });

  group('phone', () {
    testWidgets('Cancel closes the page', (t) async {
      final search = _search([]);
      await pumpHud(
        t,
        Builder(
          builder: (context) => Center(
            child: TextButton(onPressed: () => QuietSearchView.open(context, search), child: const Text('open')),
          ),
        ),
        size: const Size(390, 844),
        mode: ThemeMode.light,
        look: AppLook.quiet,
      );
      await t.tap(find.text('open'));
      await t.pumpAndSettle();
      expect(find.byKey(const Key('search-cancel')), findsOneWidget);
      await t.tap(find.byKey(const Key('search-cancel')));
      await t.pumpAndSettle();
      expect(find.byKey(const Key('search-view')), findsNothing);
    });
  });

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    testWidgets('golden desktop ${mode.name}', (t) async {
      await _pumpShell(t, _search([]), mode: mode);
      await _ctrlK(t);
      await t.enterText(find.byKey(const Key('search-field')), 'backup');
      await t.pump(const Duration(milliseconds: 300));
      await expectGolden(t, 'quiet_search_desktop_${mode.name}');
    });

    testWidgets('golden phone ${mode.name}', (t) async {
      await pumpHud(
        t,
        QuietSearchView(search: _search([]), onClose: () {}, initialQuery: 'backup', autofocus: false),
        size: const Size(390, 844),
        mode: mode,
        look: AppLook.quiet,
      );
      await t.pump(const Duration(milliseconds: 300));
      await expectGolden(t, 'quiet_search_phone_${mode.name}');
    });
  }
}
