import '../widgets/back_to_top.dart';
import '../widgets/confirm_dialog.dart';
import 'package:flutter/material.dart';
import 'package:pai_mobile/device/repositories/device_repository.dart';
import 'package:pai_mobile/models/device.dart';
import 'package:pai_mobile/plugins/plugin_repository.dart';
import 'package:pai_mobile/plugins/plugin_service.dart';
import '../../core/app_version.dart';
import '../../plugins/capability_outcome.dart';
import '../../plugins/models/plugin_capability.dart';
import '../../plugins/models/plugin_info.dart';
import '../../plugins/models/plugin_update.dart';
import '../../plugins/builtin_plugins.dart';
import 'widgets/accessibility_setup_notice.dart';
import 'widgets/builtin_capabilities_section.dart';
import 'widgets/plugin_update_sheet.dart';
import '../../plugins/plugin_manager.dart';
import 'capability_config_screen.dart';
import 'plugin_settings_screen.dart';
import 'widgets/all_files_access_notice.dart';
import 'widgets/document_search_section.dart';
import '../../documents/document_index_service.dart';
import '../../integrations/integrations_api.dart';
import '../integrations/integrations_screen.dart';
import 'widgets/plugin_install_dialog.dart';
import '../../plugins/plugin_settings.dart';
import 'plugin_test_screen.dart';
import '../../plugins/permissions/permissions_service.dart';
import 'permissions/permissions_screen.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';
import '../widgets/pai/pai.dart';

part 'plugins_quiet.dart';

class PluginsScreen extends StatefulWidget {
  final PluginManager manager;
  final DeviceRepository deviceRepository;
  final DeviceInfo? thisDevice;

  /// Built-in plugins (the agent). Null = no such section (tests, or the feature is not wired).
  final BuiltinPluginsController? builtinPlugins;

  /// Reloads the device list (online/offline of the other devices). The repository is otherwise only
  /// loaded when THIS device connects, so a device that came online later would show as offline here.
  final Future<void> Function()? onRefreshDevices;

  /// Outside services (GitHub, ...). Null = no way in to them (tests).
  final IntegrationsApi? integrations;

  const PluginsScreen({
    super.key,
    required this.manager,
    required this.deviceRepository,
    required this.thisDevice,
    this.builtinPlugins,
    this.onRefreshDevices,
    this.integrations,
  });

  @override
  State<PluginsScreen> createState() => _PluginsScreenState();
}

class _SectionHeader extends StatelessWidget {
  final String title;
  final String? subtitle;
  const _SectionHeader({required this.title, this.subtitle});

  @override
  Widget build(BuildContext context) {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        HudSectionHeader(title),
        if (subtitle != null)
          Padding(
            padding: const EdgeInsets.fromLTRB(PaiSpacing.lg, 0, PaiSpacing.lg, PaiSpacing.sm),
            child: Text(subtitle!, style: context.pai.mono(size: 12)),
          ),
      ],
    );
  }
}

/// The heading of one outcome group ("Know", "Control", ...) with its one-line purpose.
class _OutcomeHeader extends StatelessWidget {
  const _OutcomeHeader({required this.outcome});

  final CapabilityOutcome outcome;

  @override
  Widget build(BuildContext context) => Padding(
    key: Key('outcome-${outcome.name}'),
    padding: const EdgeInsets.fromLTRB(PaiSpacing.lg, PaiSpacing.md, PaiSpacing.lg, 0),
    child: Semantics(
      header: true,
      label: '${outcome.label}: ${outcome.blurb}',
      excludeSemantics: true,
      child: Row(
        children: [
          Text(outcome.label.toUpperCase(), style: Theme.of(context).textTheme.labelLarge),
          const SizedBox(width: PaiSpacing.sm),
          Expanded(
            child: Text(
              outcome.blurb,
              style: TextStyle(color: context.pai.muted),
              overflow: TextOverflow.ellipsis,
            ),
          ),
        ],
      ),
    ),
  );
}

