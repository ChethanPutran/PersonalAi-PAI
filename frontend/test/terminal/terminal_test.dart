import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/channels/channel_api.dart' show ChannelRefusal;
import 'package:pai_mobile/models/device.dart';
import 'package:pai_mobile/terminal/terminal_api.dart';
import 'package:pai_mobile/terminal/terminal_session.dart';
import 'package:pai_mobile/ui/terminal/open_terminal.dart';

class FakeSocket implements TerminalSocket {
  final controller = StreamController<dynamic>();
  final sent = <Map<String, dynamic>>[];
  bool closed = false;
  @override
  Stream<dynamic> get stream => controller.stream;
  @override
  void send(String text) => sent.add(jsonDecode(text) as Map<String, dynamic>);
  @override
  Future<void> close() async => closed = true;
  void push(Map<String, dynamic> f) => controller.add(jsonEncode(f));
}

class FakeApi implements TerminalApi {
  bool switchOn = false;
  String password = 'secret-pass';
  final opens = <List<String>>[];
  final closes = <String>[];
  @override
  Future<TerminalOpened> open(String deviceId, String pw) async {
    opens.add([deviceId, pw]);
    if (!switchOn) {
      throw ChannelRefusal(
        'The terminal is turned off for this device: turn it on in this device\'s settings.',
        status: 403,
      );
    }
    if (pw != password) throw ChannelRefusal('Wrong password.', status: 403);
    return const TerminalOpened(sessionId: 'trm_0123456789abcdef', ticket: 'tk');
  }

  @override
  Future<void> close(String sessionId) async => closes.add(sessionId);
  @override
  Uri streamUri(String sessionId, String ticket, int cols, int rows) =>
      Uri.parse('ws://x/terminal/$sessionId/stream?ticket=$ticket&cols=$cols&rows=$rows');
  @override
  Future<bool> access(String deviceId) async => switchOn;
  @override
  Future<bool> setAccess(String deviceId, bool allow) async => switchOn = allow;
}

DeviceInfo device(String id, String name, {bool connected = true}) => DeviceInfo(
  id: id,
  name: name,
  appVersion: '1',
  runtimeVersion: '1',
  platform: 'linux',
  osVersion: '6',
  architecture: 'x86_64',
  deviceType: 'server',
  status: connected ? 'online' : 'offline',
  connected: connected,
);

