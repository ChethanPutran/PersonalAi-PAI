import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/device/device_switches.dart';
import 'package:pai_mobile/device/repositories/device_repository.dart';
import 'package:pai_mobile/home/home_overview.dart';
import 'package:pai_mobile/models/device.dart';
import 'package:pai_mobile/plugins/models/plugin_capability.dart';
import 'package:pai_mobile/tasks/task.dart';
import 'package:pai_mobile/ui/devices/devices_screen.dart';
import 'package:pai_mobile/ui/shell/pai_shell.dart';
import 'package:pai_mobile/ui/shell/pai_tab.dart';

import 'fakes.dart';
import 'golden_harness.dart';

/// The quiet Devices against the Devices / PhoneDevices boards: this device, the other devices, Desk Linux selected
/// with its overview and switches; the switches show what the server answers; the actions open on that device.
final _now = DateTime(2026, 11, 23, 14, 10);

class _Devices extends DeviceRepository {
  _Devices(this._list) : super(profileService: FakeProfileService());
  final List<DeviceInfo> _list;
  @override
  List<DeviceInfo> get devices => _list;
}

DeviceInfo _device(
  String id,
  String name,
  String platform,
  String type, {
  bool connected = true,
  bool current = false,
  String os = '',
  int capabilities = 0,
}) => DeviceInfo(
  id: id,
  name: name,
  appVersion: '1.0.0',
  runtimeVersion: '3.11',
  platform: platform,
  osVersion: os,
  architecture: 'x86_64',
  deviceType: type,
  status: connected ? 'online' : 'offline',
  connected: connected,
  isCurrent: current,
  lastSeen: _now.subtract(Duration(hours: connected ? 0 : 2)),
  capabilities: [for (var i = 0; i < capabilities; i++) PluginCapability(id: 'cap.$i')],
);

final _boardDevices = [
  _device('pixel-8', 'Pixel 8', 'android', 'phone', current: true, os: 'Android 15'),
  _device('desk-linux', 'Desk Linux', 'linux', 'desktop', os: 'Ubuntu 24.04', capabilities: 44),
  _device('home-server', 'Home server', 'linux', 'server', connected: false),
];

List<Task> _tasks() => [
  for (final (id, device) in [('t1', 'pixel-8'), ('t2', 'pixel-8'), ('t3', 'desk-linux')])
    Task(id: id, title: id, status: TaskStatus.running, capability: 'files.list', deviceId: device, createdAt: _now),
];

class _Switches implements DeviceSwitchesApi {
  final calls = <String>[];
  final values = <String, DeviceSwitches>{};

  @override
  Future<DeviceSwitches> load(String deviceId) async =>
      values[deviceId] ?? const DeviceSwitches(install: true, invoke: true);

  @override
  Future<DeviceSwitches> set(String deviceId, DeviceSwitch which, bool allow, DeviceSwitches current) async {
    calls.add('$deviceId ${which.name} $allow');
    final next = switch (which) {
      DeviceSwitch.install => current.copyWith(install: allow),
      DeviceSwitch.invoke => current.copyWith(invoke: allow),
      DeviceSwitch.terminal => current.copyWith(terminal: allow),
    };
    values[deviceId] = next;
    return next;
  }
}

