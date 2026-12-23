import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/auth/auth_service.dart';
import 'package:pai_mobile/ui/auth/forgot_password_screen.dart';
import 'package:pai_mobile/ui/auth/login_screen.dart';
import 'package:pai_mobile/ui/auth/server_picker_screen.dart';
import 'package:pai_mobile/ui/auth/sign_out_dialog.dart';
import 'package:pai_mobile/ui/auth/welcome_screen.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'golden_harness.dart';

/// The quiet signed-out pages against their boards (SignUp, ServerPicker, ForgotPassword, Welcome, SignOut and the
/// phone versions, PAI-FE-011), and what they do: choosing a server, the admin-code password reset, the welcome
/// flag and the sign-out question.
void main() {
  setUpAll(loadPaiFonts);
  setUp(() => SharedPreferences.setMockInitialValues({}));

  const desktop = Size(1280, 800);
  const phone = Size(390, 844);
  const sizes = [('desktop', desktop), ('phone', phone)];

  Future<void> settle(WidgetTester t) async {
    for (var i = 0; i < 4; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
  }

  Future<void> pumpPage(WidgetTester t, Widget page, Size size, [ThemeMode mode = ThemeMode.light]) async {
    await pumpHud(t, page, size: size, mode: mode, look: AppLook.quiet);
    await settle(t);
  }

  ServerPickerScreen picker({Future<void> Function(String)? onConnect, http.Client? client}) => ServerPickerScreen(
    currentUrl: 'https://pai.home.lan',
    recent: const ['https://pai.home.lan', 'http://192.168.1.20:8000'],
    onConnect: onConnect ?? (_) async {},
    client: client,
  );

  /// Opens the sign-out question from a button, the way the account menu and Settings do.
  Widget signOutHost(ValueChanged<bool> result) => Builder(
    builder: (context) => Scaffold(
      body: Center(
        child: TextButton(
          key: const Key('open-sign-out'),
          onPressed: () async => result(await confirmQuietSignOut(context)),
          child: const Text('open'),
        ),
      ),
    ),
  );

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    for (final (name, size) in sizes) {
      testWidgets('sign up, $name, ${mode.name}', (t) async {
        await pumpPage(
          t,
          LoginScreen(
            auth: AuthService(baseUrl: 'https://pai.home.lan'),
            onAuthenticated: () {},
            onConnectServer: (_) async {},
          ),
          size,
          mode,
        );
        await t.tap(find.byKey(const Key('login-toggle')));
        await settle(t);
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_sign_up_${name}_${mode.name}');
      });

      testWidgets('choose server, $name, ${mode.name}', (t) async {
        await pumpPage(t, picker(), size, mode);
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_server_picker_${name}_${mode.name}');
      });

      testWidgets('reset password, $name, ${mode.name}', (t) async {
        await pumpPage(t, ForgotPasswordScreen(auth: AuthService(baseUrl: 'https://pai.home.lan')), size, mode);
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_forgot_password_${name}_${mode.name}');
      });

      testWidgets('welcome, $name, ${mode.name}', (t) async {
        await pumpPage(t, WelcomeScreen(serverUrl: 'https://pai.home.lan', onDone: () {}), size, mode);
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_welcome_${name}_${mode.name}');
      });

      testWidgets('sign out, $name, ${mode.name}', (t) async {
        await pumpPage(t, signOutHost((_) {}), size, mode);
        await t.tap(find.byKey(const Key('open-sign-out')));
        await settle(t);
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_sign_out_${name}_${mode.name}');
      });
    }
  }

  group('sign in and sign up', () {
    testWidgets('Change opens Choose your server; Forgot password? opens the reset page', (t) async {
      await pumpPage(
        t,
        LoginScreen(
          auth: AuthService(baseUrl: 'https://pai.home.lan'),
          onAuthenticated: () {},
          onConnectServer: (_) async {},
        ),
        desktop,
      );
      await t.tap(find.byKey(const Key('login-server-change')));
      await settle(t);
      expect(find.text('Choose your server'), findsOneWidget);
      await t.tap(find.byKey(const Key('auth-back')));
      await settle(t);
      await t.tap(find.byKey(const Key('login-forgot')));
      await settle(t);
      expect(find.text('Reset your password'), findsOneWidget);
    });

    testWidgets('a short password is refused before the account is made', (t) async {
      await pumpPage(
        t,
        LoginScreen(
          auth: AuthService(baseUrl: 'https://pai.home.lan'),
          onAuthenticated: () {},
        ),
        phone,
      );
      await t.tap(find.byKey(const Key('login-toggle')));
      await settle(t);
      await t.enterText(find.byKey(const Key('login-email')), 'a@b.co');
      await t.enterText(find.byKey(const Key('login-password')), 'short');
      await t.tap(find.byKey(const Key('login-submit')));
      await settle(t);
      expect(find.text('Use at least 8 characters for your password.'), findsOneWidget);
    });

    testWidgets('sign-up sends the account and hands the name over before signing in', (t) async {
      final calls = <String>[];
      final client = MockClient((req) async {
        calls.add(req.url.path);
        if (req.method == 'GET') return http.Response(jsonEncode({'mode': 'open'}), 200);
        expect(jsonDecode(req.body), {'email': 'ann@example.com', 'password': 'long enough'});
        return http.Response(
          jsonEncode({'access_token': 't', 'user_id': 'u1', 'email': 'ann@example.com'}),
          200,
          headers: {'content-type': 'application/json'},
        );
      });
      String? named;
      var signedIn = false;
      await http.runWithClient(() async {
        await pumpPage(
          t,
          LoginScreen(
            auth: AuthService(baseUrl: 'https://pai.home.lan'),
            onAuthenticated: () => signedIn = true,
            onRegistered: (n) => named = n,
          ),
          desktop,
        );
        await t.tap(find.byKey(const Key('login-toggle')));
        await settle(t);
        await t.enterText(find.byKey(const Key('login-name')), ' Ann ');
        await t.enterText(find.byKey(const Key('login-email')), 'ann@example.com');
        await t.enterText(find.byKey(const Key('login-password')), 'long enough');
        await t.tap(find.byKey(const Key('login-submit')));
        await t.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 50)));
        await settle(t);
      }, () => client);
      expect(calls, ['/api/v1/auth/registration', '/api/v1/auth/register']);
      expect(named, 'Ann');
      expect(signedIn, isTrue);
    });

    testWidgets('"Keep me signed in" unticked keeps the session out of storage', (t) async {
      final client = MockClient(
        (_) async => http.Response(
          jsonEncode({'access_token': 't', 'user_id': 'u1', 'email': 'ann@example.com'}),
          200,
          headers: {'content-type': 'application/json'},
        ),
      );
      final auth = AuthService(baseUrl: 'https://pai.home.lan');
      await http.runWithClient(() async {
        await pumpPage(t, LoginScreen(auth: auth, onAuthenticated: () {}), desktop);
        await t.tap(find.byKey(const Key('login-remember')));
        await t.enterText(find.byKey(const Key('login-email')), 'ann@example.com');
        await t.enterText(find.byKey(const Key('login-password')), 'secret123');
        await t.tap(find.byKey(const Key('login-submit')));
        await t.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 50)));
        await settle(t);
      }, () => client);
      expect(auth.isAuthenticated, isTrue);
      final prefs = await SharedPreferences.getInstance();
      expect(prefs.getString('auth_token'), isNull);
    });
  });

  group('choose your server', () {
    testWidgets('lists the address in use first, then the others', (t) async {
      await pumpPage(t, picker(), desktop);
      expect(find.text('pai.home.lan'), findsOneWidget);
      expect(find.text('In use now'), findsOneWidget);
      expect(find.text('192.168.1.20:8000'), findsOneWidget);
      expect(find.text('Used before'), findsOneWidget);
    });

    testWidgets('a bad address is explained and nothing is applied', (t) async {
      String? applied;
      await pumpPage(t, picker(onConnect: (u) async => applied = u), desktop);
      await t.enterText(find.byKey(const Key('server-picker-address')), 'http://');
      await t.tap(find.byKey(const Key('server-picker-connect')));
      await settle(t);
      expect(find.byKey(const Key('server-picker-error')), findsOneWidget);
      expect(applied, isNull);
    });

    testWidgets('a remembered server that answers is applied', (t) async {
      String? applied;
      final client = MockClient((req) async {
        expect(req.url.toString(), 'http://192.168.1.20:8000/api/v1/system/health');
        return http.Response('{"status": "healthy"}', 200);
      });
      await pumpPage(t, picker(onConnect: (u) async => applied = u, client: client), desktop);
      await t.tap(find.byKey(const Key('server-picker-recent-192.168.1.20:8000')));
      await t.pump();
      await t.tap(find.byKey(const Key('server-picker-connect')));
      await t.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 20)));
      await settle(t);
      expect(applied, 'http://192.168.1.20:8000');
    });

    testWidgets('a server that does not answer is only applied with Connect anyway', (t) async {
      String? applied;
      final client = MockClient((_) async => http.Response('nope', 500));
      await pumpPage(t, picker(onConnect: (u) async => applied = u, client: client), phone);
      await t.enterText(find.byKey(const Key('server-picker-address')), 'pai.example.com');
      await t.tap(find.byKey(const Key('server-picker-connect')));
      await t.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 20)));
      await settle(t);
      expect(applied, isNull);
      expect(find.byKey(const Key('server-picker-error')), findsOneWidget);
      await t.tap(find.byKey(const Key('server-picker-anyway')));
      await t.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 20)));
      await settle(t);
      expect(applied, isNotNull);
      expect(applied, contains('pai.example.com'));
    });
  });

  group('reset password with a code from the admin', () {
    Future<void> fill(WidgetTester t, {String code = 'K7Q2-9XPA', String pw = 'new password', String? confirm}) async {
      await t.enterText(find.byKey(const Key('reset-email')), 'ann@example.com');
      await t.enterText(find.byKey(const Key('reset-code')), code);
      await t.enterText(find.byKey(const Key('reset-password')), pw);
      await t.enterText(find.byKey(const Key('reset-confirm')), confirm ?? pw);
    }

    Future<void> submit(WidgetTester t) async {
      await t.ensureVisible(find.byKey(const Key('reset-submit')));
      await t.tap(find.byKey(const Key('reset-submit')));
      await t.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 20)));
      await settle(t);
    }

    Widget page() => ForgotPasswordScreen(auth: AuthService(baseUrl: 'https://pai.home.lan'));

    testWidgets('an empty code, a short password and two different passwords are refused here', (t) async {
      await pumpPage(t, page(), desktop);
      await fill(t, code: '');
      await submit(t);
      expect(find.text('Enter your email and the reset code from your admin.'), findsOneWidget);
      await fill(t, pw: 'short');
      await submit(t);
      expect(find.text('Use at least 8 characters for the new password.'), findsOneWidget);
      await fill(t, confirm: 'something else');
      await submit(t);
      expect(find.text("The two passwords don't match."), findsOneWidget);
    });

    for (final (status, detail, words) in [
      (400, 'invalid_or_expired_code', AuthService.resetCodeRefused),
      (429, 'too_many_attempts', AuthService.resetTooManyTries),
    ]) {
      testWidgets('the server says $status: the page says so', (t) async {
        final client = MockClient(
          (_) async =>
              http.Response(jsonEncode({'detail': detail}), status, headers: {'content-type': 'application/json'}),
        );
        await http.runWithClient(() async {
          await pumpPage(t, page(), phone);
          await fill(t);
          await submit(t);
        }, () => client);
        expect(find.text(words), findsOneWidget);
      });
    }

    for (final (label, detail, words) in [
      (
        'a list',
        [
          {
            'loc': ['body', 'new_password'],
            'msg': 'String should have at least 8 characters',
          },
        ],
        'String should have at least 8 characters',
      ),
      (
        'something unreadable',
        [
          {'type': 'x'},
        ],
        AuthService.resetWeakPassword,
      ),
    ]) {
      testWidgets('a refused password (422, $label) is explained', (t) async {
        final client = MockClient(
          (_) async =>
              http.Response(jsonEncode({'detail': detail}), 422, headers: {'content-type': 'application/json'}),
        );
        await http.runWithClient(() async {
          await pumpPage(t, page(), phone);
          await fill(t);
          await submit(t);
        }, () => client);
        expect(find.text(words), findsOneWidget);
      });
    }

    testWidgets('any typing of the code is accepted as long as it is not empty', (t) async {
      String? sentCode;
      final client = MockClient((req) async {
        sentCode = (jsonDecode(req.body) as Map)['code'] as String;
        return http.Response('{"ok": true}', 200, headers: {'content-type': 'application/json'});
      });
      await http.runWithClient(() async {
        await pumpPage(t, page(), desktop);
        await fill(t, code: 'k7q2 9xpa');
        await submit(t);
      }, () => client);
      expect(sentCode, 'k7q2 9xpa');
    });

    testWidgets('success sends email, code and password and goes back to sign in, which says so', (t) async {
      Map<String, dynamic>? sent;
      String? path;
      final client = MockClient((req) async {
        path = req.url.path;
        sent = jsonDecode(req.body) as Map<String, dynamic>;
        return http.Response('{"ok": true}', 200, headers: {'content-type': 'application/json'});
      });
      await http.runWithClient(() async {
        await pumpPage(
          t,
          LoginScreen(
            auth: AuthService(baseUrl: 'https://pai.home.lan'),
            onAuthenticated: () {},
          ),
          desktop,
        );
        await t.tap(find.byKey(const Key('login-forgot')));
        await settle(t);
        await fill(t, code: ' K7Q2-9XPA ');
        await submit(t);
        await settle(t); // the page closing
      }, () => client);
      expect(path, '/api/v1/auth/reset-password');
      expect(sent, {'email': 'ann@example.com', 'code': 'K7Q2-9XPA', 'new_password': 'new password'});
      expect(find.text('Reset your password'), findsNothing);
      expect(find.byKey(const Key('login-reset-notice')), findsOneWidget);
      expect(t.widget<TextField>(find.byKey(const Key('login-email'))).controller!.text, 'ann@example.com');
    });
  });

  group('welcome and sign out', () {
    testWidgets('welcome names the server; Continue and Skip both finish', (t) async {
      var done = 0;
      await pumpPage(t, WelcomeScreen(serverUrl: 'https://pai.home.lan', onDone: () => done++), phone);
      expect(find.text('pai.home.lan'), findsOneWidget);
      await t.tap(find.byKey(const Key('welcome-continue')));
      await t.tap(find.byKey(const Key('welcome-skip')));
      expect(done, 2);
    });

    test('the welcome page is shown once per account', () async {
      expect(await WelcomeOnce.shouldShow('u1'), isTrue);
      await WelcomeOnce.markShown('u1');
      expect(await WelcomeOnce.shouldShow('u1'), isFalse);
      expect(await WelcomeOnce.shouldShow('u2'), isTrue);
    });

    for (final (name, size) in sizes) {
      testWidgets('sign out asks first, $name: Cancel keeps you in, Sign out confirms', (t) async {
        final answers = <bool>[];
        await pumpPage(t, signOutHost(answers.add), size);
        await t.tap(find.byKey(const Key('open-sign-out')));
        await settle(t);
        expect(find.text('Sign out of PAI?'), findsOneWidget);
        await t.tap(find.byKey(const Key('sign-out-cancel')));
        await settle(t);
        await t.tap(find.byKey(const Key('open-sign-out')));
        await settle(t);
        await t.tap(find.byKey(const Key('sign-out-confirm')));
        await settle(t);
        expect(answers, [false, true]);
      });
    }
  });
}
