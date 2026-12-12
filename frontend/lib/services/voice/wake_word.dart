import 'package:flutter/foundation.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../../core/api/api_client.dart';

/// One word the app can offer. `builtin` words are openWakeWord's pretrained ones; `custom` words are models an admin
/// trained and added on the server (`formats` = the files the server can send).
class WakeWordInfo {
  final String id;
  final String label;
  final String phrase;
  final bool custom;
  final List<String> formats;
  const WakeWordInfo({
    required this.id,
    required this.label,
    required this.phrase,
    this.custom = false,
    this.formats = const [],
  });

  factory WakeWordInfo.fromJson(Map<String, dynamic> j) => WakeWordInfo(
        id: j['id'] as String,
        label: (j['label'] ?? j['id']) as String,
        phrase: (j['phrase'] ?? j['label'] ?? j['id']) as String,
        custom: j['kind'] == 'custom',
        formats: [for (final f in (j['formats'] as List? ?? const [])) f as String],
      );
}

/// A user's request for a phrase of their own. status: open | done | rejected.
class WakeWordRequest {
  final String id;
  final String phrase;
  final String status;
  final String note;
  const WakeWordRequest({required this.id, required this.phrase, required this.status, this.note = ''});

  factory WakeWordRequest.fromJson(Map<String, dynamic> j) => WakeWordRequest(
        id: j['id'] as String,
        phrase: j['phrase'] as String,
        status: (j['status'] ?? 'open') as String,
        note: (j['note'] ?? '') as String,
      );
}

class WakeWordCatalog {
  final bool enabled;
  final List<WakeWordInfo> words;
  final List<WakeWordRequest> requests;
  const WakeWordCatalog({this.enabled = false, this.words = const [], this.requests = const []});

  factory WakeWordCatalog.fromJson(Map<String, dynamic> j) => WakeWordCatalog(
        enabled: j['enabled'] == true,
        words: [for (final w in (j['words'] as List? ?? const [])) WakeWordInfo.fromJson(w as Map<String, dynamic>)],
        requests: [
          for (final r in (j['requests'] as List? ?? const [])) WakeWordRequest.fromJson(r as Map<String, dynamic>)
        ],
      );
}

/// The words offered by the server, and requests for a custom one.
class WakeWordService {
  final ApiClient api;
  WakeWordService(this.api);

  Future<WakeWordCatalog> load() async =>
      WakeWordCatalog.fromJson(await api.get('/voice/wake-words') as Map<String, dynamic>);

  /// Throws [ApiException] (422) with the server's reason when the phrase is not acceptable.
  Future<WakeWordRequest> request(String phrase) async => WakeWordRequest.fromJson(
      await api.post('/voice/wake-words/requests', {'phrase': phrase}) as Map<String, dynamic>);
}

/// This device's choice. Detection is per device (it needs this device's microphone), so it is kept here.
class WakeWordChoice {
  final bool enabled;
  final String? wordId;
  const WakeWordChoice({this.enabled = false, this.wordId});
  WakeWordChoice copyWith({bool? enabled, String? wordId}) =>
      WakeWordChoice(enabled: enabled ?? this.enabled, wordId: wordId ?? this.wordId);
}

class WakeWordChoiceStore {
  static const _kEnabled = 'voice.wake_enabled';
  static const _kWord = 'voice.wake_word';

  /// Bumped on every save so a running detector can follow the user's change at once.
  static final ValueNotifier<int> changes = ValueNotifier<int>(0);

  static Future<WakeWordChoice> load() async {
    try {
      final p = await SharedPreferences.getInstance();
      return WakeWordChoice(enabled: p.getBool(_kEnabled) ?? false, wordId: p.getString(_kWord));
    } catch (_) {
      return const WakeWordChoice();
    }
  }

  static Future<void> save(WakeWordChoice c) async {
    try {
      final p = await SharedPreferences.getInstance();
      await p.setBool(_kEnabled, c.enabled);
      if (c.wordId != null) await p.setString(_kWord, c.wordId!);
      changes.value++;
    } catch (_) {}
  }
}

/// What listens for the wake word on this device. The openWakeWord runtime (ONNX/TFLite on the microphone) is the next
/// step; until a detector is available [supported] is false and the settings say so instead of pretending to listen.
abstract class WakeWordDetector {
  bool get supported;

  /// Starts listening for [word]; [onDetected] fires once per detection. Audio never leaves the device.
  Future<void> start(WakeWordInfo word, void Function() onDetected);
  Future<void> stop();
}

class UnavailableWakeWordDetector implements WakeWordDetector {
  const UnavailableWakeWordDetector();
  @override
  bool get supported => false;
  @override
  Future<void> start(WakeWordInfo word, void Function() onDetected) async {}
  @override
  Future<void> stop() async {}
}
