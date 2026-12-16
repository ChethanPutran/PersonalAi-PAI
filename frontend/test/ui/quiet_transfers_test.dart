import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/models/device.dart';
import 'package:pai_mobile/transfer/transfer_tracker.dart';
import 'package:pai_mobile/ui/shell/pai_shell.dart';
import 'package:pai_mobile/ui/shell/pai_tab.dart';
import 'package:pai_mobile/ui/transfers/transfers_screen.dart';

import 'golden_harness.dart';

/// The quiet Transfers against the Transfers / PhoneTransfers boards: what is moving with progress and Cancel, what
/// moved earlier, and the "Send a file" form beside them (desktop) or as a page (phone).
final _now = DateTime(2026, 12, 16, 10, 30);

class _Api extends ApiClient {
  _Api() : super(baseUrl: 'http://x', apiPrefix: '/api/v1');
  List<Map<String, dynamic>> rows = [
    {
      'id': 'a',
      'status': 'uploading',
      'filename': 'model.bin',
      'from_device': 'desk',
      'from_name': 'Desk Linux',
      'to_device': 'srv',
      'to_name': 'Home server',
      'size': 1503238554,
      'percent': 62,
      'speed_bps': 39845888,
      'eta_seconds': 15,
      'elapsed_seconds': 41,
      'created_at': '2026-12-16T10:29:00Z',
    },
    {
      'id': 'b',
      'status': 'ready',
      'filename': 'Photos Dec.zip',
      'from_device': 'pixel',
      'from_name': 'Pixel 8',
      'to_device': 'desk',
      'to_name': 'Desk Linux',
      'size': 859832320,
      'percent': 27,
      'created_at': '2026-12-16T10:20:00Z',
    },
    {
      'id': 'c',
      'status': 'done',
      'filename': 'report.pdf',
      'from_device': 'desk',
      'from_name': 'Desk Linux',
      'to_device': 'pixel',
      'to_name': 'Pixel 8',
      'size': 2411724,
      'created_at': '2026-12-16T09:00:00Z',
    },
    {
      'id': 'd',
      'status': 'done',
      'filename': 'Q3 notes.pdf',
      'from_device': 'server',
      'from_name': 'PAI server',
      'to_device': 'desk',
      'to_name': 'Desk Linux',
      'size': 2202010,
      'saved_as': 'Q3 notes (1).pdf',
      'created_at': '2026-12-15T09:00:00Z',
    },
    {
      'id': 'e',
      'status': 'failed',
      'filename': 'backup.tar',
      'from_device': 'srv',
      'from_name': 'Home server',
      'to_device': 'desk',
      'to_name': 'Desk Linux',
      'error': 'Home server went offline at 48%',
      'created_at': '2026-12-14T09:00:00Z',
    },
  ];
  final posts = <(String, Map<String, dynamic>)>[];
  @override
  Future<dynamic> get(String path, {Map<String, String>? query}) async => path == '/transfers'
      ? {'transfers': rows}
      : {
          'effective': {'allowedPaths': <String>[]},
        };
  @override
  Future<dynamic> post(String path, Map<String, dynamic> body, {Map<String, String>? headers}) async {
    posts.add((path, body));
    return {};
  }
}

DeviceInfo _device(String id, String name, String platform, {String type = 'desktop'}) => DeviceInfo(
  id: id,
  name: name,
  appVersion: '1',
  runtimeVersion: '1',
  platform: platform,
  osVersion: '1',
  architecture: 'x86_64',
  deviceType: type,
  status: 'online',
  connected: true,
);

final _devices = [
  _device('desk', 'Desk Linux', 'linux'),
  _device('pixel', 'Pixel 8', 'android', type: 'phone'),
  _device('srv', 'Home server', 'linux', type: 'server'),
];

