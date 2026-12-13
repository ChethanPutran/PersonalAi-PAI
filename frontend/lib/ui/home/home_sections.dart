import 'package:flutter/material.dart';

import '../../home/home_overview.dart';
import '../../models/device.dart';
import '../../tasks/task.dart';
import '../theme/theme.dart';
import '../devices/device_state_chip.dart';
import '../widgets/hud/hud.dart';

/// The status pill for a task that is still going; finished tasks are not listed on Home.
HudStatus homeTaskStatus(TaskStatus status) => switch (status) {
  TaskStatus.running => HudStatus.running,
  TaskStatus.paused => HudStatus.paused,
  TaskStatus.retrying => HudStatus.retrying,
  _ => HudStatus.queued,
};

/// The lists under Home's input: what is running, the devices, recent conversations and what is scheduled next.
///
/// It only draws what [HomeOverview] holds. A section with nothing to show says so plainly; a section whose source
/// failed says that, instead of showing an empty list that looks like "nothing there".
class HomeSections extends StatelessWidget {
  /// Creates the sections.
  const HomeSections({
    super.key,
    required this.overview,
    required this.onOpenTasks,
    required this.onOpenDevices,
    required this.onOpenSchedules,
    required this.onOpenSession,
  });

  /// The data to draw.
  final HomeOverview overview;

  /// Opens the task list.
  final VoidCallback onOpenTasks;

  /// Opens the device list.
  final VoidCallback onOpenDevices;

  /// Opens the schedules.
  final VoidCallback onOpenSchedules;

  /// Opens the conversation with this id.
  final ValueChanged<String> onOpenSession;

  @override
  Widget build(BuildContext context) {
    return ListenableBuilder(
      listenable: overview,
      builder: (context, _) {
        final muted = context.pai.muted;
        final active = overview.activeTasks;
        final devices = overview.devices;
        final sessions = overview.recentSessions;
        final upcoming = overview.upcoming;
        final loaded = overview.isLoaded;
        return Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            _Section(
              key: const Key('home-running'),
              title: 'Running now',
              onOpen: onOpenTasks,
              error: overview.tasksError,
              empty: loaded && active.isEmpty ? 'Nothing is running.' : null,
              children: [
                for (final task in active)
                  ListTile(
                    dense: true,
                    contentPadding: EdgeInsets.zero,
                    title: Text(task.title, maxLines: 1, overflow: TextOverflow.ellipsis),
                    subtitle: overview.deviceName(task.deviceId) == null
                        ? null
                        : Text('on ${overview.deviceName(task.deviceId)}', style: TextStyle(color: muted)),
                    trailing: StatusChip(status: homeTaskStatus(task.status), compact: true),
                  ),
              ],
            ),
            if (overview.deviceRepository != null)
              _Section(
                key: const Key('home-devices'),
                title: 'Your devices',
                onOpen: onOpenDevices,
                empty: loaded && devices.isEmpty ? 'No devices yet.' : null,
                children: [
                  if (devices.isNotEmpty)
                    Wrap(
                      spacing: PaiSpacing.sm,
                      runSpacing: PaiSpacing.sm,
                      children: [for (final device in devices) _DeviceChip(device: device)],
                    ),
                ],
              ),
            _Section(
              key: const Key('home-conversations'),
              title: 'Recent conversations',
              error: overview.sessionsError,
              empty: loaded && sessions.isEmpty ? 'No conversations yet.' : null,
              children: [
                for (final session in sessions)
                  ListTile(
                    dense: true,
                    contentPadding: EdgeInsets.zero,
                    title: Text(session.title, maxLines: 1, overflow: TextOverflow.ellipsis),
                    subtitle: Text('${session.messageCount} messages', style: TextStyle(color: muted)),
                    onTap: () => onOpenSession(session.id),
                  ),
              ],
            ),
            _Section(
              key: const Key('home-upcoming'),
              title: 'Coming up',
              onOpen: onOpenSchedules,
              error: overview.schedulesError,
              empty: loaded && upcoming.isEmpty ? 'Nothing is scheduled.' : null,
              children: [
                for (final schedule in upcoming)
                  ListTile(
                    dense: true,
                    contentPadding: EdgeInsets.zero,
                    title: Text(schedule.title, maxLines: 1, overflow: TextOverflow.ellipsis),
                    subtitle: Text(schedule.nextLabel, style: TextStyle(color: muted)),
                  ),
              ],
            ),
          ],
        );
      },
    );
  }
}

class _Section extends StatelessWidget {
  const _Section({super.key, required this.title, required this.children, this.onOpen, this.error, this.empty});

  final String title;
  final List<Widget> children;
  final VoidCallback? onOpen;
  final String? error;
  final String? empty;

  @override
  Widget build(BuildContext context) {
    final muted = context.pai.muted;
    return Padding(
      padding: const EdgeInsets.only(top: PaiSpacing.lg),
      child: HudPanel(
        title: title,
        trailing: onOpen == null ? null : TextButton(onPressed: onOpen, child: const Text('Open')),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            if (error != null) Text(error!, style: TextStyle(color: context.pai.red)),
            if (error == null && empty != null) Text(empty!, style: TextStyle(color: muted)),
            ...children,
          ],
        ),
      ),
    );
  }
}

/// One device with its state in words (the colour alone would not tell a screen reader or a colour-blind user).
class _DeviceChip extends StatelessWidget {
  const _DeviceChip({required this.device});

  final DeviceInfo device;

  @override
  Widget build(BuildContext context) {
    final state = device.state;
    return DeviceStateChip(state: state, label: '${device.name} · ${state.label}', compact: true);
  }
}
