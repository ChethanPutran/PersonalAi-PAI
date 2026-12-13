import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/device/repositories/device_repository.dart';
import 'package:pai_mobile/home/home_overview.dart';
import 'package:pai_mobile/models/device.dart';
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

  Future<List<String>> open(WidgetTester t, List<DeviceInfo> devices, {List<Task> tasks = const []}) async {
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
      DevicesScreen(repository: _Devices(devices), overview: overview, onManage: () => calls.add('manage')),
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
}
