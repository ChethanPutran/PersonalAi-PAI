import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/chat/chat_status_service.dart';
import 'package:pai_mobile/chat/chat_stream.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/models/chat.dart';
import 'package:pai_mobile/ui/chat/chat_screen.dart';
import 'package:pai_mobile/device/repositories/device_repository.dart';
import 'package:pai_mobile/home/home_overview.dart';
import 'package:pai_mobile/models/device.dart';
import 'package:pai_mobile/plugins/permissions/permission_models.dart';
import 'package:pai_mobile/tasks/task.dart';
import 'package:pai_mobile/ui/home/home_screen.dart';
import 'package:pai_mobile/ui/shell/pai_shell.dart';
import 'package:pai_mobile/ui/shell/pai_tab.dart';

import 'fakes.dart';
import 'golden_harness.dart';

/// The quiet look's screens with the reviewed mockups' sample data (design PAI-FE-011), drawn at the mockups' sizes
/// (desktop 1280 x 800, phone 390 x 844) in light and dark. The images are compared with the mockups side by side;
/// they are goldens, so a change to the look shows up as a failed comparison.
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
}) => DeviceInfo(
  id: id,
  name: name,
  appVersion: '1.0.0',
  runtimeVersion: '3.11',
  platform: platform,
  osVersion: '1',
  architecture: 'x86_64',
  deviceType: type,
  status: connected ? 'online' : 'offline',
  connected: connected,
  isCurrent: current,
  lastSeen: DateTime.now().subtract(Duration(hours: connected ? 0 : 2)),
);

final _mockDevices = [
  _device('desk-linux', 'Desk Linux', 'linux', 'desktop'),
  _device('pixel-8', 'Pixel 8', 'android', 'phone', current: true),
  _device('home-server', 'Home server', 'linux', 'server', connected: false),
];

List<Task> _mockTasks() {
  final now = testNow;
  Task task(String id, String title, TaskStatus status, String capability, String device, {bool approval = false}) =>
      Task(
        id: id,
        title: title,
        status: status,
        capability: capability,
        deviceId: device,
        createdAt: now.subtract(const Duration(minutes: 3)),
        confirmation: approval ? const ConfirmationRequest(capability: 'files.delete') : null,
      );
  return [
    task('t1', 'Delete 4 old backups', TaskStatus.running, 'files.delete', 'desk-linux', approval: true),
    task('t2', 'Capture photo', TaskStatus.running, 'camera.capture', 'pixel-8'),
    task('t3', 'Record voice memo', TaskStatus.paused, 'audio.record', 'pixel-8'),
    task('t4', 'Sync files to laptop', TaskStatus.queued, 'transfer.send', 'desk-linux'),
  ];
}

Future<HomeOverview> _overview() async {
  final o = HomeOverview(
    loadTasks: () async => _mockTasks(),
    loadSessions: () async => const [],
    loadSchedules: () async => const [],
    deviceRepository: _Devices(_mockDevices),
  );
  await o.refresh();
  return o;
}

Widget _shell(HomeOverview overview, PaiTab tab, Widget body) {
  final waiting = overview.activeTasks.where((t) => t.confirmation != null).length;
  return PaiShell(
    index: tab.index,
    onSelect: (_) {},
    onSignOut: () {},
    onHelp: () {},
    animateBackground: false,
    destinations: [for (final t in PaiTab.values) t == PaiTab.tasks ? t.destination.withBadge(waiting) : t.destination],
    body: body,
  );
}

/// The Assistant mockup's conversations: three from today, three older; "Largest logs on Home server" is open.
class _MockChat extends FakeChatService {
  static final _today = DateTime(2026, 11, 23, 21, 10);
  static final _earlier = DateTime(2026, 11, 20, 9, 0);

  @override
  String? get sessionId => 'logs';

