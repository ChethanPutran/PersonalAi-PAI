import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/home/saved_prompts_controller.dart';
import 'package:pai_mobile/ui/home/home_screen.dart';

import 'golden_harness.dart';

class _Api extends ApiClient {
  _Api(this.stored) : super(baseUrl: 'http://test', apiPrefix: '/api/v1');
  List<Map<String, dynamic>> stored;
  final calls = <String>[];

  @override
  Future<dynamic> get(String path, {Map<String, String>? query}) async => {'prompts': stored, 'count': stored.length};

  @override
  Future<dynamic> post(String path, Map<String, dynamic> body, {Map<String, String>? headers}) async {
    calls.add('POST $path');
    if (path == '/saved-prompts')
      stored = [
        {'id': 'new', 'title': body['text'], 'text': body['text']},
        ...stored,
      ];
    return {};
  }

  @override
  Future<dynamic> delete(String path) async {
    calls.add('DELETE $path');
    stored = [
      for (final p in stored)
        if (path != '/saved-prompts/${p['id']}') p,
    ];
    return null;
  }
}

void main() {
  setUpAll(loadPaiFonts);

  Future<(SavedPromptsController, _Api, List<String>)> open(WidgetTester t, List<Map<String, dynamic>> stored) async {
    final api = _Api(stored);
    final controller = SavedPromptsController(api: api);
    addTearDown(controller.dispose);
    await controller.load();
    final sent = <String>[];
    await pumpHud(t, HomeScreen(onSubmit: sent.add, savedPrompts: controller));
    return (controller, api, sent);
  }

  String input(WidgetTester t) => t.widget<TextField>(find.byKey(const Key('home-input'))).controller!.text;

  testWidgets('a saved prompt fills the input without sending, and is marked used', (t) async {
    final (_, api, sent) = await open(t, [
      {'id': 'a', 'title': 'Disk', 'text': 'Check disk space on my server.'},
    ]);
    final tile = find.byKey(const Key('saved-a'));
    await t.ensureVisible(tile);
    await t.pump();
    await t.tap(tile);
    await t.pump();
    expect(input(t), 'Check disk space on my server.');
    expect(sent, isEmpty);
    expect(api.calls, contains('POST /saved-prompts/a/used'));
  });

  testWidgets('the bookmark saves what is typed and the list shows it; an empty input saves nothing', (t) async {
    final (_, api, _) = await open(t, const []);
    expect(find.byKey(const Key('saved-prompts-empty')), findsOneWidget);
    await t.tap(find.byKey(const Key('home-save')));
    await t.pump();
    expect(api.calls, isEmpty, reason: 'nothing typed, nothing saved');
    await t.enterText(find.byKey(const Key('home-input')), 'Summarize my inbox.');
    await t.tap(find.byKey(const Key('home-save')));
    await t.pump();
    await t.pump();
    expect(api.calls, contains('POST /saved-prompts'));
    expect(find.byKey(const Key('saved-new')), findsOneWidget);
    expect(find.text('Saved.'), findsOneWidget);
  });

  testWidgets('delete removes the prompt', (t) async {
    await open(t, [
      {'id': 'a', 'title': 'Disk', 'text': 'Check disk space.'},
    ]);
    final button = find.byKey(const Key('saved-delete-a'));
    await t.ensureVisible(button);
    await t.pump();
    await t.tap(button);
    await t.pump();
    expect(find.byKey(const Key('saved-a')), findsNothing);
  });

  testWidgets('without a controller there is no save button and no section', (t) async {
    await pumpHud(t, HomeScreen(onSubmit: (_) {}));
    expect(find.byKey(const Key('home-save')), findsNothing);
    expect(find.byKey(const Key('saved-prompts')), findsNothing);
  });
}
