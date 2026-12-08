import 'dart:io' show Platform;

import 'package:flutter/foundation.dart';
import 'package:speech_to_text/speech_to_text.dart';

/// Dictation into the chat box with the device's own speech recognition (no audio goes to PAI's server; the
/// recognised TEXT is typed into the input and the user sends it like anything typed).
abstract class Dictation {
  /// Is native recognition possible on this kind of device at all? (No prompt is shown to find out.)
  bool get supported;

  /// Asks for the microphone / recognition permission (the first time) and prepares the engine.
  /// False when it is not allowed or not installed; [lastError] says why in plain words.
  Future<bool> init();

  /// Plain-words reason the last [init] or listen failed, or null.
  String? get lastError;

  /// Starts listening. [onText] gets the words so far, [isFinal] true for the last one. [onDone] fires when it stops
  /// (silence, [stop], or an error).
  Future<void> start({required void Function(String text, bool isFinal) onText, required VoidCallback onDone});

  Future<void> stop();
  bool get listening;
}

/// [Dictation] on `speech_to_text`: Android, iOS, macOS, Windows and the web. There is no Linux implementation.
class SpeechDictation implements Dictation {
  SpeechDictation({SpeechToText? engine}) : _stt = engine ?? SpeechToText();
  final SpeechToText _stt;
  bool _ready = false;
  String? _error;
  VoidCallback? _onDone;

  @override
  bool get supported => kIsWeb || Platform.isAndroid || Platform.isIOS || Platform.isMacOS || Platform.isWindows;

  @override
  String? get lastError => _error;

  @override
  bool get listening => _stt.isListening;

  @override
  Future<bool> init() async {
    if (_ready) return true;
    _error = null;
    try {
      _ready = await _stt.initialize(
        onError: (e) {
          _error = _plain(e.errorMsg);
          _onDone?.call();
        },
        onStatus: (s) {
          if (s == 'done' || s == 'notListening') _onDone?.call();
        },
      );
      if (!_ready) {
        _error = 'Speech recognition is not available or the microphone was not allowed. '
            'Check the app\'s microphone permission in Settings.';
      }
    } catch (_) {
      _ready = false;
      _error = 'Speech recognition is not available on this device.';
    }
    return _ready;
  }

  /// speech_to_text error codes in words a person can act on.
  static String _plain(String code) => switch (code) {
        'error_no_match' || 'error_speech_timeout' => 'I did not hear anything. Try again.',
        'error_permission' => 'The microphone is not allowed for PAI. Turn it on in Settings.',
        'error_network' || 'error_network_timeout' => 'The speech service could not be reached. Check your connection.',
        'error_busy' => 'Speech recognition is busy. Try again in a moment.',
        _ => 'Speech recognition stopped ($code).',
      };

  @override
  Future<void> start({required void Function(String text, bool isFinal) onText, required VoidCallback onDone}) async {
    _onDone = onDone;
    _error = null;
    await _stt.listen(
      onResult: (r) => onText(r.recognizedWords, r.finalResult),
      listenOptions: SpeechListenOptions(partialResults: true, cancelOnError: true),
      pauseFor: const Duration(seconds: 3),
    );
  }

  @override
  Future<void> stop() async {
    await _stt.stop();
  }
}
