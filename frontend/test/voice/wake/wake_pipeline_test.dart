import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/services/voice/wake/wake_pipeline.dart';

class _Fake implements WakeInference {
  final melInputs = <Float32List>[];
  final embInputs = <Float32List>[];
  final scoreInputs = <Float32List>[];
  double next = 0.1;

  @override
  Future<List<Float32List>> melspectrogram(Float32List audio) async {
    melInputs.add(Float32List.fromList(audio));
    return [for (var f = 0; f < 8; f++) Float32List.fromList(List.filled(32, 10.0))]; // /10 + 2 = 3.0
  }

  @override
  Future<Float32List> embedding(Float32List mel) async {
    embInputs.add(Float32List.fromList(mel));
    return Float32List.fromList(List.filled(96, 0.5));
  }

  @override
  Future<double> score(Float32List embeddings) async {
    scoreInputs.add(Float32List.fromList(embeddings));
    return next;
  }

  @override
  Future<void> close() async {}
}

Uint8List pcm(int samples, {int value = 0}) {
  final b = ByteData(samples * 2);
  for (var i = 0; i < samples; i++) {
    b.setInt16(i * 2, value, Endian.little);
  }
  return b.buffer.asUint8List();
}

void main() {
  test('frames 80 ms chunks however the audio arrives, with 480 samples of context', () async {
    final f = _Fake();
    final p = WakePipeline(f);
    expect(await p.push(pcm(1000, value: 7)), isEmpty); // not a full chunk yet
    final scores = await p.push(pcm(1560, value: 7)); // 2560 samples = two chunks
    expect(scores.length, 2);
    expect(f.melInputs.length, 2);
    expect(f.melInputs[0].length, 480 + 1280);
    expect(f.melInputs[0].sublist(0, 480).every((v) => v == 0), isTrue); // no context before the first chunk
    expect(f.melInputs[0].sublist(480).every((v) => v == 7), isTrue); // int16 scale, not normalised
    expect(f.melInputs[1].sublist(0, 480).every((v) => v == 7), isTrue); // context = end of the previous chunk
  });

  test('model windows have the shapes the models expect and the mel transform is applied', () async {
    final f = _Fake();
    final p = WakePipeline(f);
    await p.push(pcm(1280 * 3));
    expect(f.embInputs.last.length, 76 * 32);
    expect(f.scoreInputs.last.length, 16 * 96);
    expect(f.embInputs.last.last, 3.0); // 10 / 10 + 2
    expect(f.embInputs.first.first, 0.0); // the buffer starts as zeros, like the reference
    expect(f.scoreInputs.last.last, 0.5);
  });

  test('an overlapping push is dropped instead of corrupting the buffers', () async {
    final p = WakePipeline(_Fake());
    final a = p.push(pcm(1280));
    final b = await p.push(pcm(1280));
    expect(b, isEmpty);
    expect((await a).length, 1);
  });

  test('trigger needs consecutive high scores, skips warm-up, then cools down', () {
    final t = WakeTrigger(threshold: 0.5, consecutive: 2, warmupChunks: 2, cooldownChunks: 3);
    expect(t.feed(0.9), isFalse); // warm-up
    expect(t.feed(0.9), isFalse); // warm-up
    expect(t.feed(0.9), isFalse); // first high
    expect(t.feed(0.2), isFalse); // streak broken
    expect(t.feed(0.9), isFalse);
    expect(t.feed(0.9), isTrue); // second in a row
    expect([t.feed(0.99), t.feed(0.99), t.feed(0.99)], everyElement(isFalse)); // cooldown
    expect(t.feed(0.9), isFalse);
    expect(t.feed(0.9), isTrue);
  });

  test('by default nothing can trigger while the buffers are still filling, however high the scores', () {
    final t = WakeTrigger();
    for (var i = 0; i < WakePipeline.fillChunks; i++) {
      expect(t.feed(0.99), isFalse, reason: 'chunk $i is still warm-up');
    }
    expect(t.feed(0.99), isFalse); // the first real high score
    expect(t.feed(0.99), isTrue); // the second in a row
  });

  test('the warm-up covers the mel buffer plus the embedding buffer (about two seconds)', () {
    expect(WakePipeline.fillChunks, greaterThanOrEqualTo(WakePipeline.embeddingFrames + 9));
    expect(WakePipeline.fillChunks * WakePipeline.chunkSamples / WakePipeline.sampleRate, lessThan(3.0));
  });
}
