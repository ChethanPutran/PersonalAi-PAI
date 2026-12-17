import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/services/voice/voice_controller.dart';
import 'package:pai_mobile/services/voice/voice_events.dart';
import 'package:pai_mobile/services/voice/voice_socket.dart';
import 'package:pai_mobile/ui/voice/voice_screen.dart';

import '../voice/fakes.dart';
import 'golden_harness.dart';

/// The quiet voice screen against the PhoneVoice board: the state over a calm orb, the live captions of both sides
/// (ISS-0387), the safety line, Mute / End (and Stop while PAI thinks or speaks). Same controller as the HUD screen.
const _ready = SessionReady(
  voiceSessionId: 'v',
  chatSessionId: 'c',
  inputSampleRate: 16000,
  outputSampleRate: 24000,
  maxUtteranceSeconds: 30,
  idleTimeoutSeconds: 120,
  maxSessionSeconds: 3600,
  stt: 'vosk',
  tts: 'piper',
  partialTranscripts: true,
  bargeIn: true,
);

void main() {
  setUpAll(loadPaiFonts);

  Future<VoiceController> open(WidgetTester t, Size size, ThemeMode mode) async {
    final c = VoiceController(
      socket: VoiceSocket(factory: () async => FakeTransport()),
      mic: FakeMic(),
      player: FakePlayer(),
      pingEvery: const Duration(hours: 1),
    );
    await pumpHud(
      t,
      VoiceScreen(controller: c, deviceId: 'dev'),
      size: size,
      mode: mode,
      look: AppLook.quiet,
    );
    c.handleEvent(_ready);
    c.connection = VoiceConnection.connected;
    return c;
  }

  Future<void> settle(WidgetTester t) async {
    for (var i = 0; i < 6; i++) {
      await t.pump(const Duration(milliseconds: 60));
    }
  }

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    testWidgets('voice, phone, ${mode.name}', (t) async {
      final c = await open(t, const Size(390, 844), mode);
      c.handleEvent(const TranscriptFinal('t', 'Remind me to call the bank at five tomorrow'));
      c.handleEvent(const AssistantTextDelta('t', 'r', 'Done. I will remind you at 5 pm tomorrow to call the bank.'));
      c.handleEvent(const AssistantTextDone('t', 'r', 'Done. I will remind you at 5 pm tomorrow to call the bank.'));
      c.handleEvent(const StateChanged(VoiceState.listening));
      c.handleEvent(const TranscriptPartial('t2', 'And add milk to'));
      await settle(t);
      expect(t.takeException(), isNull);
      await expectGolden(t, 'quiet_voice_phone_${mode.name}');
      await t.runAsync(() => c.stop().timeout(const Duration(seconds: 2)));
    });

    testWidgets('voice, desktop, ${mode.name}', (t) async {
      final c = await open(t, const Size(1280, 800), mode);
      c.handleEvent(const TranscriptFinal('t', 'What is using the most disk on my desktop?'));
      c.handleEvent(const AssistantTextDelta('t', 'r', 'Your Downloads folder, at 48 GB. Most of it is'));
      c.handleEvent(const StateChanged(VoiceState.speaking));
      await settle(t);
      expect(t.takeException(), isNull);
      await expectGolden(t, 'quiet_voice_desktop_${mode.name}');
    });
  }

  testWidgets('shows the state and the captions; Stop only while PAI works', (t) async {
    final c = await open(t, const Size(390, 844), ThemeMode.dark);
    c.handleEvent(const StateChanged(VoiceState.listening));
    await settle(t);
    expect(t.widget<Text>(find.byKey(const Key('voice-state'))).data, 'Listening…');
    expect(find.byKey(const Key('voice-stop')), findsNothing);
    c.handleEvent(const TranscriptFinal('t', 'What is the weather in Berlin?'));
    c.handleEvent(const StateChanged(VoiceState.thinking));
    await settle(t);
    expect(find.text('What is the weather in Berlin?'), findsOneWidget);
    expect(find.byKey(const Key('voice-caption-label-user')), findsOneWidget);
    expect(find.byKey(const Key('voice-stop')), findsOneWidget);
    await t.runAsync(() => c.stop().timeout(const Duration(seconds: 2)));
  });

  testWidgets('Mute toggles the microphone', (t) async {
    final c = await open(t, const Size(390, 844), ThemeMode.light);
    await settle(t);
    await t.tap(find.byKey(const Key('voice-mute')));
    await settle(t);
    expect(c.muted, isTrue);
    expect(find.text('Unmute'), findsOneWidget);
    await t.runAsync(() => c.stop().timeout(const Duration(seconds: 2)));
  });
}
