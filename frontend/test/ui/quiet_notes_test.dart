import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/notes/notes_api.dart';
import 'package:pai_mobile/ui/notes/notes_screen.dart';
import 'package:pai_mobile/ui/shell/pai_shell.dart';
import 'package:pai_mobile/ui/shell/pai_tab.dart';

import 'golden_harness.dart';

/// The quiet Notes against the Notes / PhoneNotes boards: the list (search, tag chips, time, preview) beside the open
/// note edited in place on desktop, tiles and a pushed note page on phones. Saving goes through NotesApi.update.
final _now = DateTime(2026, 12, 16, 10, 30);

Map<String, dynamic> _raw(String id, String title, String body, List<String> tags, String at) => {
  'id': id,
  'title': title,
  'body': body,
  'tags': tags,
  'updated_at': at,
};

class _Api implements NotesApi {
  List<Map<String, dynamic>> rows = [
    _raw(
      'n1',
      'Lisbon trip',
      'Flight TP 1351 on Friday, 07:40 from terminal 1.\nHotel near Cais do Sodré, check in after 15:00.\n\n'
          'To do before leaving\n- Print the boarding passes\n- Ask PAI for the route to the airport on Thursday night\n'
          '- Move the plant watering automation to the neighbour’s day\n\nPlaces\n'
          'Time Out Market, LX Factory, the tram 28 early in the morning.',
      ['travel'],
      '2026-12-16T10:24:00',
    ),
    _raw('n2', 'Week 50 report', 'Shipped the quiet look for the app. Next: redesign Activity and Devices.', [
      'work',
    ], '2026-12-15T17:00:00'),
    _raw('n3', 'Training run settings', 'Batch 64, learning rate 3e-4, 12 epochs. Watch the loss after epoch 3.', [
      'ml',
    ], '2026-12-14T09:00:00'),
    _raw('n4', 'Gift ideas', 'A good kitchen knife, the book about rivers, concert tickets for January.', [
      'personal',
    ], '2026-12-08T20:00:00'),
    _raw('n5', 'Home network', 'Router is in the hallway cupboard. Guest network name is on the fridge.', [
      'personal',
    ], '2026-12-03T08:00:00'),
  ];
  final writes = <String>[];

  @override
  Future<List<NoteView>> list({String query = '', String tag = ''}) async => [
    for (final r in rows)
      if ((tag.isEmpty || (r['tags'] as List).contains(tag)) &&
          (query.isEmpty || '${r['title']} ${r['body']}'.toLowerCase().contains(query.toLowerCase())))
        ?NoteView.tryParse(r),
  ];

  @override
  Future<NoteView> create({required String title, String body = '', List<String> tags = const []}) async {
    writes.add('create:$title');
    final r = _raw('n${rows.length + 1}', title, body, tags, '2026-12-16T10:30:00');
    rows = [r, ...rows];
    return NoteView.tryParse(r)!;
  }

  @override
  Future<NoteView> update(String id, {String? title, String? body, List<String>? tags}) async {
    writes.add('update:$id:${title ?? '-'}|${tags?.join(',') ?? '-'}');
    rows = [
      for (final r in rows)
        if (r['id'] == id)
          _raw(
            id,
            title ?? r['title'] as String,
            body ?? r['body'] as String,
            tags ?? (r['tags'] as List).cast<String>(),
            '2026-12-16T10:30:00',
          )
        else
          r,
    ];
    return NoteView.tryParse(rows.firstWhere((r) => r['id'] == id))!;
  }

  @override
  Future<void> delete(String id) async {
    writes.add('delete:$id');
    rows = [
      for (final r in rows)
        if (r['id'] != id) r,
    ];
  }
}

