import 'package:flutter/material.dart';

import '../../core/pai_links.dart';
import '../../device/device_switches.dart';
import '../../device/repositories/device_repository.dart';
import '../../home/home_overview.dart';
import '../../models/device.dart';
import '../../plugins/device_capabilities.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';
import 'device_state_chip.dart';
import 'devices_quiet.dart';

/// The Devices tab: every device the user has, its real state, what it can do and what it is running.
///
/// Read-only on purpose. Renaming, removing and the per-device switches stay in Settings, so there is one place to
/// manage a device; [onManage] takes the user there.
class DevicesScreen extends StatelessWidget {
  /// Creates the tab.
  const DevicesScreen({
    super.key,
    required this.repository,
    required this.overview,
    required this.onManage,
    this.loadCapabilities,
    this.switches,
    this.onAddDevice,
    this.onOpenTerminal,
    this.terminalPage,
    this.openLiveLogIn,
    this.onOpenLiveLog,
    this.onOpenCapabilities,
    this.onStartCloudServer,
    this.links,
  });

  /// "Open this device" from search or a notification (quiet look); null = none.
  final PaiLinks? links;

  /// The quiet look's per-device switches (install plugins, run capabilities, terminal); null hides them.
  final DeviceSwitchesApi? switches;

  /// The quiet look's actions: add a device, open a terminal / live log on a device, show its capabilities, start
  /// a cloud server. Null hides each.
  final VoidCallback? onAddDevice;
  final void Function(DeviceInfo device)? onOpenTerminal;

  /// Quiet look: the Terminal page opened inside the Devices tab (see [QuietDevices.terminalPage]).
  final Widget Function(DeviceInfo device, VoidCallback onBack)? terminalPage;

  /// Quiet look: the live-log form, opened with the Devices tab's context (see [QuietDevices.openLiveLogIn]).
  final void Function(BuildContext context, DeviceInfo device)? openLiveLogIn;
  final void Function(DeviceInfo device)? onOpenLiveLog;
  final void Function(DeviceInfo device)? onOpenCapabilities;
  final VoidCallback? onStartCloudServer;

  /// The device list with live presence.
  final DeviceRepository repository;

  /// Source of the tasks shown per device.
  final HomeOverview overview;

  /// Opens Settings, where devices are managed.
  final VoidCallback onManage;

  /// Reads the plugin capabilities of a device for its detail page (null = only the device record's own list).
  final DeviceCapabilitiesLoader? loadCapabilities;

  @override
  Widget build(BuildContext context) {
    if (!context.design.brackets) {
      return ListenableBuilder(
        listenable: Listenable.merge([repository, overview]),
        builder: (context, _) => Material(
          type: MaterialType.transparency,
          child: QuietDevices(
            devices: repository.devices,
            overview: overview,
            loading: repository.isLoading,
            switches: switches,
            onAddDevice: onAddDevice,
            onOpenTerminal: onOpenTerminal,
            terminalPage: terminalPage,
            openLiveLogIn: openLiveLogIn,
            onOpenLiveLog: onOpenLiveLog,
            onOpenCapabilities: onOpenCapabilities,
            onStartCloudServer: onStartCloudServer,
            links: links,
          ),
        ),
      );
    }
    return HudScaffold(
      appBar: HudAppBar(
        title: 'Devices',
        automaticallyImplyLeading: false,
        actions: [
          TextButton(onPressed: onManage, child: const Text('Manage')),
          const SizedBox(width: 8),
        ],
      ),
      body: ListenableBuilder(
        listenable: Listenable.merge([repository, overview]),
        builder: (context, _) {
          final devices = repository.devices;
          if (devices.isEmpty) {
            return Center(
              child: Padding(
                padding: const EdgeInsets.all(PaiSpacing.xl),
                child: Text(
                  repository.isLoading
                      ? 'Loading devices…'
                      : 'No devices yet. Sign in on a phone or computer to add one.',
                  key: const Key('devices-empty'),
                  textAlign: TextAlign.center,
                  style: TextStyle(color: context.pai.muted),
                ),
              ),
            );
          }
          return ListView(
            padding: const EdgeInsets.all(PaiSpacing.lg),
            children: [
              for (final device in devices)
                Padding(
                  padding: const EdgeInsets.only(bottom: PaiSpacing.md),
                  child: _DeviceCard(
                    device: device,
                    running: overview.activeTasksOn(device.id).length,
                    onOpen: () => Navigator.of(context).push(
                      MaterialPageRoute<void>(
                        builder: (_) =>
                            DeviceDetailScreen(device: device, overview: overview, loadCapabilities: loadCapabilities),
                      ),
                    ),
                  ),
                ),
            ],
          );
        },
      ),
    );
  }
}

class _DeviceCard extends StatelessWidget {
  const _DeviceCard({required this.device, required this.running, required this.onOpen});

  final DeviceInfo device;
  final int running;
  final VoidCallback onOpen;

  @override
  Widget build(BuildContext context) {
    final muted = context.pai.muted;
    final facts = [
      if (device.subtitleParts.isNotEmpty) device.subtitleParts,
      if (running > 0) '$running running',
      device.lastSeenLabel,
    ];
    return HudPanel(
      key: Key('device-card-${device.id}'),
      brackets: false,
      selected: device.isCurrent,
      onTap: onOpen,
      semanticLabel: '${device.name}, ${device.state.label}',
      child: Row(
        children: [
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(device.name, style: Theme.of(context).textTheme.titleMedium, overflow: TextOverflow.ellipsis),
                const SizedBox(height: 4),
                Text(facts.join(' · '), style: TextStyle(color: muted)),
              ],
            ),
          ),
          const SizedBox(width: PaiSpacing.md),
          DeviceStateChip(state: device.state),
        ],
      ),
    );
  }
}

