import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/documents/document_opener.dart';
import 'package:pai_mobile/documents/document_view.dart';

class _System implements SystemOpener {
  _System([this.answer = OpenOutcome.opened]);
  final OpenOutcome answer;
  final opened = <String>[];

  @override
  Future<OpenOutcome> open(String path) async {
    opened.add(path);
    return answer;
  }
}

void main() {
  group('which files are shown in the app', () {
    test('text, Markdown, CSV/TSV and pictures are previewed; the rest opens in its app', () {
      expect(previewKindFor('notes.md'), DocPreviewKind.markdown);
      expect(previewKindFor('Runs.CSV'), DocPreviewKind.table);
      expect(previewKindFor('a.tsv'), DocPreviewKind.table);
      expect(previewKindFor('photo.JPG'), DocPreviewKind.image);
      expect(previewKindFor('server.log'), DocPreviewKind.text);
      expect(previewKindFor('config.yaml'), DocPreviewKind.text);
      expect(previewKindFor('report.pdf'), isNull);
      expect(previewKindFor('budget.xlsx'), isNull);
      expect(previewKindFor('README'), isNull);
    });

    test('types that can run code are never handed to another app, but text ones are shown as text', () {
      for (final name in ['page.html', 'logo.svg', 'x.js', 'run.sh', 'setup.exe', 'a.desktop', 'app.apk', 'm.xlsm']) {
        expect(mayOpenOutside(name), isFalse, reason: name);
      }
      expect(previewKindFor('page.html'), DocPreviewKind.text);
      expect(previewKindFor('logo.svg'), DocPreviewKind.text); // never rendered: its scripts would run
      for (final name in ['report.pdf', 'budget.xlsx', 'letter.docx', 'clip.mp4', 'notes.md', 'README']) {
        expect(mayOpenOutside(name), isTrue, reason: name);
      }
    });

    test('the extension is read from the last part of the name only', () {
      expect(extensionOf('a.tar.GZ'), 'gz');
      expect(extensionOf('.bashrc'), '');
      expect(extensionOf('dir.d/file'), '');
    });
  });

  group('previews', () {
    test('a text file that is really binary is not shown as text', () {
      expect(buildPreview('data.txt', [104, 0, 105]), isNull);
      expect(buildPreview('report.pdf', utf8.encode('%PDF')), isNull);
    });

    test('long text is cut and says so; a byte order mark is dropped', () {
      final long = 'x' * (kPreviewMaxTextChars + 10);
      final t = buildPreview('big.log', utf8.encode(long))! as TextPreview;
      expect(t.text.length, kPreviewMaxTextChars);
      expect(t.truncated, isTrue);
      expect(t.totalChars, kPreviewMaxTextChars + 10);
      final b = buildPreview('a.md', [0xEF, 0xBB, 0xBF, ...utf8.encode('# Hi')])! as TextPreview;
      expect(b.text, '# Hi');
      expect(b.markdown, isTrue);
    });

    test('a picture too large for the app opens in its app instead', () {
      expect(buildPreview('a.png', List.filled(10, 1)), isA<ImagePreview>());
      expect(buildPreview('a.png', List.filled(kPreviewMaxImageBytes + 1, 1)), isNull);
    });
  });

  group('CSV', () {
    test('quoted cells keep commas, quotes and line breaks', () {
      final t = parseDelimited('name,note\r\n"Smith, J","said ""hi""\nthen left"\nLee,\n\n');
      expect(t.rows, [
        ['name', 'note'],
        ['Smith, J', 'said "hi"\nthen left'],
        ['Lee', ''],
      ]);
      expect(t.totalRows, 3);
      expect(t.rowsCut, isFalse);
    });

    test('TSV and a last line without a line break', () {
      final t = buildPreview('a.tsv', utf8.encode('a\tb\n1\t2'))! as TablePreview;
      expect(t.rows, [
        ['a', 'b'],
        ['1', '2'],
      ]);
    });

    test('rows and columns beyond the limits are counted, not kept', () {
      final text = List.generate(10, (i) => List.generate(6, (c) => '$i$c').join(',')).join('\n');
      final t = parseDelimited(text, maxRows: 3, maxCols: 4);
      expect(t.rows.length, 4); // the header and 3 rows
      expect(t.rows.first.length, 4);
      expect(t.totalRows, 10);
      expect(t.rowsCut, isTrue);
      expect(t.columnsCut, isTrue);
    });
  });

  group('opening in another app', () {
    late Directory tmp;
    setUp(() => tmp = Directory.systemTemp.createTempSync('pai_open_test'));
    tearDown(() => tmp.deleteSync(recursive: true));

    test('writes a private copy with a safe name and hands that path to the platform', () async {
      final system = _System();
      final opener = DocumentOpener(cacheRoot: () async => tmp, system: system);
      final outcome = await opener.open('doc_1', '../../etc/Q3 notes.pdf', [1, 2, 3]);
      expect(outcome, OpenOutcome.opened);
      final sep = Platform.pathSeparator;
      expect(system.opened, ['${tmp.path}${sep}pai_open${sep}doc_1${sep}Q3 notes.pdf']);
      expect(File(system.opened.single).readAsBytesSync(), [1, 2, 3]);
    });

    test('a type that can run code is refused before anything is written', () async {
      final system = _System();
      final opener = DocumentOpener(cacheRoot: () async => tmp, system: system);
      expect(await opener.open('doc_1', 'page.html', [1]), OpenOutcome.notAllowed);
      expect(system.opened, isEmpty);
      expect(Directory('${tmp.path}/pai_open').existsSync(), isFalse);
    });

    test('old copies are deleted on the next open, recent ones are kept', () async {
      var now = DateTime.now();
      final opener = DocumentOpener(cacheRoot: () async => tmp, system: _System(), now: () => now);
      await opener.open('old', 'a.pdf', [1]);
      now = now.add(const Duration(hours: 25));
      await opener.open('new', 'b.pdf', [2]);
      expect(Directory('${tmp.path}/pai_open/old').existsSync(), isFalse);
      expect(Directory('${tmp.path}/pai_open/new').existsSync(), isTrue);
    });

    test('the platform answer is passed on', () async {
      final opener = DocumentOpener(cacheRoot: () async => tmp, system: _System(OpenOutcome.noApp));
      expect(await opener.open('d', 'a.xyz', [1]), OpenOutcome.noApp);
    });

    test('safe file names', () {
      expect(safeFileName('a/b\\c.pdf'), 'c.pdf');
      expect(safeFileName('...hidden'), 'hidden');
      expect(safeFileName('re\u202Efdp.exe'), 're_fdp.exe');
      expect(safeFileName(''), 'file');
      final long = safeFileName('${'n' * 300}.docx');
      expect(long.length, 120);
      expect(long.endsWith('.docx'), isTrue);
    });
  });
}
