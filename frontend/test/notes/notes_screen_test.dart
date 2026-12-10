import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/notes/notes_api.dart';
import 'package:pai_mobile/ui/notes/notes_screen.dart';

Map<String, dynamic> raw(String id, String title, String body, [List<String> tags = const []]) =>
    {'id': id, 'title': title, 'body': body, 'tags': tags, 'updated_at': '2026-12-01T10:00:00+00:00'};

class FakeNotesApi implements NotesApi {
  FakeNotesApi(this.rows);
  List<Map<String, dynamic>> rows;
  bool fail = false;
  final calls = <(String, String)>[];
  @override
  Future<List<NoteView>> list({String query = '', String tag = ''}) async {
    calls.add((query, tag));
    if (fail) throw ApiException(500, null);
    return [
      for (final r in rows)
        if ((tag.isEmpty || (r['tags'] as List).contains(tag)) &&
            (query.isEmpty || '${r['title']} ${r['body']}'.toLowerCase().contains(query.toLowerCase())))
          ?NoteView.tryParse(r)
    ];
  }
}

Widget app(NotesApi api) => MaterialApp(home: NotesScreen(api: api, searchDelay: Duration.zero));

void main() {
  final rows = [raw('a', 'Groceries', 'milk and eggs', ['home']), raw('b', 'Paper idea', 'try a graph model', ['work'])];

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

  testWidgets('tag chip filters, tapping it again clears it, chips stay', (t) async {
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
    expect(find.textContaining('Notes plugin'), findsOneWidget);
    final bad = FakeNotesApi(rows)..fail = true;
    await t.pumpWidget(app(bad));
    await t.pump();
    await t.pump();
    expect(find.byKey(const Key('notes-error')), findsOneWidget);
  });
}