/// One device in full: its state, what its plugins let it do and the tasks that ran or are running on it.
class DeviceDetailScreen extends StatefulWidget {
  /// Creates the detail page for [device].
  const DeviceDetailScreen({super.key, required this.device, required this.overview, this.loadCapabilities});

  /// The device to describe.
  final DeviceInfo device;

  /// Source of the device's tasks.
  final HomeOverview overview;

  /// Reads the plugin capabilities of this device. Null = show only the device record's own capability list.
  final DeviceCapabilitiesLoader? loadCapabilities;

  @override
  State<DeviceDetailScreen> createState() => _DeviceDetailScreenState();
}

class _DeviceDetailScreenState extends State<DeviceDetailScreen> {
  Future<List<DevicePluginCapabilities>>? _capabilities;

  @override
  void initState() {
    super.initState();
    _load();
  }

  void _load() {
    _capabilities = widget.loadCapabilities?.call(widget.device.id);
  }

  @override
  Widget build(BuildContext context) {
    final device = widget.device;
    final muted = context.pai.muted;
    final tasks = widget.overview.tasksOn(device.id);
    return HudScaffold(
      appBar: HudAppBar(title: device.name),
      body: ListView(
        padding: const EdgeInsets.all(PaiSpacing.lg),
        children: [
          Row(
            children: [
              DeviceStateChip(state: device.state),
              const SizedBox(width: PaiSpacing.md),
              Expanded(
                child: Text(device.lastSeenLabel, style: TextStyle(color: muted)),
              ),
            ],
          ),
          if (device.subtitleParts.isNotEmpty) ...[
            const SizedBox(height: PaiSpacing.sm),
            Text(device.subtitleParts, style: TextStyle(color: muted)),
          ],
          const SizedBox(height: PaiSpacing.lg),
          Text('Capabilities', style: Theme.of(context).textTheme.titleMedium),
          const SizedBox(height: PaiSpacing.sm),
          ..._capabilitySection(context, muted),
          const SizedBox(height: PaiSpacing.lg),
          Text('Tasks on this device', style: Theme.of(context).textTheme.titleMedium),
          const SizedBox(height: PaiSpacing.sm),
          if (tasks.isEmpty)
            Text(
              'No tasks have run here.',
              key: const Key('device-no-tasks'),
              style: TextStyle(color: muted),
            )
          else
            for (final task in tasks)
              ListTile(
                dense: true,
                contentPadding: EdgeInsets.zero,
                title: Text(task.title, maxLines: 1, overflow: TextOverflow.ellipsis),
                trailing: StatusChip(status: HudStatusX.fromTaskStatus(task.status.name), compact: true),
              ),
        ],
      ),
    );
  }

  /// The capabilities block: plugin-backed when a loader is given, else the device record's own list.
  List<Widget> _capabilitySection(BuildContext context, Color muted) {
    final future = _capabilities;
    if (future == null) return _recordCapabilities(muted);
    return [
      FutureBuilder<List<DevicePluginCapabilities>>(
        future: future,
        builder: (context, snap) {
          if (snap.connectionState != ConnectionState.done) {
            return Text(
              'Loading capabilities…',
              key: const Key('device-capabilities-loading'),
              style: TextStyle(color: muted),
            );
          }
          if (snap.hasError) {
            return Row(
              children: [
                Expanded(
                  child: Text(
                    'Could not load what this device can do.',
                    key: const Key('device-capabilities-error'),
                    style: TextStyle(color: muted),
                  ),
                ),
                TextButton(onPressed: () => setState(_load), child: const Text('Retry')),
              ],
            );
          }
          final plugins = snap.data ?? const [];
          if (plugins.isEmpty) {
            return Text(
              'No plugins are installed on this device, so it cannot do anything yet. Install one from Capabilities.',
              key: const Key('device-no-capabilities'),
              style: TextStyle(color: muted),
            );
          }
          return Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              for (final plugin in plugins)
                Padding(
                  key: Key('device-plugin-${plugin.pluginId}'),
                  padding: const EdgeInsets.only(bottom: PaiSpacing.md),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Row(
                        children: [
                          Flexible(child: Text(plugin.name, style: Theme.of(context).textTheme.titleSmall)),
                          if (!plugin.enabled) ...[
                            const SizedBox(width: PaiSpacing.sm),
                            Text(
                              'OFF',
                              key: Key('device-plugin-off-${plugin.pluginId}'),
                              style: TextStyle(color: muted),
                            ),
                          ],
                        ],
                      ),
                      if (plugin.capabilities.isEmpty)
                        Text('No capabilities listed.', style: TextStyle(color: muted))
                      else
                        for (final id in plugin.capabilities)
                          Text(id, style: TextStyle(color: plugin.enabled ? null : muted)),
                    ],
                  ),
                ),
            ],
          );
        },
      ),
    ];
  }

  List<Widget> _recordCapabilities(Color muted) {
    final capabilities = widget.device.capabilities;
    if (capabilities.isEmpty) {
      return [
        Text(
          'This device has not reported any capabilities.',
          key: const Key('device-no-capabilities'),
          style: TextStyle(color: muted),
        ),
      ];
    }
    return [
      for (final capability in capabilities)
        ListTile(
          dense: true,
          contentPadding: EdgeInsets.zero,
          title: Text(capability.id),
          subtitle: capability.description.isEmpty
              ? null
              : Text(capability.description, style: TextStyle(color: muted)),
        ),
    ];
  }
}
