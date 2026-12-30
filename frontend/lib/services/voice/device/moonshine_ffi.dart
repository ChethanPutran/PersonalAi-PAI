import 'dart:convert';
import 'dart:ffi';
import 'dart:io';
import 'dart:typed_data';

import 'package:ffi/ffi.dart';

/// The Moonshine speech library (`libmoonshine.so`, the same C API on Android and Linux), only the calls PAI needs.
/// Every call here blocks: use it from a worker isolate (`device_listener.dart`), never from the UI.

/// Version of the C header this binding was written for (`MOONSHINE_HEADER_VERSION`).
const _headerVersion = 30000;

/// `MOONSHINE_TTS_CANCELLED`.
const _cancelled = 3;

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

final class _Option extends Struct {
  external Pointer<Utf8> name;
  external Pointer<Utf8> value;
}

final class _TtsChunk extends Struct {
  external Pointer<Float> audio;
  @Uint64()
  external int audioCount;
  @Int32()
  external int sampleRate;
  external Pointer<Utf8> text;
  @Uint64()
  external int utteranceId;
  @Int8()
  external int isFinal;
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

/// A piece of synthesized sound: PCM16LE mono.
class SynthesizedChunk {
  final Uint8List pcm;
  final int sampleRate;
  const SynthesizedChunk(this.pcm, this.sampleRate);
}

/// One loaded voice. [say] a text, then take its sound with [next] until that returns null.
class MoonshineSynthesizer {
  /// [folder] holds the voice files, [voice] is a catalogue id (`kokoro_...`, `piper_...`).
  MoonshineSynthesizer(DynamicLibrary lib, {required String folder, required String voice, required String language})
    : _push = lib.lookupFunction<Int32 Function(Int32, Pointer<Utf8>), int Function(int, Pointer<Utf8>)>(
        'moonshine_tts_push_text',
      ),
      _end = lib.lookupFunction<Int32 Function(Int32), int Function(int)>('moonshine_tts_end_input'),
      _cancel = lib.lookupFunction<Int32 Function(Int32), int Function(int)>('moonshine_tts_cancel'),
      _next = lib
          .lookupFunction<
            Int32 Function(Int32, Uint32, Pointer<Pointer<_TtsChunk>>),
            int Function(int, int, Pointer<Pointer<_TtsChunk>>)
          >('moonshine_tts_next_chunk'),
      _free = lib.lookupFunction<Void Function(Int32), void Function(int)>('moonshine_free_tts_synthesizer'),
      _errorText = lib.lookupFunction<Pointer<Utf8> Function(Int32), Pointer<Utf8> Function(int)>(
        'moonshine_error_to_string',
      ) {
    final create = lib
        .lookupFunction<
          Int32 Function(Pointer<Utf8>, Pointer<Void>, Uint64, Pointer<_Option>, Uint64, Int32),
          int Function(Pointer<Utf8>, Pointer<Void>, int, Pointer<_Option>, int, int)
        >('moonshine_create_tts_synthesizer_from_files');
    _voice = using((arena) {
      final options = arena<_Option>(2);
      for (final (i, (name, value)) in [('voice', voice), ('g2p_root', folder)].indexed) {
        (options + i).ref
          ..name = name.toNativeUtf8(allocator: arena)
          ..value = value.toNativeUtf8(allocator: arena);
      }
      return _check(create(language.toNativeUtf8(allocator: arena), nullptr, 0, options, 2, _headerVersion));
    });
  }

  final int Function(int, Pointer<Utf8>) _push;
  final int Function(int) _end, _cancel;
  final int Function(int, int, Pointer<Pointer<_TtsChunk>>) _next;
  final void Function(int) _free;
  final Pointer<Utf8> Function(int) _errorText;
  late final int _voice;
  bool _disposed = false;

  int _check(int code) =>
      code >= 0 ? code : throw MoonshineException('Speaking failed: ${_errorText(code).toDartString()}');

  void say(String text) => using((arena) {
    _check(_push(_voice, text.toNativeUtf8(allocator: arena)));
    _check(_end(_voice));
  });

  /// The next piece of sound (this is where the work happens), or null when the text is finished or was cancelled.
  SynthesizedChunk? next() => using((arena) {
    final out = arena<Pointer<_TtsChunk>>()..value = nullptr;
    var status = _check(_next(_voice, 0, out));
    // Said once after a cancel, on the first call for the NEXT text: that text is not finished.
    if (status == _cancelled) status = _check(_next(_voice, 0, out));
    if (status != 0 || out.value == nullptr) return null;
    final chunk = out.value.ref;
    final samples = chunk.audio.asTypedList(chunk.audioCount);
    final pcm = ByteData(samples.length * 2);
    for (var i = 0; i < samples.length; i++) {
      pcm.setInt16(i * 2, (samples[i] * 32767).round().clamp(-32768, 32767), Endian.little);
    }
    return SynthesizedChunk(pcm.buffer.asUint8List(), chunk.sampleRate);
  });

  /// Drops what is left of the text.
  void cancel() {
    if (!_disposed) _cancel(_voice);
  }

  void dispose() {
    if (_disposed) return;
    _disposed = true;
    _free(_voice);
  }
}
