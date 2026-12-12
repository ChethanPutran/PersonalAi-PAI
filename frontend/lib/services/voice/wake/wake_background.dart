import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';

/// Android's microphone foreground service (android/.../wake/WakeWordService.kt): while it runs, the app may keep using the
/// microphone in the background, which is what lets the wake word be heard with the screen off or another app open.
/// It records nothing; it shows a notification ("Listening for your wake word", with a Turn off button).
abstract class WakeBackground {
  /// Whether this platform has such a service.
  bool get available;

  /// Starts it (the app must be visible: Android refuses a microphone service started from the background). False if refused.
  Future<bool> start(String text);

  /// Changes the notification text (what the voice turn is doing).
  Future<void> update(String text);

  Future<void> stop();

  /// The user tapped "Turn off" on the notification.
  set onTurnedOff(void Function()? callback);
}

class NoWakeBackground implements WakeBackground {
  const NoWakeBackground();
  @override
  bool get available => false;
  @override
  Future<bool> start(String text) async => false;
  @override
  Future<void> update(String text) async {}
  @override
  Future<void> stop() async {}
  @override
  set onTurnedOff(void Function()? callback) {}
}

class AndroidWakeBackground implements WakeBackground {
  AndroidWakeBackground([MethodChannel? channel]) : _channel = channel ?? const MethodChannel('pai/wake_service') {
    _channel.setMethodCallHandler((call) async {
      if (call.method == 'turnedOff') _onTurnedOff?.call();
      return null;
    });
  }

  final MethodChannel _channel;
  void Function()? _onTurnedOff;

  static bool get platformAvailable => !kIsWeb && Platform.isAndroid;

  @override
  bool get available => platformAvailable;

  @override
  set onTurnedOff(void Function()? callback) => _onTurnedOff = callback;

  @override
  Future<bool> start(String text) async {
    try {
      return (await _channel.invokeMethod<bool>('start', {'text': text})) ?? false;
    } catch (_) {
      return false;
    }
  }

  @override
  Future<void> update(String text) async {
    try {
      await _channel.invokeMethod<void>('update', {'text': text});
    } catch (_) {}
  }

  @override
  Future<void> stop() async {
    try {
      await _channel.invokeMethod<void>('stop');
    } catch (_) {}
  }
}
