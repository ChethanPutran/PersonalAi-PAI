import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/device/remote_access.dart';
import 'package:pai_mobile/profile/account_service.dart';
import 'package:pai_mobile/profile/settings_service.dart';
import 'package:pai_mobile/ui/profile/profile_screen.dart';
import 'package:pai_mobile/ui/shell/pai_shell.dart';
import 'package:pai_mobile/ui/shell/pai_tab.dart';

import 'fakes.dart';
import 'golden_harness.dart';

/// The quiet Settings against the Settings / PhoneSettings boards: the account and sections at the left with the
/// open section beside them (desktop), one grouped list with a page per section (phone). The forms save through
/// the same /account calls as the HUD screen.
final _now = DateTime(2026, 11, 23, 14, 10);

class _Api extends ApiClient {
  _Api() : super(baseUrl: 'http://test', apiPrefix: '/api/v1');

  Map<String, dynamic> profile = {
    'id': 'u1',
    'email': 'chethan@example.com',
    'display_name': '',
    'timezone': 'Asia/Kolkata',
    'locale': 'en-IN',
  };
  Map<String, dynamic> pers = {
    'preferred_name': 'Sam',
    'about': '',
    'occupation': '',
    'likes': ['Short answers', 'Trains over flights'],
    'dislikes': ['Calls before 9 am'],
    'interests': ['Machine learning', 'Hiking', 'Photography'],
    'hobbies': <String>[],
    'tone': 'friendly',
    'detail': 'balanced',
  };
  final patches = <String, List<Map<String, dynamic>>>{};
  final puts = <String, List<Map<String, dynamic>>>{};

  @override
  Future<dynamic> get(String path, {Map<String, String>? query}) async {
    if (path == '/account/profile') return profile;
    if (path == '/account/personalization') return pers;
    if (path.startsWith('/voice/wake-words')) return {'words': <dynamic>[], 'requests': <dynamic>[]};
    if (path == '/account/usage') {
      return {
        'tracked': true,
        'used_usd': 3.4,
        'limit_usd': 10.0,
        'limit_source': 'account',
        'exceeded': false,
        'calls': 120,
        'unpriced_calls': 0,
        'period_start': 1796083200,
        'period_end': 1798761600,
      };
    }
    throw ApiException(404, {'detail': 'no fake for $path'});
  }

  @override
  Future<dynamic> patch(String path, Map<String, dynamic> body) async {
    (patches[path] ??= []).add(body);
    if (path == '/account/profile') return profile = {...profile, ...body};
    return {'id': 'pixel-8', 'name': body['name']};
  }

  @override
  Future<dynamic> put(String path, Map<String, dynamic> body) async {
    (puts[path] ??= []).add(body);
    if (path == '/account/personalization') return pers = Map<String, dynamic>.from(body);
    return {
      'allow_remote_install': body['allow_remote_install'] ?? false,
      'allow_remote_invoke': body['allow_remote_invoke'] ?? false,
    };
  }
}

void main() {
  setUpAll(loadPaiFonts);

  Future<(_Api, SettingsService)> pump(WidgetTester t, Size size, ThemeMode mode, {bool signOut = false}) async {
    final api = _Api();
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
                service: FakeProfileService(),
                settings: settings,
                currentDeviceId: 'pixel-8',
                account: AccountService(api: api),
                remoteAccess: RemoteAccessController(api: api, deviceId: 'pixel-8'),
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
    for (var i = 0; i < 4; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    return (api, settings);
  }

  Future<void> frames(WidgetTester t, [int n = 10]) async {
    for (var i = 0; i < n; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
  }

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    for (final (name, size) in [('desktop', const Size(1280, 800)), ('phone', const Size(390, 844))]) {
      testWidgets('settings, $name, ${mode.name}', (t) async {
        await pump(t, size, mode);
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_settings_${name}_${mode.name}');
      });
    }
  }

  testWidgets('personalization on desktop: chips, tone, save sends the changes', (t) async {
    final (api, _) = await pump(t, const Size(1280, 800), ThemeMode.light);
    await t.tap(find.byKey(const Key('settings-nav-personalization')));
    await frames(t, 4);
    await expectGolden(t, 'quiet_settings_personalization_desktop_light');
    await t.tap(find.byKey(const Key('tone-formal')));
    await t.pump();
    await t.tap(find.byKey(const Key('dislikes-remove-Calls before 9 am')));
    await t.pump();
    await t.drag(find.text('What you like'), const Offset(0, -500));
    await frames(t, 3);
    await t.tap(find.byKey(const Key('personalization-save')));
    await frames(t, 3);
    final sent = api.puts['/account/personalization']!.single;
    expect(sent['tone'], 'formal');
    expect(sent['dislikes'], isEmpty);
    expect(sent['interests'], ['Machine learning', 'Hiking', 'Photography']);
  });

  testWidgets('about you: the name is saved through PATCH /account/profile', (t) async {
    final (api, _) = await pump(t, const Size(1280, 800), ThemeMode.light);
    await t.enterText(find.byKey(const Key('display-name-field')), 'Chethan');
    await t.pump();
    await t.tap(find.byKey(const Key('about-you-save')));
    await frames(t, 3);
    expect(api.patches['/account/profile']!.single, {'display_name': 'Chethan'});
  });

  testWidgets('phone: a section opens as its page and comes back; theme switch changes the setting', (t) async {
    final (_, settings) = await pump(t, const Size(390, 844), ThemeMode.light);
    await t.tap(find.byKey(const Key('settings-theme-light')));
    await t.pump();
    expect(settings.darkModeEnabled, isFalse);
    await t.tap(find.byKey(const Key('settings-open-devices')));
    await frames(t);
    expect(find.byKey(const Key('settings-page-devices')), findsOneWidget);
    expect(find.text('Desk Linux'), findsOneWidget);
    expect(find.byKey(const ValueKey('remote-install-switch')), findsOneWidget);
    await t.tap(find.byKey(const Key('settings-back')).last);
    await frames(t);
    expect(find.byKey(const Key('settings-page-devices')), findsNothing);
  });

  testWidgets('sign out asks first', (t) async {
    await pump(t, const Size(1280, 800), ThemeMode.light);
    await t.tap(find.byKey(const Key('settings-sign-out')));
    await t.pumpAndSettle();
    expect(find.text('Sign out of PAI?'), findsOneWidget);
    await t.tap(find.byKey(const Key('sign-out-cancel')));
    await t.pumpAndSettle();
  });
}
