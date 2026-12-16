import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/home/plugin_availability.dart';
import 'package:pai_mobile/home/prompt_template.dart';
import 'package:pai_mobile/home/saved_prompts_controller.dart';
import 'package:pai_mobile/ui/home/home_screen.dart';
import 'package:pai_mobile/ui/home/saved_prompts_page.dart';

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

  @override
  Future<dynamic> delete(String path, {Map<String, dynamic>? body}) async {
    calls.add('DELETE $path');
    return {};
  }
}

const _desktop = Size(1280, 860);

void main() {
  setUpAll(loadPaiFonts);

  Future<(_Api, SavedPromptsController)> controllerWith(List<Map<String, dynamic>> stored) async {
    final api = _Api(stored);
    final controller = SavedPromptsController(api: api);
    addTearDown(controller.dispose);
    await controller.load();
    return (api, controller);
  }

  final remind = {'id': 'r', 'title': 'Remind', 'text': 'Remind me to {task} every {day} at {time}.'};
  final disk = {'id': 'd', 'title': 'Disk', 'text': 'How much disk space is left on my server?'};

  test('segments cut a prompt into plain text and blanks, escaped braces kept as text', () {
    final parts = PromptTemplate.parse('Use {{x}} on {server} now').segments;
    expect(parts.map((p) => (p.text, p.blank)).toList(), [('Use {x} on ', false), ('server', true), (' now', false)]);
  });

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    testWidgets('desktop: saved prompts with blank chips beside Try asking ($mode)', (t) async {
      final (_, controller) = await controllerWith([remind, disk]);
      await pumpHud(
        t,
        SavedPromptsPage(controller: controller, onUse: (_) {}, availability: PluginAvailability()),
        size: _desktop,
        mode: mode,
        look: AppLook.quiet,
      );
      expect(find.text('Prompts'), findsOneWidget);
      expect(find.text('Saved prompts'), findsOneWidget);
      expect(find.text('{task}'), findsOneWidget);
      expect(find.text('Delete'), findsNWidgets(2));
      expect(find.text('Try asking'), findsOneWidget);
      expect(find.textContaining('Turn it on in Capabilities.'), findsWidgets);
      expect(t.takeException(), isNull);
    });
  }

  testWidgets('desktop: filling the blanks shows counters and the request, then uses it and records the use', (
    t,
  ) async {
    final (api, controller) = await controllerWith([remind]);
    final used = <String>[];
    await pumpHud(
      t,
      SavedPromptsPage(controller: controller, onUse: used.add),
      size: _desktop,
      look: AppLook.quiet,
    );
    await t.tap(find.byKey(const Key('saved-r')));
    await t.pumpAndSettle();
    expect(find.text('Fill in the blanks'), findsOneWidget);
    expect(find.text('Use puts the request in the box on Home; nothing runs until you send it.'), findsOneWidget);
    await t.tap(find.byKey(const Key('param-use')));
    await t.pump();
    expect(used, isEmpty, reason: 'Use stays off until every blank is filled');
    await t.enterText(find.byKey(const Key('param-task')), 'drink water');
    await t.enterText(find.byKey(const Key('param-day')), 'weekday');
    await t.enterText(find.byKey(const Key('param-time')), '10 am');
    await t.pump();
    expect(find.text('11 / 500'), findsOneWidget);
    expect(find.text('Remind me to drink water every weekday at 10 am.'), findsOneWidget);
    await t.tap(find.byKey(const Key('param-use')));
    await t.pumpAndSettle();
    expect(used, ['Remind me to drink water every weekday at 10 am.']);
    expect(api.calls, contains('POST /saved-prompts/r/used'));
  });

  testWidgets('desktop: Delete removes a prompt', (t) async {
    final (api, controller) = await controllerWith([remind, disk]);
    await pumpHud(
      t,
      SavedPromptsPage(controller: controller, onUse: (_) {}),
      size: _desktop,
      look: AppLook.quiet,
    );
    await t.tap(find.byKey(const Key('saved-delete-d')));
    await t.pumpAndSettle();
    expect(api.calls, ['DELETE /saved-prompts/d']);
    expect(find.byKey(const Key('saved-d')), findsNothing);
  });

  testWidgets('phone: blanks in brackets, the fill-in is a sheet, swiping left deletes', (t) async {
    final (api, controller) = await controllerWith([remind, disk]);
    final used = <String>[];
    await pumpHud(
      t,
      SavedPromptsPage(controller: controller, onUse: used.add),
      mode: ThemeMode.light,
      look: AppLook.quiet,
    );
    expect(find.text('Remind me to [task] every [day] at [time].'), findsOneWidget);
    await t.tap(find.byKey(const Key('saved-r')));
    await t.pumpAndSettle();
    expect(find.byType(BottomSheet), findsOneWidget);
    await t.tap(find.text('Cancel'));
    await t.pumpAndSettle();
    expect(used, isEmpty);
    await t.drag(find.byKey(const Key('saved-d')), const Offset(-500, 0));
    await t.pumpAndSettle();
    expect(api.calls, ['DELETE /saved-prompts/d']);
    expect(find.byKey(const Key('saved-d')), findsNothing);
    expect(t.takeException(), isNull);
  });

  testWidgets('phone Home: the bookmark opens the saved prompts while the box is empty, and saves otherwise', (
    t,
  ) async {
    final (_, controller) = await controllerWith([disk]);
    final submitted = <String>[];
    await pumpHud(
      t,
      HomeScreen(onSubmit: submitted.add, savedPrompts: controller),
      mode: ThemeMode.light,
      look: AppLook.quiet,
    );
    await t.pump();
    final save = find.byKey(const Key('home-save'));
    expect(find.descendant(of: save, matching: find.byTooltip('Saved prompts')), findsOneWidget);
    await t.tap(save);
    await t.pumpAndSettle();
    expect(find.byKey(const Key('saved-prompts-page')), findsOneWidget);
    await t.tap(find.byKey(const Key('saved-d')));
    await t.pumpAndSettle();
    expect(find.byKey(const Key('saved-prompts-page')), findsNothing);
    final field = t.widget<TextField>(find.byKey(const Key('home-input')));
    expect(field.controller!.text, 'How much disk space is left on my server?');
    expect(find.byTooltip('Save this request'), findsOneWidget);
    expect(submitted, isEmpty, reason: 'nothing is sent by choosing a prompt');
  });
}
