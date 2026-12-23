// lib/notifications/notification_feed_api.dart
//
// The server's notification feed (`GET /notifications`, `POST /notifications/read`; design PAI-COM-011): what the app's
// bell lists. An older server has no feed (404): the caller then builds the list from what Home already loads.
import '../core/api/api_client.dart';

/// One entry as the server sends it.
class FeedEntry {
  const FeedEntry({
    required this.id,
    required this.kind,
    required this.level,
    required this.title,
    required this.body,
    required this.createdAt,
    required this.read,
    this.subjectType,
    this.subjectId,
    this.requestId,
    this.taskId,
    this.deviceId,
  });

  final String id;

  /// approval_needed | request_finished | request_failed | device_offline | device_online | watch | agent | transfer
  /// | schedule | plugin_failed | integration (an unknown kind is still listed).
  final String kind;

  /// info | attention | error
  final String level;
  final String title;
  final String body;
  final DateTime createdAt;
  final bool read;
  final String? subjectType;
  final String? subjectId;
  final String? requestId;
  final String? taskId;
  final String? deviceId;

  factory FeedEntry.fromJson(Map<String, dynamic> j) => FeedEntry(
    id: j['id'].toString(),
    kind: j['kind']?.toString() ?? '',
    level: j['level']?.toString() ?? 'info',
    title: j['title']?.toString() ?? '',
    body: j['body']?.toString() ?? '',
    createdAt: DateTime.tryParse(j['created_at']?.toString() ?? '') ?? DateTime.now().toUtc(),
    read: j['read'] == true,
    subjectType: j['subject_type']?.toString(),
    subjectId: j['subject_id']?.toString(),
    requestId: j['request_id']?.toString(),
    taskId: j['task_id']?.toString(),
    deviceId: j['device_id']?.toString(),
  );

  FeedEntry markedRead() => FeedEntry(
    id: id,
    kind: kind,
    level: level,
    title: title,
    body: body,
    createdAt: createdAt,
    read: true,
    subjectType: subjectType,
    subjectId: subjectId,
    requestId: requestId,
    taskId: taskId,
    deviceId: deviceId,
  );
}

/// A page of the feed.
class FeedPage {
  const FeedPage(this.items, this.unread);
  final List<FeedEntry> items;
  final int unread;
}

/// The server has no notification feed (older server, or switched off).
class FeedUnavailable implements Exception {
  const FeedUnavailable();
}

/// What the bell needs from the server (a fake in tests).
abstract class NotificationFeedApi {
  /// The newest entries; throws [FeedUnavailable] when the server has no feed.
  Future<FeedPage> page({int limit = 50});

  /// Marks [ids] read, or everything with [all].
  Future<void> markRead({List<String> ids = const [], bool all = false});
}

class HttpNotificationFeedApi implements NotificationFeedApi {
  HttpNotificationFeedApi(this.api);
  final ApiClient api;

  @override
  Future<FeedPage> page({int limit = 50}) async {
    final dynamic raw;
    try {
      raw = await api.get('/notifications', query: {'limit': '$limit'});
    } on ApiException catch (e) {
      if (e.statusCode == 404) throw const FeedUnavailable();
      rethrow;
    }
    final map = raw is Map ? Map<String, dynamic>.from(raw) : const <String, dynamic>{};
    final items = map['items'];
    return FeedPage(
      items is List
          ? [
              for (final i in items)
                if (i is Map) FeedEntry.fromJson(Map<String, dynamic>.from(i)),
            ]
          : const [],
      (map['unread'] as num?)?.toInt() ?? 0,
    );
  }

  @override
  Future<void> markRead({List<String> ids = const [], bool all = false}) async {
    await api.post('/notifications/read', {'ids': ids, 'all': all});
  }
}
