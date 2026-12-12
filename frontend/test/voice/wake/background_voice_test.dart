import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/services/voice/voice_controller.dart';
import 'package:pai_mobile/services/voice/voice_events.dart';
import 'package:pai_mobile/services/voice/voice_socket.dart';
import 'package:pai_mobile/services/voice/wake/background_voice.dart';

import '../fakes.dart';

class _Hud implements VoiceHud {
  final shown = <String>[];
  bool hidden = false;
  @override
  Future<void> show(String phase, String heard) async => shown.add('$phase|$heard');
  @override
  Future<void> hide() async => hidden = true;
}

VoiceController _controller(FakeTransport t) => VoiceController(
      socket: VoiceSocket(factory: () async => t),
      mic: FakeMic(),
      player: FakePlayer(),
      pingEvery: const Duration(hours: 1),
    );

void main() {
  test('phases map onto what the panel shows', () {
    expect(BackgroundVoiceSession.phaseOf(VoiceState.idle), 'listening');
    expect(BackgroundVoiceSession.phaseOf(VoiceState.listening), 'listening');
    expect(BackgroundVoiceSession.phaseOf(VoiceState.thinking), 'thinking');
    expect(BackgroundVoiceSession.phaseOf(VoiceState.speaking), 'speaking');
  });

  test('ends by itself when nobody says anything, and clears the panel', () async {
    final hud = _Hud();
    final s = BackgroundVoiceSession(
      controller: _controller(FakeTransport()),
      hud: hud,
      firstSpeechTimeout: const Duration(milliseconds: 60),
      tick: const Duration(milliseconds: 10),
    );
    await s.run().timeout(const Duration(seconds: 5));
    expect(hud.shown.first, 'listening|');
    expect(hud.hidden, isTrue);
  });

  test('the End button ends it at once, and ending twice is harmless', () async {
    final hud = _Hud();
    final s = BackgroundVoiceSession(controller: _controller(FakeTransport()), hud: hud);
    final done = s.run();
    await Future<void>.delayed(const Duration(milliseconds: 50));
    await s.end();
    await s.end();
    await done.timeout(const Duration(seconds: 5));
    expect(hud.hidden, isTrue);
  });
}
