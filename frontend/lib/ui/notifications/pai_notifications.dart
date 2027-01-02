import 'dart:async';

import 'package:flutter/foundation.dart';

import '../../home/home_overview.dart';
import '../../notifications/notification_feed_api.dart';
import '../../tasks/task.dart';
import '../theme/pai_clock.dart';

/// What a notification is about; it decides the tile and the action.
enum PaiNotificationKind {
  approval,
  finished,
  failed,
  deviceOffline,
  deviceOnline,
  watch,
  agent,
  transfer,
  schedule,
  plugin,
  suggestion,
}

/// One entry of the notifications list.
class PaiNotification {
  const PaiNotification({
    required this.kind,
    required this.id,
    required this.title,
    required this.subtitle,
    required this.at,
    this.read,
    this.taskId,
    this.requestId,
    this.deviceId,
    this.subjectId,
    this.bad = false,
  });

  final PaiNotificationKind kind;

  /// The entry's id: the server's id, or the task / device id when the list is built on this device.
  final String id;
  final String title;
  final String subtitle;

  /// When it happened (the newest are first).
  final DateTime at;

  /// The server's read state; null = decided by the device's "read" time.
  final bool? read;

  /// What it is about, for opening it: a task (approval, request), a request, a device, or a watch / agent /
  /// transfer / plugin operation id.
  final String? taskId;
  final String? requestId;
  final String? deviceId;
  final String? subjectId;

  /// Went wrong (a failed watch, an agent that stopped): drawn red whatever the kind.
  final bool bad;

  /// The action button's label ("Review", "View", "Devices").
  String get action => switch (kind) {
    PaiNotificationKind.approval => 'Review',
    PaiNotificationKind.finished || PaiNotificationKind.failed => 'View',
    PaiNotificationKind.deviceOffline || PaiNotificationKind.deviceOnline => 'Devices',
    PaiNotificationKind.watch => 'Watches',
    PaiNotificationKind.agent => 'Agents',
    PaiNotificationKind.transfer => 'Transfers',
    PaiNotificationKind.schedule => 'Automations',
    PaiNotificationKind.plugin => 'Capabilities',
    PaiNotificationKind.suggestion => 'Open chat',
  };

  /// The same entry, read.
  PaiNotification asRead() => PaiNotification(
    kind: kind,
    id: id,
    title: title,
    subtitle: subtitle,
    at: at,
    read: true,
    taskId: taskId,
    requestId: requestId,
    deviceId: deviceId,
    subjectId: subjectId,
    bad: bad,
  );

  /// An entry of the server's feed.
  factory PaiNotification.fromFeed(FeedEntry e) => PaiNotification(
    kind: switch (e.kind) {
      'approval_needed' => PaiNotificationKind.approval,
      'request_finished' => PaiNotificationKind.finished,
      'request_failed' => PaiNotificationKind.failed,
      'device_offline' => PaiNotificationKind.deviceOffline,
      'device_online' => PaiNotificationKind.deviceOnline,
      'watch' => PaiNotificationKind.watch,
      'agent' => PaiNotificationKind.agent,
      'transfer' => PaiNotificationKind.transfer,
      'schedule' => PaiNotificationKind.schedule,
      'plugin_failed' => PaiNotificationKind.plugin,
      'suggestion' => PaiNotificationKind.suggestion, // the offer waits above the chat box
      'integration' => PaiNotificationKind.plugin, // both open Capabilities, where Integrations is
      _ => e.level == 'error' ? PaiNotificationKind.failed : PaiNotificationKind.finished,
    },
    id: e.id,
    title: e.title,
    subtitle: e.body,
    at: e.createdAt,
    read: e.read,
    taskId: e.taskId ?? (e.subjectType == 'task' ? e.subjectId : null),
    requestId: e.requestId,
    deviceId: e.deviceId,
    subjectId: e.subjectId,
    bad: e.level == 'error',
  );
}

