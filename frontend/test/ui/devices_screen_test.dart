import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/device/repositories/device_repository.dart';
import 'package:pai_mobile/home/home_overview.dart';
import 'package:pai_mobile/models/device.dart';
import 'package:pai_mobile/plugins/device_capabilities.dart';
import 'package:pai_mobile/tasks/task.dart';
import 'package:pai_mobile/ui/devices/devices_screen.dart';

import '../tasks/helpers.dart';
import 'fakes.dart';
import 'golden_harness.dart';

class _Devices extends DeviceRepository {
  _Devices(this._list) : super(profileService: FakeProfileService());
  final List<DeviceInfo> _list;
  @override
  List<DeviceInfo> get devices => _list;
}

void main() {
  setUpAll(loadPaiFonts);

  Future<List<String>> open(
    WidgetTester t,
    List<DeviceInfo> devices, {
    List<Task> tasks = const [],
    DeviceCapabilitiesLoader? loadCapabilities,
  }) async {
    final calls = <String>[];
    final overview = HomeOverview(
      loadTasks: () async => tasks,
      loadSessions: () async => const [],
      loadSchedules: () async => const [],
      deviceRepository: _Devices(devices),
    );
    addTearDown(overview.dispose);
    await overview.refresh();
    await pumpHud(
      t,
      DevicesScreen(
        repository: _Devices(devices),
        overview: overview,
        onManage: () => calls.add('manage'),
        loadCapabilities: loadCapabilities,
      ),
    );
    return calls;
  }

  testWidgets('no devices says so', (t) async {
    await open(t, const []);
    expect(find.byKey(const Key('devices-empty')), findsOneWidget);
  });

  testWidgets('each device shows its real state, including connecting and error', (t) async {
    await open(t, [
      device('a', 'Laptop', 'linux'),
      device('b', 'Phone', 'android', connected: false),
      device('c', 'Box', 'linux', connected: false).copyWith(status: 'connecting'),
      device('d', 'Pi', 'linux', connected: false).copyWith(status: 'error'),
    ]);
    expect(find.text('ONLINE'), findsOneWidget);
    expect(find.text('OFFLINE'), findsOneWidget);
    expect(find.text('CONNECTING'), findsOneWidget);
    expect(find.text('ERROR'), findsOneWidget);
  });

  testWidgets('a card counts the tasks running on that device only', (t) async {
    await open(t, [device('pixel-8', 'Pixel 8', 'android'), device('other', 'Other', 'linux')], tasks: [mk('a')]);
    expect(find.textContaining('1 running'), findsOneWidget);
  });

  testWidgets('Manage goes to Settings', (t) async {
    final calls = await open(t, [device('a', 'Laptop', 'linux')]);
    await t.tap(find.text('Manage'));
    expect(calls, ['manage']);
  });

  testWidgets('the detail page lists real capabilities and the device tasks, and says when there are none', (t) async {
    final full = DeviceInfo.fromJson({
      'id': 'pixel-8',
      'name': 'Pixel 8',
      'status': 'online',
      'capabilities': [
        {'id': 'camera.capture', 'description': 'Take a photo'},
      ],
    });
    await open(t, [full], tasks: [mk('a', title: 'Capture photo')]);
    await t.tap(find.byKey(const Key('device-card-pixel-8')));
    await t.pumpAndSettle();
    expect(find.text('camera.capture'), findsOneWidget);
    expect(find.text('Capture photo'), findsOneWidget);
    expect(find.byKey(const Key('device-no-capabilities')), findsNothing);
  });

  testWidgets('a device with no capabilities and no tasks says so', (t) async {
    await open(t, [device('quiet', 'Quiet', 'linux')]);
    await t.tap(find.byKey(const Key('device-card-quiet')));
    await t.pumpAndSettle();
    expect(find.byKey(const Key('device-no-capabilities')), findsOneWidget);
    expect(find.byKey(const Key('device-no-tasks')), findsOneWidget);
  });

  group('plugin capabilities on the detail page', () {
    Future<void> openDetail(WidgetTester t, DeviceCapabilitiesLoader loader) async {
      await open(t, [device('phone', 'Phone', 'android')], loadCapabilities: loader);
      await t.tap(find.byKey(const Key('device-card-phone')));
      await t.pumpAndSettle();
    }

    testWidgets('lists every installed plugin with its capability ids, and marks a disabled one OFF', (t) async {
      String? asked;
      await openDetail(t, (id) async {
        asked = id;
        return const [
          DevicePluginCapabilities(
            pluginId: 'contacts',
            name: 'Contacts',
            enabled: true,
            capabilities: ['contacts.search', 'contacts.get'],
          ),
          DevicePluginCapabilities(
            pluginId: 'camera',
            name: 'Camera',
            enabled: false,
            capabilities: ['camera.capture'],
          ),
        ];
      });
      expect(asked, 'phone');
      expect(find.text('Contacts'), findsOneWidget);
      expect(find.text('contacts.search'), findsOneWidget);
      expect(find.text('contacts.get'), findsOneWidget);
      expect(find.text('camera.capture'), findsOneWidget);
      expect(find.byKey(const Key('device-plugin-off-camera')), findsOneWidget);
      expect(find.byKey(const Key('device-plugin-off-contacts')), findsNothing);
      expect(find.byKey(const Key('device-no-capabilities')), findsNothing);
    });

    testWidgets('no plugins installed says so and points to Capabilities', (t) async {
      await openDetail(t, (_) async => const []);
      expect(find.byKey(const Key('device-no-capabilities')), findsOneWidget);
      expect(find.textContaining('No plugins are installed'), findsOneWidget);
    });

    testWidgets('shows a loading line while the plugins are being read', (t) async {
      final never = Completer<List<DevicePluginCapabilities>>();
      await open(t, [device('phone', 'Phone', 'android')], loadCapabilities: (_) => never.future);
      await t.tap(find.byKey(const Key('device-card-phone')));
      await t.pump();
      await t.pump(const Duration(milliseconds: 400));
      expect(find.byKey(const Key('device-capabilities-loading')), findsOneWidget);
    });

    testWidgets('a failed read says so and Retry asks again', (t) async {
      var calls = 0;
      await openDetail(t, (_) async {
        calls++;
        if (calls == 1) throw StateError('offline');
        return const [
          DevicePluginCapabilities(pluginId: 'notes', name: 'Notes', enabled: true, capabilities: ['notes.create']),
        ];
      });
      expect(find.byKey(const Key('device-capabilities-error')), findsOneWidget);
      await t.tap(find.text('Retry'));
      await t.pumpAndSettle();
      expect(calls, 2);
      expect(find.text('notes.create'), findsOneWidget);
    });

    testWidgets('the device card no longer claims a count taken from the empty device record', (t) async {
      await open(t, [device('phone', 'Phone', 'android')]);
      expect(find.textContaining('capabilities'), findsNothing);
    });
  });
}
