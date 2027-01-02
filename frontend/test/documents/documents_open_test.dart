import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/documents/document_opener.dart';
import 'package:pai_mobile/documents/uploads_api.dart';
import 'package:pai_mobile/ui/documents/documents_screen.dart';

import '../ui/golden_harness.dart';

/// Open (PAI-FE-015): simple types in the app's viewer, the rest in the device's app, in both looks.

class _Api implements DocumentUploadsApi {
  _Api(this.files);
  final Map<String, (String, List<int>)> files;
  final calls = <String>[];
  int? sizeOverride;

  @override
  Future<List<UploadedDoc>> list() async => [
    for (final e in files.entries)
      UploadedDoc(id: e.key, filename: e.value.$1, size: sizeOverride ?? e.value.$2.length, status: 'uploaded'),
  ];

  @override
  Future<List<int>> download(String id) async {
    calls.add('download:$id');
    return files[id]!.$2;
  }

  @override
  Future<UploadedDoc> upload(String filename, List<int> bytes) => throw UnimplementedError();
  @override
  Future<UploadedDoc> start(String id) => throw UnimplementedError();
  @override
  Future<UploadedDoc> stop(String id) => throw UnimplementedError();
  @override
  Future<UploadedDoc> cancel(String id) => throw UnimplementedError();
  @override
  Future<UploadedDoc> unindex(String id) => throw UnimplementedError();
  @override
  Future<void> delete(String id) => throw UnimplementedError();
}

/// Records what would be handed to the device's app (no file is written in widget tests).
class _Opener implements DocumentOpener {
  _Opener([this.answer = OpenOutcome.opened]);
  final OpenOutcome answer;
  final opened = <String>[];

  @override
  Future<OpenOutcome> open(String docId, String filename, List<int> bytes) async {
    opened.add(filename);
    return answer;
  }

  @override
  Future<void> sweep(Directory root) async {}
  @override
  SystemOpener get system => throw UnimplementedError();
  @override
  Duration get keepFor => Duration.zero;
}

final _files = <String, (String, List<int>)>{
  'md': ('Trip ideas.md', utf8.encode('# Trip\n\n- **Goa** in May')),
  'csv': ('Runs.csv', utf8.encode('run,loss\nr1,0.52\nr2,0.31\n')),
  'pdf': ('Q3 notes.pdf', utf8.encode('%PDF-1.7')),
  'html': ('page.html', utf8.encode('<script>alert(1)</script>')),
  'exe': ('setup.exe', [77, 90]),
};

Future<void> _steps(WidgetTester t, [int n = 6]) async {
  for (var i = 0; i < n; i++) {
    await t.pump(const Duration(milliseconds: 100));
  }
}

/// Taps Open of file [id]: in the quiet desktop the file is selected first (its actions are in the side pane); in the
/// HUD its card is scrolled into view.
Future<void> _tapOpen(WidgetTester t, String id) async {
  final row = find.byKey(Key('doc-$id'));
  if (find.byKey(Key('open-$id')).evaluate().isEmpty && row.evaluate().isNotEmpty) {
    await t.tap(row);
    await _steps(t, 2);
  }
  await t.ensureVisible(find.byKey(Key('open-$id')));
  await _steps(t, 2);
  await t.tap(find.byKey(Key('open-$id')));
}

Future<(_Api, _Opener, List<String>)> _pump(
  WidgetTester t,
  AppLook look, {
  _Api? api,
  _Opener? opener,
  Size size = const Size(1280, 800),
}) async {
  final a = api ?? _Api(_files);
  final o = opener ?? _Opener();
  final saved = <String>[];
  await pumpHud(
    t,
    DocumentsScreen(
      api: a,
      opener: o,
      pollEvery: const Duration(hours: 1),
      saveFile: (name, Uint8List bytes) async {
        saved.add(name);
        return true;
      },
    ),
    size: size,
    look: look,
  );
  await _steps(t, 4);
  return (a, o, saved);
}

