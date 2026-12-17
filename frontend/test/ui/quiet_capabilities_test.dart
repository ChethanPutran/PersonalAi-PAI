import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/models/device.dart';
import 'package:pai_mobile/plugins/builtin_plugins.dart';
import 'package:pai_mobile/plugins/models/catalog_response.dart';
import 'package:pai_mobile/plugins/models/plugin_capability.dart';
import 'package:pai_mobile/plugins/models/plugin_info.dart';
import 'package:pai_mobile/plugins/models/plugin_update.dart';
import 'package:pai_mobile/plugins/plugin_manager.dart';
import 'package:pai_mobile/ui/plugins/plugins_screen.dart';
import 'package:pai_mobile/ui/shell/pai_shell.dart';
import 'package:pai_mobile/ui/shell/pai_tab.dart';

import 'fakes.dart';
import 'golden_harness.dart';

/// The quiet Capabilities against the Capabilities / PhoneCapabilities boards: built-ins with switches, one group
/// per device, Files selected with what it can do (how each capability asks, its risk) and its actions.
final _now = DateTime(2026, 11, 23, 14, 10);

class _Api extends ApiClient {
  _Api() : super(baseUrl: 'http://test', apiPrefix: '/api/v1');
  final posts = <String>[];
  final enabled = {'web_search', 'maps', 'notes'};

  @override
  Future<dynamic> get(String path, {Map<String, String>? query}) async => {
    'plugins': [
      for (final (id, name, d) in const [
        ('web_search', 'Web search', 'Auto: DuckDuckGo, then SearXNG. Searches the web for you.'),
        ('maps', 'Maps', 'OpenStreetMap. Places, routes and times.'),
        ('notes', 'Notes', 'Your own notes, kept on the server.'),
        ('documents', 'Documents', 'Read, summarize and ask about uploads.'),
        ('agent', 'Agent', 'Works step by step.'),
      ])
        {'id': id, 'name': name, 'description': d, 'builtin': true, 'enabled': enabled.contains(id)},
    ],
  };

  @override
  Future<dynamic> post(String path, Map<String, dynamic> body, {Map<String, String>? headers}) async {
    posts.add(path);
    return {};
  }
}

PluginInfo _p(
  String id,
  String name,
  String version,
  List<String> caps, {
  String description = '',
  List<String> perms = const [],
}) => PluginInfo(
  id: id,
  name: name,
  version: version,
  description: description,
  type: PluginLanguage.native,
  runtimeKind: RuntimeKind.device,
  runtimeSpec: const PluginRuntimeSpec(kind: RuntimeKind.device, language: PluginLanguage.native, nativeModule: 'x'),
  capabilities: caps,
  permissions: perms,
);

final _files = _p(
  'files',
  'Files',
  '1.2.6',
  ['files.list', 'files.read', 'files.write', 'files.delete'],
  description:
      'Lists, reads, writes and moves files inside the folders you allow in its settings. System and secret folders '
      'are always out of reach.',
  perms: ['files in allowed folders'],
);
final _shell = _p('shell', 'Shell', '1.0.4', ['shell.exec']);
final _computer = _p('computer_control', 'Computer control', '1.0.0', ['computer.observe']);
final _camera = _p('camera', 'Camera', '2.0.1', ['camera.capture']);
final _notifications = _p('notifications', 'Notifications', '1.3.0', ['notification.send']);
final _clipboard = _p('clipboard', 'Clipboard', '1.0.0', ['clipboard.read']);

DeviceInfo _dev(String id, String name, String platform, String type, {bool current = false}) => DeviceInfo(
  id: id,
  name: name,
  appVersion: '1.0.0',
  runtimeVersion: '1.0.0',
  platform: platform,
  osVersion: '',
  architecture: 'x86_64',
  deviceType: type,
  status: 'online',
  connected: true,
  isCurrent: current,
);

final _desk = _dev('desk-linux', 'Desk Linux', 'linux', 'desktop');
final _pixel = _dev('pixel-8', 'Pixel 8', 'android', 'mobile');

