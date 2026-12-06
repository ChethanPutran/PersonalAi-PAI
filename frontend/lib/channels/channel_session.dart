// lib/channels/channel_session.dart
//
// One viewer's connection to one channel: gets a one-time ticket, opens the subscriber WebSocket, keeps a bounded
// buffer of lines, ignores duplicates by sequence number, shows exact gaps, and reconnects with `from_seq` after a
// drop. UI updates are coalesced (at most one rebuild per `notifyEvery`, however many frames arrive).
import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:web_socket_channel/web_socket_channel.dart';

import 'channel_api.dart';
import 'channel_frames.dart';

enum SessionPhase { connecting, live, reconnecting, ended, unsupported, lost }

/// The socket as the session uses it (a fake in tests).
abstract class ChannelSocket {
  Stream<dynamic> get stream;
  int? get closeCode;
  Future<void> close();
}

typedef ChannelSocketFactory = ChannelSocket Function(Uri uri);

class _WsSocket implements ChannelSocket {
  _WsSocket(this._ws);
  final WebSocketChannel _ws;
  @override
  Stream<dynamic> get stream => _ws.stream;
  @override
  int? get closeCode => _ws.closeCode;
  @override
  Future<void> close() async {
    try {
      await _ws.sink.close();
    } catch (_) {}
  }
}

ChannelSocket connectWebSocket(Uri uri) => _WsSocket(WebSocketChannel.connect(uri));

class ChannelNotice {
  ChannelNotice(this.kind, this.detail);
  final String kind;
  final String detail;
}

class ChannelSession extends ChangeNotifier {
  ChannelSession({
    required this.api,
    required this.channelId,
    this.connect = connectWebSocket,
    this.maxLines = 5000,
    this.notifyEvery = const Duration(milliseconds: 100),
    this.backoff = const [Duration(seconds: 1), Duration(seconds: 2), Duration(seconds: 4), Duration(seconds: 8), Duration(seconds: 15)],
    this.maxFailures = 8,
  });

  final ChannelApi api;
  final String channelId;
  final ChannelSocketFactory connect;
  final int maxLines;
  final Duration notifyEvery;
  final List<Duration> backoff;
  final int maxFailures;

  // ---- what the screen reads
  SessionPhase _phase = SessionPhase.connecting;
  final List<LogLine> _lines = [];
  List<LogLine>? _frozen;                 // set while paused: the screen keeps showing this
  int _arrivedWhilePaused = 0;
  int droppedByDevice = 0;                // lines the device discarded to respect its limits
  int missedLines = 0;                    // lines a gap says this viewer never received
  int badItems = 0;                       // items that did not match the kind (dropped, never shown)
  int rotations = 0;
  String? stateName;
  String? endedReason;
  String? endedMessage;
  String? problem;                        // plain words for "could not connect"
  final List<ChannelNotice> notices = [];

  SessionPhase get phase => _phase;
  bool get paused => _frozen != null;
  List<LogLine> get lines => _frozen ?? _lines;
  int get newWhilePaused => _arrivedWhilePaused;
  int get lastSeq => _lastSeq;
  bool get ended => _phase == SessionPhase.ended || _phase == SessionPhase.unsupported || _phase == SessionPhase.lost;

  // ---- internals
  int _lastSeq = 0;
  int _failures = 0;
  int _fromSeqOverride = -1;
  ChannelSocket? _socket;
  StreamSubscription<dynamic>? _sub;
  Timer? _retry;
  Timer? _pending;
  bool _disposed = false;
  bool _stopRequested = false;
  bool _gotHello = false;

  /// Opens the stream (first connect, or after "Start again" made a new session).
  Future<void> start() => _open();

  Future<void> _open() async {
    if (_disposed || ended) return;
    _setPhase(_gotHello || _failures > 0 ? SessionPhase.reconnecting : SessionPhase.connecting);
    final String ticket;
    try {
      ticket = await api.ticket(channelId);
    } catch (e) {
      final r = refusalFrom(e);
      if (r.status == 404 || r.status == 410) return _end('expired', 'This log no longer exists. Start it again.');
      return _failed(r.message);
    }
    if (_disposed || _stopRequested) return;
    final from = _fromSeqOverride >= 0 ? _fromSeqOverride : (_lastSeq == 0 ? 0 : _lastSeq + 1);
    _fromSeqOverride = -1;
    try {
      final s = connect(api.streamUri(channelId, ticket, from));
      _socket = s;
      _gotHello = false;
      _sub = s.stream.listen(_onMessage, onError: (Object e) => _dropped(), onDone: _dropped, cancelOnError: true);
    } catch (e) {
      _failed("Couldn't open the live connection.");
    }
  }

