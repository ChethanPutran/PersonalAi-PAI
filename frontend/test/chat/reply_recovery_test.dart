// A chat whose reply stream died without closing is finished from the saved chat (ISS-0496).
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/chat/chat_status_service.dart';
import 'package:pai_mobile/chat/chat_stream.dart';
import 'package:pai_mobile/chat/reply_recovery.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/models/chat.dart';
import 'package:pai_mobile/ui/chat/chat_screen.dart';
import 'package:pai_mobile/ui/widgets/hud/hud.dart';

import '../ui/fakes.dart';
import '../ui/golden_harness.dart';

ChatMessage _msg(String role, String content) =>
    ChatMessage(id: '$role-$content', role: role, content: content, createdAt: DateTime.utc(2026, 12, 30));

class _Chat extends FakeChatService {
  _Chat() {
    stream.onCancel = () => cancelled = true;
  }
  bool cancelled = false;
  bool offline = false;
  int loads = 0, posts = 0;
  List<ChatMessage> saved = [];

  @override
  String? get sessionId => 's1';
  @override
  Future<ChatSessionDetail> loadSession(String id) async {
    loads++;
    if (offline) throw const SocketException('offline');
    return ChatSessionDetail(
      session: ChatSessionSummary(id: 's1', title: 't', messageCount: saved.length),
      messages: [...saved],
    );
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

Future<_Chat> _sent(WidgetTester t, AppLook look) async {
  final chat = _Chat();
  await pumpHud(
    t,
    ChatScreen(service: chat, deviceId: 'dev', statusServiceFactory: (api, sid) => _Status(api, sid)),
    size: const Size(390, 844),
    look: look,
  );
  await _pumpFor(t);
  await t.enterText(find.byType(TextField).last, 'try again');
  await t.tap(find.byTooltip('Send'));
  await _pumpFor(t);
  chat.stream.add(const ChatStreamStep(taskId: 't1', capability: 'files.grep', state: 'running', title: 'Searching'));
  await _pumpFor(t);
  chat.loads = 0;
  return chat;
}

void main() {
  setUpAll(loadPaiFonts);
  setUp(() => HudBackground.debugFlat = true);
  tearDown(() => HudBackground.debugFlat = false);

  test('the answer is the one after the newest message with these words', () {
    final u = _msg('user', 'try again');
    expect(storedReply([u, _msg('assistant', 'old'), u], 'try again'), isNull, reason: 'still running');
    expect(storedReply([u, _msg('assistant', 'old'), u, _msg('assistant', 'new')], 'try again ')?.content, 'new');
    expect(storedReply([u, _msg('user', 'later'), _msg('assistant', 'for later')], 'try again'), isNull);
    expect(storedReply(const [], 'x'), isNull);
  });

  for (final look in AppLook.values) {
    testWidgets('a dead connection ends with the saved answer, ${look.name}', (t) async {
      final chat = await _sent(t, look);
      chat.offline = true;
      chat.stream.add(const ChatStreamSilence(true));
      await _pumpFor(t);
      chat.offline = false;
      chat.saved = [_msg('user', 'try again')];
      await t.pump(const Duration(seconds: 5));
      expect(chat.cancelled, isFalse, reason: 'closing the stream would stop a request that still runs');
      expect(find.byKey(const Key('chat-stop')), findsOneWidget);

      chat.saved = [_msg('user', 'try again'), _msg('assistant', 'The phone has no Files plugin.')];
      await t.pump(const Duration(seconds: 5));
      await _pumpFor(t);
      expect(find.textContaining('The phone has no Files plugin.', findRichText: true), findsOneWidget);
      expect(find.byKey(const Key('chat-stop')), findsNothing);
      expect(chat.cancelled, isTrue);
      expect(chat.posts, 0, reason: 'the request is never sent again');
    });
  }

  testWidgets('a server that is heard again goes on as if nothing had happened', (t) async {
    final chat = await _sent(t, AppLook.quiet);
    chat.stream.add(const ChatStreamSilence(true));
    await _pumpFor(t);
    chat.stream.add(const ChatStreamSilence(false));
    await _pumpFor(t);
    final asked = chat.loads;
    await t.pump(const Duration(minutes: 20));
    expect(chat.loads, asked);
    chat.stream.add(const ChatStreamDelta('All done'));
    await _pumpFor(t);
    expect(find.textContaining('All done', findRichText: true), findsOneWidget);
    await t.tap(find.byKey(const Key('chat-stop')));
    await _pumpFor(t);
  });

  testWidgets('it gives up after a bounded time and says so', (t) async {
    final chat = await _sent(t, AppLook.quiet);
    chat.stream.add(const ChatStreamSilence(true));
    for (var i = 0; i < 181; i++) {
      await t.pump(const Duration(seconds: 5));
    }
    await _pumpFor(t);
    expect(find.textContaining('The connection was lost', findRichText: true), findsOneWidget);
    expect(find.byKey(const Key('chat-stop')), findsNothing);
    expect(chat.posts, 0);
  });
}