/// The desktop board is drawn from Desk Linux, the phone board from the Pixel: "this device" differs.
class _Manager extends ChangeNotifier implements PluginManager {
  _Manager({required this.phone});
  final bool phone;
  final enabledHere = <String>{};
  final installedHere = <String>{};
  final enabledThere = <String>{};
  final installedThere = <String>{};
  final toggles = <String>[];
  RemoteOp computerOp = const RemoteOp(phase: RemotePhase.installing, stage: 'verifying');

  late final List<PluginInfo> _here = phone
      ? [_camera, _notifications, _clipboard]
      : [_files, _shell, _computer, _clipboard];
  late final List<PluginInfo> _there = phone ? [_files, _shell, _computer] : [_camera, _notifications];
  String get _otherId => phone ? 'desk-linux' : 'pixel-8';

  @override
  String get deviceId => phone ? 'pixel-8' : 'desk-linux';
  @override
  List<PluginInfo> get thisDevicePlugins => _here;
  @override
  List<OtherDeviceGroup> get otherDeviceGroups => [OtherDeviceGroup(deviceId: _otherId, plugins: _there)];
  @override
  bool isInstalled(String id) => installedHere.contains(id);
  @override
  bool isEnabled(String id) => enabledHere.contains(id);
  @override
  bool isInstalledOnDevice(String id, String deviceId) => installedThere.contains(id);
  @override
  bool isEnabledOnDevice(String id, String deviceId) => enabledThere.contains(id);
  @override
  RemoteOp remoteStateFor(String deviceId, String id) => id == 'computer_control' ? computerOp : const RemoteOp();
  @override
  String? installedVersion(String id) => _here.where((p) => p.id == id).firstOrNull?.version;
  @override
  PluginUpdate? updateFor(String id, {String? deviceId}) {
    final p = [..._here, ..._there].firstWhere((x) => x.id == id);
    return PluginUpdate(
      pluginId: id,
      installedVersion: p.version,
      latestVersion: id == 'shell' ? '1.0.5' : p.version,
      updateAvailable: id == 'shell',
    );
  }

