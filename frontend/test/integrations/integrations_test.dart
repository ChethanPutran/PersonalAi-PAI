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
      Future<FakeIntegrations> open(WidgetTester t, {FakeIntegrations? api}) async {
        final fake = api ?? FakeIntegrations();
        await pumpHud(
          t,
          IntegrationsScreen(api: fake),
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
}
