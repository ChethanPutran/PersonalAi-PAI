import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/core/pai_links.dart';
import 'package:pai_mobile/documents/uploads_api.dart';
import 'package:pai_mobile/home/home_overview.dart';
import 'package:pai_mobile/models/device.dart';
import 'package:pai_mobile/notes/notes_api.dart';
import 'package:pai_mobile/plugins/permissions/permission_models.dart';
import 'package:pai_mobile/tasks/task.dart';
import 'package:pai_mobile/ui/devices/devices_quiet.dart';
import 'package:pai_mobile/ui/documents/documents_screen.dart';
import 'package:pai_mobile/ui/notes/notes_screen.dart';
import 'package:pai_mobile/ui/search/pai_search.dart';
import 'package:pai_mobile/ui/tasks/task_detail_screen.dart';
import 'package:pai_mobile/ui/tasks/tasks_screen.dart';
import 'package:pai_mobile/ui/widgets/pai/pai.dart' show PaiRow;

import 'fakes.dart';
import 'golden_harness.dart';

/// "Open this item" (PaiLinks, PAI-FE-011 phase 7c): a search result or a notification opens the exact task, approval,
/// note, file or device in the screen that shows it, as soon as that screen has it. A link never approves anything.

class _Docs implements DocumentUploadsApi {
  @override
  Future<List<UploadedDoc>> list() async => const [
    UploadedDoc(id: 'd1', filename: 'Q3 notes.pdf', size: 2048, status: 'indexed', chunks: 4),
    UploadedDoc(id: 'd2', filename: 'Lease.pdf', size: 4096, status: 'uploaded'),
  ];

  @override
  dynamic noSuchMethod(Invocation i) => throw UnimplementedError(i.memberName.toString());
}

class _Notes implements NotesApi {
  @override
  Future<List<NoteView>> list({String query = '', String tag = ''}) async => [
    for (final (id, title) in [('n1', 'Lisbon trip'), ('n2', 'Gift ideas')])
      if (query.isEmpty || title.toLowerCase().contains(query.toLowerCase()))
        NoteView.tryParse({
          'id': id,
          'title': title,
          'body': 'text',
          'tags': <String>[],
          'updated_at': '2026-12-16T10:00:00',
        })!,
  ];

  @override
  dynamic noSuchMethod(Invocation i) => throw UnimplementedError(i.memberName.toString());
}

DeviceInfo _device(String id, String name) => DeviceInfo(
  id: id,
  name: name,
  appVersion: '1.0.0',
  runtimeVersion: '3.11',
  platform: 'linux',
  osVersion: '1',
  architecture: 'x86_64',
  deviceType: 'desktop',
  status: 'online',
  connected: true,
);

Future<void> _settle(WidgetTester t) async {
  for (var i = 0; i < 6; i++) {
    await t.pump(const Duration(milliseconds: 100));
  }
}

