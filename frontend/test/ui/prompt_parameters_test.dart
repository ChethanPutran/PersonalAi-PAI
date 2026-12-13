import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/home/saved_prompts_controller.dart';
import 'package:pai_mobile/ui/home/saved_prompts_section.dart';

import 'golden_harness.dart';

class _Api extends ApiClient {
  _Api(this.stored) : super(baseUrl: 'http://test', apiPrefix: '/api/v1');
  final List<Map<String, dynamic>> stored;
  final calls = <String>[];

  @override
  Future<dynamic> get(String path, {Map<String, String>? query}) async => {'prompts': stored, 'count': stored.length};

  @override
  Future<dynamic> post(String path, Map<String, dynamic> body, {Map<String, String>? headers}) async {
    calls.add('POST $path');
    return {};
  }
}

void main() {
  setUpAll(loadPaiFonts);

  Future<(_Api, List<String>)> open(WidgetTester t, String text) async {
    final api = _Api([
      {'id': 'a', 'title': 'Disk', 'text': text},
    ]);
    final controller = SavedPromptsController(api: api);
    addTearDown(controller.dispose);
    await controller.load();
    final used = <String>[];
    await pumpHud(
      t,
      Scaffold(
        body: SingleChildScrollView(
          child: SavedPromptsSection(controller: controller, onUse: used.add),
        ),
      ),
    );
    return (api, used);
  }

  testWidgets('a prompt with blanks asks for them, then uses the finished text and records the use', (t) async {
    final (api, used) = await open(t, 'Check disk space on {server}.');
    await t.tap(find.byKey(const Key('saved-a')));
    await t.pumpAndSettle();
    expect(find.text('Fill in the blanks'), findsOneWidget);
    expect(t.widget<FilledButton>(find.byKey(const Key('param-use'))).onPressed, isNull, reason: 'blank not filled');
    await t.enterText(find.byKey(const Key('param-server')), ' nas-1 ');
    await t.pump();
    await t.tap(find.byKey(const Key('param-use')));
    await t.pumpAndSettle();
    expect(used, ['Check disk space on nas-1.']);
    expect(api.calls, contains('POST /saved-prompts/a/used'));
  });

  testWidgets('cancelling changes nothing and does not record a use', (t) async {
    final (api, used) = await open(t, 'Check disk space on {server}.');
    await t.tap(find.byKey(const Key('saved-a')));
    await t.pumpAndSettle();
    await t.tap(find.text('Cancel'));
    await t.pumpAndSettle();
    expect(used, isEmpty);
    expect(api.calls, isEmpty);
  });

  testWidgets('a prompt without blanks goes straight to the input as before', (t) async {
    final (_, used) = await open(t, 'Check disk space.');
    await t.tap(find.byKey(const Key('saved-a')));
    await t.pumpAndSettle();
    expect(find.text('Fill in the blanks'), findsNothing);
    expect(used, ['Check disk space.']);
  });
}
