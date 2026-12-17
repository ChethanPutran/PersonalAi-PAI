import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/services/voice/wake_word.dart';
import 'package:pai_mobile/services/voice/wake/wake_background.dart';
import 'package:pai_mobile/services/voice/wake/wake_word_controller.dart';
import 'package:shared_preferences/shared_preferences.dart';

class _Detector implements WakeWordDetector {
  bool supportedValue = true;
  final started = <String>[];
  int stops = 0;
  void Function()? fire;
  @override
  bool get supported => supportedValue;
  @override
  Future<void> start(WakeWordInfo word, void Function() onDetected) async {
    started.add(word.id);
    fire = onDetected;
  }

  @override
  Future<void> stop() async => stops++;
}

class _Background implements WakeBackground {
  bool refuse = false;
  int starts = 0;
  int stops = 0;
  void Function()? off;
  @override
  bool get available => true;
  @override
  Future<bool> start(String text) async {
    starts++;
    return !refuse;
  }

  @override
  Future<void> update(String text) async {}
  @override
  Future<void> stop() async => stops++;
  @override
  set onTurnedOff(void Function()? callback) => off = callback;
}

const _jarvis = WakeWordInfo(id: 'hey_jarvis', label: 'Hey Jarvis', phrase: 'hey jarvis');

void main() {
  late _Detector d;
  late List<String> calls;
  late _Background bg;
  late WakeWordController c;

  setUp(() {
    SharedPreferences.setMockInitialValues({});
    d = _Detector();
    calls = [];
    bg = _Background();
    c = WakeWordController(
      detector: d,
      background: bg,
      resolveWord: (id) async => id == 'hey_jarvis' ? _jarvis : null,
      onWake: (inBackground) async => calls.add(inBackground ? 'background' : 'screen'),
    );
  });
  tearDown(() => c.dispose());

  test('listens only when switched on with a word picked', () async {
    await c.refresh();
    expect(d.started, isEmpty);
    await WakeWordChoiceStore.save(const WakeWordChoice(enabled: true, wordId: 'hey_jarvis'));
    await Future<void>.delayed(Duration.zero);
    await c.refresh();
    expect(d.started, contains('hey_jarvis'));
    await WakeWordChoiceStore.save(const WakeWordChoice(enabled: false, wordId: 'hey_jarvis'));
    final before = d.stops;
    await c.refresh();
    expect(d.stops, greaterThan(before));
  });

  test('hearing the word frees the microphone, opens voice, then listens again', () async {
    await WakeWordChoiceStore.save(const WakeWordChoice(enabled: true, wordId: 'hey_jarvis'));
    await c.refresh();
    final startsBefore = d.started.length;
    d.fire!();
    await Future<void>.delayed(const Duration(milliseconds: 50));
    expect(calls, ['screen']);
    expect(d.started.length, greaterThan(startsBefore));
  });

  test('the background and an unsupported device never listen', () async {
    await WakeWordChoiceStore.save(const WakeWordChoice(enabled: true, wordId: 'hey_jarvis'));
    c.setForeground(false);
    await Future<void>.delayed(const Duration(milliseconds: 20));
    d.started.clear();
    await c.refresh();
    expect(d.started, isEmpty);
    d.supportedValue = false;
    c.setForeground(true);
    await Future<void>.delayed(const Duration(milliseconds: 20));
    expect(d.started, isEmpty);
  });

  test('in the background the microphone service keeps it listening and the turn opens no screen', () async {
    await WakeWordChoiceStore.save(const WakeWordChoice(enabled: true, wordId: 'hey_jarvis'));
    await c.refresh();
    expect(bg.starts, 1); // started while the app was in front
    c.setForeground(false);
    await Future<void>.delayed(const Duration(milliseconds: 20));
    d.started.clear();
    await c.refresh();
    expect(d.started, ['hey_jarvis']); // still listening in the background
    d.fire!();
    await Future<void>.delayed(const Duration(milliseconds: 50));
    expect(calls, ['background']);
  });

  test('if Android refuses the service, the background does not listen', () async {
    bg.refuse = true;
    await WakeWordChoiceStore.save(const WakeWordChoice(enabled: true, wordId: 'hey_jarvis'));
    await c.refresh();
    c.setForeground(false);
    await Future<void>.delayed(const Duration(milliseconds: 20));
    d.started.clear();
    await c.refresh();
    expect(d.started, isEmpty);
  });

  test('switching it off, or Turn off on the notification, stops the service and the setting', () async {
    await WakeWordChoiceStore.save(const WakeWordChoice(enabled: true, wordId: 'hey_jarvis'));
    await c.refresh();
    bg.off!(); // the notification's button
    await Future<void>.delayed(const Duration(milliseconds: 50));
    expect((await WakeWordChoiceStore.load()).enabled, isFalse);
    expect(d.stops, greaterThan(0)); // the detector was stopped too
  });

  test('a voice call that outlives its screen keeps the detector off until it ends', () async {
    await WakeWordChoiceStore.save(const WakeWordChoice(enabled: true, wordId: 'hey_jarvis'));
    await c.refresh();
    c.setCallActive(true);
    await Future<void>.delayed(const Duration(milliseconds: 20));
    d.started.clear();
    await c.refresh();
    expect(d.started, isEmpty); // the call has the microphone
    d.fire?.call(); // a late detection during the call opens nothing
    await Future<void>.delayed(const Duration(milliseconds: 20));
    expect(calls, isEmpty);
    c.setCallActive(false);
    await Future<void>.delayed(const Duration(milliseconds: 20));
    expect(d.started, ['hey_jarvis']);
  });
}
