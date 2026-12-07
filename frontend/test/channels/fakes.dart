import 'dart:async';
import 'dart:convert';

import 'package:pai_mobile/channels/channel_api.dart';
import 'package:pai_mobile/channels/channel_session.dart';

class FakeSocket implements ChannelSocket {
  FakeSocket(this.uri);
  final Uri uri;
  final _c = StreamController<dynamic>();
  @override
  int? closeCode;
  bool closed = false;
  @override
  Stream<dynamic> get stream => _c.stream;
  @override
  Future<void> close() async {
    closed = true;
  }

  void send(Map<String, dynamic> frame) => _c.add(jsonEncode(frame));
  void raw(dynamic v) => _c.add(v);
  Future<void> drop([int? code]) async {
    closeCode = code;
    await _c.close();
  }
}

class FakeApi implements ChannelApi {
  int tickets = 0;
  final stopped = <String>[];
  Object? ticketError;
  @override
  Future<String> ticket(String id) async {
    if (ticketError != null) throw ticketError!;
    return 'ticket-${++tickets}';
  }

  @override
  Uri streamUri(String id, String ticket, int fromSeq) => Uri.parse('ws://h/api/v1/channels/$id/stream?ticket=$ticket&from_seq=$fromSeq');
  @override
  Future<void> close(String id) async => stopped.add(id);
  // ---- creating channels (the start dialog) and the device switch
  final created = <({String deviceId, Map<String, dynamic> params})>[];
  Object? createError;                       // thrown by the next create() when set
  int createCount = 0;
  @override
  Future<Map<String, dynamic>> create({required String deviceId, required Map<String, dynamic> params, String kind = 'log.tail'}) async {
    final e = createError;
    if (e != null) throw e;
    created.add((deviceId: deviceId, params: params));
    return {'id': 'chn_${(++createCount).toString().padLeft(16, '0')}', 'state': 'requested'};
  }

  @override
  Future<Map<String, dynamic>> get(String id) => throw UnimplementedError();
  bool streaming = false;
  Object? streamingError;
  @override
  Future<bool> logStreaming(String deviceId) async => streaming;
  @override
  Future<bool> setLogStreaming(String deviceId, bool allow) async {
    if (streamingError != null) throw streamingError!;
    return streaming = allow;
  }
}

Map<String, dynamic> hello({String name = 'log.tail', int version = 1, String state = 'live', int oldest = 0, int latest = 0}) => {
      'type': 'hello',
      'channel': {'id': 'chn_0123456789abcdef', 'state': state},
      'kind': {'name': name, 'version': version},
      'oldest_seq': oldest,
      'latest_seq': latest,
    };

Map<String, dynamic> data(int first, List<String> texts, {int dropped = 0}) => {
      'type': 'data',
      'first_seq': first,
      'items': [for (final t in texts) {'text': t, 'ts': 1.0}],
      'dropped': dropped,
    };
