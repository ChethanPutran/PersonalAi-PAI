import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/models/device.dart';
import 'package:pai_mobile/plugins/models/plugin_capability.dart';
import 'package:pai_mobile/plugins/models/plugin_info.dart';
import 'package:pai_mobile/plugins/models/plugin_update.dart';
import 'package:pai_mobile/ui/plugins/plugin_test_screen.dart';
import 'package:pai_mobile/ui/shell/pai_shell.dart';
import 'package:pai_mobile/ui/shell/pai_tab.dart';

import '../permissions/fakes.dart';
import 'golden_harness.dart';

/// The quiet capability tester against the PluginTest / PhonePluginTest boards: device, plugin and capability at the
/// top, the parameters as labelled fields, Run, and the result (status, time, where it ran, the output) beside them
/// on desktop or under them on a phone. Running goes through the same server call as the HUD sheet.
final _now = DateTime(2026, 11, 23, 14, 10);

const _me = 'phone-1';

final _server = DeviceInfo(
  id: 'desk-1',
  name: 'Desk Linux',
  appVersion: '1',
  runtimeVersion: '1',
  platform: 'linux',
  osVersion: '6.8',
  architecture: 'x86_64',
  deviceType: 'desktop',
  status: 'online',
  connected: true,
);

const _plugin = PluginInfo(
  id: 'files',
  name: 'Files',
  version: '1.2.6',
  type: PluginLanguage.native,
  runtimeKind: RuntimeKind.device,
  runtimeSpec: PluginRuntimeSpec(kind: RuntimeKind.device, language: PluginLanguage.native, nativeModule: 'files'),
);

const _list = PluginCapability(
  id: 'files.list',
  description: 'List a folder',
  parameters: {
    'type': 'object',
    'required': ['path'],
    'properties': {
      'path': {'type': 'string', 'description': 'A folder inside the allowed folders.'},
      'include_hidden': {'type': 'boolean', 'description': 'Also list names starting with a dot.'},
    },
  },
);

const _stat = PluginCapability(
  id: 'files.stat',
  description: 'Size and dates of a file',
  parameters: {
    'type': 'object',
    'properties': {
      'path': {'type': 'string'},
    },
  },
);

class _Manager extends FakeTesterManager {
  _Manager(super.apiClient);
  @override
  PluginUpdate? updateFor(String pluginId, {String? deviceId}) => null;
}

void main() {
  setUpAll(loadPaiFonts);
  setUp(() => CapabilityTestSheet.debugTookOverride = const Duration(milliseconds: 412));
  tearDown(() => CapabilityTestSheet.debugTookOverride = null);

  Future<FakeApi> pump(WidgetTester t, Size size, ThemeMode mode, {bool run = false}) async {
    final api = FakeApi();
    api.routes['GET /auth/me'] = (_) => {'is_admin': true};
    api.routes['POST /devices/desk-1/invoke'] = (_) => {
      'task_id': 't-9',
      'status': 'completed',
      'result': {
        'path': '/home/me/projects',
        'entries': ['pai', 'notes', 'thesis'],
        'count': 3,
      },
    };
    await pumpHud(
      t,
      PaiShell(
        index: PaiTab.plugins.index,
        onSelect: (_) {},
        onSignOut: () {},
        onHelp: () {},
        animateBackground: false,
        destinations: [for (final x in PaiTab.values) x.destination],
        body: Navigator(
          onDidRemovePage: (_) {},
          pages: [
            const MaterialPage<void>(child: SizedBox()),
            MaterialPage<void>(
              child: PluginTestScreen(
                manager: _Manager(api),
                dispatcher: FakeDispatcher(),
                thisDeviceId: _me,
                plugin: _plugin,
                device: _server,
                remoteCapabilities: const [_list, _stat],
                permissions: fastService(api),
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
    if (run) {
      await t.enterText(find.byKey(const Key('tester-param-path')), '~/projects');
      await t.tap(find.byKey(const Key('tester-param-include_hidden')));
      await t.pump();
      await t.ensureVisible(find.byKey(const Key('tester-run')));
      await t.tap(find.byKey(const Key('tester-run')));
      for (var i = 0; i < 6; i++) {
        await t.pump(const Duration(milliseconds: 100));
      }
    }
    return api;
  }

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    for (final (name, size) in [('desktop', const Size(1280, 800)), ('phone', const Size(390, 844))]) {
      testWidgets('plugin test, $name, ${mode.name}', (t) async {
        await pump(t, size, mode, run: true);
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_plugin_test_${name}_${mode.name}');
      });
    }
  }

  testWidgets('before a run the result pane says what to do', (t) async {
    await pump(t, const Size(1280, 800), ThemeMode.light);
    expect(find.byKey(const Key('tester-no-result')), findsOneWidget);
    expect(find.text('Run one capability'), findsOneWidget);
    expect(find.textContaining(' required'), findsOneWidget);
  });

  testWidgets('Run sends the typed parameters to the device and shows the result', (t) async {
    final api = await pump(t, const Size(1280, 800), ThemeMode.light, run: true);
    final body = api.where('POST', '/devices/desk-1/invoke').single.body!;
    expect(body['capability'], 'files.list');
    expect(body['parameters'], {'path': '~/projects', 'include_hidden': true});
    expect(find.text('Completed'), findsOneWidget);
    expect(find.textContaining('Desk Linux'), findsWidgets);
    expect(find.textContaining('thesis'), findsOneWidget);
    expect(find.text('412 ms'), findsOneWidget);
  });

  testWidgets('Copy puts the output on the clipboard', (t) async {
    String? copied;
    t.binding.defaultBinaryMessenger.setMockMethodCallHandler(SystemChannels.platform, (call) async {
      if (call.method == 'Clipboard.setData') copied = (call.arguments as Map)['text'] as String?;
      return null;
    });
    addTearDown(() => t.binding.defaultBinaryMessenger.setMockMethodCallHandler(SystemChannels.platform, null));
    await pump(t, const Size(1280, 800), ThemeMode.light, run: true);
    await t.tap(find.byKey(const Key('tester-copy')));
    await t.pump();
    expect(copied, contains('"thesis"'));
  });

  testWidgets('picking another capability shows its parameters', (t) async {
    await pump(t, const Size(1280, 800), ThemeMode.light);
    await t.tap(find.byKey(const ValueKey('tester-capability-files-files.list')));
    await t.pumpAndSettle();
    await t.tap(find.text('files.stat').last);
    await t.pumpAndSettle();
    expect(find.byKey(const Key('tester-param-include_hidden')), findsNothing);
    expect(find.byKey(const Key('tester-param-path')), findsOneWidget);
  });
}
