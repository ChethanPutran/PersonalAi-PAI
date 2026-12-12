import 'dart:io';
import 'dart:typed_data';

import 'package:onnxruntime/onnxruntime.dart';

import 'wake_models.dart';
import 'wake_pipeline.dart';

/// The three models on ONNX Runtime (`onnxruntime` package: Android, iOS, Linux, macOS, Windows).
///
/// NOT RUN YET: written without a Flutter SDK. The model input/output names and shapes are verified against the real files;
/// the `onnxruntime` package calls below follow its documented API and must be compiled and tried on a device.
class OnnxWakeInference implements WakeInference {
  final OrtSession _mel;
  final OrtSession _emb;
  final OrtSession _word;
  final String _wordInput;
  final OrtRunOptions _run = OrtRunOptions();

  OnnxWakeInference._(this._mel, this._emb, this._word, this._wordInput);

  static Future<OnnxWakeInference> load(WakeModelPaths paths) async {
    OrtEnv.instance.init();
    OrtSession open(String p) => OrtSession.fromFile(File(p), OrtSessionOptions()..setIntraOpNumThreads(1));
    final word = open(paths.word);
    // Pretrained models call their input `x.1`; a custom model may not: ask the model.
    final input = word.inputNames.isNotEmpty ? word.inputNames.first : 'x.1';
    return OnnxWakeInference._(open(paths.melspectrogram), open(paths.embedding), word, input);
  }

  List<OrtValue?> _go(OrtSession s, String name, Float32List data, List<int> shape) {
    final input = OrtValueTensor.createTensorWithDataList(data, shape);
    try {
      return s.run(_run, {name: input});
    } finally {
      input.release();
    }
  }

  @override
  Future<List<Float32List>> melspectrogram(Float32List audio) async {
    final out = _go(_mel, 'input', audio, [1, audio.length]);
    try {
      final rows = <Float32List>[];
      _collect(out.first?.value, rows); // [time][1][frames][32] -> rows of 32
      return rows;
    } finally {
      for (final o in out) {
        o?.release();
      }
    }
  }

  @override
  Future<Float32List> embedding(Float32List mel) async {
    final out = _go(_emb, 'input_1', mel, [1, WakePipeline.melFrames, WakePipeline.melBins, 1]);
    try {
      final rows = <Float32List>[];
      _collect(out.first?.value, rows);
      return rows.first;
    } finally {
      for (final o in out) {
        o?.release();
      }
    }
  }

  @override
  Future<double> score(Float32List embeddings) async {
    final out = _go(_word, _wordInput, embeddings, [1, WakePipeline.embeddingFrames, WakePipeline.embeddingSize]);
    try {
      final rows = <Float32List>[];
      _collect(out.first?.value, rows);
      return rows.first.first;
    } finally {
      for (final o in out) {
        o?.release();
      }
    }
  }

  /// Flattens ONNX Runtime's nested lists into rows of the innermost list.
  static void _collect(Object? v, List<Float32List> rows) {
    if (v is List && v.isNotEmpty && v.first is num) {
      rows.add(Float32List.fromList([for (final n in v) (n as num).toDouble()]));
    } else if (v is List) {
      for (final e in v) {
        _collect(e, rows);
      }
    }
  }

  @override
  Future<void> close() async {
    _run.release();
    _mel.release();
    _emb.release();
    _word.release();
  }
}
