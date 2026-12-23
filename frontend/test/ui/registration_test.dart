import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/auth/auth_service.dart';
import 'package:pai_mobile/auth/registration.dart';
import 'package:pai_mobile/ui/auth/login_screen.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'golden_harness.dart';

/// Sign-up on a server that controls who joins: the invite code, accounts waiting for an administrator, and the
/// server's registration mode labelling the invite field (both looks).
void main() {
  setUpAll(loadPaiFonts);
  setUp(() => SharedPreferences.setMockInitialValues({}));

  const desktop = Size(1280, 800);
  const host = 'https://pai.home.lan';

  http.Response json(Object body, [int status = 200]) =>
      http.Response(jsonEncode(body), status, headers: {'content-type': 'application/json'});

  group('models', () {
    test('registration mode reads every wire value and tolerates unknown ones', () {
      expect(RegistrationMode.fromJson({'mode': 'open'}), RegistrationMode.open);
      expect(RegistrationMode.fromJson({'mode': 'approval'}), RegistrationMode.approval);
      expect(RegistrationMode.fromJson({'mode': 'invite_only'}), RegistrationMode.inviteOnly);
      expect(RegistrationMode.fromJson({'mode': 'something_new'}), RegistrationMode.unknown);
      expect(RegistrationMode.fromJson({}), RegistrationMode.unknown);
      expect(RegistrationMode.inviteOnly.requiresInvite, isTrue);
      expect(RegistrationMode.unknown.requiresInvite, isFalse);
      expect(RegistrationMode.approval.needsApproval, isTrue);
    });

    test('an invite code is sent trimmed, and not at all when empty', () {
      expect(normalizeInviteCode('  ab12-cd34 \n'), 'ab12-cd34');
      expect(normalizeInviteCode('   '), isNull);
      expect(normalizeInviteCode(null), isNull);
    });

    test('only a pending_approval body is a waiting account', () {
      expect(PendingApproval.fromRegisterBody({'pending_approval': true, 'email': 'a@b.co'})?.email, 'a@b.co');
      expect(PendingApproval.fromRegisterBody({'access_token': 't', 'user_id': 'u', 'email': 'a@b.co'}), isNull);
    });
  });

  group('AuthService', () {
    Future<T> withClient<T>(MockClient client, Future<T> Function() body) => http.runWithClient(body, () => client);

    test('register sends the trimmed invite code and signs in on 200', () async {
      Map<String, dynamic>? sent;
      final auth = AuthService(baseUrl: host);
      final pending = await withClient(
        MockClient((req) async {
          sent = jsonDecode(req.body) as Map<String, dynamic>;
          return json({'access_token': 't', 'user_id': 'u1', 'email': 'ann@example.com'});
        }),
        () => auth.register('ann@example.com', 'long enough', inviteCode: ' k7q2 9xpa '),
      );
      expect(sent, {'email': 'ann@example.com', 'password': 'long enough', 'invite_code': 'k7q2 9xpa'});
      expect(pending, isNull);
      expect(auth.isAuthenticated, isTrue);
    });

    test('register leaves the invite code out when none was typed', () async {
      Map<String, dynamic>? sent;
      await withClient(
        MockClient((req) async {
          sent = jsonDecode(req.body) as Map<String, dynamic>;
          return json({'access_token': 't', 'user_id': 'u1', 'email': 'ann@example.com'});
        }),
        () => AuthService(baseUrl: host).register('ann@example.com', 'long enough', inviteCode: '  '),
      );
      expect(sent!.containsKey('invite_code'), isFalse);
    });

    test('a 202 waiting answer signs nobody in', () async {
      final auth = AuthService(baseUrl: host);
      final pending = await withClient(
        MockClient((_) async => json({'pending_approval': true, 'email': 'ann@example.com'}, 202)),
        () => auth.register('ann@example.com', 'long enough'),
      );
      expect(pending?.email, 'ann@example.com');
      expect(auth.isAuthenticated, isFalse);
      expect(auth.token, isNull);
      final prefs = await SharedPreferences.getInstance();
      expect(prefs.getString('auth_token'), isNull);
    });

    Future<String> registerError(http.Response answer, {String? invite}) async {
      try {
        await withClient(
          MockClient((_) async => answer),
          () => AuthService(baseUrl: host).register('ann@example.com', 'long enough', inviteCode: invite),
        );
      } on AuthException catch (e) {
        return e.message;
      }
      fail('register did not throw');
    }

    test('register refusals are said in plain words', () async {
      expect(
        await registerError(json({'detail': 'invalid_invite_code'}, 400), invite: 'X'),
        AuthService.inviteCodeRefused,
      );
      expect(await registerError(json({'detail': 'too_many_attempts'}, 429)), AuthService.registerTooManyTries);
      expect(
        await registerError(json({'detail': 'Registration is closed on this server'}, 403)),
        AuthService.inviteCodeNeeded,
      );
      expect(
        await registerError(json({'detail': 'Registration is closed on this server'}, 403), invite: 'X'),
        'Registration is closed on this server',
      );
      expect(await registerError(json({'detail': 'Email already registered'}, 409)), 'Email already registered');
    });

    test('signing in to an account that still waits says so', () async {
      final auth = AuthService(baseUrl: host);
      await expectLater(
        withClient(
          MockClient((_) async => json({'detail': 'account_pending'}, 403)),
          () => auth.login('ann@example.com', 'long enough'),
        ),
        throwsA(isA<AuthException>().having((e) => e.message, 'message', AuthService.accountPending)),
      );
      expect(auth.isAuthenticated, isFalse);
    });

    test('the registration mode is read, and null when the server cannot say', () async {
      expect(
        await withClient(
          MockClient((_) async => json({'mode': 'invite_only'})),
          () => AuthService(baseUrl: host).registrationMode(),
        ),
        RegistrationMode.inviteOnly,
      );
      expect(
        await withClient(
          MockClient((_) async => json({'detail': 'Not Found'}, 404)),
          () => AuthService(baseUrl: host).registrationMode(),
        ),
        isNull,
      );
    });
  });

  for (final look in [AppLook.quiet, AppLook.hud]) {
    group('sign-up screen, ${look.name}', () {
      Future<void> settle(WidgetTester t) async {
        for (var i = 0; i < 4; i++) {
          await t.pump(const Duration(milliseconds: 100));
        }
      }

      /// Answers `GET /auth/registration` with [mode] (null = the server does not know the route) and
      /// `POST /auth/register` with [register]; records the register bodies in [sent].
      MockClient server({String? mode, http.Response? register, List<Map<String, dynamic>>? sent}) =>
          MockClient((req) async {
            if (req.url.path.endsWith('/auth/registration')) {
              return mode == null ? json({'detail': 'Not Found'}, 404) : json({'mode': mode});
            }
            sent?.add(jsonDecode(req.body) as Map<String, dynamic>);
            return register ?? json({'access_token': 't', 'user_id': 'u1', 'email': 'ann@example.com'});
          });

      Future<void> openSignUp(WidgetTester t, LoginScreen screen) async {
        await pumpHud(t, screen, size: desktop, mode: ThemeMode.light, look: look);
        await settle(t);
        if (look == AppLook.quiet) {
          await t.tap(find.byKey(const Key('login-toggle')));
        } else {
          await t.tap(find.text("Don't have an account? Register"));
        }
        await t.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 20)));
        await settle(t);
      }

      Future<void> fillAndSubmit(WidgetTester t, {String invite = ''}) async {
        final email = look == AppLook.quiet ? find.byKey(const Key('login-email')) : find.byType(TextField).at(0);
        final password = look == AppLook.quiet ? find.byKey(const Key('login-password')) : find.byType(TextField).at(1);
        await t.enterText(email, 'ann@example.com');
        await t.enterText(password, 'long enough');
        if (invite.isNotEmpty) {
          await t.enterText(
            find
                .descendant(
                  of: find.byKey(const Key('login-invite')),
                  matching: find.byType(TextField),
                  matchRoot: true,
                )
                .first,
            invite,
          );
        }
        final submit = look == AppLook.quiet ? find.byKey(const Key('login-submit')) : find.byIcon(Icons.person_add_alt_1);
        await t.ensureVisible(submit);
        await t.tap(submit);
        await t.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 50)));
        await settle(t);
      }

      testWidgets('an open server shows an optional invite field', (t) async {
        await http.runWithClient(() async {
          await openSignUp(
            t,
            LoginScreen(
              auth: AuthService(baseUrl: host),
              onAuthenticated: () {},
            ),
          );
        }, () => server(mode: 'open'));
        expect(find.byKey(const Key('login-invite')), findsOneWidget);
        expect(find.text('Invite code (optional)'), findsOneWidget);
        expect(find.byKey(const Key('login-approval-hint')), findsNothing);
        expect(t.takeException(), isNull);
      });

      testWidgets('an approval server says new accounts are approved', (t) async {
        await http.runWithClient(() async {
          await openSignUp(
            t,
            LoginScreen(
              auth: AuthService(baseUrl: host),
              onAuthenticated: () {},
            ),
          );
        }, () => server(mode: 'approval'));
        expect(find.text('New accounts are approved by an administrator.'), findsOneWidget);
      });

      testWidgets('an invite-only server asks for the code before sending anything', (t) async {
        final sent = <Map<String, dynamic>>[];
        await http.runWithClient(() async {
          await openSignUp(
            t,
            LoginScreen(
              auth: AuthService(baseUrl: host),
              onAuthenticated: () {},
            ),
          );
          expect(find.text('Invite code'), findsOneWidget);
          await fillAndSubmit(t);
        }, () => server(mode: 'invite_only', sent: sent));
        expect(sent, isEmpty);
        expect(find.text(AuthService.inviteCodeNeeded), findsOneWidget);
      });

      testWidgets('a server without the mode route keeps the invite field optional', (t) async {
        await http.runWithClient(() async {
          await openSignUp(
            t,
            LoginScreen(
              auth: AuthService(baseUrl: host),
              onAuthenticated: () {},
            ),
          );
        }, () => server());
        expect(find.text('Invite code (optional)'), findsOneWidget);
      });

      testWidgets('a waiting account goes back to sign-in with the e-mail kept', (t) async {
        final sent = <Map<String, dynamic>>[];
        var signedIn = false;
        String? named;
        final auth = AuthService(baseUrl: host);
        await http.runWithClient(
          () async {
            await openSignUp(
              t,
              LoginScreen(auth: auth, onAuthenticated: () => signedIn = true, onRegistered: (n) => named = n),
            );
            await fillAndSubmit(t, invite: ' ab12-cd34 ');
          },
          () => server(
            mode: 'approval',
            sent: sent,
            register: json({'pending_approval': true, 'email': 'ann@example.com'}, 202),
          ),
        );
        expect(sent.single['invite_code'], 'ab12-cd34');
        expect(signedIn, isFalse);
        expect(named, isNull);
        expect(auth.isAuthenticated, isFalse);
        expect(find.byKey(const Key('login-approval-notice')), findsOneWidget);
        expect(find.text(AuthService.accountCreatedPending), findsOneWidget);
        expect(find.byKey(const Key('login-invite')), findsNothing);
        expect(find.text('ann@example.com'), findsOneWidget);
        expect(t.takeException(), isNull);
      });

      testWidgets('a refused invite code is explained', (t) async {
        await http.runWithClient(() async {
          await openSignUp(
            t,
            LoginScreen(
              auth: AuthService(baseUrl: host),
              onAuthenticated: () {},
            ),
          );
          await fillAndSubmit(t, invite: 'WRONG-CODE');
        }, () => server(mode: 'invite_only', register: json({'detail': 'invalid_invite_code'}, 400)));
        expect(find.text(AuthService.inviteCodeRefused), findsOneWidget);
      });
    });
  }
}
