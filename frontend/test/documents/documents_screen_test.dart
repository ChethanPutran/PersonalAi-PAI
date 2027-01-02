import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/documents/uploads_api.dart';
import 'package:pai_mobile/ui/documents/documents_screen.dart';

class _Fake implements DocumentUploadsApi {
  final docs = <String, UploadedDoc>{};
  final calls = <String>[];
  Object? failNext;
  int _n = 0;

  UploadedDoc _set(String id, String status, {String? error, int chunks = 0, double? percent}) =>
      docs[id] = UploadedDoc(
        id: id,
        filename: docs[id]!.filename,
        size: docs[id]!.size,
        status: status,
        error: error,
        chunks: chunks,
        percent: percent,
      );

  void seed(String id, String name, String status, {int chunks = 0, double? percent}) =>
      docs[id] = UploadedDoc(id: id, filename: name, size: 2048, status: status, chunks: chunks, percent: percent);

  void _maybeFail() {
    final f = failNext;
    failNext = null;
    if (f != null) throw f;
  }

  @override
  Future<List<UploadedDoc>> list() async => docs.values.toList();
  @override
  Future<UploadedDoc> upload(String filename, List<int> bytes) async {
    _maybeFail();
    final id = 'doc_${_n++}';
    docs[id] = UploadedDoc(id: id, filename: filename, size: bytes.length, status: 'uploaded');
    calls.add('upload:$filename');
    return docs[id]!;
  }

  @override
  Future<UploadedDoc> start(String id) async {
    calls.add('start:$id');
    return _set(id, 'indexing', percent: 10);
  }

  @override
  Future<UploadedDoc> stop(String id) async {
    calls.add('stop:$id');
    return _set(id, 'stopped', chunks: 5);
  }

  @override
  Future<UploadedDoc> cancel(String id) async {
    calls.add('cancel:$id');
    return _set(id, 'uploaded');
  }

  @override
  Future<UploadedDoc> unindex(String id) async {
    calls.add('unindex:$id');
    return _set(id, 'uploaded');
  }

  @override
  Future<void> delete(String id) async {
    calls.add('delete:$id');
    docs.remove(id);
  }

  @override
  Future<List<int>> download(String id) async => const [];
}

Future<void> _settle(WidgetTester t) async {
  for (var i = 0; i < 5; i++) {
    await t.pump(const Duration(milliseconds: 100));
  }
}

Future<void> _open(WidgetTester t, _Fake api, {Future<PickedUpload?> Function()? pick}) async {
  await t.pumpWidget(
    MaterialApp(
      theme: ThemeData.dark(),
      home: DocumentsScreen(api: api, pollEvery: const Duration(hours: 1), pickFile: pick ?? () async => null),
    ),
  );
  await _settle(t);
}

