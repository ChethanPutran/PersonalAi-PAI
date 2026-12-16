import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/channels/channel_session.dart';
import 'package:pai_mobile/models/device.dart';
import 'package:pai_mobile/ui/channels/log_tail_screen.dart';
import 'package:pai_mobile/ui/channels/start_log_sheet.dart';
import 'package:pai_mobile/ui/shell/pai_shell.dart';
import 'package:pai_mobile/ui/shell/pai_tab.dart';

import '../channels/fakes.dart';
import 'golden_harness.dart';

/// The quiet live log against the LiveLogs / PhoneLiveLogs boards: the path and device in the header, Live / Pause /
/// Stop, level filters and search over a dark card of coloured lines, and (desktop) the start form beside it.
final _now = DateTime(2026, 11, 23, 14, 10);

class _Env {
  final api = FakeApi();
  final sockets = <FakeSocket>[];
  FakeSocket get sock => sockets.last;
  ChannelSocket connect(Uri u) {
    final s = FakeSocket(u);
    sockets.add(s);
    return s;
  }

  ChannelSession session([String id = 'chn_0000000000000001']) => ChannelSession(
    api: api,
    channelId: id,
    connect: connect,
    notifyEvery: Duration.zero,
    backoff: const [Duration(milliseconds: 1)],
  );
}

DeviceInfo _dev(String id, String name, String platform, String type, {bool current = false}) => DeviceInfo(
  id: id,
  name: name,
  appVersion: '1.0.0',
  runtimeVersion: '1.0.0',
  platform: platform,
  osVersion: '',
  architecture: 'x86_64',
  deviceType: type,
  status: 'online',
  connected: true,
  isCurrent: current,
);

final _devices = [
  _dev('pixel-8', 'Pixel 8', 'android', 'mobile', current: true),
  _dev('desk-linux', 'Desk Linux', 'linux', 'desktop'),
];

const _desktopLines = [
  '12:04:01 INFO   epoch 7/20 started, 1 812 batches',
  '12:04:09 INFO   step 1400  loss 0.412  lr 3.0e-4  12.1 it/s',
  '12:04:17 INFO   step 1500  loss 0.398  lr 3.0e-4  12.3 it/s',
  '12:04:18 WARN   grad norm 9.84 above 5.0, clipped',
  '12:04:25 INFO   step 1600  loss 0.391  lr 3.0e-4  12.2 it/s',
  '12:04:26 INFO   logging in to tracker with api_key=[REDACTED]',
  '12:04:33 INFO   step 1700  loss 0.385  lr 2.9e-4  12.0 it/s',
  '12:04:40 WARN   dataloader worker 3 slow: 2.1 s for one batch',
  '12:04:41 INFO   step 1800  loss 0.379  lr 2.9e-4  11.8 it/s',
];

const _phoneLines = [
  '12:04:11 INFO  epoch 14/40 loss 0.412 lr 3.0e-4',
  '12:04:39 INFO  epoch 14/40 step 900/1200',
  '12:05:02 WARN  grad norm 18.2 clipped to 5.0',
  '12:05:30 INFO  epoch 14/40 step 1200/1200',
  '12:05:31 INFO  saved checkpoint ckpt-14.pt (412 MB)',
  '12:05:44 ERROR dataloader worker 3 exited (code -9)',
  '12:05:45 INFO  restarting worker 3',
  '12:06:10 INFO  epoch 15/40 loss 0.398',
];

