// lib/cloud_server/cloud_server.dart
//
// The user's PAI-managed cloud server (backend: `/servers/*`, `pai.managed_servers`): one container per user that runs
// `pai-device`, so heavy tasks can run somewhere stronger than the phone. The backend pushes every change as a
// `managed_server.update` frame (no polling); a slow poll only covers a missed frame while something is changing.
import 'dart:async';

import 'package:flutter/foundation.dart';

import '../core/api/api_client.dart';

/// Statuses in which the server is changing by itself: buttons wait, the card shows progress.
const kCloudServerBusyStatuses = {'creating', 'starting', 'stopping', 'destroying'};

@immutable
class CloudResources {
  const CloudResources({required this.cpus, required this.memoryMb, required this.diskGb});
  final double cpus;
  final int memoryMb;
  final int diskGb;

  static CloudResources? tryParse(Object? raw) {
    if (raw is! Map) return null;
    final cpus = raw['cpus'], mem = raw['memory_mb'], disk = raw['disk_gb'];
    if (cpus is! num || mem is! num || disk is! num) return null;
    return CloudResources(cpus: cpus.toDouble(), memoryMb: mem.toInt(), diskGb: disk.toInt());
  }

  String get label {
    final c = cpus == cpus.roundToDouble() ? cpus.toInt().toString() : cpus.toString();
    final ram = memoryMb % 1024 == 0 ? '${memoryMb ~/ 1024} GB' : '$memoryMb MB';
    return '$c CPU · $ram RAM · $diskGb GB disk';
  }
}

@immutable
class CloudServer {
  const CloudServer({
    required this.id,
    required this.name,
    required this.status,
    required this.deviceId,
    required this.preset,
    required this.idleTimeoutMinutes,
    this.statusReason,
    this.error,
    this.resources,
    this.deviceOnline = false,
    this.lastActiveAt,
    this.createdAt,
    this.usedHours = 0,
    this.limitHours,
  });

  final String id;
  final String name;
  final String status; // creating | starting | running | stopping | stopped | failed | destroying
  final String? statusReason; // idle | user | lost | ...
  final String? error;
  final String deviceId;
  final String preset;
  final CloudResources? resources;
  final int idleTimeoutMinutes;
  final bool deviceOnline;
  final DateTime? lastActiveAt;
  final DateTime? createdAt;
  /// Hours the server ran this month, and the monthly limit (null = no limit).
  final double usedHours;
  final double? limitHours;

  bool get quotaExceeded => limitHours != null && usedHours >= limitHours!;

  bool get isBusy => kCloudServerBusyStatuses.contains(status);
  bool get isRunning => status == 'running';
  bool get canStart => status == 'stopped' || status == 'failed';
  bool get canStop => status == 'running';
  bool get canRemove => status != 'destroying';

  /// One plain sentence for the card.
  String get statusLabel => switch (status) {
        'creating' => 'Creating…',
        'starting' => 'Starting…',
        'running' => deviceOnline ? 'Running' : 'Running, connecting…',
        'stopping' => 'Stopping…',
        'stopped' => statusReason == 'idle' ? 'Stopped (it was idle)' : 'Stopped',
        'failed' => 'Failed',
        'destroying' => 'Removing…',
        _ => status,
      };