/// One plugin as a HUD panel. Same slots as a ListTile (leading / title / subtitle / trailing),
/// but the actions drop under the text on narrow screens instead of squeezing the title.
class _PluginRow extends StatelessWidget {
  final Widget? leading;
  final Widget title;
  final Widget? subtitle;
  final Widget? trailing;
  final bool isThreeLine;
  const _PluginRow({this.leading, required this.title, this.subtitle, this.trailing, this.isThreeLine = false});

  @override
  Widget build(BuildContext context) {
    final text = Theme.of(context).textTheme;
    final info = Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        DefaultTextStyle.merge(style: text.titleMedium, child: title),
        if (subtitle != null) ...[
          const SizedBox(height: 3),
          DefaultTextStyle.merge(style: text.bodySmall, child: subtitle!),
        ],
      ],
    );
    return Padding(
      padding: const EdgeInsets.symmetric(horizontal: PaiSpacing.lg, vertical: PaiSpacing.xs + 2),
      child: HudPanel(
        brackets: false,
        padding: const EdgeInsets.fromLTRB(PaiSpacing.md, PaiSpacing.md, PaiSpacing.md, PaiSpacing.sm),
        child: LayoutBuilder(
          builder: (context, box) {
            final head = Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                if (leading != null) ...[
                  Padding(padding: const EdgeInsets.only(top: 2), child: leading),
                  const SizedBox(width: PaiSpacing.md),
                ],
                Expanded(child: info),
              ],
            );
            if (trailing == null) return head;
            if (box.maxWidth >= 600) {
              return Row(
                crossAxisAlignment: CrossAxisAlignment.center,
                children: [
                  Expanded(child: head),
                  const SizedBox(width: PaiSpacing.md),
                  trailing!,
                ],
              );
            }
            return Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                head,
                Align(alignment: Alignment.centerRight, child: trailing!),
              ],
            );
          },
        ),
      ),
    );
  }
}

class _PluginsScreenState extends State<PluginsScreen> {
  void _openIntegrations() => Navigator.of(
    context,
  ).push(MaterialPageRoute<void>(builder: (_) => IntegrationsScreen(api: widget.integrations!)));

  final Set<String> _installing = {};

  // Quiet look: Installed / Available, the search, the selected plugin (device id / plugin id) and the
  // capability details loaded for it.
  bool _quietAvailable = false;
  String _quietQuery = '';
  String? _quietSelectedKey;
  final Map<String, Future<List<PluginCapability>>> _quietCaps = {};

  void _set(VoidCallback change) => setState(change);