void main() {
  setUpAll(loadPaiFonts);
  const desktop = Size(1280, 800);

  testWidgets('a task link opens its page; an approval link opens the approval dialog', (t) async {
    final links = PaiLinks();
    final tasks = [
      ...sampleTasks(),
      Task(
        id: 'ask',
        title: 'Delete 4 old backups',
        status: TaskStatus.paused,
        capability: 'files.delete',
        createdAt: pinnedNow,
        confirmation: const ConfirmationRequest(capability: 'files.delete'),
      ),
    ];
    await pumpHud(
      t,
      Material(
        child: TasksScreen(service: FakeTaskService(tasks), links: links),
      ),
      size: desktop,
      look: AppLook.quiet,
    );
    await _settle(t);
    links.open(const PaiLink(PaiLinkKind.task, 't3'));
    await _settle(t);
    expect(find.byType(TaskDetailScreen), findsOneWidget);
    expect(links.pending, isNull, reason: 'taken');
    t.state<NavigatorState>(find.byType(Navigator).first).pop();
    await _settle(t);
    links.open(const PaiLink(PaiLinkKind.approval, 'ask'));
    await _settle(t);
    expect(find.byKey(const Key('confirm-deny')), findsOneWidget, reason: 'the approval dialog, nothing approved');
  });

  testWidgets('a link that arrives before the list loads is opened once it has', (t) async {
    final links = PaiLinks()..open(const PaiLink(PaiLinkKind.task, 't1'));
    await pumpHud(
      t,
      Material(
        child: TasksScreen(service: FakeTaskService(sampleTasks()), links: links),
      ),
      size: desktop,
      look: AppLook.quiet,
    );
    await _settle(t);
    expect(find.byType(TaskDetailScreen), findsOneWidget);
  });

  testWidgets('a file link selects the file beside the table', (t) async {
    final links = PaiLinks();
    await pumpHud(
      t,
      DocumentsScreen(api: _Docs(), links: links, pollEvery: const Duration(hours: 1)),
      size: desktop,
      look: AppLook.quiet,
    );
    await _settle(t);
    expect(find.byKey(const ValueKey('doc-pane-d1')), findsOneWidget);
    links.open(const PaiLink(PaiLinkKind.document, 'd2'));
    await _settle(t);
    expect(find.byKey(const ValueKey('doc-pane-d2')), findsOneWidget);
  });

  testWidgets('a note link opens the note, clearing a search that hides it', (t) async {
    final links = PaiLinks();
    await pumpHud(
      t,
      NotesScreen(api: _Notes(), links: links),
      size: desktop,
      look: AppLook.quiet,
    );
    await _settle(t);
    await t.enterText(find.byKey(const Key('notes-search')), 'lisbon');
    await _settle(t);
    links.open(const PaiLink(PaiLinkKind.note, 'n2'));
    await _settle(t);
    expect(find.byKey(const ValueKey('note-editor-n2')), findsOneWidget);
    expect(links.pending, isNull);
  });

  testWidgets('a device link selects the device', (t) async {
    final links = PaiLinks();
    final overview = HomeOverview(
      loadTasks: () async => const [],
      loadSessions: () async => const [],
      loadSchedules: () async => const [],
    );
    addTearDown(overview.dispose);
    await pumpHud(
      t,
      Material(
        child: QuietDevices(
          devices: [_device('d1', 'Desk Linux'), _device('d2', 'Home server')],
          overview: overview,
          links: links,
        ),
      ),
      size: desktop,
      look: AppLook.quiet,
    );
    await _settle(t);
    bool selected(String id) => t.widget<PaiRow>(find.byKey(Key('device-$id'))).selected;
    expect(selected('d1'), isTrue);
    links.open(const PaiLink(PaiLinkKind.device, 'd2'));
    await _settle(t);
    expect(selected('d2'), isTrue);
    expect(selected('d1'), isFalse);
  });

  test('a link of another kind or for an item not there yet stays pending', () {
    final links = PaiLinks()..open(const PaiLink(PaiLinkKind.note, 'n1'));
    expect(links.take(const {PaiLinkKind.task}), isNull);
    expect(links.take(const {PaiLinkKind.note}, canOpen: (_) => false), isNull);
    expect(links.take(const {PaiLinkKind.note}), const PaiLink(PaiLinkKind.note, 'n1'));
    expect(links.pending, isNull);
  });

  test('search ends with one row that asks PAI to look on the devices', () {
    final search = PaiSearch(tasks: () => const [], devices: () => const [], onOpen: (_) {}, searchDevices: true);
    final results = search.query('  quarterly   report ');
    expect(results.single.kind, PaiSearchKind.deviceFiles);
    expect(results.single.id, 'quarterly report');
    expect(results.single.subtitle, 'Ask PAI to look for "quarterly report"');
    expect(search.query(''), isEmpty);
    expect(
      PaiSearch(tasks: () => const [], devices: () => const [], onOpen: (_) {}).query('x'),
      isEmpty,
      reason: 'off unless the app asks for it',
    );
  });
}
