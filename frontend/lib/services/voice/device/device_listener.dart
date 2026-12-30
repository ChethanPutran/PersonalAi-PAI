import 'dart:async';
import 'dart:isolate';
import 'dart:math' as math;
import 'dart:typed_data';

import '../audio_io.dart' show pcmLevel;
import '../voice_tuning.dart';
import 'moonshine_ffi.dart';
import 'speech_isolate.dart';
import 'utterance_tracker.dart';

/// What listening on the device reports.
sealed class HeardEvent {
  const HeardEvent();
}

/// The words so far of the request being spoken.
class HeardPartial extends HeardEvent {
  final String text;
  const HeardPartial(this.text);
}

/// A finished request.
class HeardFinal extends HeardEvent {
  final String text;
  final int speechMs; // how long the user talked
  final int finalizeMs; // from the end of the speech to this event
  const HeardFinal(this.text, {this.speechMs = 0, this.finalizeMs = 0});
}

/// This device cannot go on listening; the server has to.
class ListeningFailed extends HeardEvent {
  final String message;
  const ListeningFailed(this.message);
}

/// Turns the microphone's audio into text without the server.
abstract class SpeechListener {
  Stream<HeardEvent> get events;

  /// One PCM16LE mono 16 kHz frame.
  void add(Uint8List pcm);
  void setPause(VoicePause pause);

  /// The microphone was muted: what was said so far is the whole request.
  void flush();
  Future<void> close();
}

/// [SpeechListener] over the Moonshine library, on its own isolate.
class MoonshineListener implements SpeechListener {
  MoonshineListener._(this._worker);
  final SpeechIsolate<HeardEvent> _worker;

  /// Loads the model (a second or so). Throws [MoonshineException] when this device cannot run it.
  static Future<MoonshineListener> start({
    required String modelDir,
    required int arch,
    required VoicePause pause,
    String? libraryPath,
  }) async => MoonshineListener._(
    await SpeechIsolate.start<HeardEvent, _Setup>(
      _work,
      _Setup(modelDir, arch, pause, libraryPath),
      onCrash: () => const ListeningFailed('Speech on this device stopped working.'),
    ),
  );

  @override
  Stream<HeardEvent> get events => _worker.events;

  @override
  void add(Uint8List pcm) =>
      _worker.send(_Frame(TransferableTypedData.fromList([pcm]), DateTime.now().millisecondsSinceEpoch));

  @override
  void setPause(VoicePause pause) => _worker.send(pause);

  @override
  void flush() => _worker.send(const _Flush());

  @override
  Future<void> close() => _worker.close();
}

class _Flush {
  const _Flush();
}

class _Setup {
  final String modelDir;
  final int arch;
  final VoicePause pause;
  final String? libraryPath;
  const _Setup(this.modelDir, this.arch, this.pause, this.libraryPath);
}

class _Frame {
  final TransferableTypedData pcm;
  final int sentAtMs;
  const _Frame(this.pcm, this.sentAtMs);
}

/// Entry point of the worker isolate.
void _work((SpeechWorkerPort, _Setup) start) {
  final (main, setup) = start;
  final MoonshineRecognizer recognizer;
  try {
    recognizer = MoonshineRecognizer(openMoonshine(setup.libraryPath), modelDir: setup.modelDir, arch: setup.arch);
  } catch (e) {
    main.refuse('$e');
    return;
  }
  final port = ReceivePort();
  final worker = _Worker(recognizer, UtteranceTracker(setup.pause), main);
  port.listen((message) {
    if (message is SpeechWorkerClose) {
      recognizer.dispose();
      port.close();
      main.closed();
      return;
    }
    worker.handle(message);
  });
  main.ready(port);
}

class _Worker {
  _Worker(this._recognizer, this._tracker, this._main);

  /// Time between two caption updates; longer on a device that needs longer to recognize.
  static const _updateMs = 300;

  /// Further behind than this the device is too slow for the model: captions and answers would come too late.
  static const _tooSlowMs = 4000;

  /// The library is started afresh after this much silence, so a long quiet call does not pile anything up.
  static const _silenceRestartMs = 60000;

  final MoonshineRecognizer _recognizer;
  final UtteranceTracker _tracker;
  final SpeechWorkerPort _main;
  int _sinceUpdateMs = 0;
  int _lastCostMs = 0;
  String _lastPartial = '';
  bool _failed = false;

  void handle(Object? message) {
    if (_failed) return;
    try {
      switch (message) {
        case _Frame():
          _frame(message);
        case VoicePause():
          _tracker.pause = message;
        case _Flush():
          _finish();
      }
    } on MoonshineException catch (e) {
      _fail(e.message);
    }
  }

  void _fail(String message) {
    _failed = true;
    _main.report(ListeningFailed(message));
  }

  void _frame(_Frame frame) {
    if (DateTime.now().millisecondsSinceEpoch - frame.sentAtMs > _tooSlowMs) {
      return _fail('This device is too slow for the chosen speech model.');
    }
    final pcm = frame.pcm.materialize().asUint8List();
    final ms = pcm.lengthInBytes ~/ 2 * 1000 ~/ _recognizer.sampleRate;
    _recognizer.add(pcm);
    _tracker.audio(pcmLevel(pcm), ms);
    if (_tracker.finished) return _finish();
    _sinceUpdateMs += ms;
    if (_sinceUpdateMs < math.max(_updateMs, _lastCostMs * 3 ~/ 2)) return;
    _sinceUpdateMs = 0;
    final watch = Stopwatch()..start();
    _tracker.heard(_recognizer.lines());
    _lastCostMs = watch.elapsedMilliseconds;
    if (_tracker.finished) return _finish();
    if (_tracker.text.isNotEmpty && _tracker.text != _lastPartial) {
      _lastPartial = _tracker.text;
      _main.report(HeardPartial(_lastPartial));
    } else if (_tracker.text.isEmpty && _tracker.elapsedMs > _silenceRestartMs && _tracker.quietMs > 1000) {
      _startOver();
    }
  }

  void _finish() {
    final watch = Stopwatch()..start();
    if (!_tracker.closed) _tracker.heard(_recognizer.finish()); // the last words are not recognized yet
    if (_tracker.text.isNotEmpty) {
      _main.report(
        HeardFinal(
          _tracker.text,
          speechMs: _tracker.speechMs,
          finalizeMs: _tracker.quietMs + watch.elapsedMilliseconds,
        ),
      );
    }
    _startOver();
  }

  void _startOver() {
    _recognizer.restart();
    _tracker.reset();
    _lastPartial = '';
    _sinceUpdateMs = 0;
  }
}
