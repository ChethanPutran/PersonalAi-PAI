import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/auth/auth_service.dart';
import 'package:pai_mobile/auth/two_factor.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/ui/auth/login_screen.dart';
import 'package:pai_mobile/ui/auth/two_factor_code_screen.dart';
import 'package:pai_mobile/ui/profile/two_factor_section.dart';
import 'package:pai_mobile/ui/widgets/pai/pai.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'golden_harness.dart';

/// An in-memory `/account/two-factor` (PAI-SEC-014).
class _Api extends ApiClient {
  _Api({this.enabled = false}) : super(baseUrl: 'http://test', apiPrefix: '/api/v1');

  bool enabled;
  final calls = <String>[];
  final bodies = <Map<String, dynamic>>[];
  String? refuse; // a detail code to answer every POST with

  @override
  Future<dynamic> get(String path, {Map<String, String>? query}) async {
    calls.add('GET $path');
    return {
      'enabled': enabled,
      'enabled_at': enabled ? '2026-12-01T09:00:00+00:00' : null,
      'recovery_codes_left': enabled ? 9 : 0,
      'setup_pending': false,
      'required': false,
    };
  }

  @override
  Future<dynamic> post(String path, Map<String, dynamic> body, {Map<String, String>? headers}) async {
    calls.add('POST $path');
    bodies.add(body);
    if (refuse != null) throw ApiException(400, {'detail': refuse});
    switch (path) {
      case '/account/two-factor/setup':
        return {
          'secret': 'JBSW Y3DP EHPK 3PXP JBSW Y3DP EHPK 3PXP',
          'otpauth_uri': 'otpauth://totp/PAI:ann%40example.com?secret=JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP&issuer=PAI',
          'issuer': 'PAI',
          'account': 'ann@example.com',
          'digits': 6,
          'period': 30,
        };
      case '/account/two-factor/confirm':
      case '/account/two-factor/recovery-codes':
        enabled = true;
        return {
          'recovery_codes': [for (var i = 0; i < 10; i++) 'AB${i}D-EFG$i'],
        };
      case '/account/two-factor/disable':
        enabled = false;
        return {'enabled': false};
    }
    return const {};
  }
}

