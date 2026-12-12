import 'dart:async';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter/foundation.dart';

import '../audio_io.dart';
import '../wake_word.dart';
import 'onnx_wake_inference.dart';
import 'wake_models.dart';
import 'wake_pipeline.dart';

/// Listens for the chosen wake word on this device's microphone with openWakeWord. Audio is scored here and dropped: nothing
/// is recorded, stored or sent anywhere. The microphone is only open between [start] and [stop].
class OpenWakeWordDetector implements WakeWordDetector {
  final WakeModelStore _models;
  final AudioInput Function() _newMic;
  final Future<WakeInference> Function(WakeModelPaths) _loadInference;
  final double threshold;

  OpenWakeWordDetector(
    this._models, {
    AudioInput Function()? mic,
    Future<WakeInference> Function(WakeModelPaths)? loadInference,
    this.threshold = 0.5,
  })  : _newMic = mic ?? (() => MicCapture()),
        _loadInference = loadInference ?? OnnxWakeInference.load;

  /// ONNX Runtime ships for these; the web has no microphone stream we can score.
  static bool get platformSupported =>
      !kIsWeb && (Platform.isAndroid || Platform.isIOS || Platform.isLinux || Platform.isMacOS || Platform.isWindows);

  @override
  bool get supported => platformSupported;

  AudioInput? _mic;
  StreamSubscription<Uint8List>? _sub;
  WakePipeline? _pipeline;
  int _generation = 0;

  @override
  Future<void> start(WakeWordInfo word, void Function() onDetected) async {
    await stop();
    final gen = ++_generation;
    final mic = _newMic();
    if (!await mic.ensurePermission()) throw WakeModelException('Microphone permission is required for the wake word.');
    final paths = await _models.ensure(word);
    final pipeline = WakePipeline(await _loadInference(paths));
    if (gen != _generation) {
      await pipeline.close(); // stopped or replaced while the models loaded
      return;
    }
    final trigger = WakeTrigger(threshold: threshold);
    _pipeline = pipeline;
    _mic = mic;
    final stream = await mic.start();
    _sub = stream.listen((pcm) async {
      final scores = await pipeline.push(pcm);
      for (final s in scores) {
        if (gen == _generation && trigger.feed(s)) onDetected();
      }
    });
  }

  @override
  Future<void> stop() async {
    _generation++;
    final sub = _sub, mic = _mic, pipeline = _pipeline;
    _sub = null;
    _mic = null;
    _pipeline = null;
    await sub?.cancel();
    await mic?.stop();
    await pipeline?.close();
  }
}
