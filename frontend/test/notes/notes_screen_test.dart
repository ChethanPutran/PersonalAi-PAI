import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/notes/notes_api.dart';
import 'package:pai_mobile/plugins/builtin_plugins.dart';
import 'package:pai_mobile/ui/notes/notes_screen.dart';

Map<String, dynamic> raw(
  String id,
  String title,
  String body, [
  List<String> tags = const [],
]) => {
  'id': id,
  'title': title,
  'body': body,
  'tags': tags,
  'updated_at': '2026-12-01T10:00:00+00:00',
};

class FakeNotesApi implements NotesApi {
  FakeNotesApi(this.rows);
  List<Map<String, dynamic>> rows;
  bool fail = false;
  Object? failWith;
  final calls = <(String, String)>[];
  @override
  Future<List<NoteView>> list({String query = '', String tag = ''}) async {
    calls.add((query, tag));
    if (failWith != null) throw failWith!;
    if (fail) throw ApiException(500, null);
    return [
      for (final r in rows)
        if ((tag.isEmpty || (r['tags'] as List).contains(tag)) &&
            (query.isEmpty ||
                '${r['title']} ${r['body']}'.toLowerCase().contains(
                  query.toLowerCase(),
                )))
          ?NoteView.tryParse(r),
    ];
  }

  final writes = <String>[];
  @override
  Future<NoteView> create({
    required String title,
    String body = '',
    List<String> tags = const [],
  }) async {
    if (fail) throw ApiException(500, null);
    writes.add('create:$title|$body|${tags.join(",")}');
    final r = raw('n${rows.length}', title, body, tags);
    rows = [r, ...rows];
    return NoteView.tryParse(r)!;
  }

  @override
  Future<NoteView> update(
    String id, {
    String? title,
    String? body,
    List<String>? tags,
  }) async {
    if (fail) throw ApiException(500, null);
    writes.add(
      'update:$id:${title ?? '-'}|${body ?? '-'}|${tags?.join(",") ?? '-'}',
    );
    rows = [
      for (final r in rows)
        if (r['id'] == id)
          raw(
            id,
            title ?? r['title'] as String,
            body ?? r['body'] as String,
            tags ?? (r['tags'] as List).cast<String>(),
          )
        else
          r,
    ];
    return NoteView.tryParse(rows.firstWhere((r) => r['id'] == id))!;
  }

  @override
  Future<void> delete(String id) async {
    if (fail) throw ApiException(500, null);
    writes.add('delete:$id');
    rows = [
      for (final r in rows)
        if (r['id'] != id) r,
    ];
  }
}

/// The HUD backdrop animates forever, so pumpAndSettle never returns: a few fixed frames instead.
Future<void> settle(WidgetTester t) async {
  for (var i = 0; i < 6; i++) {
    await t.pump(const Duration(milliseconds: 100));
  }
}

Widget app(NotesApi api) => MaterialApp(
  home: NotesScreen(api: api, searchDelay: Duration.zero),
);

