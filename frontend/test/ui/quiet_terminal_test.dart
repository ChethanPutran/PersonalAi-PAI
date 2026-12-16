import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/channels/channel_api.dart' show ChannelRefusal;
import 'package:pai_mobile/models/device.dart';
import 'package:pai_mobile/terminal/terminal_api.dart';
import 'package:pai_mobile/terminal/terminal_session.dart';
import 'package:pai_mobile/ui/shell/pai_shell.dart';
import 'package:pai_mobile/ui/shell/pai_tab.dart';
import 'package:pai_mobile/ui/terminal/terminal_quiet.dart';
import 'package:pai_mobile/ui/theme/theme.dart';

import 'golden_harness.dart';

/// The quiet Terminal against the Terminal / PhoneTerminal boards: the password first, then the shell with its
/// session clock and End; the phone's extra keys and command line send what they say.
final _now = DateTime(2026, 11, 23, 14, 10);

class _Socket implements TerminalSocket {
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
  void out(String text) => push({'type': 'output', 'data': base64Encode(utf8.encode(text))});
  List<String> get typed => [
    for (final f in sent)
      if (f['type'] == 'input') f['data'] as String,
  ];
}

class _Api implements TerminalApi {
  bool switchOn = true;
  final opens = <List<String>>[];
  final closes = <String>[];
  @override
  Future<TerminalOpened> open(String deviceId, String pw) async {
    opens.add([deviceId, pw]);
    if (!switchOn) {
      throw ChannelRefusal('The terminal is turned off for this device: turn it on in Devices.', status: 403);
    }
    return const TerminalOpened(sessionId: 'trm_0123456789abcdef', ticket: 'tk');
  }

  @override
  Future<void> close(String sessionId) async => closes.add(sessionId);
  @override
  Uri streamUri(String sessionId, String ticket, int cols, int rows) => Uri.parse('ws://x/$sessionId');
  @override
  Future<bool> access(String deviceId) async => switchOn;
  @override
  Future<bool> setAccess(String deviceId, bool allow) async => switchOn = allow;
}

final _desk = DeviceInfo(
  id: 'desk-linux',
  name: 'Desk Linux',
  appVersion: '1.0.0',
  runtimeVersion: '1.0.0',
  platform: 'linux',
  osVersion: 'Ubuntu 24.04',
  architecture: 'x86_64',
  deviceType: 'desktop',
  status: 'online',
  connected: true,
);

const _g = '\x1b[32m', _b = '\x1b[34m', _y = '\x1b[33m', _r = '\x1b[31m', _0 = '\x1b[0m';

String _boardOutput(bool phone) {
  String prompt(String cmd) => '${_g}me@desk$_0:$_b~/work/pai$_0\$ $cmd\r\n';
  if (phone) {
    return '${prompt('ls')}${_b}config$_0  ${_b}data$_0  ${_b}device$_0  ${_b}frontend$_0  ${_b}prompts$_0  '
        '${_b}src$_0  ${_b}tests$_0\r\n'
        '${prompt('git status -s')}'
        ' ${_r}M$_0 frontend/lib/ui/shell/pai_shell.dart\r\n'
        ' ${_r}M$_0 frontend/lib/ui/home/home_screen.dart\r\n'
        '$_r??$_0 feature-work/\r\n'
        '${_g}me@desk$_0:$_b~/work/pai$_0\$ ';
  }
  return '${prompt('ls')}'
      '${_b}config  data  device  frontend  prompts  src  tests$_0  README.md\r\n'
      '${prompt('git status')}'
      'On branch ${_y}feat/ui-components-shell-home$_0\r\n'
      "Your branch is up to date with 'origin/feat/ui-components-shell-home'.\r\n\r\n"
      'Changes not staged for commit:\r\n'
      '  (use "git add <file>..." to update what will be committed)\r\n'
      '        ${_r}modified:   frontend/lib/ui/shell/pai_shell.dart$_0\r\n'
      '        ${_r}modified:   frontend/lib/ui/home/home_screen.dart$_0\r\n\r\n'
      'Untracked files:\r\n'
      '        ${_r}feature-work/$_0\r\n\r\n'
      '${prompt('df -h /data')}'
      'Filesystem      Size  Used Avail Use% Mounted on\r\n'
      '/dev/nvme1n1    1.8T  1.1T  640G  64% /data\r\n'
      '${_g}me@desk$_0:$_b~/work/pai$_0\$ ';
}