  /// Null when [raw] is not a usable server (no id / device): dropped, never guessed at.
  static CloudServer? tryParse(Object? raw) {
    if (raw is! Map) return null;
    final id = raw['id'], device = raw['device_id'];
    if (id is! String || id.isEmpty || device is! String || device.isEmpty) return null;
    return CloudServer(
      id: id,
      name: raw['name'] is String && (raw['name'] as String).isNotEmpty ? raw['name'] as String : 'Cloud server',
      status: raw['status'] is String ? raw['status'] as String : 'stopped',
      statusReason: raw['status_reason'] as String?,
      error: raw['error'] as String?,
      deviceId: device,
      preset: raw['preset'] is String ? raw['preset'] as String : '',
      resources: CloudResources.tryParse(raw['resources']),
      idleTimeoutMinutes: raw['idle_timeout_minutes'] is int ? raw['idle_timeout_minutes'] as int : 30,
      deviceOnline: raw['device_online'] == true,
      lastActiveAt: raw['last_active_at'] is String ? DateTime.tryParse(raw['last_active_at'] as String) : null,
      createdAt: raw['created_at'] is String ? DateTime.tryParse(raw['created_at'] as String) : null,
      usedHours: raw['usage'] is Map && (raw['usage'] as Map)['used_hours'] is num ? ((raw['usage'] as Map)['used_hours'] as num).toDouble() : 0,
      limitHours: raw['usage'] is Map && (raw['usage'] as Map)['limit_hours'] is num ? ((raw['usage'] as Map)['limit_hours'] as num).toDouble() : null,
    );
  }
}

/// What the create form offers (`GET /servers/options`).
@immutable
class CloudServerOptions {
  const CloudServerOptions({
    required this.presets,
    required this.defaultPreset,
    required this.idleDefault,
    required this.idleMin,
    required this.idleMax,
    required this.defaults,
  });
  final Map<String, CloudResources> presets;
  final String defaultPreset;
  final int idleDefault, idleMin, idleMax;
  final CloudSwitches defaults;

  /// Null when the feature is off or the answer is unusable.
  static CloudServerOptions? tryParse(Object? raw) {
    if (raw is! Map || raw['enabled'] != true) return null;
    final p = raw['presets'];
    if (p is! Map) return null;
    final presets = <String, CloudResources>{};
    p.forEach((k, v) {
      final r = CloudResources.tryParse(v);
      if (k is String && r != null) presets[k] = r;
    });
    if (presets.isEmpty) return null;
    final idle = raw['idle_timeout'] is Map ? raw['idle_timeout'] as Map : const {};
    final def = raw['default_preset'] is String && presets.containsKey(raw['default_preset'])
        ? raw['default_preset'] as String
        : presets.keys.first;
    return CloudServerOptions(
      presets: presets,
      defaultPreset: def,
      idleDefault: idle['default'] is int ? idle['default'] as int : 30,
      idleMin: idle['min'] is int ? idle['min'] as int : 5,
      idleMax: idle['max'] is int ? idle['max'] as int : 1440,
      defaults: CloudSwitches.fromJson(raw['defaults'], fallback: const CloudSwitches()),
    );
  }

  /// Auto-stop choices within the server's range (the default always included).
  List<int> get idleChoices {
    final all = {...const [15, 30, 60, 120, 240, 480, 1440], idleDefault}.where((m) => m >= idleMin && m <= idleMax).toList()..sort();
    return all.isEmpty ? [idleDefault] : all;
  }
}

/// What the owner lets happen on the server. These are the device's own switches (the same ones as on any device).
@immutable
class CloudSwitches {
  const CloudSwitches({
    this.remoteInstall = true,
    this.remoteInvoke = true,
    this.terminal = false,
    this.logStreaming = false,
  });
  final bool remoteInstall, remoteInvoke, terminal, logStreaming;

  factory CloudSwitches.fromJson(Object? raw, {required CloudSwitches fallback}) {
    if (raw is! Map) return fallback;
    bool pick(String k, bool d) => raw[k] is bool ? raw[k] as bool : d;
    return CloudSwitches(
      remoteInstall: pick('allow_remote_install', fallback.remoteInstall),
      remoteInvoke: pick('allow_remote_invoke', fallback.remoteInvoke),
      terminal: pick('allow_terminal', fallback.terminal),
      logStreaming: pick('allow_log_streaming', fallback.logStreaming),
    );
  }

  CloudSwitches copyWith({bool? remoteInstall, bool? remoteInvoke, bool? terminal, bool? logStreaming}) => CloudSwitches(
        remoteInstall: remoteInstall ?? this.remoteInstall,
        remoteInvoke: remoteInvoke ?? this.remoteInvoke,
        terminal: terminal ?? this.terminal,
        logStreaming: logStreaming ?? this.logStreaming,
      );

