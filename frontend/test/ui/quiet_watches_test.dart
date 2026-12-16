import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/models/device.dart';
import 'package:pai_mobile/ui/shell/pai_shell.dart';
import 'package:pai_mobile/ui/shell/pai_tab.dart';
import 'package:pai_mobile/ui/watches/watches_screen.dart';
import 'package:pai_mobile/watch/watch_api.dart';

import '../channels/fakes.dart';
import 'golden_harness.dart';

/// The quiet Watches against the Watches / PhoneWatches boards: the watched jobs as cards beside the selected one's
/// facts, its last report, the "keep the last lines" switch and Stop watching; on a phone the selected job as a large
/// card above the other watches. Actions are the HUD screen's.
final _now = DateTime(2026, 11, 23, 14, 10);

Map<String, dynamic> _raw(
  String id,
  String name,
  String status, {
  String condition = 'ok',
  String device = 'desk',
  String process = 'python train.py',
  String summary = '',
  String created = '2026-11-23T11:56:00',
  bool context = false,
  bool saved = false,
}) => {
  'id': id,
  'name': name,
  'device_id': device,
  'status': status,
  'condition': condition,
  'summary': summary,
  'spec': {
    'log': {'path': '/home/me/runs/$id.log'},
    'process': {'name': process},
  },
  'created_at': created,
  'failure_context': {'enabled': context, 'saved': saved, 'noted': false},
};

class _Api implements WatchApi {
  _Api(this.rows);
  final List<Map<String, dynamic>> rows;
  final calls = <String>[];
  @override
  Future<List<WatchView>> list() async => [for (final r in rows) ?WatchView.tryParse(r)];
  @override
  Future<void> stop(String id) async {
    calls.add('stop:$id');
    for (final r in rows) {
      if (r['id'] == id) r['status'] = 'stopped';
    }
  }

  @override
  Future<void> setFailureContext(String id, bool enabled) async {
    calls.add('context:$id:$enabled');
    for (final r in rows) {
      if (r['id'] == id) r['failure_context'] = {'enabled': enabled, 'saved': false, 'noted': false};
    }
  }

  @override
  Future<FailureContext> failureContext(String id) async => const FailureContext(lines: ['Traceback', 'OOM']);
  @override
  Future<void> remove(String id) async {
    calls.add('remove:$id');
    rows.removeWhere((r) => r['id'] == id);
  }
}

DeviceInfo _dev(String id, String name) => DeviceInfo(
  id: id,
  name: name,
  appVersion: '1',
  runtimeVersion: '1',
  platform: 'linux',
  osVersion: '1',
  architecture: 'x86_64',
  deviceType: 'server',
  status: 'online',
  capabilities: const [],
  metadata: const {},
);

List<Map<String, dynamic>> _rows() => [
  _raw(
    'w1',
    'Speech model training',
    'active',
    summary: 'epoch 5/12  step 1880/4400  loss 0.407\nsaved checkpoint ckpt-05-1880.pt',
    context: true,
  ),
  _raw(
    'w2',
    'Video export',
    'finished',
    process: 'ffmpeg',
    summary: 'Finished 18 min ago.',
    created: '2026-11-23T12:30:00',
  ),
  _raw(
    'w3',
    'Nightly photo sync',
    'active',
    condition: 'stalled',
    device: 'srv',
    process: 'rsync',
    summary: 'No new log lines for 20 min.',
  ),
];

void main() {
  setUpAll(loadPaiFonts);

  Future<_Api> pump(WidgetTester t, Size size, ThemeMode mode) async {
    final api = _Api(_rows());
    await pumpHud(
      t,
      PaiShell(
        index: PaiTab.watches.index,
        onSelect: (_) {},
        onSignOut: () {},
        onHelp: () {},
        animateBackground: false,
        destinations: [for (final x in PaiTab.values) x.destination],
        body: Navigator(
          onDidRemovePage: (_) {},
          pages: [
            const MaterialPage<void>(child: SizedBox()),
            MaterialPage<void>(
              child: WatchesScreen(
                api: api,
                channels: FakeApi(),
                devices: () => [_dev('desk', 'Desk Linux'), _dev('srv', 'Home server')],
                connect: FakeSocket.new,
                fallbackPoll: const Duration(hours: 1),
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
    for (var i = 0; i < 4; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    return api;
  }

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    for (final (name, size) in [('desktop', const Size(1280, 800)), ('phone', const Size(390, 844))]) {
      testWidgets('watches, $name, ${mode.name}', (t) async {
        await pump(t, size, mode);
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_watches_${name}_${mode.name}');
      });
    }
  }

  testWidgets('desktop: the first running watch is in the pane with how long it has run', (t) async {
    await pump(t, const Size(1280, 800), ThemeMode.light);
    expect(find.byKey(const ValueKey('watch-pane-w1')), findsOneWidget);
    expect(find.text('2 h 14 min'), findsOneWidget);
    expect(find.text('Desk Linux · python train.py'), findsWidgets);
    expect(find.text('Stuck'), findsOneWidget);
  });

  testWidgets('desktop: the switch and Stop watching call the watch api', (t) async {
    final api = await pump(t, const Size(1280, 800), ThemeMode.light);
    await t.tap(find.byKey(const Key('context-switch-w1')));
    await t.pump(const Duration(milliseconds: 100));
    expect(api.calls, contains('context:w1:false'));
    await t.tap(find.byKey(const Key('stop-w1')));
    await t.pump(const Duration(milliseconds: 100));
    expect(api.calls, contains('stop:w1'));
  });

  testWidgets('desktop: picking a finished watch offers Remove, asked first', (t) async {
    final api = await pump(t, const Size(1280, 800), ThemeMode.light);
    await t.tap(find.byKey(const Key('watch-w2')));
    await t.pump(const Duration(milliseconds: 100));
    expect(find.byKey(const ValueKey('watch-pane-w2')), findsOneWidget);
    await t.tap(find.byKey(const Key('remove-w2')));
    await t.pumpAndSettle();
    expect(api.calls, isEmpty);
    await t.tap(find.text('Remove').last);
    await t.pumpAndSettle();
    expect(api.calls, contains('remove:w2'));
  });

  testWidgets('phone: another watch becomes the large card', (t) async {
    await pump(t, const Size(390, 844), ThemeMode.light);
    expect(find.byKey(const ValueKey('watch-pane-w1')), findsOneWidget);
    await t.tap(find.byKey(const Key('watch-w3')));
    await t.pump(const Duration(milliseconds: 100));
    expect(find.byKey(const ValueKey('watch-pane-w3')), findsOneWidget);
    expect(find.text('Other watches'), findsOneWidget);
  });
}