void main() {
  setUpAll(loadPaiFonts);

  Future<_Api> pump(WidgetTester t, Size size, ThemeMode mode) async {
    final api = _Api();
    await pumpHud(
      t,
      PaiShell(
        index: PaiTab.notes.index,
        onSelect: (_) {},
        onSignOut: () {},
        onHelp: () {},
        animateBackground: false,
        destinations: [for (final x in PaiTab.values) x == PaiTab.tasks ? x.destination.withBadge(1) : x.destination],
        body: Navigator(
          onDidRemovePage: (_) {},
          pages: [
            const MaterialPage<void>(child: SizedBox()),
            MaterialPage<void>(
              child: NotesScreen(api: api, searchDelay: Duration.zero, saveDelay: const Duration(milliseconds: 200)),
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
    return api;
  }

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    for (final (name, size) in [('desktop', const Size(1280, 800)), ('phone', const Size(390, 844))]) {
      testWidgets('notes, $name, ${mode.name}', (t) async {
        await pump(t, size, mode);
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_notes_${name}_${mode.name}');
      });
    }
  }

  testWidgets('the list shows times as the board does and the first note is open', (t) async {
    await pump(t, const Size(1280, 800), ThemeMode.light);
    expect(find.text('5 notes'), findsOneWidget);
    expect(find.text('10:24'), findsOneWidget);
    expect(find.text('Yesterday'), findsOneWidget);
    expect(find.text('Mon'), findsOneWidget);
    expect(find.text('8 Dec'), findsOneWidget);
    expect(t.widget<TextField>(find.byKey(const Key('note-title-field'))).controller!.text, 'Lisbon trip');
    expect(find.textContaining('Saved · edited 10:24'), findsOneWidget);
  });

  testWidgets('editing saves after a pause, and a tag can be added', (t) async {
    final api = await pump(t, const Size(1280, 800), ThemeMode.light);
    await t.enterText(find.byKey(const Key('note-title-field')), 'Lisbon trip, Friday');
    await t.pump();
    expect(find.text('Saving…'), findsOneWidget);
    await t.pump(const Duration(milliseconds: 300));
    await t.pump();
    expect(api.writes, ['update:n1:Lisbon trip, Friday|travel']);
    expect(find.textContaining('Saved'), findsOneWidget);
    expect(find.text('Lisbon trip, Friday'), findsWidgets); // the list row follows

    await t.tap(find.byKey(const Key('note-add-tag')));
    await t.pump();
    await t.enterText(find.byKey(const Key('note-tag-input')), 'holiday');
    await t.testTextInput.receiveAction(TextInputAction.done);
    await t.pump(const Duration(milliseconds: 300));
    await t.pump();
    expect(api.writes.last, 'update:n1:Lisbon trip, Friday|travel,holiday');
  });

  testWidgets('picking a note opens it; a tag chip filters the list', (t) async {
    await pump(t, const Size(1280, 800), ThemeMode.light);
    await t.tap(find.byKey(const Key('note-n3')));
    await t.pump();
    expect(t.widget<TextField>(find.byKey(const Key('note-title-field'))).controller!.text, 'Training run settings');
    await t.tap(find.byKey(const Key('tag-personal')));
    await t.pump();
    await t.pump();
    expect(find.text('2 notes'), findsOneWidget);
    expect(find.byKey(const Key('note-n1')), findsNothing);
  });

  testWidgets('delete asks first', (t) async {
    final api = await pump(t, const Size(1280, 800), ThemeMode.light);
    await t.tap(find.byKey(const Key('note-delete')));
    await t.pumpAndSettle();
    await t.tap(find.byKey(const Key('delete-confirm')));
    await t.pumpAndSettle();
    expect(api.writes, ['delete:n1']);
    expect(find.text('4 notes'), findsOneWidget);
  });

  testWidgets('share copies the note', (t) async {
    String? copied;
    t.binding.defaultBinaryMessenger.setMockMethodCallHandler(SystemChannels.platform, (call) async {
      if (call.method == 'Clipboard.setData') copied = (call.arguments as Map)['text'] as String?;
      return null;
    });
    addTearDown(() => t.binding.defaultBinaryMessenger.setMockMethodCallHandler(SystemChannels.platform, null));
    await pump(t, const Size(1280, 800), ThemeMode.light);
    await t.tap(find.byKey(const Key('note-share')));
    await t.pump();
    expect(copied, startsWith('Lisbon trip\n\nFlight TP 1351'));
  });

  testWidgets('phone: a note opens as a page in the tab and back returns to the list', (t) async {
    await pump(t, const Size(390, 844), ThemeMode.light);
    expect(find.textContaining('PAI can also read and write these'), findsOneWidget);
    await t.tap(find.byKey(const Key('note-n2')));
    for (var i = 0; i < 10; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    expect(t.widget<TextField>(find.byKey(const Key('note-title-field'))).controller!.text, 'Week 50 report');
    await t.tap(find.byKey(const Key('note-back')));
    for (var i = 0; i < 10; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    expect(find.byKey(const Key('note-title-field')), findsNothing);
    expect(find.byKey(const Key('notes-back')), findsOneWidget);
  });
}
