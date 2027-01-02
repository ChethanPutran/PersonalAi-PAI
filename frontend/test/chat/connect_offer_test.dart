// A reply to a request that named a service PAI cannot use yet: the Connect button below it, in both looks.
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/chat/chat_status_service.dart';
import 'package:pai_mobile/chat/chat_stream.dart';
import 'package:pai_mobile/models/chat.dart';
import 'package:pai_mobile/ui/chat/chat_screen.dart';
import 'package:pai_mobile/ui/integrations/integrations_screen.dart';
import 'package:pai_mobile/ui/widgets/hud/hud.dart';

import '../integrations/fake_integrations.dart';
import '../ui/fakes.dart';
import '../ui/golden_harness.dart';

class _Chat extends FakeChatService {
  @override
  Stream<ChatStreamEvent> sendMessageStream({
    required String deviceId,
    required String message,
    String mode = 'text',
    String? idempotencyKey,
    List<String> attachments = const [],
    String? messageId,
    String? editMessageId,
    String? suggestionId,
    dynamic client,
  }) => Stream.value(
    ChatStreamDone(
      ChatResponse.fromJson({
        'message': 'I cannot see your GitHub issues.',
        'status': 'completed',
        'session_id': 's1',
        'connect': [
          {'id': 'github', 'name': 'GitHub', 'reconnect': false},
          {'id': 'notion', 'name': 'Notion', 'reconnect': true},
          {'name': 'no id'},
        ],
      }),
    ),
  );
}

class _Status extends ChatStatusService {
  _Status(api, String sid) : super(api: api, sessionId: sid);
  @override
  Future<void> connect() async {}
  @override
  Future<bool> waitUntilConnected({Duration timeout = const Duration(seconds: 2)}) async => true;
}

Future<void> _settle(WidgetTester t) async {
  for (var i = 0; i < 6; i++) {
    await t.pump(const Duration(milliseconds: 100));
  }
}

void main() {
  setUpAll(loadPaiFonts);
  setUp(() => HudBackground.debugFlat = true);
  tearDown(() => HudBackground.debugFlat = false);

  for (final look in [AppLook.quiet, AppLook.hud]) {
    testWidgets('the button opens Integrations and goes away once the service works, ${look.name}', (t) async {
      final api = FakeIntegrations();
      await pumpHud(
        t,
        ChatScreen(service: _Chat(), deviceId: 'dev', statusServiceFactory: _Status.new, integrations: api),
        size: const Size(420, 900),
        look: look,
      );
      await _settle(t);
      await t.enterText(find.byType(TextField).last, 'my open issues on github');
      await t.tap(find.byTooltip('Send'));
      await _settle(t);
      expect(find.text('Connect Notion again'), findsOneWidget);

      await t.tap(find.byKey(const Key('connect-offer-github')));
      await _settle(t);
      expect(find.byType(IntegrationsScreen), findsOneWidget);
      await api.connect('github', token: 'good');
      Navigator.of(t.element(find.byType(IntegrationsScreen))).pop();
      await _settle(t);
      expect(find.byKey(const Key('connect-offer-github')), findsNothing);
      expect(find.byKey(const Key('connect-offer-notion')), findsOneWidget);
    });
  }
}