  Map<String, bool> toBody() => {
        'allow_remote_install': remoteInstall,
        'allow_remote_invoke': remoteInvoke,
        'allow_terminal': terminal,
        'allow_log_streaming': logStreaming,
      };

  @override
  bool operator ==(Object other) =>
      other is CloudSwitches &&
      other.remoteInstall == remoteInstall &&
      other.remoteInvoke == remoteInvoke &&
      other.terminal == terminal &&
      other.logStreaming == logStreaming;

  @override
  int get hashCode => Object.hash(remoteInstall, remoteInvoke, terminal, logStreaming);
}

/// A plain sentence for a failed call (the backend sends `{detail: {code, message}}`).
String cloudServerErrorMessage(Object e) {
  if (e is ApiException) {
    final b = e.body;
    final detail = b is Map ? b['detail'] : null;
    if (detail is Map && detail['message'] != null) return detail['message'].toString();
    if (detail is String && detail.isNotEmpty) return detail;
    return 'The server refused (${e.statusCode}).';
  }
  return 'Could not reach the server.';
}

class CloudServerController extends ChangeNotifier {
  CloudServerController({required this.api, this.pollEvery = const Duration(seconds: 5)});

  final ApiClient api;
  final Duration pollEvery;

  bool _loaded = false;
  bool _enabled = false;
  CloudServer? _server;
  CloudServerOptions? _options;
  CloudSwitches? _switches; // the server device's switches, once read
  bool _working = false; // a request of ours is in flight
  String? _error;
  Timer? _poll;
  bool _disposed = false;

  bool get loaded => _loaded;

  /// False when this PAI does not offer cloud servers (the section is then hidden).
  bool get enabled => _enabled;
  CloudServer? get server => _server;
  CloudServerOptions? get options => _options;
  CloudSwitches? get switches => _switches;
  bool get working => _working;
  String? get error => _error;

  void clearError() {
    if (_error == null) return;
    _error = null;
    _changed();
  }

  void _changed() {
    if (!_disposed) notifyListeners();
  }

  Future<void> refresh() async {
    try {
      final me = await api.get('/servers/me');
      _enabled = me is Map && me['enabled'] == true;
      _server = _enabled ? CloudServer.tryParse(me is Map ? me['server'] : null) : null;
      if (_enabled) {
        _options ??= CloudServerOptions.tryParse(await api.get('/servers/options'));
        if (_server != null) await _loadSwitches(_server!.deviceId);
      }
      _error = null;
    } catch (e) {
      debugPrint('[CloudServer] refresh failed: $e');
      _error = cloudServerErrorMessage(e);
    }
    _loaded = true;
    _schedulePoll();
    _changed();
  }

  /// A `managed_server.update` frame's `server` view. A `destroyed` status means the record is gone.
  void apply(Object? view) {
    if (view is! Map) return;
    if (view['status'] == 'destroyed') {
      if (_server?.id == view['id']) {
        _server = null;
        _switches = null;
        _schedulePoll();
        _changed();
      }
      return;
    }
    final next = CloudServer.tryParse(view);
    if (next == null) return;
    final first = _server == null || _server!.deviceId != next.deviceId;
    _server = next;
    _enabled = true;
    _loaded = true;
    if (first) unawaited(_loadSwitches(next.deviceId).then((_) => _changed()));
    _schedulePoll();
    _changed();
  }

  void reset() {
    _poll?.cancel();
    _loaded = _enabled = _working = false;
    _server = null;
    _options = null;
    _switches = null;
    _error = null;
    _changed();
  }

  // ---- actions --------------------------------------------------------------------------------------------

  Future<bool> create({
    required String name,
    required String preset,
    required int idleTimeoutMinutes,
    required CloudSwitches switches,
  }) =>
      _act(() async {
        final r = await api.post('/servers', {
          'name': name.trim(),
          'preset': preset,
          'idle_timeout_minutes': idleTimeoutMinutes,
          ...switches.toBody(),
        });
        _server = CloudServer.tryParse(r is Map ? r['server'] : null) ?? _server;
        _switches = switches;
      });