  @override
  Future<List<ChatSessionSummary>> listSessions() async => [
    ChatSessionSummary(id: 'logs', title: 'Largest logs on Home server', messageCount: 2, lastMessageAt: _today),
    ChatSessionSummary(id: 'photo', title: 'Photo to laptop', messageCount: 4, lastMessageAt: _today),
    ChatSessionSummary(id: 'q3', title: 'Q3 notes summary', messageCount: 6, lastMessageAt: _today),
    ChatSessionSummary(id: 'trip', title: 'Route to the airport', messageCount: 2, lastMessageAt: _earlier),
    ChatSessionSummary(id: 'backup', title: 'Old backups', messageCount: 3, lastMessageAt: _earlier),
    ChatSessionSummary(id: 'paper', title: 'Papers on speech models', messageCount: 5, lastMessageAt: _earlier),
  ];

  @override
  Future<ChatSessionDetail> loadSession(String id) async => ChatSessionDetail(
    session: ChatSessionSummary(id: id, title: 'Largest logs on Home server', messageCount: 0),
    messages: const [],
  );
}

class _Status extends ChatStatusService {
  _Status(ApiClient api, String sid) : super(api: api, sessionId: sid);
  @override
  Future<void> connect() async {}
  @override
  Future<bool> waitUntilConnected({Duration timeout = const Duration(seconds: 2)}) async => true;
}

void main() {
  setUpAll(loadPaiFonts);

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    for (final (name, size) in [('desktop', const Size(1280, 800)), ('phone', const Size(390, 844))]) {
      testWidgets('home, $name, ${mode.name}', (t) async {
        final overview = await _overview();
        addTearDown(overview.dispose);
        await pumpHud(
          t,
          _shell(
            overview,
            PaiTab.home,
            HomeScreen(onSubmit: (_) {}, overview: overview, onOpenAccount: () {}, onOpenTasks: () {}),
          ),
          size: size,
          mode: mode,
          look: AppLook.quiet,
          now: DateTime(2026, 11, 23, 21, 30), // the mockups' "Good evening"
        );
        await t.pump(const Duration(milliseconds: 600));
        expect(t.takeException(), isNull);
        expect(find.text('Good evening'), findsOneWidget);
        await expectGolden(t, 'quiet_home_${name}_${mode.name}');
      });
    }
  }

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    for (final (name, size) in [('desktop', const Size(1280, 800)), ('phone', const Size(390, 844))]) {
      testWidgets('assistant, $name, ${mode.name}', (t) async {
        final overview = await _overview();
        addTearDown(overview.dispose);
        final chat = _MockChat();
        await pumpHud(
          t,
          _shell(
            overview,
            PaiTab.chat,
            ChatScreen(service: chat, deviceId: 'pixel-8', statusServiceFactory: (api, sid) => _Status(api, sid)),
          ),
          size: size,
          mode: mode,
          look: AppLook.quiet,
          now: DateTime(2026, 11, 23, 21, 30),
        );
        for (var i = 0; i < 5; i++) {
          await t.pump(const Duration(milliseconds: 100));
        }
        await t.enterText(
          find.byKey(const Key('chat-input')),
          'Find the 3 largest logs on Home server and tell me if any break the rules in this file.',
        );
        await t.tap(find.byKey(const Key('chat-send')));
        await t.pump();
        chat.stream
          ..add(const ChatStreamStep(taskId: 't1', capability: 'files.read', state: 'completed'))
          ..add(const ChatStreamStep(taskId: 't2', capability: 'shell.exec', state: 'running'))
          ..add(
            const ChatStreamDelta(
              'Home server is offline, so I will check Desk Linux, which keeps a copy of the same logs. '
              'While that runs: the policy says logs over 2 GB must be rotated weekly and kept for 30 days',
            ),
          );
        for (var i = 0; i < 6; i++) {
          await t.pump(const Duration(milliseconds: 100));
        }
        expect(t.takeException(), isNull);
        expect(find.byKey(const Key('chat-plan')), findsOneWidget);
        await expectGolden(t, 'quiet_assistant_${name}_${mode.name}');
      });
    }
  }
}