void main() {
  final rows = [
    raw('a', 'Groceries', 'milk and eggs', ['home']),
    raw('b', 'Paper idea', 'try a graph model', ['work']),
  ];

  tabTests(rows);

  testWidgets('lists notes and opens one in full', (t) async {
    await t.pumpWidget(app(FakeNotesApi(rows)));
    await t.pump();
    expect(find.text('Groceries'), findsOneWidget);
    expect(find.text('Paper idea'), findsOneWidget);
    await t.tap(find.byKey(const Key('note-b')));
    await t.pump();
    expect(find.byKey(const Key('note-body')), findsOneWidget);
    expect(find.text('try a graph model'), findsWidgets);
  });

  testWidgets('tag chip filters, tapping it again clears it, chips stay', (
    t,
  ) async {
    final api = FakeNotesApi(rows);
    await t.pumpWidget(app(api));
    await t.pump();
    await t.tap(find.byKey(const Key('tag-home')));
    await t.pump();
    expect(find.text('Groceries'), findsOneWidget);
    expect(find.text('Paper idea'), findsNothing);
    expect(find.byKey(const Key('tag-work')), findsOneWidget);
    await t.tap(find.byKey(const Key('tag-home')));
    await t.pump();
    expect(find.text('Paper idea'), findsOneWidget);
  });

  testWidgets('search asks the server', (t) async {
    final api = FakeNotesApi(rows);
    await t.pumpWidget(app(api));
    await t.pump();
    await t.enterText(find.byKey(const Key('notes-search')), 'graph');
    await t.pump(const Duration(milliseconds: 10));
    await t.pump();
    expect(api.calls.last, ('graph', ''));
    expect(find.text('Groceries'), findsNothing);
    expect(find.text('Paper idea'), findsOneWidget);
  });

  testWidgets('empty and error states', (t) async {
    await t.pumpWidget(app(FakeNotesApi([])));
    await t.pump();
    expect(find.byKey(const Key('notes-empty')), findsOneWidget);
    expect(find.textContaining('Tap + to add one'), findsOneWidget);
    final bad = FakeNotesApi(rows)..fail = true;
    await t.pumpWidget(
      const SizedBox(),
    ); // a fresh State: the same screen type would keep the old one
    await t.pumpWidget(app(bad));
    await t.pump();
    await t.pump();
    expect(find.byKey(const Key('notes-error')), findsOneWidget);
  });

  testWidgets('creates a note', (t) async {
    final api = FakeNotesApi(rows);
    await t.pumpWidget(app(api));
    await t.pump();
    await t.tap(find.byKey(const Key('notes-add')));
    await settle(t);
    await t.tap(find.byKey(const Key('edit-save'))); // no title yet
    await t.pump();
    expect(find.byKey(const Key('edit-error')), findsOneWidget);
    expect(api.writes, isEmpty);
    await t.enterText(find.byKey(const Key('edit-title')), 'Dentist');
    await t.enterText(find.byKey(const Key('edit-body')), 'Friday 10am');
    await t.enterText(find.byKey(const Key('edit-tags')), 'Health, #errands');
    await t.tap(find.byKey(const Key('edit-save')));
    await settle(t);
    expect(api.writes, ['create:Dentist|Friday 10am|health,errands']);
    expect(find.text('Dentist'), findsOneWidget); // list reloaded
  });

  testWidgets('edits and renames a note', (t) async {
    final api = FakeNotesApi(rows);
    await t.pumpWidget(app(api));
    await t.pump();
    await t.tap(find.byKey(const Key('note-a')));
    await settle(t);
    await t.tap(find.byKey(const Key('note-edit')));
    await settle(t);
    await t.enterText(find.byKey(const Key('edit-title')), 'Shopping');
    await t.tap(find.byKey(const Key('edit-save')));
    await settle(t);
    expect(api.writes, ['update:a:Shopping|milk and eggs|home']);
    expect(find.text('Shopping'), findsOneWidget);
    expect(find.text('Groceries'), findsNothing);
  });

  testWidgets(
    'deletes only after confirming; a failed save keeps the form open',
    (t) async {
      final api = FakeNotesApi(rows);
      await t.pumpWidget(app(api));
      await t.pump();
      await t.tap(find.byKey(const Key('note-a')));
      await settle(t);
      await t.tap(find.byKey(const Key('note-delete')));
      await settle(t);
      await t.tap(find.text('Cancel'));
      await settle(t);
      expect(api.writes, isEmpty);
      await t.tap(find.byKey(const Key('note-a')));
      await settle(t);
      await t.tap(find.byKey(const Key('note-delete')));
      await settle(t);
      await t.tap(find.byKey(const Key('delete-confirm')));
      await settle(t);
      expect(api.writes, ['delete:a']);
      expect(find.text('Groceries'), findsNothing);

      api.fail = true;
      await t.tap(find.byKey(const Key('notes-add')));
      await settle(t);
      await t.enterText(find.byKey(const Key('edit-title')), 'X');
      await t.tap(find.byKey(const Key('edit-save')));
      await settle(t);
      expect(find.byKey(const Key('edit-error')), findsOneWidget);
      expect(find.byKey(const Key('edit-title')), findsOneWidget);
    },
  );
}

class FakePlugins extends BuiltinPluginsController {
  FakePlugins({required bool enabled, this.known = true}) : super(api: ApiClient(baseUrl: 'http://backend.test', apiPrefix: '/api/v1')) {
    plugins = [if (known) BuiltinPlugin(id: 'notes', name: 'Notes', description: '', enabled: enabled)];
    loaded = true;
  }
  final bool known;
  final toggles = <bool>[];
  @override
  Future<void> load() async {}
  @override
  Future<void> setEnabled(String id, bool value) async {
    toggles.add(value);
    plugins = [BuiltinPlugin(id: id, name: 'Notes', description: '', enabled: value)];
    notifyListeners();
  }
}

void tabTests(List<Map<String, dynamic>> rows) {
  testWidgets('screen tells the tab when the server says the plugin is off', (t) async {
    final api = FakeNotesApi(rows)
      ..failWith = ApiException(403, {'detail': {'code': 'notes_plugin_disabled', 'message': 'off'}});
    var told = 0;
    await t.pumpWidget(MaterialApp(home: NotesScreen(api: api, onPluginOff: () => told++)));
    await settle(t);
    expect(told, 1);
  });

  testWidgets('tab: plugin off shows the turned-off page, turning it on shows the notes', (t) async {
    final plugins = FakePlugins(enabled: false);
    final api = FakeNotesApi(rows);
    await t.pumpWidget(MaterialApp(home: NotesTab(api: api, plugins: plugins)));
    await t.pump();
    expect(find.byKey(const Key('notes-off')), findsOneWidget);
    expect(find.byKey(const Key('notes-search')), findsNothing);
    expect(api.calls, isEmpty);                     // nothing is requested while it is off
    await t.tap(find.byKey(const Key('notes-enable')));
    await settle(t);
    expect(plugins.toggles, [true]);
    expect(find.byKey(const Key('notes-off')), findsNothing);
    expect(find.text('Groceries'), findsOneWidget);
  });

  testWidgets('tab: plugin on shows the notes straight away', (t) async {
    await t.pumpWidget(MaterialApp(home: NotesTab(api: FakeNotesApi(rows), plugins: FakePlugins(enabled: true))));
    await settle(t);
    expect(find.text('Groceries'), findsOneWidget);
    expect(find.byKey(const Key('notes-off')), findsNothing);
  });
}
