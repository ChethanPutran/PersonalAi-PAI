import 'package:flutter/foundation.dart';

import '../core/api/api_client.dart';
import 'remote_access.dart';

/// One device's three owner switches as the Devices page shows them: install plugins, run capabilities (both
/// `allow_remote_*`, `/devices/{id}/remote-access`) and the terminal (`/devices/{id}/terminal-access`).
@immutable
class DeviceSwitches {
  const DeviceSwitches({this.install = false, this.invoke = false, this.terminal = false});

  final bool install;
  final bool invoke;
  final bool terminal;

  /// Everything off: the answer before the server has told us (fail closed).
  static const none = DeviceSwitches();

  DeviceSwitches copyWith({bool? install, bool? invoke, bool? terminal}) => DeviceSwitches(
    install: install ?? this.install,
    invoke: invoke ?? this.invoke,
    terminal: terminal ?? this.terminal,
  );

  @override
  bool operator ==(Object other) =>
      other is DeviceSwitches && other.install == install && other.invoke == invoke && other.terminal == terminal;

  @override
  int get hashCode => Object.hash(install, invoke, terminal);
}

/// Which of the three switches.
enum DeviceSwitch { install, invoke, terminal }

/// Reads and changes any of the user's devices' switches. The owner-only routes refuse someone else's device; the
/// value shown after a change is the one the server returns, never the one asked for.
abstract class DeviceSwitchesApi {
  Future<DeviceSwitches> load(String deviceId);
  Future<DeviceSwitches> set(String deviceId, DeviceSwitch which, bool allow, DeviceSwitches current);
}

/// The REST implementation.
class HttpDeviceSwitchesApi implements DeviceSwitchesApi {
  HttpDeviceSwitchesApi(this.api);
  final ApiClient api;

  static bool _terminal(Object? raw) => raw is Map && raw['allow_terminal'] == true;

  @override
  Future<DeviceSwitches> load(String deviceId) async {
    final (remote, terminal) = await (
      api.get('/devices/$deviceId/remote-access'),
      api.get('/devices/$deviceId/terminal-access'),
    ).wait;
    final r = RemoteAccess.fromJson(remote);
    return DeviceSwitches(install: r.install, invoke: r.invoke, terminal: _terminal(terminal));
  }

  @override
  Future<DeviceSwitches> set(String deviceId, DeviceSwitch which, bool allow, DeviceSwitches current) async {
    switch (which) {
      case DeviceSwitch.terminal:
        final raw = await api.put('/devices/$deviceId/terminal-access', {'allow_terminal': allow});
        return current.copyWith(terminal: _terminal(raw));
      case DeviceSwitch.install || DeviceSwitch.invoke:
        final key = which == DeviceSwitch.install ? 'allow_remote_install' : 'allow_remote_invoke';
        final r = RemoteAccess.fromJson(await api.put('/devices/$deviceId/remote-access', {key: allow}));
        return current.copyWith(install: r.install, invoke: r.invoke);
    }
  }
}
