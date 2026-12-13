import 'package:flutter/foundation.dart';

import '../plugins/builtin_plugins.dart';
import '../plugins/plugin_manager.dart';

/// Whether the user can use a plugin right now: a built-in plugin they switched on, or a device plugin that is enabled
/// on this device or on another of their devices.
///
/// It only reads state the app already keeps; [changes] fires when any of it does, so a screen can rebuild.
class PluginAvailability {
  /// Creates the reader; either source may be null (not wired yet, or tests).
  PluginAvailability({this.builtin, this.manager});

  /// The built-in plugins and their switches.
  final BuiltinPluginsController? builtin;

  /// The device plugins on this and the user's other devices.
  final PluginManager? manager;

  /// True when plugin [id] can run for the user.
  bool isAvailable(String id) {
    final built = builtin;
    if (built != null && built.plugins.any((p) => p.id == id && p.enabled)) return true;
    final plugins = manager;
    if (plugins == null) return false;
    if (plugins.isEnabled(id)) return true;
    return plugins.otherDeviceGroups.any(
      (group) => group.plugins.any((p) => p.id == id) && plugins.isEnabledOnDevice(id, group.deviceId),
    );
  }

  /// Fires when a built-in switch or a device plugin changes.
  Listenable get changes => Listenable.merge([?builtin, ?manager]);
}