  Future<bool> start() => _act(() async => _take(await api.post('/servers/me/start', {})));
  Future<bool> stop() => _act(() async => _take(await api.post('/servers/me/stop', {})));
  Future<bool> remove() => _act(() async => api.delete('/servers/me'));

  Future<bool> update({String? name, int? idleTimeoutMinutes}) => _act(() async {
        _take(await api.patch('/servers/me', {
          'name': ?name,
          'idle_timeout_minutes': ?idleTimeoutMinutes,
        }));
      });

  Future<String?> logs({int tail = 100}) async {
    try {
      final r = await api.get('/servers/me/logs', query: {'tail': '$tail'});
      return r is Map && r['logs'] is String ? r['logs'] as String : '';
    } catch (e) {
      _error = cloudServerErrorMessage(e);
      _changed();
      return null;
    }
  }

  /// Change ONE of the server device's switches (the usual owner-only device routes).
  Future<bool> setSwitch(String which, bool value) async {
    final s = _server, cur = _switches;
    if (s == null || cur == null) return false;
    final before = cur;
    _switches = switch (which) {
      'install' => cur.copyWith(remoteInstall: value),
      'invoke' => cur.copyWith(remoteInvoke: value),
      'terminal' => cur.copyWith(terminal: value),
      _ => cur.copyWith(logStreaming: value),
    };
    _error = null;
    _changed();
    try {
      switch (which) {
        case 'install':
          await api.put('/devices/${s.deviceId}/remote-access', {'allow_remote_install': value});
        case 'invoke':
          await api.put('/devices/${s.deviceId}/remote-access', {'allow_remote_invoke': value});
        case 'terminal':
          await api.put('/devices/${s.deviceId}/terminal-access', {'allow_terminal': value});
        default:
          await api.put('/devices/${s.deviceId}/log-streaming', {'allow_log_streaming': value});
      }
      return true;
    } catch (e) {
      _switches = before; // the server did not accept it: show what is really set
      _error = cloudServerErrorMessage(e);
      _changed();
      return false;
    }
  }

  // ---- internals ------------------------------------------------------------------------------------------

  void _take(Object? r) {
    final s = CloudServer.tryParse(r is Map ? r['server'] : null);
    if (s != null) _server = s;
  }

  Future<bool> _act(Future<void> Function() body) async {
    if (_working) return false;
    _working = true;
    _error = null;
    _changed();
    try {
      await body();
      if (_server != null && _switches == null) await _loadSwitches(_server!.deviceId);
      return true;
    } catch (e) {
      _error = cloudServerErrorMessage(e);
      return false;
    } finally {
      _working = false;
      _schedulePoll();
      _changed();
    }
  }

  Future<void> _loadSwitches(String deviceId) async {
    try {
      final ra = await api.get('/devices/$deviceId/remote-access');
      final term = await api.get('/devices/$deviceId/terminal-access');
      final log = await api.get('/devices/$deviceId/log-streaming');
      _switches = CloudSwitches(
        remoteInstall: ra is Map && ra['allow_remote_install'] == true,
        remoteInvoke: ra is Map && ra['allow_remote_invoke'] == true,
        terminal: term is Map && term['allow_terminal'] == true,
        logStreaming: log is Map && log['allow_log_streaming'] == true,
      );
    } catch (e) {
      debugPrint('[CloudServer] switches not loaded: $e');
    }
  }

  /// Frames are the main signal; this only catches a missed one while the server is changing.
  void _schedulePoll() {
    _poll?.cancel();
    if (_disposed || _server == null || !_server!.isBusy) return;
    _poll = Timer(pollEvery, () async {
      await refresh();
    });
  }

  @override
  void dispose() {
    _disposed = true;
    _poll?.cancel();
    super.dispose();
  }
}
