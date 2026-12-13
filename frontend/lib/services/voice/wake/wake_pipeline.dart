import 'dart:typed_data';

/// The three openWakeWord models, behind an interface so the pipeline logic is testable without a runtime.
/// Contract (checked against the real models with `scripts/wake_word_reference.py`):
///  * melspectrogram.onnx: input `input` [1, samples] float (int16 scale) -> `output` [time, 1, frames, 32]
///  * embedding_model.onnx: input `input_1` [1, 76, 32, 1] -> `conv2d_19` [1, 1, 1, 96]
///  * `<word>.onnx`: input [1, 16, 96] -> [1, 1] score in 0..1
abstract class WakeInference {
  /// Raw mel output for [audio] (n samples, int16 scale): one 32-value row per frame.
  Future<List<Float32List>> melspectrogram(Float32List audio);

  /// 96 values for [mel] = 76 frames x 32 (row-major).
  Future<Float32List> embedding(Float32List mel);

  /// Score 0..1 for [embeddings] = 16 x 96 (row-major).
  Future<double> score(Float32List embeddings);

  Future<void> close();
}

/// Streaming openWakeWord: 80 ms chunks of 16 kHz PCM16 in, one score per chunk out. Same framing as the reference.
class WakePipeline {
  static const sampleRate = 16000;
  static const chunkSamples = 1280; // 80 ms
  static const contextSamples = 480; // the previous 30 ms the mel window also sees
  static const melFrames = 76;
  static const melBins = 32;
  static const embeddingFrames = 16;
  static const embeddingSize = 96;

  /// Chunks before the score means anything: the mel buffer needs [melFrames] frames (about 8 per chunk) and only then
  /// does each chunk add one real embedding to a buffer of [embeddingFrames] that starts as zeros. Until both are
  /// full the model scores zero padding, which can read as a detection.
  static const fillChunks = (melFrames + 7) ~/ 8 + embeddingFrames + 1;

  final WakeInference _inf;
  WakePipeline(this._inf);

  final _pending = BytesBuilder(copy: false);
  var _context = Float32List(contextSamples);
  final List<Float32List> _mel = [for (var i = 0; i < melFrames; i++) Float32List(melBins)];
  final List<Float32List> _emb = [for (var i = 0; i < embeddingFrames; i++) Float32List(embeddingSize)];
  bool _busy = false;

  /// Feeds PCM16 little-endian mono at 16 kHz (any length); returns the scores of the chunks it completed.
  /// Calls must not overlap (await each); an overlapping call returns no scores rather than corrupting the buffers.
  Future<List<double>> push(Uint8List pcm) async {
    if (_busy) return const [];
    _busy = true;
    try {
      _pending.add(pcm);
      var bytes = _pending.takeBytes();
      final scores = <double>[];
      const chunkBytes = chunkSamples * 2;
      var offset = 0;
      while (bytes.length - offset >= chunkBytes) {
        final view = ByteData.sublistView(bytes, offset, offset + chunkBytes);
        final chunk = Float32List(chunkSamples);
        for (var i = 0; i < chunkSamples; i++) {
          chunk[i] = view.getInt16(i * 2, Endian.little).toDouble();
        }
        offset += chunkBytes;
        scores.add(await _step(chunk));
      }
      if (offset < bytes.length) _pending.add(Uint8List.sublistView(bytes, offset));
      return scores;
    } finally {
      _busy = false;
    }
  }

  Future<double> _step(Float32List chunk) async {
    final window = Float32List(contextSamples + chunkSamples)
      ..setRange(0, contextSamples, _context)
      ..setRange(contextSamples, contextSamples + chunkSamples, chunk);
    _context = Float32List.fromList(window.sublist(window.length - contextSamples));

    for (final row in await _inf.melspectrogram(window)) {
      final t = Float32List(melBins);
      for (var i = 0; i < melBins; i++) {
        t[i] = row[i] / 10.0 + 2.0; // the transform openWakeWord applies to the mel output
      }
      _mel.add(t);
    }
    if (_mel.length > melFrames) _mel.removeRange(0, _mel.length - melFrames);

    _emb
      ..add(await _inf.embedding(_flatten(_mel, melFrames * melBins)))
      ..removeAt(0);
    return _inf.score(_flatten(_emb, embeddingFrames * embeddingSize));
  }

  static Float32List _flatten(List<Float32List> rows, int total) {
    final out = Float32List(total);
    var o = 0;
    for (final r in rows) {
      out.setRange(o, o + r.length, r);
      o += r.length;
    }
    return out;
  }

  Future<void> close() => _inf.close();
}

/// Turns the stream of scores into detections: needs [consecutive] chunks at or above [threshold], ignores the first
/// [warmupChunks] (default: until the pipeline's buffers hold real audio, [WakePipeline.fillChunks], about 2 s), and stays
/// quiet for [cooldownChunks] after a detection.
class WakeTrigger {
  final double threshold;
  final int consecutive;
  final int warmupChunks;
  final int cooldownChunks;
  WakeTrigger({
    this.threshold = 0.5,
    this.consecutive = 2,
    this.warmupChunks = WakePipeline.fillChunks,
    this.cooldownChunks = 25,
  });

  int _seen = 0;
  int _run = 0;
  int _cooldown = 0;

  bool feed(double score) {
    _seen++;
    if (_seen <= warmupChunks) return false;
    if (_cooldown > 0) {
      _cooldown--;
      _run = 0;
      return false;
    }
    _run = score >= threshold ? _run + 1 : 0;
    if (_run >= consecutive) {
      _run = 0;
      _cooldown = cooldownChunks;
      return true;
    }
    return false;
  }

  void reset() {
    _seen = 0;
    _run = 0;
    _cooldown = 0;
  }
}
