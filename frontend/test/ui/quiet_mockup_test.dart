import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/chat/chat_status_service.dart';
import 'package:pai_mobile/chat/chat_stream.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/documents/uploads_api.dart';
import 'package:pai_mobile/home/plugin_availability.dart';
import 'package:pai_mobile/home/saved_prompts_controller.dart';
import 'package:pai_mobile/ui/documents/documents_screen.dart' show PickedUpload;
import 'package:pai_mobile/ui/home/saved_prompts_page.dart';
import 'package:pai_mobile/models/chat.dart';
import 'package:pai_mobile/ui/chat/chat_screen.dart';
import 'package:pai_mobile/device/repositories/device_repository.dart';
import 'package:pai_mobile/home/home_overview.dart';
import 'package:pai_mobile/models/device.dart';
import 'package:pai_mobile/plugins/permissions/permission_models.dart';
import 'package:pai_mobile/tasks/confirmation_service.dart';
import 'package:pai_mobile/tasks/task.dart';
import 'package:pai_mobile/ui/home/home_screen.dart';
import 'package:pai_mobile/ui/notifications/pai_notifications.dart';
import 'package:pai_mobile/ui/search/pai_search.dart';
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
  Task task(
    String id,
    String title,
    TaskStatus status,
    String capability,
    String device, {
    bool approval = false,
    String? request,
    int minutesAgo = 3,
  }) => Task(
    id: id,
    title: title,
    status: status,
    capability: capability,
    deviceId: device,
    requestId: request,
    createdAt: now.subtract(Duration(minutes: minutesAgo)),
    confirmation: approval ? const ConfirmationRequest(capability: 'files.delete') : null,
  );
  // "Capture photo" is step 2 of 3 of one request ("step 2 of 3"); "Sync files to laptop" is its step 3 and waits for
  // it ("starts after the photo").
  return [
    task('t1', 'Delete 4 old backups', TaskStatus.running, 'files.delete', 'desk-linux', approval: true),
    task('t0', 'Open the camera', TaskStatus.completed, 'camera.open', 'pixel-8', request: 'photo', minutesAgo: 5),
    task('t2', 'Capture photo', TaskStatus.running, 'camera.capture', 'pixel-8', request: 'photo', minutesAgo: 4),
    task('t3', 'Record voice memo', TaskStatus.paused, 'audio.record', 'pixel-8'),
    task('t4', 'Sync files to laptop', TaskStatus.queued, 'transfer.send', 'desk-linux', request: 'photo'),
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
    ChatSessionSummary(
      id: 'logs',
      title: 'Largest logs on Home server',
      messageCount: 2,
      lastMessageAt: _today,
      preview: 'Waiting for your approval',
    ),
    ChatSessionSummary(
      id: 'photo',
      title: 'Photo to laptop',
      messageCount: 4,
      lastMessageAt: _today,
      preview: 'Sending to Desk Linux, 66%',
    ),
    ChatSessionSummary(
      id: 'q3',
      title: 'Q3 notes summary',
      messageCount: 6,
      lastMessageAt: _today,
      preview: 'Six sections, three actions for you',
    ),
    ChatSessionSummary(
      id: 'trip',
      title: 'Route to the airport',
      messageCount: 2,
      lastMessageAt: _earlier,
      preview: '42 min by car, leave by 07:10',
    ),
    ChatSessionSummary(
      id: 'backup',
      title: 'Old backups',
      messageCount: 3,
      lastMessageAt: _earlier,
      preview: '4 files older than 30 days',
    ),
    ChatSessionSummary(
      id: 'paper',
      title: 'Papers on speech models',
      messageCount: 5,
      lastMessageAt: _earlier,
      preview: '5 papers, newest first',
    ),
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

/// Approvals arrive only when the test feeds them; deciding records the answer.
class _Confirm extends ConfirmationService {
  _Confirm(ApiClient api, String sid) : super(api: api, sessionId: sid);
  static _Confirm? last;
  final answers = <String>[];
  @override
  Future<void> connect() async => last = this;
  @override
  Future<void> confirmWith(ConfirmationDecision decision) async => answers.add(decision.scope.name);
}

/// Uploads always succeed (the chat's attach button and chips need an uploads API, as in the app).
class _Uploads implements DocumentUploadsApi {
  @override
  Future<UploadedDoc> upload(String filename, List<int> bytes) async =>
      UploadedDoc(id: 'doc_1', filename: filename, size: bytes.length, status: 'uploaded');

  @override
  Future<void> delete(String id) async {}

  @override
  dynamic noSuchMethod(Invocation i) => throw UnimplementedError(i.memberName.toString());
}

/// The SavedPrompts board's prompts.
class _PromptsApi extends ApiClient {
  _PromptsApi() : super(baseUrl: 'http://test', apiPrefix: '/api/v1');

  @override
  Future<dynamic> get(String path, {Map<String, String>? query}) async => {
    'prompts': [
      {'id': 'p1', 'text': 'Remind me to {task} every {day} at {time}.'},
      {'id': 'p2', 'text': 'Summarize the news about {topic} from the last week.'},
      {'id': 'p3', 'text': 'Send the newest photos from {folder} to my laptop.'},
      {'id': 'p4', 'text': 'How much disk space is left on my server?'},
    ],
    'count': 4,
  };
}

Future<SavedPromptsController> _savedPrompts() async {
  final c = SavedPromptsController(api: _PromptsApi());
  await c.load();
  return c;
}

void main() {
  setUpAll(loadPaiFonts);

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    for (final (name, size) in [
      ('desktop', const Size(1280, 800)),
      ('phone', const Size(390, 844)),
      ('tablet', const Size(1024, 768)),
    ]) {
      testWidgets('home, $name, ${mode.name}', (t) async {
        final overview = await _overview();
        addTearDown(overview.dispose);
        final saved = await _savedPrompts();
        addTearDown(saved.dispose);
        final notifications = PaiNotifications(overview: overview);
        addTearDown(notifications.dispose);
        await pumpHud(
          t,
          _shell(
            overview,
            PaiTab.home,
            // Wired as app.dart wires it, so every control of the board is there.
            HomeScreen(
              onSubmit: (_) {},
              overview: overview,
              onOpenAccount: () {},
              onOpenTasks: () {},
              savedPrompts: saved,
              availability: PluginAvailability(),
              onAttach: (_) {},
              onVoice: () {},
              devices: () => overview.devices,
              search: PaiSearch(tasks: () => overview.allTasks, devices: () => overview.devices, onOpen: (_) {}),
              notifications: notifications,
            ),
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
            ChatScreen(
              service: chat,
              deviceId: 'pixel-8',
              statusServiceFactory: (api, sid) => _Status(api, sid),
              confirmationServiceFactory: (api, sid) => _Confirm(api, sid),
              uploads: _Uploads(),
              pickAttachment: () async => PickedUpload('disk-policy.md', List.filled(4096, 0)),
              devices: () => overview.devices,
            ),
          ),
          size: size,
          mode: mode,
          look: AppLook.quiet,
          now: DateTime(2026, 11, 23, 21, 30),
        );
        for (var i = 0; i < 5; i++) {
          await t.pump(const Duration(milliseconds: 100));
        }
        await t.tap(find.byTooltip('Attach a file').first);
        for (var i = 0; i < 3; i++) {
          await t.pump(const Duration(milliseconds: 50));
        }
        await t.enterText(
          find.byKey(const Key('chat-input')),
          'Find the 3 largest logs on Home server and tell me if any break the rules in this file.',
        );
        await t.tap(find.byKey(const Key('chat-send')));
        await t.pump();
        // The board's request: a plan of three steps on Desk Linux, the first done in 0.4 s, the second waiting for
        // approval, the third not started.
        chat.stream
          ..add(
            const ChatStreamPlan(
              steps: [
                ChatPlanStep(
                  taskId: 't1',
                  capability: 'files.read',
                  title: 'Read disk-policy.md',
                  deviceName: 'Desk Linux',
                ),
                ChatPlanStep(
                  taskId: 't2',
                  capability: 'shell.exec',
                  title: 'Measure the folders in /var/log',
                  deviceName: 'Desk Linux',
                ),
                ChatPlanStep(taskId: 't3', capability: 'text.compare', title: 'Compare the 3 largest with the rules'),
              ],
            ),
          )
          ..add(
            const ChatStreamStep(
              taskId: 't1',
              capability: 'files.read',
              state: 'completed',
              title: 'Read disk-policy.md',
              deviceName: 'Desk Linux',
              durationMs: 400,
            ),
          )
          ..add(const ChatStreamStep(taskId: 't2', capability: 'shell.exec', state: 'running'))
          ..add(const ChatStreamConfirm(taskId: 't2', done: false))
          ..add(
            const ChatStreamDelta(
              'Home server is offline, so I will check Desk Linux, which keeps a copy of the same logs. '
              'While that runs: the policy says logs over 2 GB must be rotated weekly and kept for 30 days',
            ),
          );
        // The desktop board's approval, asked in the conversation under the plan.
        if (name == 'desktop') {
          _Confirm.last!.handleMessage({
            'type': 'task.confirmation_requested',
            'task_id': 't2',
            'capability': 'shell.exec',
            'parameters': {'command': 'du -sh /var/log/*'},
            'reason': '',
            'confirmation': {
              'capability': 'shell.exec',
              'device_id': 'desk-linux',
              'risk': 'high',
              'allowed_scopes': ['once', 'session'],
              'parameters_summary': [
                {'name': 'command', 'value_preview': 'du -sh /var/log/*'},
              ],
            },
          });
        }
        for (var i = 0; i < 6; i++) {
          await t.pump(const Duration(milliseconds: 100));
        }
        expect(t.takeException(), isNull);
        expect(find.byKey(const Key('chat-plan')), findsOneWidget);
        if (name == 'desktop') {
          expect(find.text('Run a shell command on Desk Linux?'), findsOneWidget);
          await expectGolden(t, 'quiet_assistant_${name}_${mode.name}');
          await t.tap(find.byKey(const Key('chat-approve-once')));
          await t.pump();
          expect(_Confirm.last!.answers, ['once']);
          return;
        }
        await expectGolden(t, 'quiet_assistant_${name}_${mode.name}');
      });
    }
  }

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    for (final (name, size) in [('desktop', const Size(1280, 800)), ('phone', const Size(390, 844))]) {
      testWidgets('saved prompts, $name, ${mode.name}', (t) async {
        final overview = await _overview();
        addTearDown(overview.dispose);
        final saved = await _savedPrompts();
        addTearDown(saved.dispose);
        final page = SavedPromptsPage(controller: saved, onUse: (_) {}, availability: PluginAvailability());
        // The desktop board shows the page inside the window (sidebar and all); the phone board full screen.
        await pumpHud(
          t,
          name == 'desktop' ? _shell(overview, PaiTab.home, page) : page,
          size: size,
          mode: mode,
          look: AppLook.quiet,
          now: DateTime(2026, 11, 23, 21, 30),
        );
        await t.pump(const Duration(milliseconds: 300));
        await t.tap(find.byKey(const Key('saved-p1')));
        for (var i = 0; i < 5; i++) {
          await t.pump(const Duration(milliseconds: 100));
        }
        await t.enterText(find.byKey(const Key('param-task')), 'drink water');
        await t.enterText(find.byKey(const Key('param-day')), 'weekday');
        await t.enterText(find.byKey(const Key('param-time')), '10 am');
        for (var i = 0; i < 4; i++) {
          await t.pump(const Duration(milliseconds: 100)); // let the focus borders settle
        }
        expect(t.takeException(), isNull);
        expect(find.text('Fill in the blanks'), findsOneWidget);
        // The whole window, routes above the page included (expectGolden captures the first route only).
        await expectLater(
          find.byType(Overlay).first,
          matchesGoldenFile('../goldens/quiet_saved_prompts_${name}_${mode.name}.png'),
        );
      });
    }
  }
}
