import 'dart:async';

import '../voice_controller.dart';
import '../voice_events.dart';
import 'wake_background.dart';

/// Where a background voice turn shows what it is doing: the floating accessibility panel and the notification.
abstract class VoiceHud {
  /// phase: listening | thinking | speaking
  Future<void> show(String phase, String heard);
  Future<void> hide();
}

/// A hands-free voice conversation started by the wake word while the app stays in the background: the same voice session
/// the voice screen uses (same server, same chat history), without opening any screen. It ends when the user taps End on the
/// panel, after [firstSpeechTimeout] of silence at the start, [idleTimeout] of nothing happening afterwards, or [maxDuration].
class BackgroundVoiceSession {
  BackgroundVoiceSession({
    required this.controller,
    required this.hud,
    this.firstSpeechTimeout = const Duration(seconds: 10),
    this.idleTimeout = const Duration(seconds: 15),
    this.maxDuration = const Duration(minutes: 5),
    this.tick = const Duration(seconds: 1),
  });

  final VoiceController controller;
  final VoiceHud hud;
  final Duration firstSpeechTimeout;
  final Duration idleTimeout;
  final Duration maxDuration;
  final Duration tick;

  final _done = Completer<void>();
  Timer? _timer;
  DateTime _lastActive = DateTime.now();
  final _started = DateTime.now();
  bool _spoke = false;
  String _lastPhase = '';
  String _lastHeard = '';

  static String phaseOf(VoiceState s) => switch (s) {
        VoiceState.thinking => 'thinking',
        VoiceState.speaking => 'speaking',
        _ => 'listening',
      };

  /// Runs until the conversation is over.
  Future<void> run() async {
    controller.addListener(_onChange);
    await hud.show('listening', '');
    await controller.start();
    if (controller.error != null) {
      await end();
    } else {
      _timer = Timer.periodic(tick, (_) => _check());
    }
    await _done.future;
  }

  void _onChange() {
    if (controller.state != VoiceState.idle) {
      _lastActive = DateTime.now();
      _spoke = true;
    }
    final phase = phaseOf(controller.state);
    final heard = controller.userCaption;
    if (phase == _lastPhase && heard == _lastHeard) return;
    _lastPhase = phase;
    _lastHeard = heard;
    unawaited(hud.show(phase, heard));
  }

  void _check() {
    final now = DateTime.now();
    if (now.difference(_started) >= maxDuration) {
      unawaited(end());
      return;
    }
    if (controller.state != VoiceState.idle) return; // something is happening
    final quiet = now.difference(_lastActive);
    if (quiet >= (_spoke ? idleTimeout : firstSpeechTimeout)) unawaited(end());
  }

  /// Ends the conversation (the panel's End button, or a timeout). Safe to call twice.
  Future<void> end() async {
    if (_done.isCompleted) return;
    _timer?.cancel();
    controller.removeListener(_onChange);
    try {
      await controller.stop();
    } catch (_) {}
    controller.dispose();
    await hud.hide();
    if (!_done.isCompleted) _done.complete();
  }
}