/// The quiet look's notifications (design PAI-FE-011, boards Notifications / PhoneNotifications).
///
/// With [server] the list is the server's notification feed (PAI-COM-011): read state lives on the server, a pushed
/// `notification` frame ([handleFrame]) adds an entry at once, and the feed is read again when Home's data changes.
/// A server without the feed (404), or no [server], falls back to building the list from what Home already loads
/// ([HomeOverview]): requests waiting for an approval, requests that ended in the last day and devices that went
/// offline in the last day, with "read" as a time kept on this device ([readAt]).
class PaiNotifications extends ChangeNotifier {
  PaiNotifications({
    required this.overview,
    DateTime? readAt,
    this.saveReadAt,
    this.server,
    this.refreshDelay = const Duration(seconds: 2),
  }) : _readAt = readAt {
    overview.addListener(_onOverview);
    if (server != null) unawaited(refresh());
  }

  final HomeOverview overview;

  /// The server's feed; null = build the list on this device.
  final NotificationFeedApi? server;

  /// How long Home's data must stay quiet before the server's feed is read again.
  final Duration refreshDelay;

  List<PaiNotification>? _serverItems;
  bool _serverMissing = false;
  Timer? _refreshTimer;
  bool _disposed = false;

  /// True while the list is the server's feed.
  bool get fromServer => server != null && !_serverMissing && _serverItems != null;

  void _onOverview() {
    if (server != null && !_serverMissing) {
      _refreshTimer?.cancel();
      _refreshTimer = Timer(refreshDelay, () => unawaited(refresh()));
    }
    notifyListeners();
  }

  /// Reads the server's feed again. A server without one (404) switches this list to the on-device building for good;
  /// any other failure keeps what was shown.
  Future<void> refresh() async {
    final api = server;
    if (api == null || _serverMissing) return;
    try {
      final page = await api.page();
      if (_disposed) return;
      _serverItems = [for (final e in page.items) PaiNotification.fromFeed(e)];
    } on FeedUnavailable {
      _serverMissing = true;
      _serverItems = null;
    } on Object catch (e) {
      debugPrint('[PaiNotifications] feed not read: $e');
      return;
    }
    if (!_disposed) notifyListeners();
  }

  /// A `notification` frame the server pushed on the device socket: listed at once.
  void handleFrame(Map<String, dynamic> message) {
    final raw = message['notification'];
    if (raw is! Map || server == null || _serverMissing) return;
    final entry = PaiNotification.fromFeed(FeedEntry.fromJson(Map<String, dynamic>.from(raw)));
    final list = [
      entry,
      for (final n in _serverItems ?? const <PaiNotification>[])
        if (n.id != entry.id) n,
    ];
    _serverItems = list;
    notifyListeners();
  }

  /// Keeps [readAt] across restarts (the app stores it in the device's preferences); null = in memory only.
  final Future<void> Function(DateTime readAt)? saveReadAt;

  DateTime? _readAt;

  /// Everything up to this time has been seen; null = nothing has.
  DateTime? get readAt => _readAt;

  /// How far back finished requests and offline devices are listed.
  static const Duration window = Duration(hours: 24);

  /// Sets [readAt] (the stored value read at start, which is not saved again).
  void restoreReadAt(DateTime? value) {
    if (value == null || (_readAt != null && !value.isAfter(_readAt!))) return;
    _readAt = value;
    notifyListeners();
  }

