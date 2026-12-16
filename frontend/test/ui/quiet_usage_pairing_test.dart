import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/profile/account_service.dart';
import 'package:pai_mobile/ui/auth/server_picker_screen.dart';
import 'package:pai_mobile/ui/auth/welcome_screen.dart';
import 'package:pai_mobile/ui/devices/add_device_page.dart';
import 'package:pai_mobile/ui/profile/usage_section.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'golden_harness.dart';

/// The app gaps closed after phase 7a (PAI-FE-011): Settings > Usage (boards Settings / PhoneSettings), the "Add a
/// device" page opened from Welcome and Devices, and "Scan QR code" on the phone server picker (PhoneServerPicker).
class _UsageApi extends ApiClient {
  _UsageApi(this.usage) : super(baseUrl: 'http://test', apiPrefix: '/api/v1');
  Map<String, dynamic> usage;
  int calls = 0;

  @override
  Future<dynamic> get(String path, {Map<String, String>? query}) async {
    if (path == '/account/usage') {
      calls++;
      return usage;
    }
    throw ApiException(404, {'detail': 'no fake for $path'});
  }
}

// 1 Dec 2026 .. 1 Jan 2027 (UTC), as the server sends them (epoch seconds).
const _start = 1796083200;
const _end = 1798761600;

Map<String, dynamic> _usage({double used = 6.2, double? limit = 10, String source = 'account', bool tracked = true}) =>
    {
      'tracked': tracked,
      'used_usd': used,
      'limit_usd': limit,
      'limit_source': limit == null ? 'none' : source,
      'exceeded': limit != null && used >= limit,
      'calls': 412,
      'unpriced_calls': 0,
      'period_start': _start,
      'period_end': _end,
    };

