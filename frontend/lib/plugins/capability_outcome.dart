import 'models/plugin_info.dart';

/// What a plugin is mostly for, in the words a person uses ("what do I want done?") rather than its technical name.
///
/// Each plugin has ONE primary outcome, so a list grouped by outcome never shows a plugin twice. A plugin this table
/// does not know (a new one, or a third-party one) lands in [other], so it is still listed, never hidden.
enum CapabilityOutcome {
  know('Know', 'Find out and look things up'),
  build('Build', 'Create and change files, notes and code'),
  control('Control', 'Act on a device: camera, screen, apps, input'),
  automate('Automate', 'Work on its own over time'),
  other('Other', 'Everything else');

  const CapabilityOutcome(this.label, this.blurb);

  /// The group heading.
  final String label;

  /// One line saying what the group is for.
  final String blurb;
}

/// Plugin id -> primary outcome. Covers every plugin in `plugin_registry/plugins` and the built-in plugins the user
/// switches on; `test/plugins/capability_outcome_test.dart` fails when a registry plugin is missing here.
const Map<String, CapabilityOutcome> kPluginOutcomes = {
  // Know
  'web_search': CapabilityOutcome.know,
  'maps': CapabilityOutcome.know,
  'documents': CapabilityOutcome.know,
  'location': CapabilityOutcome.know,
  'device_info': CapabilityOutcome.know,
  'system_server': CapabilityOutcome.know,
  'contacts': CapabilityOutcome.know,
  'git_server': CapabilityOutcome.know,
  // Build
  'notes': CapabilityOutcome.build,
  'files': CapabilityOutcome.build,
  'files_android': CapabilityOutcome.build,
  'files_server': CapabilityOutcome.build,
  'shell': CapabilityOutcome.build,
  'shell_server': CapabilityOutcome.build,
  'docker_server': CapabilityOutcome.build,
  // Control
  'camera': CapabilityOutcome.control,
  'screen': CapabilityOutcome.control,
  'input': CapabilityOutcome.control,
  'desktop': CapabilityOutcome.control,
  'computer_control': CapabilityOutcome.control,
  'phone': CapabilityOutcome.control,
  'browser': CapabilityOutcome.control,
  'browser_linux': CapabilityOutcome.control,
  // Automate
  'agent': CapabilityOutcome.automate,
};

/// The primary outcome of plugin [id]; [CapabilityOutcome.other] when the table does not know it.
CapabilityOutcome outcomeOfPlugin(String id) => kPluginOutcomes[id] ?? CapabilityOutcome.other;

/// [plugins] grouped by outcome, in the enum's order, leaving out empty groups. Order inside a group is kept.
List<(CapabilityOutcome, List<PluginInfo>)> groupByOutcome(Iterable<PluginInfo> plugins) {
  final groups = <CapabilityOutcome, List<PluginInfo>>{};
  for (final plugin in plugins) {
    groups.putIfAbsent(outcomeOfPlugin(plugin.id), () => []).add(plugin);
  }
  return [
    for (final outcome in CapabilityOutcome.values)
      if (groups[outcome] != null) (outcome, groups[outcome]!),
  ];
}
