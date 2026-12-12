import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/services/voice/wake_word.dart';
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

const _jarvis = WakeWordInfo(id: 'hey_jarvis', label: 'Hey Jarvis', phrase: 'hey jarvis');

void main() {
  late _Detector d;
  late List<String> calls;
  late WakeWordController c;

  setUp(() {
    SharedPreferences.setMockInitialValues({});
    d = _Detector();
    calls = [];
    c = WakeWordController(
      detector: d,
      resolveWord: (id) async => id == 'hey_jarvis' ? _jarvis : null,
      onWake: () async => calls.add('voice'),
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
    expect(calls, ['voice']);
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
}
