import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/services/voice/voice_captions.dart';

void main() {
  test('a partial is replaced in place and settled by the final', () {
    final c = VoiceCaptions()
      ..userPartial('t1', 'turn on')
      ..userPartial('t1', 'turn on the')
      ..userFinal('t1', 'Turn on the lights');
    expect(c.lines.single.text, 'Turn on the lights');
    expect(c.lines.single.live, isFalse);
    c.userPartial('t1', 'late partial'); // after the final: ignored
    expect(c.lines.single.text, 'Turn on the lights');
  });

  test('assistant deltas accumulate; done settles; late deltas after done are dropped', () {
    final c = VoiceCaptions()
      ..assistantDelta('r1', 'It is ')
      ..assistantDelta('r1', 'sunny');
    expect(c.lines.single.text, 'It is sunny');
    expect(c.lines.single.live, isTrue);
    c
      ..assistantDone('r1', 'It is sunny.')
      ..assistantDelta('r1', ' extra');
    expect(c.lines.single.text, 'It is sunny.');
    expect(c.lines.single.live, isFalse);
  });

  test('an empty final drops the live line; the list keeps only the newest lines', () {
    final c = VoiceCaptions(maxLines: 3)
      ..userPartial('t1', 'hmm')
      ..userFinal('t1', '');
    expect(c.isEmpty, isTrue);
    for (var i = 0; i < 5; i++) {
      c.userFinal('t$i', 'line $i');
    }
    expect(c.lines.map((l) => l.text), ['line 2', 'line 3', 'line 4']);
    expect(c.latest!.text, 'line 4');
  });

  test('interrupted without a response id cuts the live reply', () {
    final c = VoiceCaptions()
      ..assistantDelta('r1', 'A long answer that')
      ..assistantInterrupted(null, '');
    expect(c.lines.single.interrupted, isTrue);
    expect(c.lines.single.live, isFalse);
  });
}
