import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/documents/uploads_api.dart';
import 'package:pai_mobile/ui/documents/documents_screen.dart';
import 'package:pai_mobile/ui/shell/pai_shell.dart';
import 'package:pai_mobile/ui/shell/pai_tab.dart';

import 'golden_harness.dart';

/// The quiet Documents against the Documents / PhoneDocuments boards: the files as a table with the selected one
/// beside it (desktop), the newest as a card and the others as rows (phone). Actions call DocumentUploadsApi.
final _now = DateTime(2026, 12, 16, 10, 30);

class _Api implements DocumentUploadsApi {
  final docs = <String, UploadedDoc>{
    'd1': const UploadedDoc(id: 'd1', filename: 'Q3 notes.pdf', size: 2202010, status: 'indexed', chunks: 42),
    'd2': const UploadedDoc(id: 'd2', filename: 'Flat lease scan.pdf', size: 7130317, status: 'uploaded'),
    'd3': const UploadedDoc(id: 'd3', filename: 'Home budget 2026.xlsx', size: 86016, status: 'indexed', chunks: 9),
    'd4': const UploadedDoc(id: 'd4', filename: 'Cover letter draft.docx', size: 31744, status: 'uploaded'),
    'd5': const UploadedDoc(id: 'd5', filename: 'Trip ideas.md', size: 4096, status: 'indexed', chunks: 3),
    'd6': const UploadedDoc(id: 'd6', filename: 'Training runs.csv', size: 217088, status: 'uploaded'),
  };
  final calls = <String>[];
  Object? downloadError;

  UploadedDoc _with(String id, String status) {
    final d = docs[id]!;
    return docs[id] = UploadedDoc(id: id, filename: d.filename, size: d.size, status: status);
  }

  @override
  Future<List<UploadedDoc>> list() async => docs.values.toList();
  @override
  Future<UploadedDoc> upload(String filename, List<int> bytes) async {
    calls.add('upload:$filename');
    return docs['n'] = UploadedDoc(id: 'n', filename: filename, size: bytes.length, status: 'uploaded');
  }

  @override
  Future<UploadedDoc> start(String id) async {
    calls.add('start:$id');
    return _with(id, 'queued');
  }

  @override
  Future<UploadedDoc> stop(String id) async {
    calls.add('stop:$id');
    return _with(id, 'stopped');
  }

  @override
  Future<UploadedDoc> cancel(String id) async {
    calls.add('cancel:$id');
    return _with(id, 'uploaded');
  }

  @override
  Future<UploadedDoc> unindex(String id) async {
    calls.add('unindex:$id');
    return _with(id, 'uploaded');
  }

  @override
  Future<void> delete(String id) async {
    calls.add('delete:$id');
    docs.remove(id);
  }

  @override
  Future<List<int>> download(String id) async {
    calls.add('download:$id');
    if (downloadError != null) throw downloadError!;
    return [104, 105];
  }
}

