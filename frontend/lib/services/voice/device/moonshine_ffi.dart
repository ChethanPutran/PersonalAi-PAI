import 'dart:convert';
import 'dart:ffi';
import 'dart:io';
import 'dart:typed_data';

import 'package:ffi/ffi.dart';

/// The Moonshine speech library (`libmoonshine.so`, the same C API on Android and Linux), only the calls PAI needs.
/// Every call here blocks: use it from a worker isolate (`device_listener.dart`), never from the UI.

/// Version of the C header this binding was written for (`MOONSHINE_HEADER_VERSION`).
const _headerVersion = 30000;

final class _Line extends Struct {
  external Pointer<Utf8> text;
  external Pointer<Float> audio;
  @Size()
  external int audioCount;
  @Float()
  external double startTime;
  @Float()
  external double duration;
  @Uint64()
  external int id;
  @Int8()
  external int isComplete;
  @Int8()
  external int isUpdated;
  @Int8()
  external int isNew;
  @Int8()
  external int hasTextChanged;
  @Int8()
  external int haveSpeakersChanged;
  external Pointer<Void> speakerSpans;
  @Uint64()
  external int speakerSpanCount;
  @Uint32()
  external int latencyMs;
  external Pointer<Void> words;
  @Uint64()
  external int wordCount;
}

final class _Transcript extends Struct {
  external Pointer<_Line> lines;
  @Uint64()
  external int lineCount;
}

/// One stretch of speech between two pauses. [complete] once the speaker paused: its words no longer change.
class HeardLine {
  final String text;
  final int startMs;
  final int endMs;
  final bool complete;
  const HeardLine(this.text, {required this.startMs, required this.endMs, required this.complete});
}

/// The library reported a failure, or it is not on this device.
class MoonshineException implements Exception {
  final String message;
  const MoonshineException(this.message);
  @override
  String toString() => message;
}

/// Opens the bundled library. Throws [MoonshineException] when this device cannot run it (missing, or the system is
/// too old for it).
DynamicLibrary openMoonshine([String? path]) {
  const name = 'libmoonshine.so';
  final bundled = '${File(Platform.resolvedExecutable).parent.path}/lib/$name';
  final file = path ?? (Platform.isLinux && File(bundled).existsSync() ? bundled : name);
  try {
    return DynamicLibrary.open(file);
  } on ArgumentError catch (e) {
    throw MoonshineException('Speech on this device is not available: ${e.message}');
  }
}

/// One loaded model with one running stream of microphone audio.
class MoonshineRecognizer {
  MoonshineRecognizer(DynamicLibrary lib, {required String modelDir, required int arch, this.sampleRate = 16000})
    : _add = lib
          .lookupFunction<
            Int32 Function(Int32, Int32, Pointer<Float>, Uint64, Int32, Uint32),
            int Function(int, int, Pointer<Float>, int, int, int)
          >('moonshine_transcribe_add_audio_to_stream'),
      _transcribe = lib
          .lookupFunction<
            Int32 Function(Int32, Int32, Uint32, Pointer<Pointer<_Transcript>>),
            int Function(int, int, int, Pointer<Pointer<_Transcript>>)
          >('moonshine_transcribe_stream'),
      _start = lib.lookupFunction<Int32 Function(Int32, Int32), int Function(int, int)>('moonshine_start_stream'),
      _stop = lib.lookupFunction<Int32 Function(Int32, Int32), int Function(int, int)>('moonshine_stop_stream'),
      _freeStream = lib.lookupFunction<Int32 Function(Int32, Int32), int Function(int, int)>('moonshine_free_stream'),
      _free = lib.lookupFunction<Void Function(Int32), void Function(int)>('moonshine_free_transcriber'),
      _errorText = lib.lookupFunction<Pointer<Utf8> Function(Int32), Pointer<Utf8> Function(int)>(
        'moonshine_error_to_string',
      ) {
    final load = lib
        .lookupFunction<
          Int32 Function(Pointer<Utf8>, Uint32, Pointer<Void>, Uint64, Int32),
          int Function(Pointer<Utf8>, int, Pointer<Void>, int, int)
        >('moonshine_load_transcriber_from_files');
    final create = lib.lookupFunction<Int32 Function(Int32, Uint32), int Function(int, int)>('moonshine_create_stream');
    final dir = modelDir.toNativeUtf8();
    try {
      _model = _check(load(dir, arch, nullptr, 0, _headerVersion));
    } finally {
      malloc.free(dir);
    }
    try {
      _stream = _check(create(_model, 0));
      _check(_start(_model, _stream));
    } catch (_) {
      _free(_model);
      rethrow;
    }
  }

  final int sampleRate;
  final int Function(int, int, Pointer<Float>, int, int, int) _add;
  final int Function(int, int, int, Pointer<Pointer<_Transcript>>) _transcribe;
  final int Function(int, int) _start, _stop, _freeStream;
  final void Function(int) _free;
  final Pointer<Utf8> Function(int) _errorText;
  late final int _model;
  late final int _stream;
  bool _disposed = false;

  int _check(int code) =>
      code >= 0 ? code : throw MoonshineException('Speech recognition failed: ${_errorText(code).toDartString()}');

  /// Queues PCM16LE mono audio (cheap; [lines] does the work).
  void add(Uint8List pcm) {
    final count = pcm.lengthInBytes ~/ 2;
    if (count == 0) return;
    final data = ByteData.sublistView(pcm);
    final samples = malloc<Float>(count);
    try {
      final view = samples.asTypedList(count);
      for (var i = 0; i < count; i++) {
        view[i] = data.getInt16(i * 2, Endian.little) / 32768.0;
      }
      _check(_add(_model, _stream, samples, count, sampleRate, 0));
    } finally {
      malloc.free(samples);
    }
  }

  /// Recognizes the audio queued so far and returns every line since the last [restart].
  List<HeardLine> lines() {
    final out = malloc<Pointer<_Transcript>>()..value = nullptr;
    try {
      _check(_transcribe(_model, _stream, 0, out));
      if (out.value == nullptr) return const [];
      final transcript = out.value.ref;
      return [for (var i = 0; i < transcript.lineCount; i++) _line((transcript.lines + i).ref)];
    } finally {
      malloc.free(out);
    }
  }

  HeardLine _line(_Line l) {
    // Decoded leniently: a word cut in the middle of a character must not end the call.
    final text = l.text == nullptr
        ? ''
        : utf8.decode(l.text.cast<Uint8>().asTypedList(l.text.length), allowMalformed: true).trim();
    final start = (l.startTime * 1000).round();
    return HeardLine(text, startMs: start, endMs: start + (l.duration * 1000).round(), complete: l.isComplete != 0);
  }

  /// Forgets what was said and starts again with the next audio.
  void restart() {
    _stop(_model, _stream); // refused when already stopped by [finish], which is fine
    _check(_start(_model, _stream));
  }

  /// Everything said since the last [restart], with the audio still queued recognized too. Call [restart] afterwards.
  List<HeardLine> finish() {
    _check(_stop(_model, _stream));
    return lines();
  }

  void dispose() {
    if (_disposed) return;
    _disposed = true;
    _freeStream(_model, _stream);
    _free(_model);
  }
}
