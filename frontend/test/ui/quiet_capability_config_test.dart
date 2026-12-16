import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/plugins/models/device_plugin.dart';
import 'package:pai_mobile/plugins/models/plugin_capability.dart';
import 'package:pai_mobile/plugins/models/plugin_info.dart';
import 'package:pai_mobile/plugins/plugin_manager.dart';
import 'package:pai_mobile/plugins/plugin_registry.dart';
import 'package:pai_mobile/plugins/plugin_service.dart';
import 'package:pai_mobile/ui/plugins/capability_config_screen.dart';
import 'package:pai_mobile/ui/shell/pai_shell.dart';
import 'package:pai_mobile/ui/shell/pai_tab.dart';

import 'golden_harness.dart';

/// The quiet capability configuration against the CapabilityConfig / PhoneCapabilityConfig boards: each capability
/// with its switch, the first open with its parameters (name, type, default, the value, its description); Save sends
/// the same snapshot as the HUD screen.
final _now = DateTime(2026, 11, 23, 14, 10);

final _files = PluginInfo(
  id: 'files_server',
  name: 'Files (server)',
  version: '1.2.6',
  type: PluginLanguage.python,
  runtimeKind: RuntimeKind.device,
  runtimeSpec: const PluginRuntimeSpec(kind: RuntimeKind.device, language: PluginLanguage.python, nativeModule: 'x'),
);

PluginCapability _cap(String id, String description, [Map<String, dynamic> props = const {}]) => PluginCapability(
  id: id,
  description: description,
  requireConfirmation: false,
  parameters: {'type': 'object', 'properties': props},
);

final _caps = [
  _cap('files.list', 'List a folder inside the allowed folders.', {
    'path': {'type': 'string', 'description': 'The file or folder, absolute or relative to the first allowed folder.'},
    'recursive': {'type': 'boolean', 'default': false, 'description': 'Include everything inside sub-folders too.'},
    'limit': {'type': 'integer', 'default': 500, 'description': 'Largest number of entries to return.'},
  }),
  _cap('files.read', 'Read a file as text, at most 1 MB unless asked for less.'),
  _cap('files.write', 'Write text to a file, replacing it or adding to the end.'),
  _cap('files.delete', 'Delete a file or folder. Use recursive for a folder that is not empty.'),
  _cap('files.stat', 'Size, type and times of one known path.'),
];

class _Service implements PluginService {
  @override
  final registry = PluginRegistry()..add(DevicePlugin(info: _files, capabilities: _caps));
  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

class _Manager extends ChangeNotifier implements PluginManager {
  @override
  final PluginService service = _Service();
  Map<String, Map<String, dynamic>>? saved;
  @override
  Future<Map<String, Map<String, dynamic>>> loadCapabilityConfig(String pluginId) async => {
    'files.delete': {'enabled': false},
  };
  @override
  Future<void> saveCapabilityConfig(String pluginId, Map<String, Map<String, dynamic>> capabilities) async =>
      saved = capabilities;
  @override
  String? installedVersion(String pluginId) => '1.2.6';
  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

void main() {
  setUpAll(loadPaiFonts);

  Future<_Manager> pump(WidgetTester t, Size size, ThemeMode mode) async {
    final manager = _Manager();
    await pumpHud(
      t,
      PaiShell(
        index: PaiTab.plugins.index,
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
              child: CapabilityConfigScreen(manager: manager, plugin: _files, deviceName: 'Home server'),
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
    return manager;
  }

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    for (final (name, size) in [('desktop', const Size(1280, 800)), ('phone', const Size(390, 844))]) {
      testWidgets('capability config, $name, ${mode.name}', (t) async {
        await pump(t, size, mode);
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_capability_config_${name}_${mode.name}');
      });
    }
  }

  testWidgets('a saved switch-off loads; edits and switches are saved together', (t) async {
    final manager = await pump(t, const Size(1280, 800), ThemeMode.light);
    expect(find.byKey(const Key('config-param-files.list-limit')), findsOneWidget);
    expect(find.byKey(const Key('config-param-files.read-path')), findsNothing);
    await t.enterText(find.byKey(const Key('config-files.list-limit')), '50');
    await t.tap(find.byKey(const Key('config-files.list-recursive')));
    await t.tap(find.byKey(const Key('config-switch-files.stat')));
    await t.pump();
    await t.tap(find.byKey(const Key('config-save')));
    await t.pump();
    final saved = manager.saved!;
    expect(saved['files.list']!['params'], {'path': null, 'recursive': true, 'limit': 50});
    expect(saved['files.delete']!['enabled'], isFalse);
    expect(saved['files.stat']!['enabled'], isFalse);
    expect(saved['files.read']!['enabled'], isTrue);
  });

  testWidgets('a row opens and closes its parameters', (t) async {
    await pump(t, const Size(1280, 800), ThemeMode.light);
    await t.tap(find.byKey(const Key('config-open-files.list')));
    await t.pump();
    expect(find.byKey(const Key('config-param-files.list-limit')), findsNothing);
  });
}