void main() {
  testWidgets('empty state, then uploading a file indexes it right away by default', (t) async {
    final api = _Fake();
    await _open(t, api, pick: () async => const PickedUpload('plan.pdf', [1, 2, 3]));
    expect(find.text('No documents yet'), findsOneWidget);
    await t.tap(find.byKey(const Key('upload-file')));
    await _settle(t);
    expect(api.calls, ['upload:plan.pdf', 'start:doc_0']);
    expect(find.text('plan.pdf'), findsOneWidget);
    expect(find.text('Indexing'), findsOneWidget);
    expect(find.byKey(const Key('progress-doc_0')), findsOneWidget);
  });

  testWidgets('a file PAI made says so', (t) async {
    final api = _Fake()..seed('a', 'mine.txt', 'uploaded');
    api.docs['b'] = UploadedDoc.fromJson({'id': 'b', 'filename': 'report.txt', 'size': 9, 'made_by_pai': true});
    await _open(t, api);
    expect(find.textContaining('Made by PAI'), findsOneWidget);
  });

  testWidgets('with "start indexing after upload" off the file just stays uploaded', (t) async {
    final api = _Fake();
    await _open(t, api, pick: () async => const PickedUpload('a.txt', [1]));
    await t.tap(find.byKey(const Key('index-after-upload')));
    await t.pump();
    await t.tap(find.byKey(const Key('upload-file')));
    await _settle(t);
    expect(api.calls, ['upload:a.txt']);
    expect(find.text('Not indexed'), findsOneWidget);
    expect(find.byKey(const Key('start-doc_0')), findsOneWidget);
  });

  testWidgets('start, stop and cancel follow the file status', (t) async {
    final api = _Fake()
      ..seed('a', 'a.txt', 'uploaded')
      ..seed('b', 'b.txt', 'indexing', percent: 40);
    await _open(t, api);
    expect(find.byKey(const Key('stop-a')), findsNothing); // not running: no Stop / Cancel
    expect(find.byKey(const Key('stop-b')), findsOneWidget);
    expect(find.byKey(const Key('start-b')), findsNothing); // running: no Index

    await t.tap(find.byKey(const Key('stop-b')));
    await _settle(t);
    expect(find.text('Stopped, partly indexed'), findsOneWidget);
    expect(find.byKey(const Key('unindex-b')), findsOneWidget); // partial index can be removed
    expect(find.byKey(const Key('start-b')), findsOneWidget);

    await t.tap(find.byKey(const Key('start-a')));
    await _settle(t);
    await t.tap(find.byKey(const Key('cancel-a')));
    await _settle(t);
    expect(api.calls, ['stop:b', 'start:a', 'cancel:a']);
    expect(find.text('Not indexed'), findsNWidgets(1));
  });

  testWidgets('remove from index keeps the file, delete asks first and removes it', (t) async {
    final api = _Fake()..seed('a', 'a.pdf', 'indexed', chunks: 12);
    await _open(t, api);
    expect(find.textContaining('12 passages'), findsOneWidget);
    await t.tap(find.byKey(const Key('unindex-a')));
    await _settle(t);
    expect(find.text('a.pdf'), findsOneWidget);
    expect(find.text('Not indexed'), findsOneWidget);

    await t.tap(find.byKey(const Key('delete-a')));
    await _settle(t);
    await t.tap(find.text('Keep')); // declining deletes nothing
    await _settle(t);
    expect(api.docs.containsKey('a'), isTrue);

    await t.tap(find.byKey(const Key('delete-a')));
    await _settle(t);
    await t.tap(find.byKey(const Key('confirm-delete')));
    await _settle(t);
    expect(api.calls, ['unindex:a', 'delete:a']);
    expect(find.text('a.pdf'), findsNothing);
    expect(find.text('No documents yet'), findsOneWidget);
  });

  testWidgets('a refused upload shows the server reason, a failed file shows why', (t) async {
    final api = _Fake()..seed('f', 'scan.pdf', 'failed');
    api.docs['f'] = UploadedDoc(
      id: 'f',
      filename: 'scan.pdf',
      size: 1,
      status: 'failed',
      error: 'no readable text was found',
    );
    api.failNext = ApiException(415, {'detail': "'.exe' files are not supported"});
    await _open(t, api, pick: () async => const PickedUpload('x.exe', [1]));
    expect(find.text('no readable text was found'), findsOneWidget);
    await t.tap(find.byKey(const Key('upload-file')));
    await _settle(t);
    expect(find.text("'.exe' files are not supported"), findsOneWidget);
  });

  testWidgets('a long list is built lazily: only the visible cards exist', (t) async {
    final api = _Fake();
    for (var i = 0; i < 3000; i++) {
      api.seed('d$i', 'file$i.txt', 'uploaded');
    }
    await _open(t, api);
    final built = find.byWidgetPredicate((w) => w.key is Key && '${w.key}'.startsWith("[<'doc-"));
    expect(built, findsWidgets);
    expect(built.evaluate().length, lessThan(40));
    await t.scrollUntilVisible(find.byKey(const Key('doc-d2999')), 500000, scrollable: find.byType(Scrollable).first);
    expect(find.byKey(const Key('doc-d2999')), findsOneWidget);
  });
}