  /// Every notification, newest first.
  List<PaiNotification> get items {
    final fromFeed = _serverItems;
    if (fromFeed != null && !_serverMissing) return fromFeed;
    final now = PaiClock.now();
    final since = now.subtract(window);
    final out = <PaiNotification>[];
    for (final t in overview.activeTasks) {
      if (t.confirmation == null) continue;
      final device = overview.deviceName(t.deviceId);
      out.add(
        PaiNotification(
          kind: PaiNotificationKind.approval,
          id: t.id,
          taskId: t.id,
          requestId: t.requestId,
          title: '${t.title}?',
          subtitle: device == null ? 'Waiting for you' : '$device is waiting for you',
          at: t.createdAt,
        ),
      );
    }
    for (final t in overview.recentlyFinished(within: window, limit: 20)) {
      final failed = t.status != TaskStatus.completed;
      out.add(
        PaiNotification(
          kind: failed ? PaiNotificationKind.failed : PaiNotificationKind.finished,
          id: t.id,
          taskId: t.id,
          requestId: t.requestId,
          title: t.title,
          subtitle: switch (t.status) {
            TaskStatus.failed => 'Failed. See what happened in Activity',
            TaskStatus.cancelled => 'Cancelled',
            _ => 'Finished. The result is ready in Activity',
          },
          at: t.completedAt ?? t.createdAt,
        ),
      );
    }
    final devices = overview.devices;
    final online = devices.where((d) => d.connected || d.isCurrent).length;
    for (final d in devices) {
      final seen = d.lastSeen;
      if (d.connected || d.isCurrent || seen == null || seen.isBefore(since)) continue;
      out.add(
        PaiNotification(
          kind: PaiNotificationKind.deviceOffline,
          id: d.id,
          deviceId: d.id,
          title: '${d.name} went offline',
          subtitle: devices.length == 1
              ? 'Your device is offline'
              : '$online of your ${devices.length} devices ${online == 1 ? 'is' : 'are'} online',
          at: seen,
        ),
      );
    }
    out.sort((a, b) => b.at.compareTo(a.at));
    return out;
  }

  /// Whether [n] is unread: the server's read state, or newer than the last "Mark all read" on this device.
  bool isNew(PaiNotification n) => n.read != null ? !n.read! : (_readAt == null || n.at.isAfter(_readAt!));

  /// How many notifications are new.
  int get unread => items.where(isNew).length;

  /// Marks everything read (on the server too when the list is its feed).
  Future<void> markAllRead() async {
    final now = PaiClock.now();
    _readAt = now;
    final fromFeed = _serverItems;
    if (fromFeed != null && !_serverMissing) {
      _serverItems = [for (final n in fromFeed) n.asRead()];
      notifyListeners();
      try {
        await server!.markRead(all: true);
      } on Object catch (e) {
        debugPrint('[PaiNotifications] mark all read not saved: $e');
      }
      return;
    }
    notifyListeners();
    await saveReadAt?.call(now);
  }

  /// Marks one entry read when it is opened (server feed only; the on-device list keeps its "read" time).
  Future<void> markRead(PaiNotification n) async {
    final fromFeed = _serverItems;
    if (fromFeed == null || _serverMissing || n.read != false) return;
    _serverItems = [for (final x in fromFeed) x.id == n.id ? x.asRead() : x];
    notifyListeners();
    try {
      await server!.markRead(ids: [n.id]);
    } on Object catch (e) {
      debugPrint('[PaiNotifications] read state not saved: $e');
    }
  }

  @override
  void dispose() {
    _disposed = true;
    _refreshTimer?.cancel();
    overview.removeListener(_onOverview);
    super.dispose();
  }
}

/// "Now", "12 min ago", "3 h ago", "Yesterday", or the date, for [at].
String paiNotificationTime(DateTime at) {
  final now = PaiClock.now();
  final ago = now.difference(at);
  if (ago.inMinutes < 1) return 'Now';
  if (ago.inMinutes < 60) return '${ago.inMinutes} min ago';
  final day = DateTime(now.year, now.month, now.day);
  final local = at.toLocal();
  if (!local.isBefore(day)) return '${ago.inHours} h ago';
  if (!local.isBefore(day.subtract(const Duration(days: 1)))) return 'Yesterday';
  const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  return '${local.day} ${months[local.month - 1]}';
}
