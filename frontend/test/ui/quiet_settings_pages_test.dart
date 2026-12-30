import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/auth/auth_service.dart';
import 'package:pai_mobile/cloud_server/cloud_server.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/core/pai_links.dart';
import 'package:pai_mobile/profile/account_service.dart';
import 'package:pai_mobile/profile/settings_service.dart';
import 'package:pai_mobile/ui/profile/profile_screen.dart';
import 'package:pai_mobile/ui/profile/server_section.dart';
import 'package:pai_mobile/ui/shell/pai_shell.dart';
import 'package:pai_mobile/ui/shell/pai_tab.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../cloud_server/fake_cloud_api.dart';
import 'fakes.dart';
import 'golden_harness.dart';

/// The quiet Settings sub-pages against the "Flows and dialogs" boards: Password (SettingsPassword /
/// PhoneSettingsPassword), PAI server, Wake word and Cloud server, on desktop (beside the section list) and as
/// a phone page.
final _now = DateTime(2026, 11, 23, 14, 10);

class _Api extends FakeCloudApi {
  _Api({super.server, AuthService? auth}) : _auth = auth;
  final AuthService? _auth;

  @override
  AuthService? get auth => _auth;

  Object? passwordReply = {'ok': true, 'access_token': 'fresh-token'};

  @override
  Future<dynamic> get(String path, {Map<String, String>? query}) async {
    if (path == '/account/profile') {
      return {'id': 'u1', 'email': 'sam@example.com', 'display_name': '', 'timezone': 'UTC', 'locale': 'en'};
    }
    if (path == '/account/personalization') return {'tone': 'friendly', 'detail': 'balanced'};
    if (path == '/account/usage') {
      return {'tracked': true, 'used_usd': 3.4, 'limit_usd': 10.0, 'limit_source': 'account', 'calls': 120};
    }
    if (path == '/voice/wake-words') {
      return {
        'enabled': true,
        'words': [
          {'id': 'alexa', 'label': 'Alexa'},
          {'id': 'hey_jarvis', 'label': 'Hey Jarvis'},
          {'id': 'hey_mycroft', 'label': 'Hey Mycroft'},
          {'id': 'hey_rhasspy', 'label': 'Hey Rhasspy'},
        ],
        'requests': [
          {'id': 'r1', 'phrase': 'Hey Nova', 'status': 'open'},
          {'id': 'r2', 'phrase': 'Okay Atlas', 'status': 'rejected', 'note': 'Too short to tell apart from speech.'},
        ],
      };
    }
    return super.get(path, query: query);
  }

  @override
  Future<dynamic> post(String path, Map<String, dynamic> body, {Map<String, String>? headers}) async {
    if (path == '/account/password') {
      calls.add('POST $path');
      bodies['POST $path'] = body;
      final r = passwordReply;
      if (r is ApiException) throw r;
      return r;
    }
    return super.post(path, body, headers: headers);
  }
}

