import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/chat/chat_status_service.dart';
import 'package:pai_mobile/chat/chat_stream.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/models/chat.dart';
import 'package:pai_mobile/ui/chat/chat_screen.dart';
import 'package:pai_mobile/ui/widgets/hud/hud.dart';

import '../ui/fakes.dart';
import '../ui/golden_harness.dart';

/// Stop while a reply is being written, as the web chat has it: the send button turns into Stop, Stop closes the reply
/// stream (the server stops the request when its connection closes), the request is never sent again through the
/// plain POST, and what was written so far stays, marked "(stopped)".
class _Chat extends FakeChatService {
  bool cancelled = false;
  int posts = 0;

  _Chat() {
    stream.onCancel = () => cancelled = true;
  }

  @override
  Future<ChatResponse> sendMessage({
    required String deviceId,
    required String message,
    String mode = 'text',
    String? idempotencyKey,
    List<String> attachments = const [],
    String? messageId,
    String? editMessageId,
    String? suggestionId,
  }) async {
    posts++;
    return ChatResponse(message: 'sent again', status: 'completed', sessionId: 's1', tasks: const []);
  }
}

class _Status extends ChatStatusService {
  _Status(ApiClient api, String sid) : super(api: api, sessionId: sid);
  @override
  Future<void> connect() async {}
  @override
  Future<bool> waitUntilConnected({Duration timeout = const Duration(seconds: 2)}) async => true;
}

Future<void> _pumpFor(WidgetTester t) async {
  for (var i = 0; i < 6; i++) {
    await t.pump(const Duration(milliseconds: 100));
  }
}

void main() {
  setUpAll(loadPaiFonts);
  setUp(() => HudBackground.debugFlat = true);
  tearDown(() => HudBackground.debugFlat = false);

  for (final (look, size) in [
    (AppLook.quiet, const Size(1280, 800)),
    (AppLook.quiet, const Size(390, 844)),
    (AppLook.hud, const Size(390, 844)),
  ]) {
    testWidgets('Stop ends the reply, ${look.name} at ${size.width.toInt()} px', (t) async {
      final chat = _Chat();
      await pumpHud(
        t,
        ChatScreen(service: chat, deviceId: 'dev', statusServiceFactory: (api, sid) => _Status(api, sid)),
        size: size,
        look: look,
      );
      await _pumpFor(t);
      expect(find.byKey(const Key('chat-stop')), findsNothing);

      await t.enterText(find.byType(TextField).last, 'Find the largest logs');
      await t.tap(find.byTooltip('Send'));
      await _pumpFor(t);
      // Stop shows while the request is planned, before any text arrives.
      expect(find.byKey(const Key('chat-stop')), findsOneWidget);

      chat.stream.add(const ChatStreamDelta('Looking at the logs'));
      await _pumpFor(t);
      await t.tap(find.byKey(const Key('chat-stop')));
      await _pumpFor(t);

      expect(chat.cancelled, isTrue, reason: 'Stop closes the reply stream');
      expect(chat.posts, 0, reason: 'a stopped request is never sent again');
      expect(find.textContaining('Looking at the logs', findRichText: true), findsOneWidget);
      expect(find.textContaining('(stopped)', findRichText: true), findsOneWidget);
      expect(find.byKey(const Key('chat-stop')), findsNothing);
      expect(t.takeException(), isNull);
    });
  }
}
