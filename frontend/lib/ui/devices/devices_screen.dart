import 'package:flutter/material.dart';

import '../../device/repositories/device_repository.dart';
import '../../home/home_overview.dart';
import '../../models/device.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';
import 'device_state_chip.dart';

/// The Devices tab: every device the user has, its real state, what it can do and what it is running.
///
/// Read-only on purpose. Renaming, removing and the per-device switches stay in Settings, so there is one place to
/// manage a device; [onManage] takes the user there.
class DevicesScreen extends StatelessWidget {
  /// Creates the tab.
  const DevicesScreen({super.key, required this.repository, required this.overview, required this.onManage});

  /// The device list with live presence.
  final DeviceRepository repository;

  /// Source of the tasks shown per device.
  final HomeOverview overview;

  /// Opens Settings, where devices are managed.
  final VoidCallback onManage;

  @override
  Widget build(BuildContext context) {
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
                        builder: (_) => DeviceDetailScreen(device: device, overview: overview),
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
      '${device.capabilities.length} capabilities',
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

/// One device in full: its state, its capabilities and the tasks that ran or are running on it.
class DeviceDetailScreen extends StatelessWidget {
  /// Creates the detail page for [device].
  const DeviceDetailScreen({super.key, required this.device, required this.overview});

  /// The device to describe.
  final DeviceInfo device;

  /// Source of the device's tasks.
  final HomeOverview overview;

  @override
  Widget build(BuildContext context) {
    final muted = context.pai.muted;
    final tasks = overview.tasksOn(device.id);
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
          if (device.capabilities.isEmpty)
            Text(
              'This device has not reported any capabilities.',
              key: const Key('device-no-capabilities'),
              style: TextStyle(color: muted),
            )
          else
            for (final capability in device.capabilities)
              ListTile(
                dense: true,
                contentPadding: EdgeInsets.zero,
                title: Text(capability.id),
                subtitle: capability.description.isEmpty
                    ? null
                    : Text(capability.description, style: TextStyle(color: muted)),
              ),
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
}
