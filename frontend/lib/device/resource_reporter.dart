// lib/device/resource_reporter.dart
//
// Builds the `resources` / `profile` objects that ride on the heartbeat frame (wire contract v1: the backend
// keeps the latest sample and 5-minute aggregates). Figures come from the Android `pai/resources` channel, on a Linux
// desktop from `LinuxResourceProbe`; elsewhere (web, tests) every call returns null and nothing is sent. Never throws.
//
// The owner's `allow_resource_reporting` switch (default ON until the backend says otherwise) decides whether
// anything is attached at all. Only aggregate numbers leave the device: no app, file or process names.
import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';

import 'linux_resource_probe.dart';

class ResourceReporter {
  ResourceReporter({MethodChannel? channel, this.linux, DateTime Function()? clock, this.profileEvery = 30})
    : _channel = channel ?? const MethodChannel('pai/resources'),
      _clock = clock ?? DateTime.now;

  final MethodChannel _channel;

  /// Measures instead of the channel on a Linux desktop; null everywhere else.
  final LinuxResourceProbe? linux;
  final DateTime Function() _clock;

  /// Send the static profile again every N beats (and always on the first beat after a (re)connect).
  final int profileEvery;

  /// The owner's switch for this device. Default on; see [applySwitches].
  bool enabled = true;

  /// Heartbeat -> heartbeat_ack time of the last round trip, reported as network.rtt_ms.
  double? lastRttMs;

  int _beat = 0;

  /// Call when the socket (re)connects: the next beat carries the profile.
  void connectionStarted() => _beat = 0;

  /// Reads `allow_resource_reporting` out of a `device_switches` dict (connected / device.switches frames).
  void applySwitches(Object? switches) {
    if (switches is Map && switches['allow_resource_reporting'] is bool) {
      enabled = switches['allow_resource_reporting'] as bool;
    }
  }

  /// The extra heartbeat fields (`resources`, maybe `profile`), or an empty map when sharing is off or the
  /// platform cannot measure.
  Future<Map<String, dynamic>> heartbeatFields() async {
    if (!enabled) return const {};
    final sample = await readSample();
    if (sample == null) return const {};
    final out = <String, dynamic>{'resources': sample};
    if (_beat % profileEvery == 0) {
      final p = await profile();
      if (p != null) out['profile'] = p;
    }
    _beat++;
    return out;
  }

  /// One sample per the contract, or null when unavailable.
  @visibleForTesting
  Future<Map<String, dynamic>?> readSample() async {
    final raw = await _call('sample');
    if (raw == null) return null;
    final network = _map(raw['network']) ?? <String, dynamic>{};
    final rtt = lastRttMs;
    if (rtt != null) network['rtt_ms'] = rtt;
    final out = <String, dynamic>{'v': 1, 'sampled_at': _clock().toUtc().toIso8601String(), 'gpus': _list(raw['gpus'])};
    void put(String k, Object? v) {
      if (v != null) out[k] = v;
    }

    put('cpu', _map(raw['cpu']));
    put('memory', _map(raw['memory']));
    put('disk', _map(raw['disk']));
    put('network', network.isEmpty ? null : network);
    put('battery', _map(raw['battery']));
    put('thermal', raw['thermal'] is String ? raw['thermal'] : null);
    put('pai', _map(raw['pai']));
    return out;
  }

  /// The static profile, or null when unavailable.
  Future<Map<String, dynamic>?> profile() async {
    final raw = await _call('profile');
    if (raw == null) return null;
    return {
      'cpu_model': raw['cpu_model'] is String ? raw['cpu_model'] : null,
      'cores': raw['cores'],
      'ram_total': raw['ram_total'],
      'disk_total': raw['disk_total'],
      'gpus': _list(raw['gpus']),
      'has_battery': raw['has_battery'] == true,
      'os': raw['os'],
    };
  }

  Future<Map<String, dynamic>?> _call(String method) async {
    try {
      final probe = linux;
      if (probe != null) return method == 'sample' ? await probe.sample() : await probe.profile();
      return _map(await _channel.invokeMethod<Object?>(method));
    } on MissingPluginException {
      return null; // no probe on this platform
    } catch (e) {
      debugPrint('[ResourceReporter] $method failed: $e');
      return null;
    }
  }

  static List<dynamic> _list(Object? v) => v is List ? v : const <dynamic>[];

  static Map<String, dynamic>? _map(Object? v) {
    if (v is! Map) return null;
    return {for (final e in v.entries) e.key.toString(): e.value};
  }
}