void main() {
  setUpAll(loadPaiFonts);

  Future<_Api> pump(WidgetTester t, Size size, ThemeMode mode) async {
    final api = _Api();
    final tracker = TransferTracker(api: api);
    await pumpHud(
      t,
      PaiShell(
        index: PaiTab.transfers.index,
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
              child: TransfersScreen(
                tracker: tracker,
                devices: () => _devices,
                thisDeviceId: 'desk',
                fallbackPoll: const Duration(hours: 1),
                pickFile: () async => const PickedFile('/home/me/Documents/report.pdf', 'report.pdf', 2411724),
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
      testWidgets('transfers, $name, ${mode.name}', (t) async {
        await pump(t, size, mode);
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_transfers_${name}_${mode.name}');
      });
    }
  }

  testWidgets('moving files show progress and details; earlier ones their result', (t) async {
    await pump(t, const Size(1280, 800), ThemeMode.light);
    expect(find.text('62%'), findsOneWidget);
    expect(find.textContaining('about 15 s left'), findsOneWidget);
    expect(find.textContaining('Waiting for Desk Linux'), findsOneWidget);
    expect(find.textContaining('saved as Q3 notes (1).pdf'), findsOneWidget);
    expect(find.textContaining('Home server went offline at 48%'), findsOneWidget);
    expect(find.text('Failed'), findsWidgets);
  });

  testWidgets('Cancel cancels that transfer', (t) async {
    final api = await pump(t, const Size(1280, 800), ThemeMode.light);
    await t.tap(find.byKey(const Key('cancel-a')));
    await t.pump();
    expect(api.posts.single.$1, '/transfers/a/cancel');
  });

  testWidgets('the history filter keeps failed ones only', (t) async {
    await pump(t, const Size(1280, 800), ThemeMode.light);
    await t.tap(find.byKey(const Key('history-filter-failed')));
    await t.pump();
    expect(find.byKey(const Key('transfer-e')), findsOneWidget);
    expect(find.byKey(const Key('transfer-c')), findsNothing);
  });

  testWidgets('send: choose a file and a device, then Send posts the transfer', (t) async {
    final api = await pump(t, const Size(1280, 800), ThemeMode.light);
    await t.tap(find.byKey(const Key('send-browse')));
    await t.pump();
    await t.tap(find.byKey(const Key('send-to')));
    await t.pumpAndSettle();
    await t.tap(find.text('Pixel 8').last);
    await t.pumpAndSettle();
    await t.tap(find.byKey(const Key('send-go')));
    await t.pump();
    await t.pump();
    final (path, body) = api.posts.single;
    expect(path, '/transfers');
    expect(body, {'to_device': 'pixel', 'path': '/home/me/Documents/report.pdf'});
  });

  testWidgets('get: From another device asks it for the typed file', (t) async {
    final api = await pump(t, const Size(1280, 800), ThemeMode.light);
    await t.tap(find.byKey(const Key('send-from')));
    await t.pumpAndSettle();
    await t.tap(find.text('Home server').last);
    await t.pumpAndSettle();
    await t.enterText(find.byKey(const Key('get-remote-path')), '~/model.bin');
    await t.pump();
    await t.tap(find.byKey(const Key('send-go')));
    await t.pump();
    await t.pump();
    expect(api.posts.single.$2, {'from_device': 'srv', 'to_device': 'desk', 'path': '~/model.bin'});
  });

  testWidgets('phone: Cancel all asks first; the send form opens as a page', (t) async {
    final api = await pump(t, const Size(390, 844), ThemeMode.light);
    await t.tap(find.byKey(const Key('cancel-all')));
    await t.pumpAndSettle();
    await t.tap(find.byKey(const Key('cancel-all-confirm')));
    await t.pumpAndSettle();
    expect([for (final p in api.posts) p.$1], ['/transfers/a/cancel', '/transfers/b/cancel']);

    await t.tap(find.byKey(const Key('transfers-send-toggle')));
    for (var i = 0; i < 10; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    expect(find.byKey(const Key('send-form')), findsOneWidget);
    await t.tap(find.byKey(const Key('send-back')));
    for (var i = 0; i < 10; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    expect(find.byKey(const Key('send-form')), findsNothing);
  });
}
