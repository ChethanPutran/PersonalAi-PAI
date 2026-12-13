// lib/terminal/terminal_session.dart
//
// One viewer's connection to one terminal: opens the WebSocket with the single-use ticket, feeds the shell's bytes to
// the xterm `Terminal` (a character split across two frames still renders), and sends keystrokes and size changes
// back. Nothing typed or printed is stored. Leaving closes the shell on the device.
import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:web_socket_channel/web_socket_channel.dart';
import 'package:xterm/xterm.dart';

import 'terminal_api.dart';

enum TerminalPhase { connecting, live, ended }

/// The socket as the session uses it (a fake in tests).
abstract class TerminalSocket {
  Stream<dynamic> get stream;
  void send(String text);
  Future<void> close();
}

typedef TerminalSocketFactory = TerminalSocket Function(Uri uri);

class _WsTerminalSocket implements TerminalSocket {
  _WsTerminalSocket(this._ws);
  final WebSocketChannel _ws;
  @override
  Stream<dynamic> get stream => _ws.stream;
  @override
  void send(String text) => _ws.sink.add(text);
  @override
  Future<void> close() async {
    try {
      await _ws.sink.close();
    } catch (_) {}
  }
}

TerminalSocket connectTerminalSocket(Uri uri) => _WsTerminalSocket(WebSocketChannel.connect(uri));

class _TerminalSink implements Sink<String> {
  _TerminalSink(this._terminal);
  final Terminal _terminal;
  @override
  void add(String data) => _terminal.write(data);
  @override
  void close() {}
}

class TerminalSession extends ChangeNotifier {
  TerminalSession({required this.api, required this.opened, this.connect = connectTerminalSocket, int maxLines = 5000})
    : terminal = Terminal(maxLines: maxLines);

  final TerminalApi api;
  final TerminalOpened opened;
  final TerminalSocketFactory connect;
  final Terminal terminal;

  TerminalPhase _phase = TerminalPhase.connecting;
  String? _endReason;
  TerminalSocket? _socket;
  StreamSubscription<dynamic>? _sub;
  late final ByteConversionSink _decoder = const Utf8Decoder(
    allowMalformed: true,
  ).startChunkedConversion(_TerminalSink(terminal));
  bool _disposed = false;

  TerminalPhase get phase => _phase;
  String? get endReason => _endReason;
  bool get isLive => _phase == TerminalPhase.live;

  /// Opens the stream. Call once, after the screen is up (the terminal reports its real size first).
  void start() {
    if (_socket != null) return;
    final socket = connect(api.streamUri(opened.sessionId, opened.ticket, terminal.viewWidth, terminal.viewHeight));
    _socket = socket;
    terminal.onOutput = (data) {
      if (_phase != TerminalPhase.ended) socket.send(jsonEncode({'type': 'input', 'data': data}));
    };
    terminal.onResize = (cols, rows, _, _) {
      if (_phase != TerminalPhase.ended) socket.send(jsonEncode({'type': 'resize', 'cols': cols, 'rows': rows}));
    };
    _sub = socket.stream.listen(
      _onFrame,
      onError: (_) => _end('The connection was lost.'),
      onDone: () => _end('The connection closed.'),
    );
  }

  void _onFrame(dynamic raw) {
    if (raw is! String) return;
    final Object? f;
    try {
      f = jsonDecode(raw);
    } catch (_) {
      return;
    }
    if (f is! Map) return;
    switch (f['type']) {
      case 'ready':
        _phase = TerminalPhase.live;
        notifyListeners();
      case 'output':
        final data = f['data'];
        if (data is String) {
          try {
            _decoder.add(base64Decode(data));
          } catch (_) {}
        }
      case 'exit':
        final r = f['reason'];
        _end(r is String && r.isNotEmpty ? r : 'The session ended.');
    }
  }

  void _end(String reason) {
    if (_phase == TerminalPhase.ended) return;
    _phase = TerminalPhase.ended;
    _endReason = reason;
    terminal.write('\r\n\x1b[2m[$reason]\x1b[0m\r\n');
    unawaited(_sub?.cancel());
    unawaited(_socket?.close());
    if (!_disposed) notifyListeners();
  }

  /// The user closes the session: the shell on the device is stopped.
  Future<void> closeSession() async {
    final s = _socket;
    if (s != null && _phase != TerminalPhase.ended) s.send(jsonEncode({'type': 'close'}));
    _end('You closed the session.');
    try {
      await api.close(opened.sessionId);
    } catch (_) {}
  }

  @override
  void dispose() {
    _disposed = true;
    unawaited(_sub?.cancel());
    unawaited(_socket?.close()); // the backend closes the shell when the viewer's socket goes
    super.dispose();
  }
}
