import 'dart:typed_data';

import 'package:cross_file/cross_file.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/chat/dropped_files.dart';
import 'package:pai_mobile/ui/chat/chat_drop_zone.dart';

XFile _f(String name, [int size = 4]) => XFile.fromData(Uint8List(size), name: name, path: name);

void main() {
  test('supported files are read, the rest are reported with a reason', () async {
    final r = await readDropped([_f('notes.TXT'), _f('photo.png'), _f('noext'), _f('report.pdf')], room: 5);
    expect(r.files.map((f) => f.name), ['notes.TXT', 'report.pdf']);
    expect(r.skipped, hasLength(2));
    expect(r.skipped.first, contains('photo.png'));
    expect(r.skipped.first, contains('not supported'));
  });

  test('only as many as there is room for', () async {
    final r = await readDropped([_f('a.txt'), _f('b.txt'), _f('c.txt')], room: 2);
    expect(r.files.map((f) => f.name), ['a.txt', 'b.txt']);
    expect(r.skipped.single, contains('c.txt'));
  });

  test('no room at all attaches nothing', () async {
    final r = await readDropped([_f('a.txt')], room: 0);
    expect(r.files, isEmpty);
    expect(r.skipped, hasLength(1));
  });

  test('a file over the size limit is skipped', () async {
    final r = await readDropped([_f('big.txt', 100)], room: 5, maxBytes: 50);
    expect(r.files, isEmpty);
    expect(r.skipped.single, contains('25 MB'));
  });

  testWidgets('the drop zone shows its child and no hint until files are over it', (t) async {
    await t.pumpWidget(
      MaterialApp(
        home: ChatDropZone(onFiles: (_) {}, child: const Text('chat')),
      ),
    );
    expect(find.text('chat'), findsOneWidget);
    expect(find.byKey(const Key('drop-hint')), findsNothing);
  });
}
