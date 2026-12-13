/// What one installed plugin lets a device do, for the device detail page.
class DevicePluginCapabilities {
  /// Creates the entry.
  const DevicePluginCapabilities({
    required this.pluginId,
    required this.name,
    required this.enabled,
    required this.capabilities,
  });

  /// The plugin's id (`contacts`).
  final String pluginId;

  /// The plugin's display name, or its id when the catalog does not know it.
  final String name;

  /// Whether the plugin is turned on for that device. A disabled plugin is installed but offers nothing to run.
  final bool enabled;

  /// Capability ids the installed plugin provides (`contacts.search`).
  final List<String> capabilities;
}

/// Loads [DevicePluginCapabilities] for a device id (backed by `PluginManager.capabilitiesOnDevice`).
typedef DeviceCapabilitiesLoader = Future<List<DevicePluginCapabilities>> Function(String deviceId);