void main() {
  setUpAll(loadPaiFonts);
  setUp(() => SharedPreferences.setMockInitialValues({}));

  const desktop = Size(1280, 800);
  const phone = Size(390, 844);

  Future<void> settle(WidgetTester t) async {
    for (var i = 0; i < 4; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
  }

  Future<void> pumpPage(WidgetTester t, Widget page, Size size, [ThemeMode mode = ThemeMode.light]) async {
    await pumpHud(t, page, size: size, mode: mode, look: AppLook.quiet);
    await settle(t);
  }

  Widget usagePage(_UsageApi api) => Scaffold(
    body: ListView(
      padding: const EdgeInsets.all(28),
      children: [UsageSection(service: AccountService(api: api))],
    ),
  );

  group('usage', () {
    for (final mode in [ThemeMode.light, ThemeMode.dark]) {
      testWidgets('usage section, desktop, ${mode.name}', (t) async {
        await pumpPage(t, usagePage(_UsageApi(_usage())), desktop, mode);
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_usage_desktop_${mode.name}');
      });
    }

    testWidgets('this month against the limit an admin set', (t) async {
      await pumpPage(t, usagePage(_UsageApi(_usage())), desktop);
      expect(find.text('December 2026'), findsOneWidget);
      expect(find.text('62%'), findsOneWidget);
      expect(find.text('\$6.20 used'), findsOneWidget);
      expect(find.text('\$10.00 limit'), findsOneWidget);
      expect(find.text('Set by your admin for your account'), findsOneWidget);
      expect(find.text('412'), findsOneWidget);
      expect(find.text('1 January'), findsOneWidget);
      expect(find.byKey(const Key('usage-exceeded')), findsNothing);
    });

    testWidgets('no limit: plain words, no bar', (t) async {
      await pumpPage(t, usagePage(_UsageApi(_usage(limit: null))), desktop);
      expect(find.text('No limit'), findsOneWidget);
      expect(find.byKey(const Key('usage-limit')), findsNothing);
      expect(find.textContaining('has no monthly limit'), findsOneWidget);
    });

    testWidgets('limit reached: says chat and agents are paused', (t) async {
      await pumpPage(t, usagePage(_UsageApi(_usage(used: 10.5))), desktop);
      expect(find.byKey(const Key('usage-exceeded')), findsOneWidget);
      expect(find.text('100%'), findsOneWidget);
    });

    testWidgets('a server that keeps no figures says so', (t) async {
      await pumpPage(t, usagePage(_UsageApi(_usage(tracked: false))), desktop);
      expect(find.byKey(const Key('usage-off')), findsOneWidget);
    });

    testWidgets('the phone row shows used of limit', (t) async {
      var opened = 0;
      await pumpPage(
        t,
        Scaffold(
          body: UsageSummaryRow(
            service: AccountService(api: _UsageApi(_usage(used: 3.4))),
            onTap: () => opened++,
          ),
        ),
        phone,
      );
      expect(find.text('\$3.40 of \$10'), findsOneWidget);
      await t.tap(find.byKey(const Key('settings-open-usage')));
      expect(opened, 1);
    });

    test('the model reads the server fields', () {
      final u = AccountUsage.fromJson(_usage());
      expect(u.fraction, closeTo(0.62, 1e-9));
      expect(u.periodStart, DateTime.utc(2026, 12));
      expect(u.periodEnd, DateTime.utc(2027));
      expect(AccountUsage.fromJson(_usage(limit: null)).unlimited, isTrue);
    });
  });

  group('add a device', () {
    for (final mode in [ThemeMode.light, ThemeMode.dark]) {
      for (final (name, size) in [('desktop', desktop), ('phone', phone)]) {
        testWidgets('add a device, $name, ${mode.name}', (t) async {
          await pumpPage(
            t,
            const AddDevicePage(serverUrl: 'https://pai.home.lan', email: 'sam@example.com'),
            size,
            mode,
          );
          expect(t.takeException(), isNull);
          await expectGolden(t, 'quiet_add_device_${name}_${mode.name}');
        });
      }
    }

    testWidgets('the address is shown, copied and encoded in the QR code', (t) async {
      String? copied;
      t.binding.defaultBinaryMessenger.setMockMethodCallHandler(SystemChannels.platform, (call) async {
        if (call.method == 'Clipboard.setData') copied = (call.arguments as Map)['text'] as String?;
        return null;
      });
      addTearDown(() => t.binding.defaultBinaryMessenger.setMockMethodCallHandler(SystemChannels.platform, null));
      await pumpPage(t, const AddDevicePage(serverUrl: 'https://pai.home.lan', email: 'sam@example.com'), desktop);
      expect(find.byKey(const Key('add-device-qr')), findsOneWidget);
      await t.tap(find.byKey(const Key('add-device-copy-address')));
      await t.pump();
      expect(copied, 'https://pai.home.lan');
      expect(find.text('Copied'), findsOneWidget);
      await t.pump(const Duration(seconds: 3));
    });

    test('the computer commands point the agent at this server and account, never a real password', () {
      final c = AddDevicePage.linuxCommands('https://pai.home.lan', 'sam@example.com');
      expect(c, contains('export PAI_BACKEND_URL=https://pai.home.lan'));
      expect(c, contains('export PAI_SERVER_EMAIL=sam@example.com'));
      expect(c, contains("PAI_SERVER_PASSWORD='your password'"));
      expect(c, contains('pai-server'));
    });

    testWidgets('both welcome steps open it', (t) async {
      var opened = 0;
      await pumpPage(
        t,
        WelcomeScreen(serverUrl: 'https://pai.home.lan', onDone: () {}, onAddDevice: () => opened++),
        phone,
      );
      await t.tap(find.byKey(const Key('welcome-step-pair')));
      await t.tap(find.byKey(const Key('welcome-step-computer')));
      expect(opened, 2);
    });
  });

  group('scan QR code', () {
    ServerPickerScreen picker({
      required Future<String?> Function(BuildContext) scanner,
      Future<void> Function(String)? onConnect,
      http.Client? client,
    }) => ServerPickerScreen(
      currentUrl: 'https://pai.home.lan',
      recent: const ['https://pai.home.lan'],
      onConnect: onConnect ?? (_) async {},
      client: client,
      scanner: scanner,
    );

    testWidgets('a scanned address is checked and applied like a typed one', (t) async {
      String? applied;
      final client = MockClient((req) async {
        expect(req.url.toString(), 'http://192.168.1.20:8000/api/v1/system/health');
        return http.Response('{"status": "healthy"}', 200);
      });
      await pumpPage(
        t,
        picker(scanner: (_) async => 'http://192.168.1.20:8000', onConnect: (u) async => applied = u, client: client),
        phone,
      );
      await t.tap(find.byKey(const Key('server-picker-scan')));
      await t.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 20)));
      await settle(t);
      expect(applied, 'http://192.168.1.20:8000');
    });

    testWidgets('a code that is not an address is refused, nothing applied', (t) async {
      String? applied;
      await pumpPage(t, picker(scanner: (_) async => 'not a url at all', onConnect: (u) async => applied = u), phone);
      await t.tap(find.byKey(const Key('server-picker-scan')));
      await settle(t);
      expect(find.byKey(const Key('server-picker-error')), findsOneWidget);
      expect(applied, isNull);
    });

    testWidgets('cancelling the scan changes nothing', (t) async {
      String? applied;
      await pumpPage(t, picker(scanner: (_) async => null, onConnect: (u) async => applied = u), phone);
      await t.tap(find.byKey(const Key('server-picker-scan')));
      await settle(t);
      expect(applied, isNull);
      expect(find.byKey(const Key('server-picker-error')), findsNothing);
    });

    testWidgets('desktop does not offer it', (t) async {
      await pumpPage(t, picker(scanner: (_) async => 'x'), desktop);
      expect(find.byKey(const Key('server-picker-scan')), findsNothing);
    });
  });
}
