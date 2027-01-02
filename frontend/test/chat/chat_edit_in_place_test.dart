import 'dart:async';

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

class _Status extends ChatStatusService {
  _Status(ApiClient api, String sid) : super(api: api, sessionId: sid);
  @override
  Future<void> connect() async {}
  @override
  Future<bool> waitUntilConnected({Duration timeout = const Duration(seconds: 2)}) async => true;
}

ChatMessage _m(String id, String role, String text) =>
    ChatMessage(id: id, role: role, content: text, createdAt: DateTime(2026, 12, 30, 9));

/// A server that keeps one chat, and edits it as the real one does.
class _Server extends FakeChatService {
  List<ChatMessage> saved = [
    _m('u1', 'user', 'first question'),
    _m('a1', 'assistant', 'first answer'),
    _m('u2', 'user', 'second question'),
    _m('a2', 'assistant', 'second answer'),
    _m('u3', 'user', 'third question'),
    _m('a3', 'assistant', 'third answer'),
  ];
  final edits = <String?>[];
  final sessions = <String?>[];
  Object? refuse;

  @override
  String? get sessionId => 's1';

  @override
  Future<ChatSessionDetail> loadSession(String id) async => ChatSessionDetail(
    session: ChatSessionSummary(id: id, title: 't', messageCount: saved.length),
    messages: [...saved],
  );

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
  }) {
    edits.add(editMessageId);
    sessions.add(sessionId);
    if (refuse case final error?) return Stream.error(error);
    if (editMessageId != null) saved = saved.sublist(0, saved.indexWhere((m) => m.id == editMessageId));
    saved = [...saved, _m(messageId!, 'user', message), _m('r$messageId', 'assistant', 'answer to $message')];
    return Stream.value(
      ChatStreamDone(
        ChatResponse(message: 'answer to $message', status: 'completed', sessionId: 's1', tasks: const []),
      ),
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
  }) async => throw refuse!;
}

Future<void> _settle(WidgetTester t) async {
  for (var i = 0; i < 6; i++) {
    await t.pump(const Duration(milliseconds: 100));
  }
}

Future<void> _open(WidgetTester t, _Server server, AppLook look, Size size) async {
  await pumpHud(
    t,
    ChatScreen(service: server, deviceId: 'dev', statusServiceFactory: (api, sid) => _Status(api, sid)),
    size: size,
    look: look,
  );
  await _settle(t);
}

Future<void> _edit(WidgetTester t, int which, String text) async {
  final button = find.byKey(const Key('message-edit')).at(which);
  await t.ensureVisible(button);
  await t.tap(button);
  await _settle(t);
  await t.enterText(find.byType(TextField).last, text);
  await t.tap(find.byTooltip('Send'));
  await _settle(t);
}

void main() {
  setUpAll(loadPaiFonts);
  setUp(() => HudBackground.debugFlat = true);
  tearDown(() => HudBackground.debugFlat = false);

  for (final (look, size) in [
    (AppLook.quiet, const Size(1280, 1600)),
    (AppLook.quiet, const Size(390, 1600)),
    (AppLook.hud, const Size(390, 1600)),
  ]) {
    testWidgets('sending an edit replaces the message and all below it, ${look.name} ${size.width.toInt()} px', (
      t,
    ) async {
      final server = _Server();
      await _open(t, server, look, size);
      await _edit(t, 1, 'better question');

      expect(server.edits, ['u2']);
      expect(server.sessions, ['s1'], reason: 'the same chat goes on');
      expect(find.text('first question'), findsOneWidget);
      expect(find.text('better question'), findsOneWidget);
      for (final gone in ['second question', 'second answer', 'third question', 'third answer']) {
        expect(find.textContaining(gone), findsNothing, reason: gone);
      }
      expect(find.byKey(const Key('editing-bar')), findsNothing);

      await _edit(t, 1, 'best question'); // the message just sent, without loading the chat again
      expect(server.edits.last, isNot('u2'));
      expect(
        [
          for (final m in server.saved)
            if (m.role == 'user') m.content,
        ],
        ['first question', 'best question'],
      );
      expect(t.takeException(), isNull);
    });
  }

  testWidgets('an ordinary message replaces nothing', (t) async {
    final server = _Server();
    await _open(t, server, AppLook.quiet, const Size(1280, 1600));
    await t.enterText(find.byType(TextField).last, 'one more');
    await t.tap(find.byTooltip('Send'));
    await _settle(t);
    expect(server.edits, [null]);
    expect(find.text('third question'), findsOneWidget);
  });

  testWidgets('a refused edit shows what the server still holds and keeps the new text', (t) async {
    final server = _Server()..refuse = ApiException(409, 'PAI is still working in this chat.');
    await _open(t, server, AppLook.quiet, const Size(1280, 1600));
    await _edit(t, 1, 'better question');
    expect(find.text('second question'), findsOneWidget);
    expect(find.text('third question'), findsOneWidget);
    expect(find.textContaining('still working'), findsOneWidget);
    expect(t.widget<TextField>(find.byType(TextField).last).controller!.text, 'better question');
  });

  test('a message that never reached the server has nothing to replace, unless a later one did', () async {
    final server = _Server();
    expect(await server.editTarget([_m('lost', 'user', 'x')]), isNull);
    expect(await server.editTarget([_m('lost', 'user', 'x'), _m('a2', 'assistant', 'y'), _m('u3', 'user', 'z')]), 'u3');
  });
}
