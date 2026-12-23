import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/device/repositories/device_repository.dart';
import 'package:pai_mobile/home/home_overview.dart';
import 'package:pai_mobile/models/device.dart';
import 'package:pai_mobile/notifications/notification_feed_api.dart';
import 'package:pai_mobile/plugins/permissions/permission_models.dart';
import 'package:pai_mobile/tasks/task.dart';
import 'package:pai_mobile/ui/home/home_screen.dart';
import 'package:pai_mobile/ui/notifications/pai_notifications.dart';
import 'package:pai_mobile/ui/notifications/quiet_notifications.dart';
import 'package:pai_mobile/ui/search/pai_search.dart';
import 'package:pai_mobile/ui/shell/pai_shell.dart';
import 'package:pai_mobile/ui/shell/pai_tab.dart';
import 'package:pai_mobile/ui/theme/pai_clock.dart';

import 'fakes.dart';
import 'golden_harness.dart';

/// The quiet look's notifications (boards Notifications / PhoneNotifications): built from Home's overview, New and
/// Earlier split at the last "Mark all read", each entry opening what it is about.

class _Devices extends DeviceRepository {
  _Devices(this._list) : super(profileService: FakeProfileService());
  final List<DeviceInfo> _list;
  @override
  List<DeviceInfo> get devices => _list;
}

DeviceInfo _device(String id, String name, {bool connected = true, DateTime? lastSeen, bool current = false}) =>
    DeviceInfo(
      id: id,
      name: name,
      appVersion: '1.0.0',
      runtimeVersion: '3.11',
      platform: 'linux',
      osVersion: '1',
      architecture: 'x86_64',
      deviceType: 'desktop',
      status: connected ? 'online' : 'offline',
      connected: connected,
      isCurrent: current,
      lastSeen: lastSeen,
    );

/// The boards' sample: an approval waiting now, a request done 12 minutes ago, Home server offline for 2 hours.
Future<HomeOverview> _overview() async {
  final now = testNow;
  final o = HomeOverview(
    loadTasks: () async => [
      Task(
        id: 't1',
        title: 'Delete 4 old backups',
        status: TaskStatus.running,
        capability: 'files.delete',
        deviceId: 'desk-linux',
        createdAt: now,
        confirmation: const ConfirmationRequest(capability: 'files.delete'),
      ),
      Task(
        id: 't2',
        title: 'Summarize the quarterly report',
        status: TaskStatus.completed,
        capability: 'document.summarize',
        deviceId: 'desk-linux',
        createdAt: now.subtract(const Duration(minutes: 14)),
        completedAt: now.subtract(const Duration(minutes: 12)),
      ),
    ],
    loadSessions: () async => const [],
    loadSchedules: () async => const [],
    deviceRepository: _Devices([
      _device('desk-linux', 'Desk Linux'),
      _device('pixel-8', 'Pixel 8', current: true),
      _device('home-server', 'Home server', connected: false, lastSeen: now.subtract(const Duration(hours: 2))),
    ]),
  );
  await o.refresh();
  return o;
}

/// The server's feed (PAI-COM-011) as a fake: what it lists, and every "read" call it got.
class _Feed implements NotificationFeedApi {
  _Feed(this.entries, {this.missing = false});
  List<FeedEntry> entries;
  final bool missing;
  final reads = <String>[];

  @override
  Future<FeedPage> page({int limit = 50}) async {
    if (missing) throw const FeedUnavailable();
    return FeedPage(entries, entries.where((e) => !e.read).length);
  }

  @override
  Future<void> markRead({List<String> ids = const [], bool all = false}) async {
    reads.add(all ? 'all' : ids.join(','));
    entries = [for (final e in entries) all || ids.contains(e.id) ? e.markedRead() : e];
  }
}

FeedEntry _entry(
  String id,
  String kind,
  String title,
  String body,
  Duration ago, {
  String level = 'info',
  bool read = false,
  String? taskId,
  String? deviceId,
  String? subjectType,
  String? subjectId,
}) => FeedEntry(
  id: id,
  kind: kind,
  level: level,
  title: title,
  body: body,
  createdAt: testNow.subtract(ago),
  read: read,
  taskId: taskId,
  deviceId: deviceId,
  subjectType: subjectType,
  subjectId: subjectId,
);

