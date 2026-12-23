// Integrations in the app (PAI-PLG-019): reading the services, connecting with a token, the switches, disconnecting, and
// what is said when something is off. Every screen test runs in both looks.
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/integrations/integration.dart';
import 'package:pai_mobile/integrations/integrations_api.dart';
import 'package:pai_mobile/ui/integrations/integrations_screen.dart';

import '../ui/golden_harness.dart';
import 'fake_integrations.dart';

/// Lets a page or dialog transition end (the HUD backdrop animates forever, so no pumpAndSettle).
Future<void> settle(WidgetTester t) async {
  for (var i = 0; i < 4; i++) {
    await t.pump(const Duration(milliseconds: 200));
  }
}

Future<void> tapKey(WidgetTester t, String key) async {
  await t.ensureVisible(find.byKey(Key(key)));
  await t.pump();
  await t.tap(find.byKey(Key(key)));
  await settle(t);
}

/// The app is left for the browser and opened again.
Future<void> comeBack(WidgetTester t) async {
  for (final state in [
    AppLifecycleState.inactive,
    AppLifecycleState.hidden,
    AppLifecycleState.paused,
    AppLifecycleState.hidden,
    AppLifecycleState.inactive,
    AppLifecycleState.resumed,
  ]) {
    t.binding.handleAppLifecycleStateChanged(state);
  }
  await settle(t);
}

