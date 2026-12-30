import 'dart:async';
import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:flutter/scheduler.dart';
import 'package:flutter/services.dart';
import 'package:flutter/widgets.dart';

import 'voice_captions.dart';
import 'voice_controller.dart';
import 'voice_events.dart';

/// A voice call that outlives the voice screen (PAI-FE-012).
///
/// Leaving the voice screen (back, the close chevron, another tab) no longer ends the conversation: the call keeps its
/// [VoiceController] here, a floating bubble shows it above every screen, and tapping the bubble returns to the
/// voice screen. Only End (on the screen, the bubble or the notification) stops it, which releases the microphone and
/// the socket. On Android the call also owns a microphone foreground service while it runs, so it keeps listening
/// with the app in the background, and a bubble over other apps when the user allowed that.
class VoiceCall extends ChangeNotifier with WidgetsBindingObserver {
  VoiceCall({VoiceCallBackground? background, bool observeLifecycle = true})
    : background = background ?? VoiceCallBackground.forPlatform() {
    this.background.onEnd = () => unawaited(end());
    this.background.onOpen = () => onOpenScreen?.call();
    if (observeLifecycle) WidgetsBinding.instance.addObserver(this);
    _observing = observeLifecycle;
  }

  final VoiceCallBackground background;
  bool _observing = false;

  /// Opens the voice screen for the running call (set by the app, which owns the navigator).
  VoidCallback? onOpenScreen;

  VoiceController? _controller;
  int _screens = 0; // voice screens showing this call (a screen pushed over another counts twice)
  bool _inBackground = false;
  String _lastStatus = '';

  /// The running call's controller, or null when there is no call.
  VoiceController? get controller => _controller;

  bool get active => _controller != null;

  /// The app is not in front (another app, the home screen, a locked phone).
  bool get inBackground => _inBackground;

  /// Whether a voice screen of this call is on screen (then the bubble hides).
  bool get screenVisible => _screens > 0;

  /// Starts a call with [create], or returns the one already running (a second Talk tap returns to it).
  Future<VoiceController> begin(VoiceController Function() create) async {
    final existing = _controller;
    if (existing != null) return existing;
    final c = create();
    _controller = c;
    c.addListener(_onChange);
    _changed();
    await c.start();
    if (_controller != c) return c; // ended while starting
    if (c.error != null && !c.active) {
      // The microphone or the connection failed before anything began: keep it on the screen so the user sees why,
      // but do not hold a foreground service for a call that never started.
      return c;
    }
    await background.start(statusText(c));
    return c;
  }

  /// Ends the call: microphone, socket, background service and bubble are all released.
  Future<void> end() async {
    final c = _controller;
    if (c == null) return;
    _controller = null;
    c.removeListener(_onChange);
    _lastStatus = '';
    _changed();
    await background.stop();
    await c.stop();
    c.dispose();
  }

  /// The voice screen of this call appeared / went away.
  void screenShown() {
    _screens++;
    _changed();
  }

  void screenHidden() {
    if (_screens > 0) _screens--;
    _changed();
  }

  void _onChange() {
    final c = _controller;
    if (c == null) return;
    if (!c.running && !screenVisible) {
      // The session ended on its own (fatal error, the server closed it) while nobody was looking: nothing to return to.
      unawaited(end());
      return;
    }
    final text = statusText(c);
    if (text != _lastStatus) {
      _lastStatus = text;
      unawaited(background.update(text, phase: phaseOf(c)));
    }
    _changed();
  }

  /// Screens report themselves from initState / dispose, which run inside a build: tell listeners after that frame.
  void _changed() {
    final binding = SchedulerBinding.instance;
    if (binding.schedulerPhase == SchedulerPhase.persistentCallbacks) {
      if (_notifyScheduled) return;
      _notifyScheduled = true;
      binding.addPostFrameCallback((_) {
        _notifyScheduled = false;
        if (!_disposed) notifyListeners();
      });
    } else {
      notifyListeners();
    }
  }

  bool _notifyScheduled = false;
  bool _disposed = false;

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    final away = state == AppLifecycleState.paused || state == AppLifecycleState.hidden;
    if (state == AppLifecycleState.resumed) {
      if (_inBackground) unawaited(background.hideBubble());
      _inBackground = false;
      if (active) _changed();
    } else if (away && !_inBackground) {
      _inBackground = true;
      if (active) {
        unawaited(background.showBubble());
        _changed();
      }
    }
  }

  /// listening | thinking | speaking | muted, for the bubble and the notification.
  static String phaseOf(VoiceController c) {
    if (c.muted) return 'muted';
    return switch (c.state) {
      VoiceState.thinking => 'thinking',
      VoiceState.speaking => 'speaking',
      _ => 'listening',
    };
  }

  static const approvalText = 'Waiting for your approval';

  /// One line for the notification and the bubble: the state, then the newest caption.
  static String statusText(VoiceController c) {
    if (c.approvals.isNotEmpty) return approvalText;
    final phase = switch (phaseOf(c)) {
      'muted' => 'Muted',
      'thinking' => 'PAI is thinking',
      'speaking' => 'PAI is speaking',
      _ => 'Listening',
    };
    final line = c.captions.latest;
    if (line == null) return phase;
    final who = line.speaker == VoiceSpeaker.user ? 'You' : 'PAI';
    return '$phase · $who: ${line.text}';
  }

  @override
  void dispose() {
    _disposed = true;
    if (_observing) WidgetsBinding.instance.removeObserver(this);
    final c = _controller;
    _controller = null;
    if (c != null) {
      c.removeListener(_onChange);
      unawaited(background.stop());
      c.dispose();
    }
    super.dispose();
  }
}

