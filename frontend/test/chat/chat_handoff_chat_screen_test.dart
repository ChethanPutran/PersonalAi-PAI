import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/chat/chat_handoff.dart';
import 'package:pai_mobile/models/chat.dart';
import 'package:pai_mobile/ui/chat/chat_screen.dart';

import '../ui/fakes.dart';
import '../ui/golden_harness.dart';

/// A chat service that can open one stored conversation.
class _StoredChats extends FakeChatService {
  final opened = <String>[];

  @override
  Future<void> setSessionId(String? id) async {}

  @override
  Future<ChatSessionDetail> loadSession(String id) async {
    opened.add(id);
    return ChatSessionDetail(
      session: ChatSessionSummary(id: id, title: 'Trip plan', messageCount: 1),
      messages: [
        ChatMessage(id: 'm1', role: 'user', content: 'Where should we stay in Lisbon?', createdAt: DateTime(2030)),
      ],
    );
  }
}

String _composer(WidgetTester t) => t.widget<TextField>(find.byType(TextField)).controller!.text;

/// A first message waits a bounded 2 s for the live-status socket; pump past it so no timer outlives the test.
Future<void> _letSendSettle(WidgetTester t) => t.pump(const Duration(seconds: 3));

void main() {
  setUpAll(loadPaiFonts);

  Future<ChatHandoff> open(WidgetTester t) async {
    final prompt = ChatHandoff();
    await pumpHud(t, ChatScreen(service: FakeChatService(), deviceId: 'dev', handoff: prompt));
    await t.pump(const Duration(milliseconds: 100));
    return prompt;
  }

  testWidgets('a request from Home is sent like a typed one and the composer stays empty', (t) async {
    final prompt = await open(t);
    prompt.submit('Build me a website.');
    await t.pump();
    expect(find.textContaining('Build me a website.'), findsOneWidget); // the user bubble: it went through _send
    expect(_composer(t), isEmpty);
    expect(prompt.hasPrompt, isFalse);
    await _letSendSettle(t);
  });

  testWidgets('a draft is not mixed into the request: it goes to the composer for review, unsent', (t) async {
    final prompt = await open(t);
    await t.enterText(find.byType(TextField), 'my draft');
    prompt.submit('from home');
    await t.pump();
    expect(_composer(t), 'my draft\nfrom home');
    expect(find.textContaining('from home'), findsOneWidget); // only inside the text field, no message bubble
    expect(find.byType(ChatMessageBubble), findsNothing);
  });

  testWidgets('while a reply is being written the request waits instead of being lost', (t) async {
    final prompt = await open(t);
    prompt.submit('first');
    await t.pump();
    prompt.submit('second');
    await t.pump();
    expect(prompt.hasPrompt, isTrue);
    expect(find.textContaining('second'), findsNothing);
    await _letSendSettle(t);
  });

  testWidgets('a conversation chosen on Home is opened, with its messages, without sending anything', (t) async {
    final handoff = ChatHandoff();
    final service = _StoredChats();
    await pumpHud(t, ChatScreen(service: service, deviceId: 'dev', handoff: handoff));
    await t.pump(const Duration(milliseconds: 100));
    handoff.openSession('s9');
    await t.pump();
    await t.pump(const Duration(milliseconds: 100));
    expect(service.opened, contains('s9'));
    expect(find.textContaining('Where should we stay in Lisbon?'), findsOneWidget);
    expect(handoff.hasSession, isFalse);
  });
}