void main() {
  setUpAll(loadPaiFonts);

  Future<(_Switches, List<String>)> pump(WidgetTester t, Size size, ThemeMode mode, {List<DeviceInfo>? devices}) async {
    final list = devices ?? _boardDevices;
    final overview = HomeOverview(
      loadTasks: () async => _tasks(),
      loadSessions: () async => const [],
      loadSchedules: () async => const [],
      deviceRepository: _Devices(list),
    );
    await overview.refresh();
    addTearDown(overview.dispose);
    final switches = _Switches();
    final opened = <String>[];
    await pumpHud(
      t,
      PaiShell(
        index: PaiTab.devices.index,
        onSelect: (_) {},
        onSignOut: () {},
        onHelp: () {},
        animateBackground: false,
        destinations: [for (final x in PaiTab.values) x == PaiTab.tasks ? x.destination.withBadge(1) : x.destination],
        body: DevicesScreen(
          repository: _Devices(list),
          overview: overview,
          onManage: () {},
          switches: switches,
          onAddDevice: () => opened.add('add'),
          onStartCloudServer: () => opened.add('cloud'),
          onOpenTerminal: (d) => opened.add('terminal ${d.id}'),
          onOpenLiveLog: (d) => opened.add('log ${d.id}'),
          onOpenCapabilities: (d) => opened.add('capabilities ${d.id}'),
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
    return (switches, opened);
  }

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    for (final (name, size) in [('desktop', const Size(1280, 800)), ('phone', const Size(390, 844))]) {
      testWidgets('devices, $name, ${mode.name}', (t) async {
        await pump(t, size, mode);
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_devices_${name}_${mode.name}');
      });
    }
  }

  testWidgets('desktop: the other online device is selected, with its overview and the server\'s switches', (t) async {
    await pump(t, const Size(1280, 800), ThemeMode.light);
    expect(find.byKey(const ValueKey('device-pane-desk-linux')), findsOneWidget);
    expect(find.text('Ubuntu 24.04 (x86_64)'), findsOneWidget);
    expect(find.text('1 task'), findsOneWidget);
    expect(find.text('44'), findsOneWidget);
    expect(find.text('Android phone · 2 running'), findsOneWidget);
    expect(find.text('Server · seen 2 h ago'), findsOneWidget);
  });

  testWidgets('desktop: a switch saves through the API; Terminal waits for its switch', (t) async {
    final (switches, opened) = await pump(t, const Size(1280, 800), ThemeMode.light);
    await t.tap(find.byKey(const Key('device-terminal')));
    expect(opened, isEmpty); // the terminal switch is off
    await t.tap(
      find.descendant(of: find.byKey(const Key('device-switch-terminal')), matching: find.byType(GestureDetector)),
    );
    await t.pump();
    expect(switches.calls, ['desk-linux terminal true']);
    await t.tap(find.byKey(const Key('device-terminal')));
    await t.tap(find.byKey(const Key('device-live-log')));
    await t.tap(find.byKey(const Key('device-capabilities')));
    expect(opened, ['terminal desk-linux', 'log desk-linux', 'capabilities desk-linux']);
  });

  testWidgets('desktop: picking another device shows its pane; Online hides the offline one', (t) async {
    await pump(t, const Size(1280, 800), ThemeMode.light);
    await t.tap(find.byKey(const Key('device-home-server')));
    await t.pump();
    expect(find.byKey(const ValueKey('device-pane-home-server')), findsOneWidget);
    await t.tap(find.byKey(const Key('devices-filter-online')));
    await t.pump();
    expect(find.byKey(const Key('device-home-server')), findsNothing);
  });

  testWidgets('phone: a device opens as its own page inside the tab, and back returns', (t) async {
    await pump(t, const Size(390, 844), ThemeMode.light);
    await t.tap(find.byKey(const Key('device-desk-linux')));
    for (var i = 0; i < 6; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    expect(find.byKey(const ValueKey('device-page-desk-linux')), findsOneWidget);
    await t.tap(find.byKey(const Key('device-back')));
    for (var i = 0; i < 6; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    expect(find.byKey(const ValueKey('device-page-desk-linux')), findsNothing);
  });

  for (final (name, size) in [('desktop', const Size(1280, 800)), ('phone', const Size(390, 844))]) {
    testWidgets('only this device: a card says what another device is for, $name', (t) async {
      final (_, opened) = await pump(t, size, ThemeMode.light, devices: [_boardDevices.first]);
      expect(find.byKey(const Key('devices-add-another')), findsOneWidget);
      expect(find.byKey(const Key('devices-add-row')), findsNothing);
      await t.ensureVisible(find.byKey(const Key('devices-add-another-button')));
      await t.tap(find.byKey(const Key('devices-add-another-button')));
      expect(opened, contains('add'));
      await expectGolden(t, 'quiet_devices_only_this_${name}_light');
    });
  }
}
