// lib/channels/channel_api.dart
//
// The backend's /channels API as the app uses it. Starting a channel is always an explicit user action (design 4.3).
import 'package:flutter/foundation.dart';

import '../core/api/api_client.dart';
import 'channel_frames.dart';

/// A refusal with plain words for the user (the server's message when it gave one).
class ChannelRefusal implements Exception {
  ChannelRefusal(this.message, {this.status});
  final String message;
  final int? status;
  @override
  String toString() => message;
}

/// What the session and the start dialog need from the backend (a fake in tests).
abstract class ChannelApi {
  Future<Map<String, dynamic>> create({
    required String deviceId,
    required Map<String, dynamic> params,
    String kind = 'log.tail',
  });
  Future<Map<String, dynamic>> get(String id);
  Future<void> close(String id);

  /// A single-use ticket for the stream WebSocket (the login token never goes in a URL).
  Future<String> ticket(String id);
  Uri streamUri(String id, String ticket, int fromSeq);

  /// The owner's switch for one device: may lines of files on it leave it?
  Future<bool> logStreaming(String deviceId);
  Future<bool> setLogStreaming(String deviceId, bool allow);
}

/// The message to show for a failed call: the server's plain `detail` when there is one.
ChannelRefusal refusalFrom(Object error) {
  if (error is ChannelRefusal) return error;
  if (error is ApiException) {
    final body = error.body;
    final detail = body is Map ? body['detail'] : null;
    if (detail is String && detail.isNotEmpty) return ChannelRefusal(detail, status: error.statusCode);
    return ChannelRefusal(switch (error.statusCode) {
      401 => 'Please sign in again.',
      404 => 'That device or log was not found.',
      503 => 'Live logs are not available on this server.',
      _ => 'The server could not do that (${error.statusCode}).',
    }, status: error.statusCode);
  }
  return ChannelRefusal("Couldn't reach the server. Check your connection and try again.");
}

class HttpChannelApi implements ChannelApi {
  HttpChannelApi(this.api);
  final ApiClient api;

  static Map<String, dynamic> _map(dynamic v) => v is Map ? Map<String, dynamic>.from(v) : <String, dynamic>{};

  Future<T> _guard<T>(Future<T> Function() call) async {
    try {
      return await call();
    } catch (e) {
      throw refusalFrom(e);
    }
  }

  @override
  Future<Map<String, dynamic>> create({
    required String deviceId,
    required Map<String, dynamic> params,
    String kind = 'log.tail',
  }) => _guard(
    () async => _map(
      await api.post('/channels', {
        'device_id': deviceId,
        'kind': kind,
        'params': params,
        'sink_supports': sinkSupports, // so the server refuses a kind this app could not show
      }),
    ),
  );

  @override
  Future<Map<String, dynamic>> get(String id) => _guard(() async => _map(await api.get('/channels/$id')));

  @override
  Future<void> close(String id) => _guard(() async {
    await api.delete('/channels/$id');
  });

  @override
  Future<String> ticket(String id) => _guard(() async {
    final t = _map(await api.post('/channels/$id/ticket', {}))['ticket'];
    if (t is! String || t.isEmpty) throw ChannelRefusal('The server did not give a ticket for this log.');
    return t;
  });

  @override
  Uri streamUri(String id, String ticket, int fromSeq) {
    final http = Uri.parse(api.baseUrl);
    final base = http.replace(scheme: http.scheme == 'https' ? 'wss' : 'ws');
    final prefix = api.apiPrefix.startsWith('/') ? api.apiPrefix : '/${api.apiPrefix}';
    final root = base.path.endsWith('/') ? base.path.substring(0, base.path.length - 1) : base.path;
    return base.replace(
      path: '$root$prefix/channels/$id/stream',
      queryParameters: {'ticket': ticket, 'from_seq': '$fromSeq'},
    );
  }

  @override
  Future<bool> logStreaming(String deviceId) =>
      _guard(() async => _map(await api.get('/devices/$deviceId/log-streaming'))['allow_log_streaming'] == true);

  @override
  Future<bool> setLogStreaming(String deviceId, bool allow) => _guard(
    () async =>
        _map(
          await api.put('/devices/$deviceId/log-streaming', {'allow_log_streaming': allow}),
        )['allow_log_streaming'] ==
        true,
  );
}

/// Never print a stream URL as is: it carries a one-time ticket.
String describeStreamUri(Uri u) => kDebugMode ? '${u.scheme}://${u.host}${u.path}' : 'channel stream';
