import 'dart:async';

import '../audio_io.dart' show AudioOutput;
import 'device_speaker.dart';

/// Speaks the reply the server sends as text, in order, and says how much of it was really heard.
///
/// The server keeps only what was heard when the user cuts in, and speaks the rest itself when this device gives up.
class DeviceReply {
  DeviceReply(this._speaker, this._player, {required this.onProgress, required this.onFailed}) {
    _sub = _speaker.events.listen(_onSpoken);
  }

  final SpeechSpeaker _speaker;
  final AudioOutput _player;

  /// [begun] pieces of the reply started to play; [done]: all of it was played.
  final void Function(String responseId, int begun, {required bool done}) onProgress;

  /// Called once, after everything this device did make was played.
  final void Function(String message) onFailed;

  late final StreamSubscription<SpokenEvent> _sub;
  int _nextJob = 0;
  int _firstJob = 0; // of the current reply: piece i is job _firstJob + i
  String? _responseId;
  String? _dropped; // a reply that was cut off: its late pieces are not spoken
  final List<int> _startsMs = []; // where each piece begins in the reply's sound
  int _fedMs = 0;
  int _made = 0; // pieces whose sound is complete
  int _reported = 0;
  bool _configured = false; // the player was set up for this reply
  bool _closing = false; // the player was told that no more sound comes
  bool _complete = false; // the server sent the last piece
  bool _quiet = false; // nothing was left to play at the last [tick]
  String? _failure;
  bool _gaveUp = false;

  void speak(String responseId, String text) {
    if (responseId == _dropped || _failure != null) return;
    if (responseId != _responseId) {
      if (_responseId != null) _speaker.cancel();
      _reset();
      _responseId = responseId;
      _firstJob = _nextJob;
    }
    _speaker.say(_nextJob++, text);
  }

  void end(String responseId) {
    if (responseId == _responseId) _complete = true;
  }

  /// The reply was cut off. The caller silences the player.
  void cancel() {
    if (_responseId == null) return;
    _dropped = _responseId;
    _speaker.cancel();
    _reset();
  }

  void _reset() {
    _responseId = null;
    _firstJob = _nextJob;
    _startsMs.clear();
    _fedMs = 0;
    _made = 0;
    _reported = 0;
    _configured = false;
    _closing = false;
    _complete = false;
    _quiet = false;
  }

  void _onSpoken(SpokenEvent event) {
    switch (event) {
      case SpokenAudio():
        final piece = event.job - _firstJob;
        if (_responseId == null || piece < 0) return; // of a reply that was cut off
        if (!_configured && event.sampleRate > 0) {
          _configured = true;
          unawaited(_player.configure(event.sampleRate));
        }
        while (_startsMs.length <= piece) {
          _startsMs.add(_fedMs);
        }
        final pcm = event.pcm.materialize().asUint8List();
        if (pcm.isNotEmpty) {
          _player.feed(pcm);
          _fedMs += pcm.length ~/ 2 * 1000 ~/ event.sampleRate;
        }
        if (event.last) _made = piece + 1;
      case SpeakingFailed():
        _failure ??= event.message;
    }
  }

  int get _expected => _nextJob - _firstJob;

  /// Follows the playback; called many times a second during a call.
  void tick() {
    final id = _responseId;
    if (id == null) {
      if (_failure != null) _giveUp();
      return;
    }
    final allMade = _failure != null || (_complete && _made == _expected);
    if (allMade && !_closing) {
      _closing = true;
      _player.endResponse(); // a very short reply would otherwise wait for more sound
    }
    final quiet = allMade && _player.bufferedMs == 0;
    if (quiet && _quiet) {
      // Twice in a row: the last slice has left the speaker too.
      onProgress(id, _startsMs.length, done: _failure == null);
      _reset();
      _dropped = id;
      if (_failure != null) _giveUp();
      return;
    }
    _quiet = quiet;
    final played = _player.playedMs;
    final begun = played <= 0 ? 0 : _startsMs.where((start) => start < played).length;
    if (begun > _reported) {
      _reported = begun;
      onProgress(id, begun, done: false);
    }
  }

  void _giveUp() {
    if (_gaveUp) return;
    _gaveUp = true;
    onFailed(_failure!);
  }

  /// Stops using this device's voice after what it already made was played, then [onFailed] is called with [why].
  void handOver(String why) {
    _failure ??= why;
    _speaker.cancel();
  }

  Future<void> close() async {
    await _sub.cancel();
    await _speaker.close();
  }
}
