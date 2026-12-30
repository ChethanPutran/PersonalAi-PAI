import 'dart:math' as math;

import '../voice_tuning.dart';
import 'moonshine_ffi.dart';

/// Decides from the recognized lines and the loudness of the microphone when the user has finished a request.
///
/// The recognizer closes a line at every short pause ("Open the log. And tell me..."), which is too early to
/// answer. A request ends when the microphone has been quiet for the user's chosen pause.
/// Pure and clocked by the audio itself, so it does not depend on how fast the device is.
class UtteranceTracker {
  UtteranceTracker(this.pause);

  /// The user's "Pause before PAI answers".
  VoicePause pause;

  /// Longest request before it is sent anyway.
  static const maxSpeechMs = 30000;

  /// In a noisy room the microphone never gets quiet: this long after the last closed line the request ends anyway.
  static const noisyRoomMs = 2500;

  /// Extra quiet needed while the recognizer still thinks somebody is talking (a soft voice).
  static const _openLineMs = 100;

  /// Below this level nothing counts as speech; above it, a quarter of the recent peak does.
  static const _floor = 0.008;
  static const _loudShare = 0.25;
  static const _peakDecayPerSecond = 0.88;

  static final _word = RegExp(r'[\p{L}\p{N}]', unicode: true);

  int _nowMs = 0;
  int _lastLoudMs = 0;
  int? _allClosedAtMs;
  double _peak = 0;
  int _saidFromMs = 0;
  String text = '';

  int get _pauseMs => switch (pause) {
    VoicePause.quick => 400,
    VoicePause.normal => 600,
    VoicePause.relaxed => 1200,
  };

  /// Audio time since the last loud moment.
  int get quietMs => _nowMs - _lastLoudMs;

  /// How long the user talked.
  int get speechMs => math.max(0, _lastLoudMs - _saidFromMs);

  /// Audio time since the last [reset].
  int get elapsedMs => _nowMs;

  /// One microphone frame: its loudness (0..1) and length.
  void audio(double level, int ms) {
    _nowMs += ms;
    _peak = math.max(level, _peak * math.pow(_peakDecayPerSecond, ms / 1000));
    if (level > math.max(_floor, _peak * _loudShare)) _lastLoudMs = _nowMs;
  }

  /// The newest lines.
  void heard(List<HeardLine> lines) {
    final said = [
      for (final l in lines)
        if (_word.hasMatch(l.text)) l,
    ];
    text = said.map((l) => l.text).join(' ');
    if (said.isEmpty) return;
    _saidFromMs = said.first.startMs;
    _allClosedAtMs = lines.every((l) => l.complete) ? _allClosedAtMs ?? _nowMs : null;
  }

  /// Every line of [text] is closed: its words are final.
  bool get closed => _allClosedAtMs != null;

  /// The request in [text] is over.
  bool get finished {
    if (text.isEmpty) return false;
    final closedAt = _allClosedAtMs;
    return quietMs >= (closedAt == null ? _pauseMs + _openLineMs : _pauseMs) ||
        (closedAt != null && _nowMs - closedAt >= noisyRoomMs) ||
        _nowMs - _saidFromMs >= maxSpeechMs;
  }

  /// A new request starts with the next audio.
  void reset() {
    _nowMs = 0;
    _lastLoudMs = 0;
    _allClosedAtMs = null;
    text = '';
  }
}