void main() {
  setUpAll(loadPaiFonts);

  for (final look in AppLook.values.where((l) => l != AppLook.unknown)) {
    group(look.name, () {
      testWidgets('Markdown opens in the app viewer, rendered, with Download and Open in another app', (t) async {
        final (api, opener, saved) = await _pump(t, look);
        await _tapOpen(t, 'md');
        await _steps(t);
        expect(api.calls, ['download:md']);
        expect(find.byKey(const Key('viewer-markdown')), findsOneWidget);
        expect(find.text('Trip'), findsOneWidget); // the heading, without its "#"
        expect(opener.opened, isEmpty);
        await t.tap(find.byKey(const Key('viewer-open-outside')));
        await _steps(t);
        expect(opener.opened, ['Trip ideas.md']);
        await t.tap(find.byKey(const Key('viewer-download')));
        await _steps(t);
        expect(saved, ['Trip ideas.md']);
        expect(t.takeException(), isNull);
      });

      testWidgets('CSV opens as a table', (t) async {
        await _pump(t, look);
        await _tapOpen(t, 'csv');
        await _steps(t);
        expect(find.byKey(const Key('viewer-table')), findsOneWidget);
        expect(find.text('loss'), findsOneWidget);
        expect(find.text('0.31'), findsOneWidget);
        expect(t.takeException(), isNull);
      });

      testWidgets('a PDF goes to the device app, not the viewer', (t) async {
        final (_, opener, _) = await _pump(t, look);
        await _tapOpen(t, 'pdf');
        await _steps(t);
        expect(opener.opened, ['Q3 notes.pdf']);
        expect(find.byKey(const Key('viewer-title')), findsNothing);
        expect(find.byKey(const Key('viewer-markdown')), findsNothing);
      });

      testWidgets('HTML is shown as its source and never handed to another app', (t) async {
        final (_, opener, _) = await _pump(t, look);
        await _tapOpen(t, 'html');
        await _steps(t);
        expect(find.byKey(const Key('viewer-text')), findsOneWidget);
        expect(find.byKey(const Key('viewer-open-outside')), findsNothing);
        expect(opener.opened, isEmpty);
      });

      testWidgets('a program is refused without fetching it', (t) async {
        final (api, opener, _) = await _pump(t, look);
        await _tapOpen(t, 'exe');
        await _steps(t);
        expect(api.calls, isEmpty);
        expect(opener.opened, isEmpty);
        expect(find.textContaining('can run code'), findsOneWidget);
      });

      testWidgets('no app for the type says so on the screen', (t) async {
        await _pump(t, look, opener: _Opener(OpenOutcome.noApp));
        await _tapOpen(t, 'pdf');
        await _steps(t);
        expect(find.textContaining('No app on this device opens .pdf files'), findsOneWidget);
      });

      testWidgets('a large file asks first; Cancel fetches nothing', (t) async {
        final api = _Api({'pdf': _files['pdf']!})..sizeOverride = 40 * 1024 * 1024;
        final (_, opener, _) = await _pump(t, look, api: api);
        await _tapOpen(t, 'pdf');
        await _steps(t, 3);
        expect(find.text('Open a large file?'), findsOneWidget);
        await t.tap(find.text('Cancel'));
        await _steps(t, 3);
        expect(api.calls, isEmpty);
        await _tapOpen(t, 'pdf');
        await _steps(t, 3);
        await t.tap(find.byKey(const Key('confirm-open')));
        await _steps(t);
        expect(opener.opened, ['Q3 notes.pdf']);
      });
    });
  }

  testWidgets('quiet phone: the newest file card has Open first', (t) async {
    final (_, opener, _) = await _pump(
      t,
      AppLook.quiet,
      api: _Api({'pdf': _files['pdf']!}),
      size: const Size(390, 844),
    );
    await _tapOpen(t, 'pdf');
    await _steps(t);
    expect(opener.opened, ['Q3 notes.pdf']);
  });
}
