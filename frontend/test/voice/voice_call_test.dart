import 'package:flutter/widgets.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/services/voice/voice_call.dart';
import 'package:pai_mobile/services/voice/voice_controller.dart';
import 'package:pai_mobile/services/voice/voice_events.dart';
import 'package:pai_mobile/services/voice/voice_socket.dart';

import 'fakes.dart';

/// Records what the call asked of the platform (Android's service, notification and bubble).
class FakeCallBackground implements VoiceCallBackground {
  final calls = <String>[];
  final updates = <String>[];
  bool overlay = false;
  bool overlaySupported = false;
  VoidCallback? end;
  VoidCallback? open;
  @override
  set onEnd(VoidCallback? callback) => end = callback;
  @override
  set onOpen(VoidCallback? callback) => open = callback;
  @override
  Future<void> start(String text) async => calls.add('start');
  @override
  Future<void> update(String text, {required String phase}) async => updates.add('$phase|$text');
  @override
  Future<void> stop() async => calls.add('stop');
  @override
  Future<void> showBubble() async => calls.add('showBubble');
  @override
  Future<void> hideBubble() async => calls.add('hideBubble');
  void Function(String taskId, bool allow)? answer;
  final approvals = <OutsideApproval>[];
  final errors = <String?>[];
  @override
  set onApproval(void Function(String taskId, bool allow)? callback) => answer = callback;
  @override
  Future<bool> showApproval(OutsideApproval approval, {String? error}) async {
    calls.add('showApproval');
    approvals.add(approval);
    errors.add(error);
    return overlay;
  }

  @override
  Future<void> hideApproval() async => calls.add('hideApproval');
  @override
  bool get supportsOverlay => overlaySupported;
  @override
  Future<bool> canDrawOverlays() async => overlay;
  @override
  Future<void> requestOverlay() async => calls.add('requestOverlay');
}

const ready = SessionReady(
  voiceSessionId: 'v',
  chatSessionId: 'c',
  inputSampleRate: 16000,
  outputSampleRate: 24000,
  maxUtteranceSeconds: 30,
  idleTimeoutSeconds: 120,
  maxSessionSeconds: 3600,
  stt: 'fake',
  tts: 'fake',
  partialTranscripts: true,
  bargeIn: true,
);

(VoiceController, FakeMic, FakeTransport) rig() {
  final mic = FakeMic();
  final t = FakeTransport();
  final c = VoiceController(
    socket: VoiceSocket(factory: () async => t),
    mic: mic,
    player: FakePlayer(),
    pingEvery: const Duration(hours: 1),
  );
  return (c, mic, t);
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  test('a call begins once, survives its screen and ends only on End (microphone and socket released)', () async {
    final bg = FakeCallBackground();
    final call = VoiceCall(background: bg, observeLifecycle: false);
    final (c, mic, t) = rig();
    call.screenShown();
    expect(await call.begin(() => c), same(c));
    c.handleEvent(ready);
    await Future<void>.delayed(Duration.zero); // the microphone opens once the session is ready
    expect(call.active, isTrue);
    expect(bg.calls, ['start']); // the microphone service starts while the app is in front
    final (other, _, _) = rig();
    expect(await call.begin(() => other), same(c)); // a second Talk returns to the running call

    call.screenHidden(); // the screen went away: the call goes on
    expect(call.active, isTrue);
    expect(call.screenVisible, isFalse);
    expect(mic.running, isTrue);

    await call.end();
    expect(call.active, isFalse);
    expect(bg.calls, ['start', 'stop']);
    expect(mic.running, isFalse);
    expect(t.closed, isTrue);
  });

  test('End on the notification or the bubble over other apps ends the call', () async {
    final bg = FakeCallBackground();
    final call = VoiceCall(background: bg, observeLifecycle: false);
    final (c, _, _) = rig();
    await call.begin(() => c);
    bg.end!();
    await Future<void>.delayed(Duration.zero);
    expect(call.active, isFalse);
    var opened = 0;
    call.onOpenScreen = () => opened++;
    bg.open!();
    expect(opened, 1);
  });

  test('going to the background shows the bubble over other apps; coming back hides it', () async {
    final bg = FakeCallBackground();
    final call = VoiceCall(background: bg, observeLifecycle: false);
    final (c, _, _) = rig();
    await call.begin(() => c);
    call.didChangeAppLifecycleState(AppLifecycleState.inactive);
    call.didChangeAppLifecycleState(AppLifecycleState.hidden);
    call.didChangeAppLifecycleState(AppLifecycleState.paused);
    call.didChangeAppLifecycleState(AppLifecycleState.resumed);
    expect(bg.calls, ['start', 'showBubble', 'hideBubble']);
    await call.end();
  });

  test('the notification follows the state and the newest caption', () async {
    final bg = FakeCallBackground();
    final call = VoiceCall(background: bg, observeLifecycle: false);
    final (c, _, _) = rig();
    await call.begin(() => c);
    c.handleEvent(ready);
    c.handleEvent(const TranscriptFinal('t1', 'What time is it?'));
    c.handleEvent(const StateChanged(VoiceState.thinking));
    expect(bg.updates.last, 'thinking|PAI is thinking · You: What time is it?');
    c.handleEvent(const AssistantTextDelta('t1', 'r1', 'It is noon.'));
    c.handleEvent(const StateChanged(VoiceState.speaking));
    expect(bg.updates.last, 'speaking|PAI is speaking · PAI: It is noon.');
    await call.end();
  });

  test('a session the server ended while the screen was away ends the call (no dead bubble)', () async {
    final bg = FakeCallBackground();
    final call = VoiceCall(background: bg, observeLifecycle: false);
    final (c, _, _) = rig();
    await call.begin(() => c);
    c.handleEvent(const SessionEnded('idle_timeout'));
    await Future<void>.delayed(const Duration(milliseconds: 20));
    expect(call.active, isFalse);
    expect(bg.calls, contains('stop'));
  });
}
