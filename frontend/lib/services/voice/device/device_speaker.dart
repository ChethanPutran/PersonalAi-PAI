import 'dart:async';
import 'dart:collection';
import 'dart:isolate';
import 'dart:typed_data';

import 'moonshine_ffi.dart';
import 'speech_isolate.dart';

/// What speaking on the device reports.
sealed class SpokenEvent {
  const SpokenEvent();
}

/// Sound of the text given to [SpeechSpeaker.say] as [job]. The last one of a job has no more after it ([last]) and may
/// be empty (text without anything to pronounce).
class SpokenAudio extends SpokenEvent {
  final int job;
  final TransferableTypedData pcm; // PCM16LE mono
  final int sampleRate;
  final bool last;
  const SpokenAudio(this.job, this.pcm, {required this.sampleRate, required this.last});
}

/// This device cannot go on speaking; the server has to.
class SpeakingFailed extends SpokenEvent {
  final String message;
  const SpeakingFailed(this.message);
}

/// Turns text into sound without the server.
abstract class SpeechSpeaker {
  Stream<SpokenEvent> get events;

  /// Queues [text]. Jobs are numbered by the caller, upwards.
  void say(int job, String text);

  /// Forgets everything queued. Sound of older jobs may still arrive and has to be ignored.
  void cancel();
  Future<void> close();
}

/// [SpeechSpeaker] over the Moonshine library, on its own isolate.
class MoonshineSpeaker implements SpeechSpeaker {
  MoonshineSpeaker._(this._worker);
  final SpeechIsolate<SpokenEvent> _worker;

  /// Loads the voice (about a second). Throws [MoonshineException] when this device cannot run it.
  static Future<MoonshineSpeaker> start({
    required String folder,
    required String voice,
    required String language,
    String? libraryPath,
  }) async => MoonshineSpeaker._(
    await SpeechIsolate.start<SpokenEvent, _Setup>(
      _work,
      _Setup(folder, voice, language, libraryPath),
      onCrash: () => const SpeakingFailed('Speaking on this device stopped working.'),
    ),
  );

  @override
  Stream<SpokenEvent> get events => _worker.events;
  @override
  void say(int job, String text) => _worker.send(_Job(job, text));
  @override
  void cancel() => _worker.send(const _Cancel());
  @override
  Future<void> close() => _worker.close();
}

class _Setup {
  final String folder;
  final String voice;
  final String language;
  final String? libraryPath;
  const _Setup(this.folder, this.voice, this.language, this.libraryPath);
}

class _Job {
  final int id;
  final String text;
  const _Job(this.id, this.text);
}

class _Cancel {
  const _Cancel();
}

/// Entry point of the worker isolate.
void _work((SpeechWorkerPort, _Setup) start) {
  final (main, setup) = start;
  final MoonshineSynthesizer voice;
  try {
    voice = MoonshineSynthesizer(
      openMoonshine(setup.libraryPath),
      folder: setup.folder,
      voice: setup.voice,
      language: setup.language,
    );
  } catch (e) {
    main.refuse('$e');
    return;
  }
  final port = ReceivePort();
  final worker = _Worker(voice, main);
  port.listen((message) {
    switch (message) {
      case _Job():
        worker.add(message);
      case _Cancel():
        worker.cancel();
      case SpeechWorkerClose():
        worker.cancel();
        voice.dispose();
        port.close();
        main.closed();
    }
  });
  main.ready(port);
}

class _Worker {
  _Worker(this._voice, this._main);

  /// A voice that needs longer to make the sound than the sound lasts leaves gaps: the server speaks better then.
  static const _tooSlow = 1.1;

  /// Short pieces say little about the speed.
  static const _measuredMs = 800;

  final MoonshineSynthesizer _voice;
  final SpeechWorkerPort _main;
  final _queue = Queue<_Job>();
  bool _busy = false;
  int _generation = 0;
  int _slowInARow = 0;

  void add(_Job job) {
    _queue.add(job);
    if (!_busy) unawaited(_run());
  }

  void cancel() {
    _generation++;
    _queue.clear();
    _voice.cancel();
  }

  Future<void> _run() async {
    _busy = true;
    while (_queue.isNotEmpty) {
      final job = _queue.removeFirst();
      final generation = _generation;
      var costMs = 0, soundMs = 0;
      try {
        final watch = Stopwatch()..start();
        _voice.say(job.text);
        while (true) {
          final chunk = _voice.next();
          costMs += watch.elapsedMilliseconds;
          final samples = chunk?.pcm ?? Uint8List(0);
          final rate = chunk?.sampleRate ?? 0;
          if (rate > 0) soundMs += samples.length ~/ 2 * 1000 ~/ rate;
          _main.report(
            SpokenAudio(job.id, TransferableTypedData.fromList([samples]), sampleRate: rate, last: chunk == null),
          );
          if (chunk == null) break;
          await Future<void>.delayed(Duration.zero); // lets a cancel or close in between two chunks
          if (generation != _generation) break;
          watch.reset();
        }
      } on MoonshineException catch (e) {
        _queue.clear();
        _main.report(SpeakingFailed(e.message));
        break;
      }
      if (soundMs < _measuredMs) continue;
      _slowInARow = costMs > soundMs * _tooSlow ? _slowInARow + 1 : 0;
      if (_slowInARow == 2) {
        _queue.clear();
        _main.report(const SpeakingFailed('This device is too slow for the chosen voice.'));
        break;
      }
    }
    _busy = false;
  }
}