void main() {
  setUpAll(loadPaiFonts);

  Future<_Env> pump(WidgetTester t, Size size, ThemeMode mode) async {
    final env = _Env();
    final phone = size.width < 720;
    final path = phone ? '~/runs/resnet/train.log' : '/home/you/train.log';
    await pumpHud(
      t,
      PaiShell(
        index: PaiTab.devices.index,
        onSelect: (_) {},
        onSignOut: () {},
        onHelp: () {},
        animateBackground: false,
        destinations: [for (final x in PaiTab.values) x == PaiTab.tasks ? x.destination.withBadge(1) : x.destination],
        body: Navigator(
          onDidRemovePage: (_) {},
          pages: [
            const MaterialPage<void>(child: SizedBox()),
            MaterialPage<void>(
              child: LogTailScreen(
                api: env.api,
                session: env.session(),
                title: 'train.log',
                connect: env.connect,
                devices: () => _devices,
                thisDeviceId: 'pixel-8',
                deviceId: 'desk-linux',
                params: {'path': path, 'follow': true, 'backlog_lines': 200},
                backLabel: 'Devices',
              ),
            ),
          ],
        ),
      ),
      size: size,
      mode: mode,
      look: AppLook.quiet,
      now: _now,
    );
    await t.pump(const Duration(milliseconds: 50));
    env.sock.send(hello());
    env.sock.send(data(1, phone ? _phoneLines : _desktopLines));
    for (var i = 0; i < 6; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    return env;
  }

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    for (final (name, size) in [('desktop', const Size(1280, 800)), ('phone', const Size(390, 844))]) {
      testWidgets('live log, $name, ${mode.name}', (t) async {
        await pump(t, size, mode);
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_live_log_${name}_${mode.name}');
      });
    }
  }

  testWidgets('desktop: header names the path and device; levels filter; Pause pauses', (t) async {
    await pump(t, const Size(1280, 800), ThemeMode.light);
    expect(t.widget<Text>(find.byKey(const Key('log-title'))).data, '/home/you/train.log');
    expect(find.text('Desk Linux · following the end of the file'), findsOneWidget);
    expect(find.text('Live'), findsOneWidget);
    await t.tap(find.byKey(const Key('level-warn')));
    await t.pump();
    expect(find.text('2 of 9 lines'), findsOneWidget);
    await t.tap(find.byKey(const Key('pause')));
    await t.pump();
    expect(find.text('Paused'), findsOneWidget);
    expect(find.text('Resume'), findsOneWidget);
  });

  testWidgets('desktop: the side form opens another log in the same viewer', (t) async {
    final env = await pump(t, const Size(1280, 800), ThemeMode.light);
    expect(find.byKey(const Key('log-side')), findsOneWidget);
    await t.enterText(find.byKey(const Key('log-path')), '/var/log/syslog');
    await t.tap(find.byKey(const Key('log-start')));
    await t.pump();
    await t.pump(const Duration(milliseconds: 50));
    expect(env.api.created.single.params['path'], '/var/log/syslog');
    expect(env.api.created.single.deviceId, 'desk-linux');
    expect(t.widget<Text>(find.byKey(const Key('log-title'))).data, '/var/log/syslog');
  });

  testWidgets('phone: Errors shows only errors; Stop asks first', (t) async {
    final env = await pump(t, const Size(390, 844), ThemeMode.light);
    expect(find.text('train.log'), findsOneWidget);
    await t.tap(find.byKey(const Key('level-error')));
    await t.pump();
    expect(find.textContaining('dataloader worker 3 exited', findRichText: true), findsOneWidget);
    expect(find.textContaining('restarting worker 3', findRichText: true), findsNothing);
    await t.tap(find.byKey(const Key('stop')));
    await t.pump();
    await t.tap(find.byKey(const Key('confirm-stop')));
    await t.pump();
    expect(env.api.stopped, isNotEmpty);
  });

  testWidgets('the start dialog in the quiet look opens the viewer on the caller\'s navigator', (t) async {
    final env = _Env();
    final inner = GlobalKey<NavigatorState>();
    await pumpHud(
      t,
      Navigator(
        key: inner,
        onGenerateRoute: (_) => MaterialPageRoute<void>(
          builder: (c) => Scaffold(
            body: TextButton(
              onPressed: () => openLiveLog(
                c,
                api: env.api,
                devices: () => _devices,
                thisDeviceId: 'pixel-8',
                initialDeviceId: 'desk-linux',
                connect: env.connect,
                backLabel: 'Devices',
              ),
              child: const Text('open'),
            ),
          ),
        ),
      ),
      size: const Size(1280, 800),
      mode: ThemeMode.light,
      look: AppLook.quiet,
      now: _now,
    );
    await t.tap(find.text('open'));
    await t.pump();
    await t.pump(const Duration(milliseconds: 300));
    expect(find.text('Follow a file on one of your devices.'), findsOneWidget);
    await expectLater(find.byType(Overlay).first, matchesGoldenFile('../goldens/quiet_live_log_start_light.png'));
    await t.enterText(find.byKey(const Key('log-path')), '/home/you/train.log');
    await t.tap(find.byKey(const Key('log-start')));
    for (var i = 0; i < 4; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    expect(inner.currentState!.canPop(), isTrue);
    expect(find.byType(LogTailScreen), findsOneWidget);
    expect(find.text('Follow a file on one of your devices.'), findsNothing);
  });
}
