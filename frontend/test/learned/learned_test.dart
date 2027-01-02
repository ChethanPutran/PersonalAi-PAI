// "What PAI has learned" in the app (PAI-MEM-014): shown, and forgotten one by one or all at once, in both looks.
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/learned/learned_api.dart';
import 'package:pai_mobile/ui/learned/learned_section.dart';
import 'package:pai_mobile/ui/learned/name_questions.dart';

import '../ui/golden_harness.dart';

class _Api extends LearnedApi {
  _Api() : super(ApiClient(baseUrl: 'http://test'));

  List<LearnedItem> items = const [LearnedItem(kind: 'lesson', id: 'a', text: 'docker.logs looks with docker.ps')];
  var forgotAll = false;
  final answers = <String>[];

  @override
  Future<List<({String id, String text})>> proposals() async => const [(id: 'p', text: 'Remember that web is web-1?')];

  @override
  Future<void> remember(String id) async => answers.add('yes $id');

  @override
  Future<List<LearnedItem>> list() async => items;

  @override
  Future<void> forget(LearnedItem item) async => items = [
    for (final i in items)
      if (i.id != item.id) i,
  ];

  @override
  Future<void> forgetAll() async => forgotAll = true;
}

void main() {
  testWidgets('a name is stored only when Remember is pressed', (t) async {
    final api = _Api();
    await pumpHud(
      t,
      Scaffold(body: NameQuestions(api: api)),
      look: AppLook.quiet,
    );
    await t.pump();
    expect(api.answers, isEmpty);
    await t.tap(find.text('Remember'));
    await t.pump();
    expect(api.answers, ['yes p']);
    expect(find.byKey(const Key('name-p')), findsNothing);
  });

  for (final look in [AppLook.quiet, AppLook.hud]) {
    testWidgets('an entry is forgotten; forgetting all asks first (${look.name})', (t) async {
      final api = _Api();
      await pumpHud(
        t,
        Scaffold(
          body: ListView(children: [LearnedSection(api: api)]),
        ),
        look: look,
      );
      await t.pump();
      await t.tap(find.text('Forget all'));
      for (var i = 0; i < 4; i++) {
        await t.pump(const Duration(milliseconds: 300));
      }
      expect(api.forgotAll, isFalse);
      await t.tap(find.text('Cancel'));
      for (var i = 0; i < 4; i++) {
        await t.pump(const Duration(milliseconds: 300));
      }
      await t.tap(find.text('Forget'));
      await t.pump();
      await t.pump();
      expect(find.text('Nothing learned yet.'), findsOneWidget);
      expect(api.forgotAll, isFalse);
    });
  }
}
