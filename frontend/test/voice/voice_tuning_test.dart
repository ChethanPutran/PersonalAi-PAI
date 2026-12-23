import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/services/voice/voice_controller.dart';
import 'package:pai_mobile/services/voice/voice_events.dart';
import 'package:pai_mobile/services/voice/voice_socket.dart';
import 'package:pai_mobile/services/voice/voice_tuning.dart';
import 'package:pai_mobile/ui/voice/voice_screen.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'fakes.dart';

void main() {
  test('session.start and session.update carry the choices, omitted when unset', () {
    expect(jsonDecode(const SessionStartMsg().encode()).containsKey('vad_pause'), isFalse);
    final start = jsonDecode(const SessionStartMsg(vadSensitivity: 'high', vadPause: 'relaxed').encode());
    expect(start['vad_sensitivity'], 'high');
    expect(start['vad_pause'], 'relaxed');
    expect(jsonDecode(const SessionUpdateMsg(vadPause: 'quick').encode()), {
      'type': 'session.update',
      'vad_pause': 'quick',
    });
    expect(jsonDecode(const SessionStartMsg().encode()).containsKey('spoken_status'), isFalse);
    expect(jsonDecode(const SessionStartMsg(spokenStatus: true).encode())['spoken_status'], isTrue);
    expect(jsonDecode(const SessionUpdateMsg(spokenStatus: false).encode())['spoken_status'], isFalse);
    // a reconnect keeps the session id AND the choices
    final c = const SessionStartMsg(vadPause: 'quick').copyWith(sessionId: 's1');
    expect(c.vadPause, 'quick');
  });

  test('choices are remembered and a bad stored value falls back to normal', () async {
    SharedPreferences.setMockInitialValues({'voice.vad_pause': 'nonsense'});
    expect((await VoiceTuningStore.load()).pause, VoicePause.normal);
    await VoiceTuningStore.save(const VoiceTuning(sensitivity: VoiceSensitivity.high, pause: VoicePause.quick));
    final t = await VoiceTuningStore.load();
    expect(t.sensitivity, VoiceSensitivity.high);
    expect(t.pause, VoicePause.quick);
  });

  testWidgets('changing a choice in the sheet updates the live call and is saved', (tester) async {
    SharedPreferences.setMockInitialValues({});
    final transport = FakeTransport();
    final c = VoiceController(
      socket: VoiceSocket(factory: () async => transport),
      mic: FakeMic(),
      player: FakePlayer(),
      pingEvery: const Duration(hours: 1),
    );
    await tester.pumpWidget(
      MaterialApp(
        home: VoiceScreen(controller: c, deviceId: 'dev'),
      ),
    );
    await tester.pump(const Duration(milliseconds: 50));
    await tester.pump(const Duration(milliseconds: 50));

    await tester.tap(find.byTooltip('Microphone settings'));
    // The HUD backdrop animates forever, so no pumpAndSettle: a few fixed pumps let the sheet finish sliding in.
    for (var i = 0; i < 4; i++) {
      await tester.pump(const Duration(milliseconds: 200));
    }
    await tester.tap(find.text('Quick'));
    await tester.pump(const Duration(milliseconds: 100));

    expect(c.tuning.pause, VoicePause.quick);
    expect(transport.sentText.any((m) => m['type'] == 'session.update' && m['vad_pause'] == 'quick'), isTrue);
    expect((await VoiceTuningStore.load()).pause, VoicePause.quick);
  });
}