void main() {
  group('TerminalSession', () {
    test('shell output reaches the terminal, even a character split across frames', () async {
      final sock = FakeSocket();
      final s = TerminalSession(
        api: FakeApi(),
        opened: const TerminalOpened(sessionId: 'trm_0123456789abcdef', ticket: 'tk'),
        connect: (_) => sock,
      );
      s.start();
      sock.push({'type': 'ready'});
      final euro = utf8.encode('€');
      sock.push({
        'type': 'output',
        'data': base64Encode([...utf8.encode('hi '), euro[0], euro[1]]),
      });
      sock.push({
        'type': 'output',
        'data': base64Encode([euro[2], ...utf8.encode('\r\n')]),
      });
      await Future<void>.delayed(Duration.zero);
      expect(s.isLive, isTrue);
      expect(s.terminal.buffer.lines[0].toString().trimRight(), 'hi €');
      s.dispose();
    });

    test('keystrokes and resizes are sent; an exit frame ends the session', () async {
      final sock = FakeSocket();
      final s = TerminalSession(
        api: FakeApi(),
        opened: const TerminalOpened(sessionId: 'trm_0123456789abcdef', ticket: 'tk'),
        connect: (_) => sock,
      );
      s.start();
      s.terminal.textInput('ls\r');
      s.terminal.resize(100, 30);
      expect(sock.sent, contains(equals({'type': 'input', 'data': 'ls\r'})));
      expect(sock.sent, contains(equals({'type': 'resize', 'cols': 100, 'rows': 30})));
      sock.push({'type': 'exit', 'code': 0, 'reason': 'the shell ended'});
      await Future<void>.delayed(Duration.zero);
      expect(s.phase, TerminalPhase.ended);
      expect(s.endReason, 'the shell ended');
      s.terminal.textInput('after');
      expect(sock.sent.where((f) => f['data'] == 'after'), isEmpty); // nothing is sent once it is over
      expect(sock.closed, isTrue);
      s.dispose();
    });

    test('closing tells the backend and the device; leaving the screen closes the socket', () async {
      final sock = FakeSocket();
      final api = FakeApi();
      final s = TerminalSession(
        api: api,
        opened: const TerminalOpened(sessionId: 'trm_0123456789abcdef', ticket: 'tk'),
        connect: (_) => sock,
      );
      s.start();
      await s.closeSession();
      expect(sock.sent, contains(equals({'type': 'close'})));
      expect(api.closes, ['trm_0123456789abcdef']);
      s.dispose();
      final sock2 = FakeSocket();
      final s2 = TerminalSession(
        api: api,
        opened: const TerminalOpened(sessionId: 'trm_fedcba9876543210', ticket: 't'),
        connect: (_) => sock2,
      )..start();
      s2.dispose();
      expect(sock2.closed, isTrue);
    });

    test('dropped connection is reported, not hidden', () async {
      final sock = FakeSocket();
      final s = TerminalSession(
        api: FakeApi(),
        opened: const TerminalOpened(sessionId: 'trm_0123456789abcdef', ticket: 'tk'),
        connect: (_) => sock,
      )..start();
      await sock.controller.close();
      await Future<void>.delayed(Duration.zero);
      expect(s.phase, TerminalPhase.ended);
      expect(s.endReason, 'The connection closed.');
      s.dispose();
    });
  });

  group('refusals', () {
    test('plain words and the switch-off detection', () {
      expect(isSwitchOff(ChannelRefusal('The terminal is turned off for this device', status: 403)), isTrue);
      expect(isSwitchOff(ChannelRefusal('Wrong password.', status: 403)), isFalse);
      expect(terminalRefusalFrom(StateError('x')).message, contains("Couldn't reach"));
    });
  });

  group('open dialog', () {
    Future<FakeApi> pump(WidgetTester t, {List<DeviceInfo>? devices}) async {
      final api = FakeApi();
      await t.pumpWidget(
        MaterialApp(
          home: Builder(
            builder: (c) => Scaffold(
              body: TextButton(
                onPressed: () => openTerminal(
                  c,
                  api: api,
                  devices: () => devices ?? [device('d1', 'Server box'), device('d2', 'Offline one', connected: false)],
                  connect: (_) => FakeSocket(),
                ),
                child: const Text('go'),
              ),
            ),
          ),
        ),
      );
      await t.tap(find.text('go'));
      await t.pumpAndSettle();
      return api;
    }

    testWidgets('only connected devices are offered, and it explains what it does', (t) async {
      await pump(t);
      expect(find.textContaining('Everything you type goes to that device'), findsOneWidget);
      expect(find.text('Server box'), findsOneWidget);
      expect(find.text('Offline one'), findsNothing);
    });

    testWidgets('switch off: the refusal is shown with an offer to turn it on, then it opens', (t) async {
      final api = await pump(t);
      await t.enterText(find.byKey(const ValueKey('terminal-password')), 'secret-pass');
      await t.tap(find.byKey(const ValueKey('terminal-open')));
      await t.pumpAndSettle();
      expect(find.textContaining('turned off'), findsOneWidget);
      await t.tap(find.byKey(const ValueKey('terminal-turn-on')));
      await t.pumpAndSettle();
      expect(api.switchOn, isTrue);
      expect(find.byKey(const ValueKey('terminal-turn-on')), findsNothing);
      await t.tap(find.byKey(const ValueKey('terminal-open')));
      await t.pump();
      await t.pump(const Duration(milliseconds: 300));
      expect(api.opens.length, 2);
      expect(find.byKey(const ValueKey('terminal-status')), findsOneWidget); // the terminal screen is up
    });

    testWidgets('a wrong password stays in the dialog with plain words and clears nothing else', (t) async {
      final api = await pump(t);
      api.switchOn = true;
      await t.enterText(find.byKey(const ValueKey('terminal-password')), 'nope');
      await t.tap(find.byKey(const ValueKey('terminal-open')));
      await t.pumpAndSettle();
      expect(find.text('Wrong password.'), findsOneWidget);
      expect(find.byKey(const ValueKey('terminal-turn-on')), findsNothing);
    });

    testWidgets('no connected device: says so and cannot open', (t) async {
      await pump(t, devices: [device('d2', 'Offline one', connected: false)]);
      expect(find.byKey(const ValueKey('terminal-no-devices')), findsOneWidget);
      final open = t.widget<FilledButton>(find.byKey(const ValueKey('terminal-open')));
      expect(open.onPressed, isNull);
    });
  });
}
