import 'dart:async';

import 'package:flutter/foundation.dart';

import '../wake_word.dart';

/// Keeps the detector in step with the user's choice: starts it when wake words are on, a word is picked and the app is in
/// front; stops it otherwise; and hands the microphone to the voice screen when the word is heard.
class WakeWordController {
  final WakeWordDetector detector;
  final Future<WakeWordInfo?> Function(String id) resolveWord;

  /// Opens the voice screen; completes when the user ends the call.
  final Future<void> Function() onWake;

  WakeWordController({required this.detector, required this.resolveWord, required this.onWake}) {
    WakeWordChoiceStore.changes.addListener(_onChoice);
  }

  bool _foreground = true;
  bool _inCall = false;
  bool _disposed = false;
  String? error;

  void _onChoice() => unawaited(refresh());

  void setForeground(bool value) {
    if (_foreground == value) return;
    _foreground = value;
    unawaited(refresh());
  }

  Future<void> refresh() async {
    if (_disposed) return;
    if (!detector.supported) return;
    if (_inCall || !_foreground) {
      await detector.stop();
      return;
    }
    final choice = await WakeWordChoiceStore.load();
    final id = choice.wordId;
    if (!choice.enabled || id == null) {
      await detector.stop();
      return;
    }
    try {
      final word = await resolveWord(id);
      if (word == null) {
        await detector.stop();
        return;
      }
      error = null;
      await detector.start(word, _heard);
    } catch (e) {
      error = '$e';
      await detector.stop();
    }
  }

  void _heard() {
    if (_inCall || _disposed) return;
    _inCall = true;
    unawaited(() async {
      await detector.stop(); // the voice screen needs the microphone
      try {
        await onWake();
      } finally {
        _inCall = false;
        await refresh();
      }
    }());
  }

  Future<void> dispose() async {
    _disposed = true;
    WakeWordChoiceStore.changes.removeListener(_onChoice);
    await detector.stop();
  }
}
