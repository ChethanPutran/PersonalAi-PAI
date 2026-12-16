import 'package:flutter/foundation.dart';

import '../../home/home_overview.dart';
import '../../tasks/task.dart';
import '../theme/pai_clock.dart';

/// What a notification is about; it decides the tile and the action.
enum PaiNotificationKind { approval, finished, failed, deviceOffline }

/// One entry of the notifications list.
class PaiNotification {
  const PaiNotification({
    required this.kind,
    required this.id,
    required this.title,
    required this.subtitle,
    required this.at,
  });

  final PaiNotificationKind kind;

  /// The task or device id.
  final String id;
  final String title;
  final String subtitle;

  /// When it happened (the newest are first).
  final DateTime at;

  /// The action button's label ("Review", "View", "Devices").
  String get action => switch (kind) {
    PaiNotificationKind.approval => 'Review',
    PaiNotificationKind.finished || PaiNotificationKind.failed => 'View',
    PaiNotificationKind.deviceOffline => 'Devices',
  };
}

/// The quiet look's notifications (design PAI-FE-011, boards Notifications / PhoneNotifications), built from what
/// Home already loads ([HomeOverview]): requests waiting for an approval, requests that ended in the last day and
/// devices that went offline in the last day. There is no notification history on the server; "read" is a time kept
/// on this device ([readAt]): everything newer is New, the rest is Earlier, and "Mark all read" moves it to now.
class PaiNotifications extends ChangeNotifier {
  PaiNotifications({required this.overview, DateTime? readAt, this.saveReadAt}) : _readAt = readAt {
    overview.addListener(notifyListeners);
  }

  final HomeOverview overview;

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

  /// Whether [n] arrived after the last "Mark all read".
  bool isNew(PaiNotification n) => _readAt == null || n.at.isAfter(_readAt!);

  /// How many notifications are new.
  int get unread => items.where(isNew).length;

  /// Marks everything read.
  Future<void> markAllRead() async {
    final now = PaiClock.now();
    _readAt = now;
    notifyListeners();
    await saveReadAt?.call(now);
  }

  @override
  void dispose() {
    overview.removeListener(notifyListeners);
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
