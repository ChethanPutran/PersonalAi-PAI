import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/device/repositories/device_repository.dart';
import 'package:pai_mobile/home/home_overview.dart';
import 'package:pai_mobile/models/device.dart';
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

void main() {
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