  @override
  bool? hasSettingsKnown(String targetDeviceId, String pluginId) => pluginId == 'files';
  @override
  Future<List<PluginCapability>> remoteCapabilities(String targetDeviceId, String pluginId) async => [
    if (pluginId == 'files')
      for (final (id, risk, ask) in const [
        ('files.list', 'low', false),
        ('files.read', 'low', false),
        ('files.write', 'medium', true),
        ('files.delete', 'high', true),
      ])
        PluginCapability(id: id, description: '', requireConfirmation: ask, risk: risk),
  ];
  @override
  Future<void> enable(String id) async => toggles.add('enable $id');
  @override
  Future<void> disable(String id) async => toggles.add('disable $id');
  @override
  Future<void> enableOnDevice(String id, String deviceId) async => toggles.add('enable $id on $deviceId');
  @override
  Future<void> disableOnDevice(String id, String deviceId) async => toggles.add('disable $id on $deviceId');
  @override
  Future<void> loadCatalog({Duration? maxAge}) async {}

  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

_Manager _board({required bool phone}) {
  final m = _Manager(phone: phone);
  if (phone) {
    m.installedHere.addAll(['camera', 'notifications']);
    m.enabledHere.add('camera');
    m.installedThere.addAll(['files', 'shell']);
    m.enabledThere.addAll(['files', 'shell']);
  } else {
    m.installedHere.addAll(['files', 'shell']);
    m.enabledHere.addAll(['files', 'shell']);
    m.installedThere.addAll(['camera', 'notifications']);
    m.enabledThere.add('camera');
  }
  return m;
}

void main() {
  setUpAll(loadPaiFonts);

  Future<(_Manager, _Api)> pump(WidgetTester t, Size size, ThemeMode mode) async {
    final phone = size.width < 720;
    final manager = _board(phone: phone);
    final api = _Api();
    final builtins = BuiltinPluginsController(api: api);
    addTearDown(builtins.dispose);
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
            if (phone) const MaterialPage<void>(child: SizedBox()),
            MaterialPage<void>(
              child: PluginsScreen(
                manager: manager,
                deviceRepository: FakeDeviceRepository([_desk, _pixel]),
                thisDevice: phone ? _pixel : _desk,
                builtinPlugins: builtins,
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
    return (manager, api);
  }

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    for (final (name, size) in [('desktop', const Size(1280, 800)), ('phone', const Size(390, 844))]) {
      testWidgets('capabilities, $name, ${mode.name}', (t) async {
        await pump(t, size, mode);
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_capabilities_${name}_${mode.name}');
      });
    }
  }

  testWidgets('desktop: Files is selected with how each capability asks and its risk', (t) async {
    await pump(t, const Size(1280, 800), ThemeMode.light);
    expect(find.byKey(const ValueKey('plugin-pane-desk-linux/files')), findsOneWidget);
    expect(find.text('Desk Linux · version 1.2.6'), findsOneWidget);
    expect(find.text('Asks every time'), findsOneWidget);
    expect(find.text('High'), findsOneWidget);
    expect(find.text('Update to 1.0.5'), findsOneWidget);
    expect(find.text('Verifying'), findsOneWidget);
  });

  testWidgets('desktop: a built-in switch and the plugin switch go to the server', (t) async {
    final (manager, api) = await pump(t, const Size(1280, 800), ThemeMode.light);
    await t.tap(find.byKey(const Key('builtin-switch-documents')));
    await t.pump();
    expect(api.posts, ['/plugins/documents/enable']);
    await t.tap(find.byKey(const Key('plugin-pixel-8-camera')));
    await t.pump();
    expect(find.text('Pixel 8 · version 2.0.1'), findsOneWidget);
    await t.tap(find.byKey(const Key('plugin-switch')));
    await t.pump();
    expect(manager.toggles, ['disable camera on pixel-8']);
  });

  testWidgets('desktop: Available lists what is not installed, with Install', (t) async {
    await pump(t, const Size(1280, 800), ThemeMode.light);
    await t.tap(find.byKey(const Key('caps-available')));
    await t.pump();
    expect(find.byKey(const Key('install-desk-linux-clipboard')), findsOneWidget);
    expect(find.byKey(const Key('install-desk-linux-computer_control')), findsOneWidget);
    expect(find.byKey(const Key('builtin-capabilities')), findsNothing);
    await t.enterText(find.byKey(const Key('caps-search')), 'clip');
    await t.pump();
    expect(find.byKey(const Key('install-desk-linux-computer_control')), findsNothing);
  });

  testWidgets('phone: a plugin opens as its own page; back returns', (t) async {
    await pump(t, const Size(390, 844), ThemeMode.light);
    await t.scrollUntilVisible(
      find.byKey(const Key('plugin-desk-linux-files')),
      200,
      scrollable: find.byType(Scrollable).first,
    );
    await t.tap(find.byKey(const Key('plugin-desk-linux-files')));
    for (var i = 0; i < 4; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    expect(find.byKey(const ValueKey('plugin-page-desk-linux/files')), findsOneWidget);
    await t.tap(find.byKey(const Key('plugin-back')));
    for (var i = 0; i < 10; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    expect(find.byKey(const ValueKey('plugin-page-desk-linux/files')), findsNothing);
  });

  testWidgets('desktop: an available plugin row opens it beside the list', (t) async {
    await pump(t, const Size(1280, 800), ThemeMode.light);
    await t.tap(find.byKey(const Key('caps-available')));
    await t.pump();
    final first = find.byKey(const ValueKey('plugin-pane-desk-linux/clipboard'));
    final second = find.byKey(const ValueKey('plugin-pane-desk-linux/computer_control'));
    expect(first.evaluate().length + second.evaluate().length, 1, reason: 'one plugin is open beside the list');
    final target = first.evaluate().isEmpty ? 'clipboard' : 'computer_control';
    await t.tap(find.byKey(Key('plugin-desk-linux-$target')));
    await t.pump();
    expect(find.byKey(ValueKey('plugin-pane-desk-linux/$target')), findsOneWidget);
  });

  testWidgets('phone: an available plugin row opens its page', (t) async {
    await pump(t, const Size(390, 844), ThemeMode.light);
    await t.tap(find.byKey(const Key('caps-available')));
    await t.pump();
    await t.tap(find.byKey(const Key('plugin-desk-linux-computer_control')));
    for (var i = 0; i < 4; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    expect(find.byKey(const ValueKey('plugin-page-desk-linux/computer_control')), findsOneWidget);
  });
}