void main() {
  setUpAll(loadPaiFonts);

  Future<(_Api, _Socket)> pump(WidgetTester t, Size size, ThemeMode mode, {bool open = true}) async {
    final api = _Api();
    final socket = _Socket();
    addTearDown(() => unawaited(socket.controller.close()));
    await pumpHud(
      t,
      PaiShell(
        index: PaiTab.devices.index,
        onSelect: (_) {},
        onSignOut: () {},
        onHelp: () {},
        animateBackground: false,
        destinations: [for (final x in PaiTab.values) x == PaiTab.tasks ? x.destination.withBadge(1) : x.destination],
        body: QuietTerminal(api: api, device: _desk, connect: (_) => socket, onBack: () {}),
      ),
      size: size,
      mode: mode,
      look: AppLook.quiet,
      now: _now,
    );
    if (open) {
      await t.enterText(find.byKey(const Key('terminal-password')), 'secret-pass');
      await t.tap(find.byKey(const Key('terminal-open')));
      await t.pump();
      await t.pump();
      socket.push({'type': 'ready'});
      await t.pump();
      PaiClock.now = () => _now.add(const Duration(minutes: 4, seconds: 12));
      socket.out(_boardOutput(size.width < 720));
      for (var i = 0; i < 3; i++) {
        await t.pump(const Duration(milliseconds: 1000));
      }
    }
    return (api, socket);
  }

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    for (final (name, size) in [('desktop', const Size(1280, 800)), ('phone', const Size(390, 844))]) {
      testWidgets('terminal, $name, ${mode.name}', (t) async {
        await pump(t, size, mode);
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_terminal_${name}_${mode.name}');
      });
    }
  }

  testWidgets('desktop: before a session, the password card and the rules', (t) async {
    await pump(t, const Size(1280, 800), ThemeMode.light, open: false);
    expect(find.text('Before a session starts'), findsOneWidget);
    expect(find.byKey(const Key('terminal-empty')), findsOneWidget);
    expect(find.byKey(const Key('terminal-rules')), findsOneWidget);
    expect(find.byKey(const Key('terminal-close')), findsNothing);
    await t.tap(find.byKey(const Key('terminal-open')));
    await t.pump();
    expect(find.text('Enter your password.'), findsOneWidget);
    await expectGolden(t, 'quiet_terminal_before_desktop_light');
  });

  testWidgets('a switched-off device offers to turn it on, then opens', (t) async {
    final api = _Api()..switchOn = false;
    final socket = _Socket();
    addTearDown(() => unawaited(socket.controller.close()));
    await pumpHud(
      t,
      QuietTerminal(api: api, device: _desk, connect: (_) => socket),
      size: const Size(1280, 800),
      look: AppLook.quiet,
      now: _now,
    );
    await t.enterText(find.byKey(const Key('terminal-password')), 'pw');
    await t.tap(find.byKey(const Key('terminal-open')));
    await t.pump();
    expect(find.byKey(const Key('terminal-turn-on')), findsOneWidget);
    await t.tap(find.byKey(const Key('terminal-turn-on')));
    await t.pump();
    expect(api.switchOn, isTrue);
    await t.enterText(find.byKey(const Key('terminal-password')), 'pw');
    await t.tap(find.byKey(const Key('terminal-open')));
    await t.pump();
    await t.pump();
    expect(api.opens.last, ['desk-linux', 'pw']);
    expect(find.byKey(const Key('terminal-view')), findsOneWidget);
  });

  testWidgets('desktop: live session shows the clock; End session closes the shell', (t) async {
    final (api, socket) = await pump(t, const Size(1280, 800), ThemeMode.light);
    expect(find.text('Session 04:12 · ends after 15 min idle'), findsOneWidget);
    await t.tap(find.byKey(const Key('terminal-close')));
    await t.pump();
    expect(socket.sent.last['type'], 'close');
    expect(api.closes, ['trm_0123456789abcdef']);
    expect(find.text('Session closed'), findsOneWidget);
  });

  testWidgets('phone: keys and the command line send what they say; Ctrl applies to the next key', (t) async {
    final (_, socket) = await pump(t, const Size(390, 844), ThemeMode.light);
    await t.enterText(find.byKey(const Key('terminal-command')), 'ls -la');
    await t.testTextInput.receiveAction(TextInputAction.send);
    await t.pump();
    expect(socket.typed.last, 'ls -la\r');
    await t.tap(find.byKey(const Key('key-ctrl')));
    await t.pump();
    await t.enterText(find.byKey(const Key('terminal-command')), 'c');
    await t.testTextInput.receiveAction(TextInputAction.send);
    await t.pump();
    expect(socket.typed.last, '\x03\r');
    await t.tap(find.byKey(const Key('key-Esc')));
    await t.pump();
    expect(socket.typed.last, '\x1b');
  });

  test('withModifiers and sessionClock', () {
    expect(withModifiers('d', ctrl: true), '\x04');
    expect(withModifiers('x', alt: true), '\x1bx');
    expect(withModifiers('abc'), 'abc');
    expect(sessionClock(const Duration(minutes: 4, seconds: 12)), '04:12');
    expect(sessionClock(const Duration(hours: 1, minutes: 2, seconds: 9)), '1:02:09');
  });
}