  @override
  void initState() {
    super.initState();
    // After this frame, never during it: this screen is built while the app itself is building (every tab is rebuilt
    // when the phone's More page closes), and both calls notify widgets above or beside it at once (the app's
    // setState, the built-in plugins' listeners). A release build then keeps such a widget marked dirty without ever
    // building it again, so the app stopped following the selected tab (ISS-0499).
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) return;
      widget.builtinPlugins?.load();
      _refreshDevices();
    });
  }

  Future<void> _refreshDevices() async {
    try {
      await widget.onRefreshDevices?.call();
    } catch (_) {
      /* keep the last known list */
    }
  }

  Future<void> _refresh() async {
    await Future.wait([
      widget.manager.loadCatalog(),
      widget.builtinPlugins?.load() ?? Future<void>.value(),
      _refreshDevices(),
    ]);
  }

  Widget _builtinSection() => widget.builtinPlugins == null
      ? const SizedBox.shrink()
      : BuiltinCapabilitiesSection(controller: widget.builtinPlugins!);

  // ---------------------------------------------------------------------------
  // Install — with permission-consent flow
  // ---------------------------------------------------------------------------
  Future<void> _handleInstall(String pluginId, String version) async {
    final plugin = widget.manager.get(pluginId);
    if (plugin == null) return;

    // A plugin with settings asks for them first (the install dialog); without settings it installs at once.
    final deviceId = widget.manager.deviceId;
    PluginSettings? settings;
    try {
      settings = await widget.manager.loadSettings(deviceId, pluginId);
    } catch (_) {
      settings = null; // the server could not say: install with defaults, settings stay editable later
    }
    if (!mounted) return;
    if (settings != null && settings.hasSettings) {
      final done = await showPluginInstallDialog(
        context,
        pluginName: plugin.name,
        plugin: plugin,
        targetName: widget.thisDevice?.name ?? 'this device',
        isThisDevice: true,
        settings: settings,
        footer: pluginId == _filesAndroidId
            ? const Padding(padding: EdgeInsets.only(top: 8), child: AllFilesAccessNotice())
            : null,
        onInstall: (config) => _installLocal(plugin, version, config),
      );
      if (done != true) return; // cancelled (or installed: _installLocal already told the user)
      return;
    }
    await _installLocal(plugin, version, null);
  }

  static const _filesAndroidId = 'files_android';

  /// Runs the local install and tells the user how it went. Settings problems are rethrown for the dialog.
  Future<void> _installLocal(PluginInfo plugin, String version, Map<String, dynamic>? config) async {
    final pluginId = plugin.id;
    setState(() => _installing.add(pluginId));
    try {
      await widget.manager.install(pluginId, version, config: config);
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text('Plugin installed')));
    } on PluginSettingsException {
      rethrow;
    } on PluginPermissionDeniedException catch (e) {
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(
            '${plugin.name}: permission denied '
            '(${e.denied.join(", ")}). Tap Enable to retry.',
          ),
        ),
      );
    } on PluginPermissionPendingException catch (e) {
      // Only reachable if consent is wired but the runtime still reports
      // pending after grant — e.g. flaky OS handler.
      if (!mounted) return;
      ScaffoldMessenger.of(
        context,
      ).showSnackBar(SnackBar(content: Text('${plugin.name}: consent pending for ${e.pending.join(", ")}')));
    } on PluginRepositoryException catch (e) {
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Install failed: $e')));
    } catch (e) {
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Install failed: $e')));
    } finally {
      if (mounted) setState(() => _installing.remove(pluginId));
    }
  }

  // ---------------------------------------------------------------------------
  // Update
  // ---------------------------------------------------------------------------

  /// Shows what the update changes first; only installs if the user confirms.
  Future<void> _showUpdate(PluginInfo plugin, {String? deviceId, String? deviceName}) async {
    final update = widget.manager.updateFor(plugin.id, deviceId: deviceId);
    if (update == null) return;
    final go = await showPluginUpdateSheet(
      context,
      plugin: plugin,
      update: update,
      deviceName: deviceName ?? widget.thisDevice?.name,
    );
    if (go != true || !mounted) return;

    final messenger = ScaffoldMessenger.of(context);
    setState(() => _installing.add(plugin.id));
    try {
      if (deviceId == null) {
        await widget.manager.update(plugin.id);
        messenger.showSnackBar(SnackBar(content: Text('${plugin.name} updated to v${update.latestVersion}')));
      } else {
        await widget.manager.updateOnDevice(plugin.id, deviceId);
        messenger.showSnackBar(SnackBar(content: Text('Update requested on ${deviceName ?? 'device'}')));
      }
    } catch (e) {
      messenger.showSnackBar(SnackBar(content: Text('Update failed: $e')));
    } finally {
      if (mounted) setState(() => _installing.remove(plugin.id));
    }
  }

  /// "v1.0.0" or "v1.0.0 → v2.0.0" plus a tappable hint when a newer version is blocked.
  Widget _versionLine(PluginInfo plugin, PluginUpdate? update, String? installed, List<String> caps) {
    final shown = installed ?? plugin.version;
    final label = (update?.updateAvailable ?? false) ? 'v$shown → v${update!.latestVersion}' : 'v$shown';
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text('$label  ·  ${caps.join(", ")}'),
        if (update?.blocked != null)
          Padding(
            padding: const EdgeInsets.only(top: 2),
            child: Text(
              'v${update!.blocked!.version} needs ${update.blocked!.required ?? 'a newer version'}',
              style: TextStyle(fontSize: 11, color: context.pai.muted),
            ),
          ),
      ],
    );
  }

  // ---------------------------------------------------------------------------
  // Uninstall (unchanged)
  // ---------------------------------------------------------------------------

  Future<void> _uninstall(String id) async {
    final messenger = ScaffoldMessenger.of(context);
    if (!await confirmDestructive(
      context,
      title: 'Uninstall plugin?',
      message: 'This removes the plugin and its saved settings from the device.',
      confirmLabel: 'Uninstall',
    )) {
      return;
    }
    try {
      await widget.manager.uninstall(id);
      if (!mounted) return;
      messenger.showSnackBar(const SnackBar(content: Text('Plugin uninstalled')));
    } catch (e) {
      if (!mounted) return;
      messenger.showSnackBar(SnackBar(content: Text('Uninstall failed: $e')));
    }
  }

  // ---------------------------------------------------------------------------
  // Build (unchanged except Install button now calls _handleInstall)
  // ---------------------------------------------------------------------------

  @override
  Widget build(BuildContext context) {
    if (!context.design.brackets) return _quietBuild(context);
    return HudScaffold(
      appBar: HudAppBar(
        title: 'Capabilities',
        automaticallyImplyLeading: false,
        actions: [
          if (widget.integrations != null)
            IconButton(
              key: const Key('open-integrations'),
              tooltip: 'Integrations',
              icon: const Icon(Icons.cloud_outlined),
              onPressed: _openIntegrations,
            ),
          IconButton(
            key: const Key('open-permissions'),
            tooltip: 'Permissions',
            icon: const Icon(Icons.verified_user_outlined),
            onPressed: () => Navigator.of(context).push(
              MaterialPageRoute<void>(
                builder: (_) => PermissionsScreen(
                  service: PermissionsService.of(widget.manager.api),
                  deviceNames: {if (widget.thisDevice != null) widget.thisDevice!.id: widget.thisDevice!.name},
                ),
              ),
            ),
          ),
        ],
      ),
      body: ListenableBuilder(
        listenable: Listenable.merge([widget.manager, widget.deviceRepository]),
        builder: (context, _) {
          final thisDevicePlugins = widget.manager.thisDevicePlugins;
          // A device that was deleted can linger in the cached catalog until the next refresh: show only devices
          // the account still has (never an "Unknown device (id)" row).
          final otherGroups = widget.manager.otherDeviceGroups
              .where((g) => widget.deviceRepository.getDevice(g.deviceId) != null)
              .toList();

          if (thisDevicePlugins.isEmpty && otherGroups.isEmpty) {
            return RefreshIndicator(
              onRefresh: _refresh,
              child: LayoutBuilder(
                builder: (context, box) => ListView(
                  physics: const AlwaysScrollableScrollPhysics(),
                  children: [
                    _builtinSection(),
                    SizedBox(
                      height: box.maxHeight,
                      child: const HudEmptyState(
                        icon: Icons.extension_outlined,
                        title: 'No plugins',
                        message: 'No plugins compatible with your devices.',
                      ),
                    ),
                  ],
                ),
              ),
            );
          }

          return BackToTop(
            child: RefreshIndicator(
              onRefresh: _refresh,
              child: Align(
                alignment: Alignment.topCenter,
                child: ConstrainedBox(
                  constraints: const BoxConstraints(maxWidth: 860),
                  child: ListView(
                    physics: const AlwaysScrollableScrollPhysics(),
                    children: [
                      _builtinSection(),
                      _SectionHeader(
                        title: 'This device',
                        subtitle:
                            '${widget.thisDevice?.name} · ${widget.thisDevice?.platform}/${widget.thisDevice?.architecture}',
                      ),
                      if (thisDevicePlugins.isEmpty)
                        Padding(
                          padding: EdgeInsets.symmetric(horizontal: 16, vertical: 8),
                          child: Text(
                            'No plugins available for this device.',
                            style: TextStyle(color: context.pai.muted),
                          ),
                        )
                      else
                        for (final (outcome, plugins) in groupByOutcome(thisDevicePlugins)) ...[
                          _OutcomeHeader(outcome: outcome),
                          ...plugins.map((p) => _buildThisDeviceTile(p)),
                        ],

                      if (otherGroups.isNotEmpty) ...[
                        const SizedBox(height: 16),
                        const _SectionHeader(title: 'Your other devices'),
                        for (final group in otherGroups) ...[
                          Builder(
                            builder: (context) {
                              final device = widget.deviceRepository.getDevice(group.deviceId);

                              if (device == null) return const SizedBox.shrink();

                              return Column(
                                crossAxisAlignment: CrossAxisAlignment.start,
                                children: [
                                  Padding(
                                    padding: const EdgeInsets.fromLTRB(16, 16, 16, 4),
                                    child: Row(
                                      children: [
                                        Expanded(
                                          child: Text(device.name, style: Theme.of(context).textTheme.titleMedium),
                                        ),
                                        StatusChip(
                                          status: device.connected ? HudStatus.online : HudStatus.offline,
                                          compact: true,
                                        ),
                                      ],
                                    ),
                                  ),

                                  Padding(
                                    padding: const EdgeInsets.symmetric(horizontal: 16),
                                    child: Text(device.subtitleParts, style: context.pai.mono(size: 12)),
                                  ),

                                  ...group.plugins.map((plugin) => _buildOtherDeviceTile(plugin, device)),
                                ],
                              );
                            },
                          ),
                        ],
                      ],
                      const SizedBox(height: 24),
                    ],
                  ),
                ),
              ),
            ),
          );
        },
      ),
    );
  }

  Widget _buildThisDeviceTile(PluginInfo plugin) {
    final installing = _installing.contains(plugin.id);
    final installed = widget.manager.isInstalled(plugin.id);
    final enabled = widget.manager.isEnabled(plugin.id);
    final update = installed ? widget.manager.updateFor(plugin.id) : null;
    final canUpdate = update?.updateAvailable ?? false;
    // Installed: show what THIS install can do (its version), not the newest catalog entry.
    final caps = installed
        ? (widget.manager.installedCapabilities(plugin.id) ?? plugin.capabilities)
        : plugin.capabilities;

    final row = _PluginRow(
      title: Text(plugin.name),
      subtitle: _versionLine(plugin, update, installed ? widget.manager.installedVersion(plugin.id) : null, caps),
      isThreeLine: true,
      trailing: installing
          ? const SizedBox(width: 24, height: 24, child: CircularProgressIndicator())
          : installed
          ? Wrap(
              // Wrap, not Row: with the Update button the actions no longer fit one line on a
              // narrow screen or at large text sizes; they flow onto a second line instead.
              alignment: WrapAlignment.end,
              crossAxisAlignment: WrapCrossAlignment.center,
              children: [
                if (canUpdate)
                  Padding(
                    padding: const EdgeInsets.only(right: 4),
                    child: FilledButton.tonalIcon(
                      key: Key('update-${plugin.id}'),
                      icon: const Icon(Icons.system_update_alt, size: 18),
                      label: const Text('Update'),
                      onPressed: () => _showUpdate(plugin),
                    ),
                  )
                else if (update?.blocked != null)
                  IconButton(
                    icon: const Icon(Icons.info_outline),
                    tooltip: "Why can't I update?",
                    onPressed: () => showPluginUpdateSheet(context, plugin: plugin, update: update!, canUpdate: false),
                  ),
                Switch(
                  value: enabled,
                  onChanged: (value) async {
                    try {
                      if (value) {
                        await widget.manager.enable(plugin.id);
                      } else {
                        await widget.manager.disable(plugin.id);
                      }
                    } catch (e) {
                      if (!mounted) return;
                      ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Operation failed: $e')));
                    }
                  },
                ),
                IconButton(
                  icon: const Icon(Icons.science_outlined),
                  tooltip: 'Test capabilities',
                  onPressed: () {
                    Navigator.of(context).push(
                      MaterialPageRoute(
                        builder: (_) => PluginTestScreen(
                          manager: widget.manager,
                          dispatcher: widget.manager.dispatcher,
                          plugin: plugin,
                          device: widget.thisDevice!,
                          thisDeviceId: widget.thisDevice!.id,
                        ),
                      ),
                    );
                  },
                ),
                if (widget.manager.hasSettingsKnown(widget.manager.deviceId, plugin.id) != false)
                  IconButton(
                    key: Key('plugin-settings-${plugin.id}'),
                    icon: const Icon(Icons.tune),
                    tooltip: 'Plugin settings',
                    onPressed: () => _openSettings(
                      plugin,
                      targetId: widget.manager.deviceId,
                      targetName: widget.thisDevice?.name ?? 'this device',
                      isThisDevice: true,
                    ),
                  ),
                IconButton(
                  icon: const Icon(Icons.settings),
                  tooltip: 'Configure capabilities',
                  onPressed: () async {
                    final changed = await Navigator.of(context).push<bool>(
                      MaterialPageRoute(
                        builder: (_) => CapabilityConfigScreen(manager: widget.manager, plugin: plugin),
                      ),
                    );

                    if (changed == true) {
                      debugPrint('[PluginsScreen] config changed for ${plugin.id}');
                    }
                  },
                ),
                IconButton(
                  icon: const Icon(Icons.delete_outline),
                  tooltip: 'Uninstall',
                  onPressed: () => _uninstall(plugin.id),
                ),
              ],
            )
          : _installButton(plugin),
    );
    // Android computer control only works once the user turns on PAI's Accessibility Service in Android
    // Settings: say so, right under the plugin, and show whether it is on.
    if (plugin.id == 'computer_control_android' && installed) {
      return Column(children: [row, const AccessibilitySetupNotice()]);
    }
    return row;
  }

  /// Install, unless no version of the plugin can run on this device/app.
  Widget _installButton(PluginInfo plugin) {
    final why = !plugin.compatible ? plugin.incompatibleReason : appIncompatibility(plugin.runtimeSpec.minAppVersion);
    if (why == null) {
      return FilledButton(onPressed: () => _handleInstall(plugin.id, plugin.version), child: const Text('Install'));
    }
    return Tooltip(
      message: why,
      triggerMode: TooltipTriggerMode.tap,
      child: FilledButton(onPressed: null, child: const Text('Unavailable')),
    );
  }

  Widget _buildOtherDeviceTile(PluginInfo plugin, DeviceInfo device) {
    final remote = widget.manager.remoteStateFor(device.id, plugin.id);

    if (remote.phase == RemotePhase.installing) {
      return _PluginRow(
        leading: const Icon(Icons.devices_other_outlined),
        title: Text(plugin.name),
        subtitle: Text(
          // The live stage the device reports: Downloading…, Verifying…, Installing…, or
          // "Waiting for permission on the device".
          '${remote.stageLabel} · ${device.name}',
          key: const ValueKey('remote-stage'),
          style: TextStyle(fontSize: 12, color: context.pai.muted),
        ),
        trailing: const SizedBox(width: 24, height: 24, child: CircularProgressIndicator(strokeWidth: 2)),
      );
    }

    if (remote.phase == RemotePhase.failed) {
      return _PluginRow(
        leading: const Icon(Icons.error_outline, color: PaiColors.red),
        title: Text(plugin.name),
        // A clear reason and what to do about it, never a raw exception.
        subtitle: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              remote.error ?? "The installation didn't finish.",
              key: const ValueKey('remote-error'),
              style: const TextStyle(fontSize: 12, color: PaiColors.red),
              maxLines: 3,
              overflow: TextOverflow.ellipsis,
            ),
            if (remote.hint != null && remote.hint!.isNotEmpty)
              Text(
                remote.hint!,
                key: const ValueKey('remote-hint'),
                style: TextStyle(fontSize: 12, color: context.pai.muted),
                maxLines: 3,
                overflow: TextOverflow.ellipsis,
              ),
          ],
        ),
        trailing: FilledButton(
          onPressed: device.connected
              ? () => remote.kind == 'uninstall'
                    ? _uninstallOnRemote(plugin, device)
                    : _retryInstallOnRemote(plugin, device.id)
              : null,
          child: const Text('Retry'),
        ),
      );
    }

    final remoteInstalled = widget.manager.isInstalledOnDevice(plugin.id, device.id);

    final remoteEnabled = widget.manager.isEnabledOnDevice(plugin.id, device.id);

    final remoteUpdate = remoteInstalled ? widget.manager.updateFor(plugin.id, deviceId: device.id) : null;

    if (remoteInstalled) {
      final version = 'v${remoteUpdate?.installedVersion ?? plugin.version}';
      // An offline device cannot run anything: show what was last known, dimmed, and offer nothing that needs it.
      if (!device.connected) {
        return Opacity(
          key: Key('plugin-offline-${device.id}-${plugin.id}'),
          opacity: 0.6,
          child: _PluginRow(
            leading: const Icon(Icons.devices_other_outlined),
            title: Text(plugin.name),
            subtitle: Text(
              'Offline · last known: installed $version${remoteEnabled ? ", was enabled" : ", was disabled"}',
              style: TextStyle(fontSize: 12, color: context.pai.muted),
            ),
            trailing: Wrap(
              alignment: WrapAlignment.end,
              crossAxisAlignment: WrapCrossAlignment.center,
              children: [const StatusChip(status: HudStatus.offline, compact: true)],
            ),
          ),
        );
      }
      return _PluginRow(
        leading: const Icon(Icons.devices_other_outlined),
        title: Text(plugin.name),
        subtitle: Text(
          'Installed · $version'
          '${remoteUpdate?.updateAvailable == true ? " → v${remoteUpdate!.latestVersion}" : ""}'
          '${remoteEnabled ? " · enabled" : " · disabled"}',
          style: const TextStyle(fontSize: 12),
        ),
        trailing: Wrap(
          alignment: WrapAlignment.end,
          crossAxisAlignment: WrapCrossAlignment.center,
          children: [
            if (remoteUpdate?.updateAvailable == true)
              FilledButton.tonal(
                onPressed: () => _showUpdate(plugin, deviceId: device.id, deviceName: device.name),
                child: const Text('Update'),
              ),
            Switch(
              value: remoteEnabled,
              onChanged: (value) async {
                try {
                  if (value) {
                    await widget.manager.enableOnDevice(plugin.id, device.id);
                  } else {
                    await widget.manager.disableOnDevice(plugin.id, device.id);
                  }
                } catch (e) {
                  if (!mounted) return;
                  ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Toggle failed: $e')));
                }
              },
            ),
            IconButton(
              key: Key('plugin-uninstall-${device.id}-${plugin.id}'),
              icon: const Icon(Icons.delete_outline),
              tooltip: 'Uninstall from ${device.name}',
              onPressed: () => _uninstallOnRemote(plugin, device),
            ),
            IconButton(
              icon: const Icon(Icons.science_outlined),
              tooltip: 'Test capabilities on ${device.name}',
              onPressed: () => _openRemoteTest(plugin, device),
            ),
            if (widget.manager.hasSettingsKnown(device.id, plugin.id) != false)
              IconButton(
                key: Key('plugin-settings-${device.id}-${plugin.id}'),
                icon: const Icon(Icons.tune),
                tooltip: 'Plugin settings on ${device.name}',
                onPressed: () =>
                    _openSettings(plugin, targetId: device.id, targetName: device.name, isThisDevice: false),
              ),
          ],
        ),
      );
    }

    return _PluginRow(
      leading: const Icon(Icons.devices_other_outlined),
      title: Text(plugin.name),
      subtitle: Text('Available · ${plugin.version}', style: TextStyle(fontSize: 12, color: context.pai.muted)),
      trailing: FilledButton(
        onPressed: device.connected ? () => _installOnRemote(plugin, device) : null,
        child: Text(device.connected ? 'Install' : 'Offline'),
      ),
    );
  }

  // ---------------------------------------------------------------------------
  // Remote helpers (unchanged)
  // ---------------------------------------------------------------------------

  Future<void> _installOnRemote(PluginInfo plugin, DeviceInfo device) async {
    PluginSettings? settings;
    try {
      settings = await widget.manager.loadSettings(device.id, plugin.id);
    } catch (_) {
      settings = null;
    }
    if (!mounted) return;
    if (settings != null && settings.hasSettings) {
      await showPluginInstallDialog(
        context,
        pluginName: plugin.name,
        plugin: plugin,
        targetName: device.name,
        isThisDevice: false,
        settings: settings,
        onInstall: (config) => _requestRemoteInstall(plugin, device, config),
      );
      return;
    }
    await _requestRemoteInstall(plugin, device, null);
  }

  Future<void> _requestRemoteInstall(PluginInfo plugin, DeviceInfo device, Map<String, dynamic>? config) async {
    try {
      await widget.manager.installOnDevice(plugin.id, plugin.version, device.id, config: config);
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Install requested on ${device.name}')));
    } on PluginSettingsException {
      rethrow;
    } catch (_) {
      // The manager already recorded a plain-language reason; the tile shows it with a Retry.
      if (!mounted) return;
      final op = widget.manager.remoteStateFor(device.id, plugin.id);
      ScaffoldMessenger.of(
        context,
      ).showSnackBar(SnackBar(content: Text(op.error ?? "Couldn't start the install on ${device.name}.")));
    }
  }

  Future<void> _uninstallOnRemote(PluginInfo plugin, DeviceInfo device) async {
    final messenger = ScaffoldMessenger.of(context);
    if (!await confirmDestructive(
      context,
      title: 'Uninstall from ${device.name}?',
      message: 'This removes ${plugin.name} and its saved settings from ${device.name}.',
      confirmLabel: 'Uninstall',
    )) {
      return;
    }
    try {
      await widget.manager.uninstallOnDevice(plugin.id, device.id);
    } catch (_) {
      if (!mounted) return;
      final op = widget.manager.remoteStateFor(device.id, plugin.id);
      messenger.showSnackBar(SnackBar(content: Text(op.error ?? "Couldn't send the request.")));
    }
  }

  Future<void> _retryInstallOnRemote(PluginInfo plugin, String deviceId) async {
    try {
      await widget.manager.retryInstallOnDevice(plugin.id, plugin.version, deviceId);
    } catch (_) {
      if (!mounted) return;
      final op = widget.manager.remoteStateFor(deviceId, plugin.id);
      ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(op.error ?? "Couldn't retry the install.")));
    }
  }

  Future<void> _openSettings(
    PluginInfo plugin, {
    required String targetId,
    required String targetName,
    required bool isThisDevice,
  }) async {
    await Navigator.of(context).push<void>(
      MaterialPageRoute(
        builder: (_) => PluginSettingsScreen(
          pluginName: plugin.name,
          deviceName: targetName,
          isThisDevice: isThisDevice,
          load: () => widget.manager.loadSettings(targetId, plugin.id),
          save: (changes) => widget.manager.saveSettings(targetId, plugin.id, changes),
          footer: isThisDevice && plugin.id == _filesAndroidId ? _filesFooter() : null,
          pluginId: plugin.id,
          description: plugin.description,
          version: isThisDevice
              ? widget.manager.installedVersion(plugin.id)
              : widget.manager.updateFor(plugin.id, deviceId: targetId)?.installedVersion,
        ),
      ),
    );
  }

  /// All files access notice, plus Document search when the app has the indexer running.
  Widget _filesFooter() {
    final index = DocumentIndexHub.instance;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        const AllFilesAccessNotice(),
        if (index != null) ...[const SizedBox(height: 12), DocumentSearchSection(controller: index)],
      ],
    );
  }

  Future<void> _openRemoteTest(PluginInfo plugin, DeviceInfo device) async {
    // The catalog only has capability ids: the parameters to test with come from the manifest of the version
    // installed on that device.
    List<PluginCapability> capabilities;
    try {
      capabilities = await widget.manager.remoteCapabilities(device.id, plugin.id);
    } catch (e) {
      if (!mounted) return;
      ScaffoldMessenger.of(
        context,
      ).showSnackBar(SnackBar(content: Text('Could not load ${plugin.name} capabilities from the backend: $e')));
      return;
    }
    if (!mounted) return;
    await Navigator.of(context).push(
      MaterialPageRoute(
        builder: (_) => PluginTestScreen(
          manager: widget.manager,
          dispatcher: widget.manager.dispatcher,
          plugin: plugin,
          device: device,
          thisDeviceId: widget.thisDevice!.id,
          remoteCapabilities: capabilities,
        ),
      ),
    );
  }
}