void main() {
  setUpAll(loadPaiFonts);
  setUp(() => SharedPreferences.setMockInitialValues({}));

  const desktop = Size(1280, 800);
  const phone = Size(390, 844);
  const challenge = TwoFactorChallenge(token: 'chal', email: 'ann@example.com');

  Future<void> settle(WidgetTester t) async {
    for (var i = 0; i < 4; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
  }

  Future<void> pumpPage(
    WidgetTester t,
    Widget page,
    Size size, {
    ThemeMode mode = ThemeMode.light,
    AppLook look = AppLook.quiet,
  }) async {
    await pumpHud(t, page, size: size, mode: mode, look: look);
    await settle(t);
  }

  /// The section inside a page, the way Settings shows it.
  Widget sectionPage(_Api api) => Scaffold(
    body: SingleChildScrollView(
      padding: const EdgeInsets.all(24),
      child: TwoFactorSection(service: TwoFactorService(api)),
    ),
  );

  http.Response json(Object body, [int status = 200]) =>
      http.Response(jsonEncode(body), status, headers: {'content-type': 'application/json'});

  group('goldens (quiet)', () {
    for (final mode in [ThemeMode.light, ThemeMode.dark]) {
      for (final (name, size) in [('desktop', desktop), ('phone', phone)]) {
        testWidgets('code step, $name, ${mode.name}', (t) async {
          await pumpPage(
            t,
            TwoFactorCodeScreen(auth: AuthService(baseUrl: 'https://pai.home.lan'), challenge: challenge),
            size,
            mode: mode,
          );
          expect(t.takeException(), isNull);
          await expectGolden(t, 'quiet_two_factor_code_${name}_${mode.name}');
        });
      }
    }

    testWidgets('settings: scan step, desktop', (t) async {
      final api = _Api();
      await pumpPage(t, sectionPage(api), desktop);
      await t.tap(find.byKey(const Key('two-factor-turn-on')));
      await settle(t);
      await t.enterText(find.byKey(const Key('two-factor-password')), 'secret password');
      await t.tap(find.byKey(const Key('two-factor-submit')));
      await settle(t);
      expect(find.byKey(const Key('two-factor-qr')), findsOneWidget);
      expect(t.takeException(), isNull);
      await expectGolden(t, 'quiet_two_factor_settings_scan_desktop_light');
    });

    testWidgets('settings: on, phone', (t) async {
      await pumpPage(t, sectionPage(_Api(enabled: true)), phone);
      expect(t.takeException(), isNull);
      await expectGolden(t, 'quiet_two_factor_settings_on_phone_light');
    });
  });

  group('sign-in', () {
    testWidgets('a challenge opens the code step; the right code signs in', (t) async {
      final calls = <String>[];
      final sent = <Map<String, dynamic>>[];
      var signedIn = false;
      final client = MockClient((req) async {
        calls.add(req.url.path);
        sent.add(jsonDecode(req.body) as Map<String, dynamic>);
        if (req.url.path.endsWith('/auth/login')) {
          return json({
            'two_factor_required': true,
            'challenge_token': 'chal',
            'methods': ['totp', 'recovery'],
            'expires_in': 300,
            'email': 'ann@example.com',
          });
        }
        return json({'access_token': 't', 'user_id': 'u1', 'email': 'ann@example.com'});
      });
      final auth = AuthService(baseUrl: 'https://pai.home.lan');
      await http.runWithClient(() async {
        await pumpPage(t, LoginScreen(auth: auth, onAuthenticated: () => signedIn = true), desktop);
        await t.enterText(find.byKey(const Key('login-email')), 'ann@example.com');
        await t.enterText(find.byKey(const Key('login-password')), 'long enough');
        await t.tap(find.byKey(const Key('login-submit')));
        await t.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 50)));
        await settle(t);
        expect(find.text('Two-step verification'), findsOneWidget);
        expect(signedIn, isFalse);
        expect(auth.isAuthenticated, isFalse);
        await t.enterText(find.byKey(const Key('two-factor-code')), '123 456');
        await t.tap(find.byKey(const Key('two-factor-submit')));
        await t.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 50)));
        await settle(t);
      }, () => client);
      expect(calls, ['/api/v1/auth/login', '/api/v1/auth/login/two-factor']);
      expect(sent.last, {'challenge_token': 'chal', 'code': '123456'});
      expect(signedIn, isTrue);
      expect(auth.token, 't');
    });

    testWidgets('a wrong code stays on the page with plain words', (t) async {
      final client = MockClient((_) async => json({'detail': 'invalid_code'}, 401));
      await http.runWithClient(() async {
        await pumpPage(
          t,
          TwoFactorCodeScreen(auth: AuthService(baseUrl: 'https://pai.home.lan'), challenge: challenge),
          desktop,
        );
        await t.enterText(find.byKey(const Key('two-factor-code')), '000000');
        await t.tap(find.byKey(const Key('two-factor-submit')));
        await t.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 50)));
        await settle(t);
      }, () => client);
      expect(find.text(twoFactorWords['invalid_code']!), findsOneWidget);
    });

    testWidgets('an expired challenge says to sign in again', (t) async {
      final client = MockClient((_) async => json({'detail': 'challenge_expired'}, 401));
      await http.runWithClient(() async {
        await pumpPage(
          t,
          TwoFactorCodeScreen(auth: AuthService(baseUrl: 'https://pai.home.lan'), challenge: challenge),
          desktop,
        );
        await t.enterText(find.byKey(const Key('two-factor-code')), '000000');
        await t.tap(find.byKey(const Key('two-factor-submit')));
        await t.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 50)));
        await settle(t);
      }, () => client);
      expect(find.text('Sign in again'), findsOneWidget);
      expect(find.text(twoFactorWords['challenge_expired']!), findsOneWidget);
    });

    testWidgets('a recovery code can be used instead', (t) async {
      final sent = <Map<String, dynamic>>[];
      final client = MockClient((req) async {
        sent.add(jsonDecode(req.body) as Map<String, dynamic>);
        return json({'access_token': 't', 'user_id': 'u1', 'email': 'ann@example.com'});
      });
      await http.runWithClient(() async {
        await pumpPage(
          t,
          TwoFactorCodeScreen(auth: AuthService(baseUrl: 'https://pai.home.lan'), challenge: challenge),
          phone,
        );
        await t.tap(find.byKey(const Key('two-factor-swap')));
        await settle(t);
        expect(find.text('Use a recovery code'), findsOneWidget);
        await t.enterText(find.byKey(const Key('two-factor-code')), 'abcd-efgh');
        await t.tap(find.byKey(const Key('two-factor-submit')));
        await t.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 50)));
        await settle(t);
      }, () => client);
      expect(sent.single['code'], 'ABCD-EFGH');
    });

    testWidgets('the HUD look renders the code step', (t) async {
      await pumpPage(
        t,
        TwoFactorCodeScreen(auth: AuthService(baseUrl: 'https://pai.home.lan'), challenge: challenge),
        phone,
        mode: ThemeMode.dark,
        look: AppLook.hud,
      );
      expect(t.takeException(), isNull);
      expect(find.textContaining('authenticator app'), findsOneWidget);
      expect(find.byKey(const Key('two-factor-code')), findsOneWidget);
    });
  });

  group('settings', () {
    testWidgets('turning it on: password, scan, first code, then the recovery codes once', (t) async {
      final api = _Api();
      await pumpPage(t, sectionPage(api), desktop);
      expect(find.byKey(const Key('two-factor-state')), findsOneWidget);
      expect(find.text('Off'), findsOneWidget);
      await t.tap(find.byKey(const Key('two-factor-turn-on')));
      await settle(t);
      await t.enterText(find.byKey(const Key('two-factor-password')), 'secret password');
      await t.tap(find.byKey(const Key('two-factor-submit')));
      await settle(t);
      expect(find.text('JBSW Y3DP EHPK 3PXP JBSW Y3DP EHPK 3PXP'), findsOneWidget);
      await t.enterText(find.byKey(const Key('two-factor-code')), '123456');
      await t.tap(find.byKey(const Key('two-factor-submit')));
      await settle(t);
      expect(find.byKey(const Key('two-factor-recovery-codes')), findsOneWidget);
      expect(find.text('AB0D-EFG0'), findsOneWidget);
      await t.tap(find.byKey(const Key('two-factor-codes-done')));
      await settle(t);
      expect(find.text('On'), findsOneWidget);
      expect(find.text('AB0D-EFG0'), findsNothing);
      expect(api.calls, [
        'GET /account/two-factor',
        'POST /account/two-factor/setup',
        'POST /account/two-factor/confirm',
        'GET /account/two-factor',
      ]);
      expect(api.bodies[0], {'password': 'secret password'});
      expect(api.bodies[1], {'code': '123456'});
    });

    testWidgets('turning it off needs the password and a code; a refusal is shown', (t) async {
      final api = _Api(enabled: true);
      await pumpPage(t, sectionPage(api), desktop);
      await t.tap(find.byKey(const Key('two-factor-turn-off')));
      await settle(t);
      await t.enterText(find.byKey(const Key('two-factor-password')), 'secret password');
      await t.enterText(find.byKey(const Key('two-factor-code')), '654321');
      api.refuse = 'invalid_code';
      await t.tap(find.byKey(const Key('two-factor-submit')));
      await settle(t);
      expect(find.textContaining(twoFactorWords['invalid_code']!, findRichText: true), findsOneWidget);
      api.refuse = null;
      await t.tap(find.byKey(const Key('two-factor-submit')));
      await settle(t);
      expect(api.bodies.last, {'password': 'secret password', 'code': '654321'});
      expect(find.text('Off'), findsOneWidget);
    });

    testWidgets('the HUD look renders the section', (t) async {
      await pumpPage(t, sectionPage(_Api(enabled: true)), phone, mode: ThemeMode.dark, look: AppLook.hud);
      expect(t.takeException(), isNull);
      expect(find.byType(PaiFormButton), findsWidgets);
    });
  });
}
