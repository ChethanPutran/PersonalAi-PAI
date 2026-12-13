import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/home/plugin_availability.dart';
import 'package:pai_mobile/home/starter_goals.dart';
import 'package:pai_mobile/plugins/builtin_plugins.dart';
import 'package:pai_mobile/ui/home/home_screen.dart';
import 'package:pai_mobile/ui/home/starter_gallery.dart';

import 'fakes.dart';
import 'golden_harness.dart';

class _Api extends ApiClient {
  _Api() : super(baseUrl: 'http://test', apiPrefix: '/api/v1');
}

BuiltinPluginsController _builtin({bool search = false}) =>
    BuiltinPluginsController(api: _Api())
      ..plugins = [BuiltinPlugin(id: 'web_search', name: 'Web search', description: '', enabled: search)];

const _goals = [
  StarterGoal('Remind me to stretch.'),
  StarterGoal('Search the web for news.', needs: ['web_search']),
  StarterGoal('Take a photo.', needs: ['camera']),
];

Widget _page(Widget child) => Scaffold(body: SingleChildScrollView(child: child));

void main() {
  setUpAll(loadPaiFonts);

  test('a built-in plugin is available only while its switch is on; a device plugin when enabled on a device', () {
    final off = PluginAvailability(builtin: _builtin());
    expect(off.isAvailable('web_search'), isFalse);
    expect(PluginAvailability(builtin: _builtin(search: true)).isAvailable('web_search'), isTrue);
    expect(off.isAvailable('anything'), isFalse, reason: 'unknown means not available, never assumed');
    final withManager = PluginAvailability(manager: FakePluginManager());
    expect(withManager.isAvailable('camera'), isTrue, reason: 'enabled on this device');
    expect(withManager.isAvailable('location'), isFalse, reason: 'listed but not enabled');
  });

  testWidgets('ready goals fill the input without sending; locked goals say what they need and open Capabilities', (
    t,
  ) async {
    final used = <String>[];
    var opened = 0;
    await pumpHud(
      t,
      _page(
        StarterGallery(
          availability: PluginAvailability(builtin: _builtin(), manager: FakePluginManager()),
          goals: _goals,
          onUse: used.add,
          onOpenCapabilities: () => opened++,
        ),
      ),
    );
    expect(find.byKey(const Key('starter-ready-Remind me to stretch.')), findsOneWidget);
    expect(find.byKey(const Key('starter-ready-Take a photo.')), findsOneWidget, reason: 'camera is enabled');
    expect(find.text('Needs Web search. Turn it on in Capabilities.'), findsOneWidget);
    await t.tap(find.text('Remind me to stretch.'));
    expect(used, ['Remind me to stretch.']);
    await t.tap(find.text('Search the web for news.'));
    expect(opened, 1);
    expect(used, hasLength(1), reason: 'a locked goal is not put into the input');
  });

  testWidgets('turning a built-in plugin on moves its goal from locked to ready', (t) async {
    final builtin = _builtin();
    await pumpHud(
      t,
      _page(
        StarterGallery(
          availability: PluginAvailability(builtin: builtin),
          goals: const [
            StarterGoal('Search the web for news.', needs: ['web_search']),
          ],
          onUse: (_) {},
          onOpenCapabilities: () {},
        ),
      ),
    );
    expect(find.byKey(const Key('starter-locked-Search the web for news.')), findsOneWidget);
    builtin.plugins = [const BuiltinPlugin(id: 'web_search', name: 'Web search', description: '', enabled: true)];
    builtin.notifyListeners();
    await t.pump();
    expect(find.byKey(const Key('starter-ready-Search the web for news.')), findsOneWidget);
  });

  testWidgets('on Home a ready goal lands in the input and nothing is submitted', (t) async {
    final sent = <String>[];
    await pumpHud(
      t,
      HomeScreen(
        onSubmit: sent.add,
        availability: PluginAvailability(builtin: _builtin(search: true)),
      ),
    );
    final tile = find.byKey(Key('starter-ready-${kStarterGoals[1].text}'));
    await t.ensureVisible(tile);
    await t.pump();
    await t.tap(tile);
    await t.pump();
    expect(t.widget<TextField>(find.byKey(const Key('home-input'))).controller!.text, kStarterGoals[1].text);
    expect(sent, isEmpty);
  });
}