List<FeedEntry> _serverEntries() => [
  _entry(
    'a1',
    'approval_needed',
    'Delete 4 old backups needs your approval',
    'Desk Linux is waiting for you',
    const Duration(minutes: 1),
    level: 'attention',
    taskId: 't1',
    subjectType: 'task',
    subjectId: 't1',
  ),
  _entry(
    'w1',
    'watch',
    'Training run failed',
    'The log stopped with an error',
    const Duration(minutes: 8),
    level: 'error',
    subjectType: 'watch',
    subjectId: 'w-train',
  ),
  _entry(
    'g1',
    'agent',
    'Research agent has a question',
    'Open the agent to see it',
    const Duration(minutes: 20),
    level: 'attention',
    subjectType: 'agent',
    subjectId: 'ag1',
  ),
  _entry(
    'd1',
    'device_online',
    'Home server is back online',
    '',
    const Duration(minutes: 40),
    deviceId: 'home-server',
    subjectType: 'device',
    subjectId: 'home-server',
  ),
  _entry(
    'p1',
    'plugin_failed',
    'Browser could not be installed',
    'Desk Linux ran out of disk space',
    const Duration(hours: 2),
    level: 'error',
    read: true,
    deviceId: 'desk-linux',
  ),
  _entry(
    'r1',
    'request_finished',
    'Summarize the quarterly report',
    'Finished. The result is ready in Activity',
    const Duration(hours: 3),
    read: true,
    taskId: 't2',
  ),
];

