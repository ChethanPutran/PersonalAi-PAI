import 'dart:async';

import 'package:flutter/foundation.dart';

import '../wake_word.dart';
import 'wake_background.dart';

/// Keeps the detector in step with the user's choice. It listens when wake words are on and a word is picked, and either the
/// app is in front or the microphone foreground service is running (Android), which is what allows listening in the background.
/// When the word is heard the detector stops (it frees the microphone) and [onWake] runs: with the app in front it opens the
/// voice screen; in the background it runs a hands-free voice turn shown in the accessibility panel, without opening the app.
class WakeWordController {
  final WakeWordDetector detector;
  final Future<WakeWordInfo?> Function(String id) resolveWord;

  /// [inBackground] is true when the app was not in front: do not open any screen. Completes when the conversation ends.
  final Future<void> Function(bool inBackground) onWake;
  final WakeBackground background;

  WakeWordController({
    required this.detector,
    required this.resolveWord,
    required this.onWake,
    this.background = const NoWakeBackground(),
  }) {
    WakeWordChoiceStore.changes.addListener(_onChoice);
    background.onTurnedOff = _turnedOffFromNotification;
  }

  bool _foreground = true;
  bool _inCall = false;
  bool _callActive = false; // a voice call runs (it may outlive its screen): the detector stays off
  bool _disposed = false;
  bool _serviceRunning = false;
  String? error;

  void _onChoice() => unawaited(refresh());

  /// "Turn off" on the notification: the user's setting goes off, which stops everything through [refresh].
  void _turnedOffFromNotification() {
    _serviceRunning = false;
    unawaited(() async {
      final c = await WakeWordChoiceStore.load();
      await WakeWordChoiceStore.save(c.copyWith(enabled: false));
    }());
  }

  void setForeground(bool value) {
    if (_foreground == value) return;
    _foreground = value;
    unawaited(refresh());
  }

  /// A voice call started or ended. The call keeps the microphone while it runs, even with its screen closed, so the
  /// detector must not listen until it ends.
  void setCallActive(bool value) {
    if (_callActive == value) return;
    _callActive = value;
    unawaited(refresh());
  }

  Future<void> _queue = Future<void>.value();

  /// Brings the detector and the service in line with the choice. Calls run one after another (a settings change and a
  /// lifecycle change can arrive together; two at once would both see "service not running" and both start it).
  Future<void> refresh() {
    final next = _queue.then((_) => _refreshNow());
    _queue = next.catchError((Object _) {});
    return next;
  }

  Future<void> _refreshNow() async {
    if (_disposed) return;
    if (!detector.supported) return;
    final choice = await WakeWordChoiceStore.load();
    final id = choice.wordId;
    final wanted = choice.enabled && id != null;
    if (!wanted) {
      await detector.stop();
      await _stopService();
      return;
    }
    if (_inCall || _callActive) {
      await detector.stop(); // the voice session needs the microphone
      return;
    }
    try {
      final word = await resolveWord(id);
      if (word == null) {
        await detector.stop();
        return;
      }
      // Android only starts a microphone service while the app is visible, so start it now; once running it lets the
      // detector keep listening after the app goes to the background.
      if (_foreground && background.available && !_serviceRunning) {
        _serviceRunning = await background.start('Listening for "${word.label}"');
      }
      if (!_foreground && !_serviceRunning) {
        await detector.stop(); // no service: Android would cut the microphone in the background anyway
        return;
      }
      error = null;
      await detector.start(word, _heard);
    } catch (e) {
      error = '$e';
      await detector.stop();
    }
  }

  Future<void> _stopService() async {
    if (!_serviceRunning) return;
    _serviceRunning = false;
    await background.stop();
  }

  void _heard() {
    if (_inCall || _callActive || _disposed) return;
    _inCall = true;
    final inBackground = !_foreground;
    unawaited(() async {
      await detector.stop(); // free the microphone for the voice session
      try {
        await onWake(inBackground);
      } catch (e) {
        debugPrint('[WakeWordController] voice after wake word failed: $e');
      } finally {
        _inCall = false;
        await refresh();
      }
    }());
  }

  Future<void> dispose() async {
    _disposed = true;
    WakeWordChoiceStore.changes.removeListener(_onChoice);
    background.onTurnedOff = null;
    await detector.stop();
    await _stopService();
  }
}