void main() {
  setUpAll(loadPaiFonts);

  Future<(_Api, List<String>)> pump(
    WidgetTester t,
    Size size,
    ThemeMode mode, {
    _Api? withApi,
    Future<bool> Function(String name, Uint8List bytes)? saveFile,
  }) async {
    final api = withApi ?? _Api();
    final asked = <String>[];
    await pumpHud(
      t,
      PaiShell(
        index: PaiTab.documents.index,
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
              child: DocumentsScreen(
                api: api,
                pollEvery: const Duration(hours: 1),
                pickFile: () async => const PickedUpload('new.txt', [104, 105]),
                onAsk: (d, request) => asked.add(request),
                onDownload: saveFile != null ? null : (d) async => asked.add('download:${d.id}'),
                saveFile: saveFile ?? saveWithDialog,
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
    for (var i = 0; i < 4; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    return (api, asked);
  }

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    for (final (name, size) in [('desktop', const Size(1280, 800)), ('phone', const Size(390, 844))]) {
      testWidgets('documents, $name, ${mode.name}', (t) async {
        await pump(t, size, mode);
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_documents_${name}_${mode.name}');
      });
    }
  }

  testWidgets('the table shows each file and the first is open beside it', (t) async {
    await pump(t, const Size(1280, 800), ThemeMode.light);
    expect(find.text('2.1 MB'), findsWidgets);
    expect(t.widget<Text>(find.byKey(const Key('state-d2'))).data, 'Not indexed');
    expect(t.widget<Text>(find.byKey(const Key('doc-name'))).data, 'Q3 notes.pdf');
    expect(find.text('Up to date'), findsOneWidget);
  });

  testWidgets('a file PAI made says so, an uploaded one does not', (t) async {
    final made = UploadedDoc.fromJson({'id': 'm', 'filename': 'report.txt', 'size': 9, 'made_by_pai': true});
    for (final (size, label) in [(const Size(1280, 800), 'Made by PAI'), (const Size(390, 844), 'made by PAI')]) {
      await pump(t, size, ThemeMode.light, withApi: _Api()..docs['m'] = made);
      expect(find.textContaining(label), findsOneWidget);
    }
  });

  testWidgets('index, ask and delete go through the api and the callbacks', (t) async {
    final (api, asked) = await pump(t, const Size(1280, 800), ThemeMode.light);
    await t.tap(find.byKey(const Key('doc-d2')));
    await t.pump();
    await t.tap(find.byKey(const Key('start-d2')));
    await t.pump();
    await t.pump();
    expect(api.calls, ['start:d2']);
    expect(t.widget<Text>(find.byKey(const Key('state-d2'))).data, 'Waiting to index');
    await t.tap(find.byKey(const Key('summarize-d2')));
    expect(asked, ['Summarize Flat lease scan.pdf']);
    await t.tap(find.byKey(const Key('delete-d2')));
    for (var i = 0; i < 6; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    await t.tap(find.byKey(const Key('confirm-delete')));
    for (var i = 0; i < 6; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    expect(api.calls.last, 'delete:d2');
    expect(find.byKey(const Key('doc-d2')), findsNothing);
  });

  testWidgets('Upload picks a file, uploads it and starts indexing', (t) async {
    final (api, _) = await pump(t, const Size(1280, 800), ThemeMode.light);
    await t.tap(find.byKey(const Key('upload-file')));
    await t.pump();
    await t.pump();
    expect(api.calls, ['upload:new.txt', 'start:n']);
  });

  testWidgets('search narrows the table', (t) async {
    await pump(t, const Size(1280, 800), ThemeMode.light);
    await t.enterText(find.byKey(const Key('docs-search')), 'budget');
    await t.pump();
    expect(find.byKey(const Key('doc-d3')), findsOneWidget);
    expect(find.byKey(const Key('doc-d1')), findsNothing);
  });

  testWidgets('phone: a row opens the file as a page in the tab', (t) async {
    await pump(t, const Size(390, 844), ThemeMode.light);
    await t.tap(find.byKey(const Key('doc-d3')));
    for (var i = 0; i < 10; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    expect(t.widget<Text>(find.byKey(const Key('doc-name'))).data, 'Home budget 2026.xlsx');
    await t.tap(find.byKey(const Key('doc-back')));
    for (var i = 0; i < 10; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    expect(find.byKey(const Key('doc-name')), findsNothing);
  });

  testWidgets('Download fetches the file and saves it where the user chooses', (t) async {
    final saved = <String>[];
    final (api, _) = await pump(
      t,
      const Size(1280, 800),
      ThemeMode.light,
      saveFile: (name, bytes) async {
        saved.add('$name:${bytes.length}');
        return true;
      },
    );
    await t.tap(find.byKey(const Key('download-d1')));
    for (var i = 0; i < 4; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    expect(api.calls, contains('download:d1'));
    expect(saved, ['Q3 notes.pdf:2']);
  });

  testWidgets('a failed download says so on the screen', (t) async {
    final api = _Api()..downloadError = Exception('offline');
    var saves = 0;
    await pump(
      t,
      const Size(1280, 800),
      ThemeMode.light,
      withApi: api,
      saveFile: (name, bytes) async {
        saves++;
        return true;
      },
    );
    await t.tap(find.byKey(const Key('download-d1')));
    for (var i = 0; i < 4; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    expect(saves, 0);
    expect(find.textContaining('Could not download Q3 notes.pdf'), findsOneWidget);
  });
}