/// What keeps a call alive outside the app: on Android a microphone foreground service with an ongoing
/// notification (End, tap to return) and, when the user allowed "Display over other apps", a bubble over other apps.
abstract class VoiceCallBackground {
  factory VoiceCallBackground.forPlatform() =>
      !kIsWeb && Platform.isAndroid ? AndroidVoiceCallBackground() : const NoVoiceCallBackground();

  /// The user tapped End on the notification or the bubble over other apps.
  set onEnd(VoidCallback? callback);

  /// The user tapped the notification or the bubble over other apps: show the voice screen.
  set onOpen(VoidCallback? callback);

  Future<void> start(String text);
  Future<void> update(String text, {required String phase});
  Future<void> stop();

  /// Shows / hides the bubble over other apps (does nothing without the permission).
  Future<void> showBubble();
  Future<void> hideBubble();

  /// The user tapped Allow once / Deny on the approval shown over other apps.
  set onApproval(void Function(String taskId, bool allow)? callback);

  /// Asks for an approval outside the app: a pop-up over other apps, or a notification that opens PAI when that is
  /// not allowed. True when the pop-up is what the user sees. [error] says why the last answer did not count.
  Future<bool> showApproval(OutsideApproval approval, {String? error});
  Future<void> hideApproval();

  /// Whether the bubble over other apps can be shown, and asking for it (opens Android's settings page).
  bool get supportsOverlay;
  Future<bool> canDrawOverlays();
  Future<void> requestOverlay();
}

/// The words of an approval as the pop-up over other apps shows them (the server's masked summary, never raw values).
@immutable
class OutsideApproval {
  const OutsideApproval({
    required this.taskId,
    required this.title,
    required this.detail,
    required this.risk,
    this.warning = '',
  });

  final String taskId;
  final String title;
  final String detail;
  final String risk;
  final String warning;

  Map<String, Object?> toMap() => {
    'taskId': taskId,
    'title': title,
    'detail': detail,
    'risk': risk,
    'warning': warning,
  };
}

class NoVoiceCallBackground implements VoiceCallBackground {
  const NoVoiceCallBackground();
  @override
  set onEnd(VoidCallback? callback) {}
  @override
  set onOpen(VoidCallback? callback) {}
  @override
  Future<void> start(String text) async {}
  @override
  Future<void> update(String text, {required String phase}) async {}
  @override
  Future<void> stop() async {}
  @override
  Future<void> showBubble() async {}
  @override
  Future<void> hideBubble() async {}
  @override
  set onApproval(void Function(String taskId, bool allow)? callback) {}
  @override
  Future<bool> showApproval(OutsideApproval approval, {String? error}) async => false;
  @override
  Future<void> hideApproval() async {}
  @override
  bool get supportsOverlay => false;
  @override
  Future<bool> canDrawOverlays() async => false;
  @override
  Future<void> requestOverlay() async {}
}

/// android/.../voice/VoiceCallService.kt over the `pai/voice_call` channel.
class AndroidVoiceCallBackground implements VoiceCallBackground {
  AndroidVoiceCallBackground([MethodChannel? channel]) : _channel = channel ?? const MethodChannel(channelName) {
    _channel.setMethodCallHandler((call) async {
      switch (call.method) {
        case 'end':
          _onEnd?.call();
        case 'open':
          _onOpen?.call();
        case 'approval':
          final a = call.arguments;
          if (a is Map && a['taskId'] is String) _onApproval?.call(a['taskId'] as String, a['allow'] == true);
      }
      return null;
    });
  }

  static const channelName = 'pai/voice_call';
  final MethodChannel _channel;
  VoidCallback? _onEnd;
  VoidCallback? _onOpen;
  void Function(String taskId, bool allow)? _onApproval;

  @override
  set onEnd(VoidCallback? callback) => _onEnd = callback;
  @override
  set onOpen(VoidCallback? callback) => _onOpen = callback;

  Future<T?> _call<T>(String method, [Map<String, Object?>? args]) async {
    try {
      return await _channel.invokeMethod<T>(method, args);
    } on PlatformException catch (e) {
      debugPrint('[VoiceCall] $method failed: ${e.message}');
      return null;
    } on MissingPluginException {
      return null;
    }
  }

  @override
  Future<void> start(String text) => _call<void>('start', {'text': text});
  @override
  Future<void> update(String text, {required String phase}) => _call<void>('update', {'text': text, 'phase': phase});
  @override
  Future<void> stop() => _call<void>('stop');
  @override
  Future<void> showBubble() => _call<void>('showBubble');
  @override
  Future<void> hideBubble() => _call<void>('hideBubble');
  @override
  set onApproval(void Function(String taskId, bool allow)? callback) => _onApproval = callback;
  @override
  Future<bool> showApproval(OutsideApproval approval, {String? error}) async =>
      (await _call<bool>('showApproval', {...approval.toMap(), 'error': error})) ?? false;
  @override
  Future<void> hideApproval() => _call<void>('hideApproval');
  @override
  bool get supportsOverlay => true;
  @override
  Future<bool> canDrawOverlays() async => (await _call<bool>('canDrawOverlays')) ?? false;
  @override
  Future<void> requestOverlay() => _call<void>('requestOverlay');
}
