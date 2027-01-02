import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/chat/chat_status_service.dart';
import 'package:pai_mobile/chat/chat_stream.dart';
import 'package:pai_mobile/chat/request_progress.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/models/chat.dart';
import 'package:pai_mobile/skills/skill_checklist.dart';
import 'package:pai_mobile/ui/chat/chat_screen.dart';
import 'package:pai_mobile/ui/skills/skill_checklist_card.dart';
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
    String? messageId,
    String? editMessageId,
    String? suggestionId,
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
    testWidgets('a skill that waits is answered with a button, ${look.name}', (t) async {
      final chat = _Chat();
      await pumpHud(
        t,
        ChatScreen(service: chat, deviceId: 'dev', statusServiceFactory: _Status.new),
        size: const Size(420, 900),
        look: look,
      );
      await _pumpFor(t);
      Future<void> pauses({required bool canChange}) async {
        chat.turn
          ..add(
            ChatStreamSkillRun(
              SkillChecklist(
                name: 'Report',
                steps: [SkillChecklistStep(number: 1, title: 'Write it', state: SkillStepState.done)],
              ),
            ),
          )
          ..add(ChatStreamSkillWaiting(SkillCheckpoint(question: 'Is it right?', canChange: canChange)))
          ..add(
            ChatStreamDone(ChatResponse(message: 'The text.', status: 'completed', sessionId: 's1', tasks: const [])),
          );
        unawaited(chat.turn.close());
        await _pumpFor(t);
      }

      await t.enterText(find.byType(TextField).last, '/run report');
      await t.tap(find.byTooltip('Send'));
      await _pumpFor(t);
      expect(find.byType(SkillCheckpointBar), findsNothing);
      await pauses(canChange: true);
      await t.tap(find.byKey(const Key('skill-change')));
      await _pumpFor(t);
      final field = t.widget<TextField>(find.byType(TextField).last);
      expect(field.controller!.text, 'change it: ');
      expect(field.focusNode!.hasFocus, isTrue);
      expect(chat.sent, ['/run report'], reason: 'the user still has to say what');
      await t.enterText(find.byType(TextField).last, '');
      await _pumpFor(t);

      await t.tap(find.byKey(const Key('skill-continue')));
      await _pumpFor(t);
      expect(chat.sent.last, '/skill continue');
      expect(find.byType(SkillCheckpointBar), findsNothing, reason: 'it was answered');
      await pauses(canChange: false);
      expect(find.byKey(const Key('skill-change')), findsNothing);
      await t.tap(find.byKey(const Key('skill-stop')));
      await _pumpFor(t);
      expect(chat.sent.last, '/skill stop');
      expect(t.takeException(), isNull);
    });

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