void main() {
  test('a service to connect again opens Capabilities', () {
    final n = PaiNotification.fromFeed(
      _entry(
        'i1',
        'integration',
        'Connect Notion again',
        'Open Integrations to connect it again.',
        Duration.zero,
        level: 'attention',
      ),
    );
    expect((n.kind, n.bad), (PaiNotificationKind.plugin, false));
  });

  test('a scheduled skill that ended leads to the automations', () {
    final n = PaiNotification.fromFeed(
      _entry('s1', 'schedule', 'Morning check', 'It did not finish.', Duration.zero, level: 'error'),
    );
    expect((n.kind, n.action, n.bad), (PaiNotificationKind.schedule, 'Automations', true));
  });

  setUpAll(loadPaiFonts);

  group('PaiNotifications', () {
    test('lists approvals, finished requests and offline devices, newest first; mark all read', () async {
      final overview = await _overview();
      addTearDown(overview.dispose);
      DateTime? saved;
      final feed = PaiNotifications(overview: overview, saveReadAt: (t) async => saved = t);
      addTearDown(feed.dispose);
      PaiClock.now = () => testNow;
      addTearDown(() => PaiClock.now = DateTime.now);
      final items = feed.items;
      expect(items.map((n) => n.kind), [
        PaiNotificationKind.approval,
        PaiNotificationKind.finished,
        PaiNotificationKind.deviceOffline,
      ]);
      expect(items.first.title, 'Delete 4 old backups?');
      expect(items.first.subtitle, 'Desk Linux is waiting for you');
      expect(items.last.subtitle, '2 of your 3 devices are online');
      expect(feed.unread, 3);
      await feed.markAllRead();
      expect(feed.unread, 0);
      expect(saved, testNow);
    });

    test('a stored read time only moves forward', () async {
      final overview = await _overview();
      addTearDown(overview.dispose);
      final feed = PaiNotifications(overview: overview, readAt: testNow);
      addTearDown(feed.dispose);
      feed.restoreReadAt(testNow.subtract(const Duration(days: 1)));
      expect(feed.readAt, testNow);
    });

    test('times read like the boards', () {
      PaiClock.now = () => testNow;
      addTearDown(() => PaiClock.now = DateTime.now);
      expect(paiNotificationTime(testNow), 'Now');
      expect(paiNotificationTime(testNow.subtract(const Duration(minutes: 12))), '12 min ago');
      expect(paiNotificationTime(testNow.subtract(const Duration(hours: 2))), '2 h ago');
      expect(paiNotificationTime(testNow.subtract(const Duration(hours: 20))), 'Yesterday');
      expect(paiNotificationTime(DateTime(2026, 11, 3, 9)), '3 Nov');
    });
  });

  Future<(PaiNotifications, List<PaiNotification>)> pumpPage(
    WidgetTester t, {
    required Size size,
    ThemeMode mode = ThemeMode.light,
    bool inShell = false,
  }) async {
    final overview = await _overview();
    addTearDown(overview.dispose);
    // Read up to an hour ago: the offline device (2 h) is Earlier, the rest New, as on the boards.
    final feed = PaiNotifications(overview: overview, readAt: testNow.subtract(const Duration(hours: 1)));
    addTearDown(feed.dispose);
    final opened = <PaiNotification>[];
    final page = QuietNotificationsPage(feed: feed, onOpen: opened.add);
    await pumpHud(
      t,
      inShell
          ? PaiShell(
              index: PaiTab.home.index,
              onSelect: (_) {},
              onSignOut: () {},
              animateBackground: false,
              destinations: [for (final tab in PaiTab.values) tab.destination],
              body: page,
            )
          : page,
      size: size,
      mode: mode,
      look: AppLook.quiet,
    );
    await t.pump(const Duration(milliseconds: 300));
    return (feed, opened);
  }

  testWidgets('New and Earlier; Mark all read moves everything to Earlier', (t) async {
    final (feed, _) = await pumpPage(t, size: const Size(1280, 800));
    expect(find.text('New'), findsOneWidget);
    expect(find.text('Earlier'), findsOneWidget);
    expect(find.byKey(const Key('notification-unread')), findsNWidgets(2));
    await t.tap(find.byKey(const Key('notifications-mark-all-read')));
    await t.pump();
    expect(find.text('New'), findsNothing);
    expect(feed.unread, 0);
  });

  testWidgets('the action button opens what it is about (desktop); the row does on phones', (t) async {
    final (_, opened) = await pumpPage(t, size: const Size(1280, 800));
    await t.tap(find.byKey(const Key('notification-action-home-server')));
    await t.pump();
    expect(opened.single.kind, PaiNotificationKind.deviceOffline);
  });

  testWidgets('phone: tapping a row opens it', (t) async {
    final (_, opened) = await pumpPage(t, size: const Size(390, 844));
    await t.tap(find.byKey(const Key('notification-t1')));
    await t.pump();
    expect(opened.single.kind, PaiNotificationKind.approval);
  });

  testWidgets('nothing to show says so', (t) async {
    final overview = HomeOverview(
      loadTasks: () async => const [],
      loadSessions: () async => const [],
      loadSchedules: () async => const [],
    );
    await overview.refresh();
    addTearDown(overview.dispose);
    final feed = PaiNotifications(overview: overview);
    addTearDown(feed.dispose);
    await pumpHud(
      t,
      QuietNotificationsPage(feed: feed, onOpen: (_) {}),
      size: const Size(1280, 800),
      mode: ThemeMode.light,
      look: AppLook.quiet,
    );
    expect(find.byKey(const Key('notifications-empty')), findsOneWidget);
  });

  testWidgets('Home: the bell shows a dot while something is new and opens the page; phone has search too', (t) async {
    final overview = await _overview();
    addTearDown(overview.dispose);
    final feed = PaiNotifications(overview: overview);
    addTearDown(feed.dispose);
    final search = PaiSearch(tasks: () => const [], devices: () => const [], onOpen: (_) {});
    await pumpHud(
      t,
      HomeScreen(onSubmit: (_) {}, overview: overview, notifications: feed, search: search, onOpenAccount: () {}),
      size: const Size(390, 844),
      mode: ThemeMode.light,
      look: AppLook.quiet,
    );
    await t.pump(const Duration(milliseconds: 600));
    expect(find.byKey(const Key('home-search')), findsOneWidget);
    expect(find.byKey(const Key('home-notifications-dot')), findsOneWidget);
    await t.tap(find.byKey(const Key('home-notifications')));
    await t.pumpAndSettle();
    expect(find.byKey(const Key('notifications-page')), findsOneWidget);
    await t.tap(find.byKey(const Key('notifications-mark-all-read')));
    await t.pump();
    await t.tap(find.byKey(const Key('notifications-back')));
    await t.pumpAndSettle();
    expect(find.byKey(const Key('home-notifications-dot')), findsNothing);
  });

  group('server feed', () {
    test('lists what the server recorded, unread from the server; a pushed frame is listed at once', () async {
      final overview = await _overview();
      addTearDown(overview.dispose);
      final server = _Feed(_serverEntries());
      final feed = PaiNotifications(overview: overview, server: server);
      addTearDown(feed.dispose);
      await feed.refresh();
      expect(feed.fromServer, isTrue);
      expect(feed.items.map((n) => n.id), ['a1', 'w1', 'g1', 'd1', 'p1', 'r1']);
      expect(feed.items[1].kind, PaiNotificationKind.watch);
      expect(feed.items[1].bad, isTrue);
      expect(feed.items.first.taskId, 't1');
      expect(feed.unread, 4);
      feed.handleFrame({
        'type': 'notification',
        'notification': {
          'id': 'x1',
          'kind': 'device_offline',
          'level': 'attention',
          'title': 'Pixel 8 went offline',
          'body': '',
          'created_at': testNow.toIso8601String(),
          'read': false,
          'device_id': 'pixel-8',
        },
      });
      expect(feed.items.first.id, 'x1');
      expect(feed.items.first.kind, PaiNotificationKind.deviceOffline);
      expect(feed.unread, 5);
    });

    test('opening one marks it read on the server; Mark all read marks everything', () async {
      final overview = await _overview();
      addTearDown(overview.dispose);
      final server = _Feed(_serverEntries());
      final feed = PaiNotifications(overview: overview, server: server);
      addTearDown(feed.dispose);
      await feed.refresh();
      await feed.markRead(feed.items[1]);
      expect(server.reads, ['w1']);
      expect(feed.unread, 3);
      await feed.markAllRead();
      expect(server.reads.last, 'all');
      expect(feed.unread, 0);
    });

    test('an older server without a feed (404) keeps the list built on this device', () async {
      final overview = await _overview();
      addTearDown(overview.dispose);
      PaiClock.now = () => testNow;
      addTearDown(() => PaiClock.now = DateTime.now);
      final feed = PaiNotifications(overview: overview, server: _Feed(const [], missing: true));
      addTearDown(feed.dispose);
      await feed.refresh();
      expect(feed.fromServer, isFalse);
      expect(feed.items.map((n) => n.kind), [
        PaiNotificationKind.approval,
        PaiNotificationKind.finished,
        PaiNotificationKind.deviceOffline,
      ]);
      feed.handleFrame({
        'notification': {'id': 'x', 'kind': 'watch', 'created_at': testNow.toIso8601String()},
      });
      expect(feed.items.length, 3, reason: 'frames are ignored without a feed');
    });
  });

  Future<void> pumpServerPage(WidgetTester t, {required Size size, required ThemeMode mode}) async {
    final overview = await _overview();
    addTearDown(overview.dispose);
    final feed = PaiNotifications(overview: overview, server: _Feed(_serverEntries()));
    addTearDown(feed.dispose);
    await feed.refresh();
    await pumpHud(
      t,
      QuietNotificationsPage(feed: feed, onOpen: (_) {}),
      size: size,
      mode: mode,
      look: AppLook.quiet,
    );
    await t.pump(const Duration(milliseconds: 300));
  }

  testWidgets('server feed: every kind has its row, unread ones in New', (t) async {
    await pumpServerPage(t, size: const Size(1280, 800), mode: ThemeMode.light);
    for (final id in ['a1', 'w1', 'g1', 'd1', 'p1', 'r1']) {
      expect(find.byKey(Key('notification-$id')), findsOneWidget, reason: id);
    }
    expect(find.byKey(const Key('notification-unread')), findsNWidgets(4));
  });

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    testWidgets('golden server feed desktop ${mode.name}', (t) async {
      await pumpServerPage(t, size: const Size(1280, 800), mode: mode);
      await expectGolden(t, 'quiet_notifications_feed_desktop_${mode.name}');
    });
    testWidgets('golden server feed phone ${mode.name}', (t) async {
      await pumpServerPage(t, size: const Size(390, 844), mode: mode);
      await expectGolden(t, 'quiet_notifications_feed_phone_${mode.name}');
    });
  }

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    testWidgets('golden desktop ${mode.name}', (t) async {
      await pumpPage(t, size: const Size(1280, 800), mode: mode, inShell: true);
      await expectGolden(t, 'quiet_notifications_desktop_${mode.name}');
    });
    testWidgets('golden phone ${mode.name}', (t) async {
      await pumpPage(t, size: const Size(390, 844), mode: mode);
      await expectGolden(t, 'quiet_notifications_phone_${mode.name}');
    });
  }
}