void main() {
  setUpAll(loadPaiFonts);

  test('rows are read tolerantly: unknown words never crash, a row without an id is dropped', () {
    final s = Integration.tryParse({
      'id': 'x',
      'name': 'X',
      'auth': 'magic',
      'connection': {'id': 'c', 'status': 'odd', 'account': null, 'tools_on': '3'},
    })!;
    expect(
      (s.auth, s.connection!.status, s.connection!.toolsOn),
      (IntegrationAuth.unknown, IntegrationStatus.unknown, 0),
    );
    expect(Integration.tryParse({'name': 'no id'}), isNull);
    final tool = IntegrationTool.tryParse({'name': 'list_issues', 'effect': 'new'})!;
    expect((tool.label, tool.effect, tool.enabled), ('List issues', ToolEffect.unknown, false));
  });

  group('the API client', () {
    /// Runs [body] against a server that always gives this answer; the requests it got come back.
    Future<List<http.Request>> against(int status, String answer, Future<void> Function(IntegrationsApi) body) async {
      final seen = <http.Request>[];
      await http.runWithClient(
        () => body(HttpIntegrationsApi(ApiClient(baseUrl: 'http://pai'))),
        () => MockClient((request) async {
          seen.add(request);
          return http.Response(answer, status, headers: {'content-type': 'application/json'});
        }),
      );
      return seen;
    }

    test('sends the token only in the body, and names the connection and the tool in the path', () async {
      final seen = await against(200, '{}', (api) async {
        await api.connect('github', token: 'secret');
        await api.connect('huggingface');
        await api.setToolEnabled('c1', 'list_issues', enabled: false);
      });
      expect(
        [for (final r in seen) (r.method, r.url.path.split('/integrations').last, r.body)],
        [
          ('POST', '/github/connect', '{"token":"secret"}'),
          ('POST', '/huggingface/connect', '{}'),
          ('PUT', '/c1/tools/list_issues', '{"enabled":false}'),
        ],
      );
    });

    test('takes a sign-in address only when it is a web address', () async {
      final seen = await against(200, '{"url":"https://pai.example/start?ticket=t1"}', (api) async {
        expect('${await api.signInLink('notion')}', 'https://pai.example/start?ticket=t1');
      });
      expect(seen.single.url.path, endsWith('/integrations/notion/sign-in'));
      for (final answer in ['{"url":"file:///etc/passwd"}', '{"url":7}', '[]']) {
        await against(200, answer, (api) async => expectLater(api.signInLink('notion'), throwsFormatException));
      }
    });

    test('turns the refusals the server explains into words, and leaves other errors alone', () async {
      await against(422, '{"detail":{"code":"auth","message":"GitHub refused it."}}', (api) async {
        await expectLater(
          api.connect('github', token: 'x'),
          throwsA(isA<IntegrationRefusedException>().having((e) => e.message, 'message', 'GitHub refused it.')),
        );
      });
      await against(403, '{"detail":{"code":"integrations_disabled","message":"Off."}}', (api) async {
        await expectLater(api.list(), throwsA(isA<IntegrationsDisabledException>()));
      });
      await against(500, 'oops', (api) async {
        await expectLater(api.list(), throwsA(isA<ApiException>()));
      });
    });
  });

  for (final look in [AppLook.quiet, AppLook.hud]) {
    group('the screens, ${look.name}', () {
      final opened = <String>[];
      var browserWorks = true;
      setUp(() {
        opened.clear();
        browserWorks = true;
      });

      Future<FakeIntegrations> open(WidgetTester t, {FakeIntegrations? api}) async {
        final fake = api ?? FakeIntegrations();
        await pumpHud(
          t,
          IntegrationsScreen(
            api: fake,
            openBrowser: (address) async {
              opened.add('$address');
              return browserWorks;
            },
          ),
          size: phone,
          look: look,
        );
        await settle(t);
        return fake;
      }

      testWidgets('a refused token stays in the dialog with the reason; a good one connects', (t) async {
        final api = await open(t);
        await tapKey(t, 'integration-connect-github');
        expect(find.text('Make a read-only token at GitHub.'), findsOneWidget);
        expect(t.widget<TextField>(find.byKey(const Key('integration-token'))).obscureText, isTrue);

        await t.enterText(find.byKey(const Key('integration-token')), 'bad');
        await t.pump();
        await tapKey(t, 'integration-token-submit');
        expect(find.text('GitHub did not accept the token.'), findsOneWidget);

        await t.enterText(find.byKey(const Key('integration-token')), ' good ');
        await t.pump();
        await tapKey(t, 'integration-token-submit');
        expect(find.byKey(const Key('integration-token')), findsNothing);
        expect(find.text('Connected as ana-dev · 2 of 2 actions on'), findsOneWidget);
        expect(api.calls, ['connect:github:bad', 'connect:github:good']);
      });

      testWidgets('a service without a sign-in connects at once', (t) async {
        final api = await open(t);
        await tapKey(t, 'integration-connect-huggingface');
        expect(api.calls, ['connect:huggingface:null']);
        expect(find.textContaining('Connected ·'), findsOneWidget);
      });

      testWidgets('a connected service: switch an action off, give a new token, disconnect', (t) async {
        final api = await open(t, api: FakeIntegrations(connected: true, needsReconnect: true));
        expect(find.text('Needs a new token'), findsOneWidget);
        expect(find.text('Sign in again to keep using it'), findsOneWidget);
        await tapKey(t, 'integration-github');
        expect(find.byKey(const Key('integration-reconnect')), findsOneWidget);
        expect(find.text('List issues'), findsOneWidget);

        await tapKey(t, 'integration-tool-create_issue');
        expect(t.widget<Switch>(find.byKey(const Key('integration-tool-create_issue'))).value, isFalse);

        await tapKey(t, 'integration-new-token');
        await t.enterText(find.byKey(const Key('integration-token')), 'good');
        await t.pump();
        await tapKey(t, 'integration-token-submit');
        expect(find.byKey(const Key('integration-reconnect')), findsNothing);

        await tapKey(t, 'integration-disconnect');
        expect(find.text('Disconnect GitHub?'), findsOneWidget);
        await t.tap(find.text('Disconnect').last);
        await settle(t);
        expect(find.byKey(const Key('integration-connect-github')), findsOneWidget);
        expect(api.calls, ['tool:create_issue:false', 'token:good', 'disconnect:c1']);
      });

      testWidgets('a service with a sign-in page opens the browser, and shows the connection on return', (t) async {
        final api = await open(t);
        await tapKey(t, 'integration-connect-notion');
        expect(opened, ['https://pai.example/start?ticket=t1']);
        expect(find.textContaining('Sign in to Notion in your browser'), findsOneWidget);
        expect(find.text('Copy link'), findsOneWidget);
        expect(find.byKey(const Key('integration-connect-notion')), findsOneWidget, reason: 'not connected yet');
        api.finishSignIn();
        await comeBack(t);
        expect(find.textContaining('Connected as Ana'), findsOneWidget);
      });

      testWidgets('without a browser, or a server address, it says so', (t) async {
        final api = await open(t);
        browserWorks = false;
        await tapKey(t, 'integration-connect-notion');
        expect(find.text("Couldn't open your browser."), findsOneWidget);
        api.signInFailure = const IntegrationRefusedException('This server has no public address yet.');
        await tapKey(t, 'integration-connect-notion');
        expect(find.text('This server has no public address yet.'), findsOneWidget);
        expect(opened, hasLength(1));
      });

      testWidgets('a sign-in that ended is renewed from its page', (t) async {
        final api = await open(t, api: FakeIntegrations(connected: true, needsReconnect: true));
        await tapKey(t, 'integration-notion');
        expect(find.textContaining('The sign-in at Notion has ended'), findsOneWidget);
        expect(find.byKey(const Key('integration-new-token')), findsNothing);
        await tapKey(t, 'integration-sign-in-again');
        expect(opened, hasLength(1));
        api.finishSignIn();
        await comeBack(t);
        expect(find.byKey(const Key('integration-reconnect')), findsNothing);
      });

      testWidgets('switched off, or unreachable, it says so', (t) async {
        final api = await open(t, api: FakeIntegrations()..failure = const IntegrationsDisabledException());
        expect(find.text('Integrations are switched off on this server.'), findsOneWidget);
        api.failure = Exception('offline');
        await tapKey(t, 'integrations-retry');
        expect(find.textContaining("Couldn't load your integrations"), findsOneWidget);
        api.failure = null;
        await tapKey(t, 'integrations-retry');
        expect(find.byKey(const Key('integrations-error')), findsNothing);
        expect(find.byKey(const Key('integration-github')), findsOneWidget);
      });
    });
  }

  for (final look in AppLook.values) {
    testWidgets('a server is added by its address, and looked at again (${look.name})', (t) async {
      final api = FakeIntegrations();
      await pumpHud(t, IntegrationsScreen(api: api), look: look);
      await settle(t);
      expect(find.byKey(const Key('integrations-add')), findsNothing, reason: 'only for those who may');

      api.canAdd = true;
      await comeBack(t);
      await tapKey(t, 'integrations-add');
      await t.enterText(find.byKey(const Key('add-server-name')), ' Box ');
      await t.enterText(find.byKey(const Key('add-server-url')), 'https://nobody.example/');
      await t.pump();
      await tapKey(t, 'add-server-submit');
      expect(find.text('Box cannot be reached.'), findsOneWidget);
      await t.enterText(find.byKey(const Key('add-server-url')), 'https://box.example/mcp');
      await t.enterText(find.byKey(const Key('add-server-token')), 'secret');
      await t.pump();
      await tapKey(t, 'add-server-submit');
      expect(api.calls, ['add:Box:https://nobody.example/:null', 'add:Box:https://box.example/mcp:secret']);

      await tapKey(t, 'integration-x_box_1');
      expect(find.byKey(const Key('integration-custom')), findsOneWidget);
      await tapKey(t, 'integration-look-again');
      expect(api.calls.last, 'look:c9');
      expect(find.textContaining('New and changed actions are switched off'), findsOneWidget);
    });
  }
}
