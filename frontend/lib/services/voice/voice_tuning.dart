import 'package:shared_preferences/shared_preferences.dart';

/// How easily the microphone counts as speech. `high` hears a quiet voice or a far mic, `low` ignores a noisy room.
enum VoiceSensitivity { low, normal, high }

/// How long a silence ends your turn. `quick` answers sooner, `relaxed` waits for slow talkers.
enum VoicePause { quick, normal, relaxed }

/// The user's two voice choices. The server scales ITS settings by them (never replaces them), so `normal` is the
/// admin's default. Sent in `session.start` and, when changed mid-call, `session.update`.
class VoiceTuning {
  final VoiceSensitivity sensitivity;
  final VoicePause pause;
  const VoiceTuning({this.sensitivity = VoiceSensitivity.normal, this.pause = VoicePause.normal});

  VoiceTuning copyWith({VoiceSensitivity? sensitivity, VoicePause? pause}) =>
      VoiceTuning(sensitivity: sensitivity ?? this.sensitivity, pause: pause ?? this.pause);

  @override
  bool operator ==(Object other) =>
      other is VoiceTuning && other.sensitivity == sensitivity && other.pause == pause;
  @override
  int get hashCode => Object.hash(sensitivity, pause);
}

/// Remembers the choices on this device.
class VoiceTuningStore {
  static const _kSensitivity = 'voice.vad_sensitivity';
  static const _kPause = 'voice.vad_pause';

  static Future<VoiceTuning> load() async {
    try {
      final p = await SharedPreferences.getInstance();
      return VoiceTuning(
        sensitivity: _byName(VoiceSensitivity.values, p.getString(_kSensitivity), VoiceSensitivity.normal),
        pause: _byName(VoicePause.values, p.getString(_kPause), VoicePause.normal),
      );
    } catch (_) {
      return const VoiceTuning();
    }
  }

  static Future<void> save(VoiceTuning t) async {
    try {
      final p = await SharedPreferences.getInstance();
      await p.setString(_kSensitivity, t.sensitivity.name);
      await p.setString(_kPause, t.pause.name);
    } catch (_) {}
  }

  static T _byName<T extends Enum>(List<T> values, String? name, T fallback) {
    for (final v in values) {
      if (v.name == name) return v;
    }
    return fallback;
  }
}