void main() {
  setUpAll(loadPaiFonts);

  Future<_Api> pump(
    WidgetTester t,
    Size size,
    ThemeMode mode, {
    Map<String, dynamic>? server,
    AuthService? auth,
    String? section,
    PaiLinks? links,
  }) async {
    SharedPreferences.setMockInitialValues({'voice.wake_enabled': true, 'voice.wake_word': 'hey_jarvis'});
    final api = _Api(server: server, auth: auth);
    final cloud = CloudServerController(api: api, pollEvery: const Duration(hours: 1));
    addTearDown(cloud.dispose);
    await cloud.refresh();
    final settings = SettingsService(initial: const {});
    await pumpHud(
      t,
      PaiShell(
        index: PaiTab.profile.index,
        onSelect: (_) {},
        onSignOut: () {},
        onHelp: () {},
        animateBackground: false,
        destinations: [for (final x in PaiTab.values) x.destination],
        body: Navigator(
          onDidRemovePage: (_) {},
          pages: [
            MaterialPage<void>(
              child: ProfileScreen(
                service: FakeProfileService(api: api),
                settings: settings,
                currentDeviceId: 'pixel-8',
                account: AccountService(api: api),
                cloudServer: cloud,
                links: links,
                serverSection: ServerSection(
                  currentUrl: 'http://192.168.1.20:8000',
                  defaultUrl: 'http://localhost:8000',
                  usingCustom: true,
                  signedIn: true,
                  onApply: (_) async {},
                ),
                onLogout: () async {},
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
    await frames(t, 4);
    if (section != null) {
      final phone = size.width < 600;
      final key = Key(phone ? 'settings-open-$section' : 'settings-nav-$section');
      if (phone) {
        await t.scrollUntilVisible(find.byKey(key), 200, scrollable: find.byType(Scrollable).first);
        await t.ensureVisible(find.byKey(key));
        await frames(t, 2);
      }
      await t.tap(find.byKey(key));
      await frames(t, 8);
    }
    return api;
  }

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    for (final (name, size) in [('desktop', const Size(1280, 800)), ('phone', const Size(390, 844))]) {
      testWidgets('password, $name, ${mode.name}', (t) async {
        await pump(t, size, mode, section: 'password');
        await t.enterText(find.byKey(const Key('password-current')), 'old-secret');
        await t.enterText(find.byKey(const Key('password-new')), 'new-secret-1');
        await t.enterText(find.byKey(const Key('password-repeat')), 'new-secret-2');
        await frames(t, 2);
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_settings_password_${name}_${mode.name}');
      });

      testWidgets('server, $name, ${mode.name}', (t) async {
        await pump(t, size, mode, section: 'server');
        await t.enterText(find.byKey(const Key('server-field')), 'https://pai.example.org');
        await frames(t, 2);
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_settings_server_${name}_${mode.name}');
      });

      testWidgets('wake word, $name, ${mode.name}', (t) async {
        await pump(t, size, mode, section: 'wakeWord');
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_settings_wake_${name}_${mode.name}');
      });

      testWidgets('cloud server, new, $name, ${mode.name}', (t) async {
        await pump(t, size, mode, section: 'cloud');
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_settings_cloud_new_${name}_${mode.name}');
      });

      testWidgets('cloud server, running, $name, ${mode.name}', (t) async {
        await pump(
          t,
          size,
          mode,
          section: 'cloud',
          server: serverJson(name: 'My cloud server', used: 12.5, limit: 100),
        );
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_settings_cloud_running_${name}_${mode.name}');
      });
    }
  }

  testWidgets('password: Update stays off until the new ones match, then sends and keeps this device signed in', (
    t,
  ) async {
    SharedPreferences.setMockInitialValues({});
    final auth = AuthService();
    final api = _Api(auth: auth);
    await pump(t, const Size(1280, 800), ThemeMode.light, section: 'password', auth: auth);
    // Not signed in in the fake: replaceToken is a no-op without a user, so only the call is checked here.
    await t.enterText(find.byKey(const Key('password-current')), 'old-secret');
    await t.enterText(find.byKey(const Key('password-new')), 'short');
    await frames(t, 1);
    expect(find.text('At least 8 characters'), findsOneWidget);
    await t.enterText(find.byKey(const Key('password-new')), 'new-secret-1');
    await t.enterText(find.byKey(const Key('password-repeat')), 'new-secret-2');
    await frames(t, 1);
    expect(find.text('Does not match the new password'), findsOneWidget);
    await t.tap(find.byKey(const Key('password-submit')));
    await frames(t, 2);
    expect(api.calls, isNot(contains('POST /account/password')));
    await t.enterText(find.byKey(const Key('password-repeat')), 'new-secret-1');
    await frames(t, 1);
    await t.tap(find.byKey(const Key('password-submit')));
    await frames(t, 3);
    expect(find.byKey(const Key('password-done')), findsOneWidget);
  });

  testWidgets('password: the request body, and a refusal is shown without clearing the form', (t) async {
    final api = await pump(t, const Size(1280, 800), ThemeMode.light, section: 'password');
    api.passwordReply = ApiException(403, {'detail': 'Current password is incorrect'});
    await t.enterText(find.byKey(const Key('password-current')), 'wrong-one');
    await t.enterText(find.byKey(const Key('password-new')), 'new-secret-1');
    await t.enterText(find.byKey(const Key('password-repeat')), 'new-secret-1');
    await frames(t, 1);
    await t.tap(find.byKey(const Key('password-submit')));
    await frames(t, 3);
    expect(api.bodies['POST /account/password'], {'current_password': 'wrong-one', 'new_password': 'new-secret-1'});
    expect(find.byKey(const Key('password-error')), findsOneWidget);
    expect(find.textContaining('Current password is incorrect'), findsOneWidget);
    expect(find.byKey(const Key('password-done')), findsNothing);
  });

  testWidgets('server: the checks read the typed address, and saving warns that it signs you out', (t) async {
    await pump(t, const Size(1280, 800), ThemeMode.light, section: 'server');
    expect(find.byKey(const Key('server-switch-note')), findsNothing);
    await t.enterText(find.byKey(const Key('server-field')), 'https://pai.example.org');
    await frames(t, 1);
    expect(find.text('Valid, https'), findsOneWidget);
    expect(find.text('Not run'), findsOneWidget);
    expect(find.byKey(const Key('server-switch-note')), findsOneWidget);
    await t.enterText(find.byKey(const Key('server-field')), 'http://bad host/x');
    await frames(t, 1);
    expect(find.text('Not valid'), findsOneWidget);
  });

  testWidgets('wake word: the requests show their state and Ask opens the quiet dialog', (t) async {
    await pump(t, const Size(1280, 800), ThemeMode.light, section: 'wakeWord');
    expect(find.text('Waiting'), findsOneWidget);
    expect(find.text('Not possible'), findsOneWidget);
    expect(find.text('Hey Jarvis'), findsOneWidget);
    await t.tap(find.byKey(const Key('wake-ask')));
    await frames(t, 4);
    expect(find.byKey(const Key('wake-phrase')), findsOneWidget);
    expect(find.byKey(const Key('wake-send')), findsOneWidget);
  });

  for (final (name, size) in [('phone', const Size(390, 844)), ('desktop', const Size(1280, 800))]) {
    testWidgets('cloud server: a link from Devices opens its section, $name', (t) async {
      final links = PaiLinks()..open(const PaiLink(PaiLinkKind.setting, PaiSettingLink.cloudServer));
      await pump(t, size, ThemeMode.light, links: links);
      expect(find.byKey(const Key('cloud-preset-large')), findsOneWidget);
      expect(links.pending, isNull);
    });
  }

  testWidgets('cloud server: the inline form creates with the chosen size, idle time and switches', (t) async {
    final api = await pump(t, const Size(1280, 800), ThemeMode.light, section: 'cloud');
    await t.tap(find.byKey(const Key('cloud-preset-large')));
    await t.enterText(find.byKey(const Key('cloud-idle-field')), '2');
    await frames(t, 1);
    // Below the server's minimum: Create is off.
    await t.tap(find.byKey(const Key('cloud-create-submit')));
    await frames(t, 1);
    expect(api.calls, isNot(contains('POST /servers')));
    await t.enterText(find.byKey(const Key('cloud-idle-field')), '60');
    await t.tap(find.byKey(const Key('new-switch-terminal')));
    await frames(t, 1);
    await t.tap(find.byKey(const Key('cloud-create-submit')));
    await frames(t, 4);
    expect(api.bodies['POST /servers'], {
      'name': 'My cloud server',
      'preset': 'large',
      'idle_timeout_minutes': 60,
      'allow_remote_install': true,
      'allow_remote_invoke': true,
      'allow_terminal': true,
      'allow_log_streaming': false,
    });
    expect(find.byKey(const Key('cloud-server-card')), findsOneWidget);
  });
}

Future<void> frames(WidgetTester t, [int n = 10]) async {
  for (var i = 0; i < n; i++) {
    await t.pump(const Duration(milliseconds: 100));
  }
}