  void _onMessage(dynamic message) {
    if (_disposed) return;
    Object? json;
    try {
      json = jsonDecode(message is String ? message : utf8.decode(message as List<int>));
    } catch (_) {
      return;                                               // not JSON: ignore
    }
    final frame = parseFrame(json);
    if (frame == null) return;
    switch (frame) {
      case HelloFrame():
        if (!canRender(frame.kindName, frame.kindVersion)) {
          // Never render by guessing: a newer or unknown kind is not shown.
          _detach();
          _phase = SessionPhase.unsupported;
          endedMessage = 'Update the app to view this stream (${frame.kindName} version ${frame.kindVersion}).';
          _flush();
          return;
        }
        _gotHello = true;
        _failures = 0;
        problem = null;
        stateName = frame.state;
        if (_phase != SessionPhase.ended) _phase = SessionPhase.live;
      case DataFrame():
        _applyData(frame);
      case GapFrame():
        missedLines += frame.count;
        if (frame.toSeq > _lastSeq) _lastSeq = frame.toSeq;
        _notice('gap', '${frame.count} lines were missed (${frame.fromSeq} to ${frame.toSeq}).');
      case EventFrame():
        if (frame.kind == 'rotated') rotations++;
        _notice(frame.kind, frame.detail);
      case StateFrame():
        stateName = frame.state;
      case ClosedFrame():
        _end(frame.reason, frame.message.isNotEmpty ? frame.message : closedHeadline(frame.reason));
        return;
    }
    _changed();
  }

  void _applyData(DataFrame f) {
    droppedByDevice += f.dropped;
    badItems += f.bad;
    for (var i = 0; i < f.items.length; i++) {
      final seq = f.firstSeq + i;
      if (seq <= _lastSeq) continue;                        // a duplicate (a replay overlapping what we have)
      _lastSeq = seq;
      final it = f.items[i];
      if (it == null) continue;
      _lines.add(LogLine(seq, it.text, it.ts));
      if (_frozen != null) _arrivedWhilePaused++;
    }
    if (_lines.length > maxLines + 500) _lines.removeRange(0, _lines.length - maxLines);
  }

  void _notice(String kind, String detail) {
    notices.add(ChannelNotice(kind, detail));
    if (notices.length > 20) notices.removeAt(0);
  }

  void _dropped() {
    _detach();
    if (_disposed || ended || _stopRequested) return;
    final code = _socket?.closeCode;
    _socket = null;
    if (code == 4404) return _end('source_error', 'This log no longer exists. Start it again.');
    if (code == 4409) {
      _fromSeqOverride = 0;                                 // we were ahead of what the server has: take it from the start
    }
    _failures++;
    if (_failures > maxFailures) {
      _phase = SessionPhase.lost;
      problem = "Lost the connection to this log. It may still be running; open it again to check.";
      _flush();
      return;
    }
    _setPhase(SessionPhase.reconnecting);
    final wait = backoff[(_failures - 1).clamp(0, backoff.length - 1)];
    _retry?.cancel();
    _retry = Timer(wait, () => unawaited(_open()));
  }

  void _failed(String message) {
    problem = message;
    _failures++;
    if (_failures > maxFailures) {
      _phase = SessionPhase.lost;
      _flush();
      return;
    }
    _setPhase(SessionPhase.reconnecting);
    _retry?.cancel();
    _retry = Timer(backoff[(_failures - 1).clamp(0, backoff.length - 1)], () => unawaited(_open()));
  }

  void _end(String reason, String message) {
    _detach();
    _phase = SessionPhase.ended;
    endedReason = reason;
    endedMessage = message;
    _retry?.cancel();
    _flush();
  }

  void _detach() {
    _sub?.cancel();
    _sub = null;
    final s = _socket;
    if (s != null) unawaited(s.close());
  }

  // ---- user actions
  /// Pause freezes what the screen shows; lines keep arriving underneath (up to the buffer's cap).
  void pause() {
    if (_frozen != null) return;
    _frozen = List<LogLine>.of(_lines);
    _arrivedWhilePaused = 0;
    _flush();
  }

  void resume() {
    if (_frozen == null) return;
    _frozen = null;
    _arrivedWhilePaused = 0;
    _flush();
  }

  /// Stop the log for everyone and end this session.
  Future<void> stop() async {
    _stopRequested = true;
    _retry?.cancel();
    try {
      await api.close(channelId);
    } catch (e) {
      debugPrint('[Channel] could not stop $channelId: ${refusalFrom(e)}');
    }
    _end('user_closed', closedHeadline('user_closed'));
  }

  // ---- coalesced notifications
  void _setPhase(SessionPhase p) {
    if (_phase == p) return;
    _phase = p;
    _changed();
  }

  void _changed() {
    if (_disposed) return;
    if (notifyEvery == Duration.zero) return notifyListeners();
    _pending ??= Timer(notifyEvery, () {
      _pending = null;
      if (!_disposed) notifyListeners();
    });
  }

  void _flush() {
    _pending?.cancel();
    _pending = null;
    if (!_disposed) notifyListeners();
  }

  @override
  void dispose() {
    _disposed = true;
    _retry?.cancel();
    _pending?.cancel();
    _detach();
    super.dispose();
  }
}
