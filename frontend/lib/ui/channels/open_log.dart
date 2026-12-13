import 'package:flutter/material.dart';

import '../../channels/channel_api.dart';
import '../../channels/channel_session.dart';
import 'log_tail_screen.dart';

/// Creates a channel and a session for it. Throws [ChannelRefusal] (plain words) when the server says no.
Future<ChannelSession> createLogSession(
  ChannelApi api,
  String deviceId,
  Map<String, dynamic> params, {
  ChannelSocketFactory connect = connectWebSocket,
}) async {
  final ch = await api.create(deviceId: deviceId, params: params);
  return ChannelSession(api: api, channelId: ch['id'].toString(), connect: connect);
}

/// Opens the log viewer for [params] on [deviceId] (the caller shows any [ChannelRefusal]). "Start again" in the
/// viewer makes the same request again.
Future<void> openLogViewer(
  BuildContext context, {
  required ChannelApi api,
  required String deviceId,
  required Map<String, dynamic> params,
  required String title,
  ChannelSocketFactory connect = connectWebSocket,
}) async {
  final session = await createLogSession(api, deviceId, params, connect: connect);
  if (!context.mounted) {
    session.dispose();
    return;
  }
  await Navigator.of(context).push(
    MaterialPageRoute<void>(
      builder: (_) => LogTailScreen(
        api: api,
        session: session,
        title: title,
        restart: () => createLogSession(api, deviceId, params, connect: connect),
        connect: connect,
      ),
    ),
  );
}
