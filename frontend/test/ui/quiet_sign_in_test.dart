import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/auth/auth_service.dart';
import 'package:pai_mobile/ui/auth/login_screen.dart';

import 'golden_harness.dart';

/// The quiet sign-in against the SignIn / PhoneSignIn boards: what PAI is beside the form on desktop, the mark,
/// server row and one card for email and password on a phone. Behaviour is the HUD screen's.
void main() {
  setUpAll(loadPaiFonts);

  Future<void> pump(WidgetTester t, Size size, ThemeMode mode) async {
    await pumpHud(
      t,
      LoginScreen(
        auth: AuthService(baseUrl: 'https://pai.home.lan'),
        onAuthenticated: () {},
        serverSection: const Text('server editor', key: Key('server-editor')),
      ),
      size: size,
      mode: mode,
      look: AppLook.quiet,
    );
    for (var i = 0; i < 3; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
  }

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    for (final (name, size) in [('desktop', const Size(1280, 800)), ('phone', const Size(390, 844))]) {
      testWidgets('sign in, $name, ${mode.name}', (t) async {
        await pump(t, size, mode);
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_sign_in_${name}_${mode.name}');
      });
    }
  }

  testWidgets('shows the server (whole address on desktop, host on a phone); Change opens the server editor', (
    t,
  ) async {
    await pump(t, const Size(390, 844), ThemeMode.light);
    expect(t.widget<Text>(find.byKey(const Key('login-server-host'))).data, 'pai.home.lan');
    await pump(t, const Size(1280, 800), ThemeMode.light);
    expect(t.widget<Text>(find.byKey(const Key('login-server-host'))).data, 'https://pai.home.lan');
    expect(find.byKey(const Key('server-editor')), findsNothing);
    await t.tap(find.byKey(const Key('login-server-change')));
    await t.pump();
    expect(find.byKey(const Key('server-editor')), findsOneWidget);
  });

  testWidgets('empty fields say what is missing; the password can be shown', (t) async {
    await pump(t, const Size(390, 844), ThemeMode.light);
    await t.tap(find.byKey(const Key('login-submit')));
    await t.pump();
    expect(find.text('Email and password are required.'), findsOneWidget);
    TextField field() => t.widget<TextField>(find.byKey(const Key('login-password')));
    expect(field().obscureText, isTrue);
    await t.tap(find.byKey(const Key('login-show-password')));
    await t.pump();
    expect(field().obscureText, isFalse);
  });

  testWidgets('Create an account switches the form to registering', (t) async {
    await pump(t, const Size(1280, 800), ThemeMode.light);
    await t.tap(find.byKey(const Key('login-toggle')));
    await t.pump();
    expect(find.text('Create your account'), findsOneWidget);
    expect(find.text('Create account'), findsOneWidget);
    expect(find.byKey(const Key('login-name')), findsOneWidget);
    expect(find.byKey(const Key('login-remember')), findsNothing);
  });
}
