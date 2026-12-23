import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/chat/chat_status_service.dart';
import 'package:pai_mobile/chat/chat_stream.dart';
import 'package:pai_mobile/chat/request_progress.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/models/chat.dart';
import 'package:pai_mobile/ui/chat/chat_screen.dart';
import 'package:pai_mobile/ui/widgets/hud/hud.dart';

import '../ui/fakes.dart';
import '../ui/golden_harness.dart';

/// Every request has its own stream, as on the server.
class _Chat extends FakeChatService {
  final sent = <String>[];
  late StreamController<ChatStreamEvent> turn;

  @override
  Stream<ChatStreamEvent> sendMessageStream({
    required String deviceId,
    required String message,
    String mode = 'text',
    String? idempotencyKey,
    List<String> attachments = const [],
    dynamic client,
  }) {
    sent.add(message);
    turn = StreamController();
    return turn.stream;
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

RequestProgress _after(List<(String, String)> steps, {bool failed = false}) {
  final p = RequestProgress();
  for (final (i, (capability, state)) in steps.indexed) {
    p.step(ChatStreamStep(taskId: '$i', capability: capability, state: state));
  }
  return p..finish(failed: failed);
}

void main() {
  setUpAll(loadPaiFonts);
  setUp(() => HudBackground.debugFlat = true);
  tearDown(() => HudBackground.debugFlat = false);

  test('only finished work that can be repeated can become a skill', () {
    expect(_after([('files.list', 'completed'), ('chat.reply', 'completed')]).canBecomeSkill, isTrue);
    expect(_after([('chat.reply', 'completed')]).canBecomeSkill, isFalse);
    expect(_after([('files.list', 'completed'), ('notes.create', 'failed')]).canBecomeSkill, isFalse);
    expect(_after([('schedule.create', 'completed')]).canBecomeSkill, isFalse);
    expect(_after([('files.list', 'completed')], failed: true).canBecomeSkill, isFalse);
  });

  for (final look in [AppLook.quiet, AppLook.hud]) {
    for (final on in [true, false]) {
      testWidgets('Save as skill, ${look.name}, skills ${on ? 'on' : 'off'}', (t) async {
        final chat = _Chat();
        await pumpHud(
          t,
          ChatScreen(
            service: chat,
            deviceId: 'dev',
            statusServiceFactory: _Status.new,
            skillsAvailable: () async => on,
          ),
          size: const Size(420, 900),
          look: look,
        );
        await _pumpFor(t);
        await t.enterText(find.byType(TextField).last, 'Check my disk');
        await t.tap(find.byTooltip('Send'));
        await _pumpFor(t);
        chat.turn.add(const ChatStreamStep(taskId: 'a', capability: 'system.disk', state: 'completed'));
        await _pumpFor(t);
        final button = find.byKey(const Key('chat-save-skill'));
        expect(button, findsNothing, reason: 'the request still runs');
        chat.turn.add(
          ChatStreamDone(ChatResponse(message: 'Half full.', status: 'completed', sessionId: 's1', tasks: const [])),
        );
        unawaited(chat.turn.close());
        await _pumpFor(t);
        expect(button, on ? findsOneWidget : findsNothing);
        if (on) {
          await t.tap(button);
          await _pumpFor(t);
          expect(chat.sent, ['Check my disk', '/skill from-last']);
          expect(button, findsNothing);
        }
        expect(t.takeException(), isNull);
      });
    }
  }
}
