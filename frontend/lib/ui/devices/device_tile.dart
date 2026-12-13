import 'package:flutter/material.dart';
import 'package:pai_mobile/models/device.dart';

import '../../profile/settings_service.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';

/// One device row with an expandable settings panel.
///
/// Actions are driven entirely by the callbacks: if `onDisconnect` /
/// `onRemove` are null, the corresponding button is hidden. No extra
/// permission flag is needed — the parent decides who can manage what.
class DeviceTile extends StatefulWidget {
  final DeviceInfo device;
  final SettingsService settings;
  final VoidCallback? onDisconnect;
  final VoidCallback? onRemove;

  /// This device is the user's PAI-managed cloud server: it is removed from the Cloud server card (which
  /// says that its files go too), never as a plain device.
  final bool isCloudServer;

  const DeviceTile({
    required this.device,
    required this.settings,
    this.onDisconnect,
    this.onRemove,
    this.isCloudServer = false,
  });

  @override
  State<DeviceTile> createState() => DeviceTileState();
}

class DeviceTileState extends State<DeviceTile> {
  bool _expanded = false;

  @override
  Widget build(BuildContext context) {
    final d = widget.device;
    final theme = Theme.of(context);
    final hasActions = widget.onDisconnect != null || widget.onRemove != null;

    return Padding(
      padding: const EdgeInsets.symmetric(
        horizontal: PaiSpacing.lg,
        vertical: PaiSpacing.xs + 2,
      ),
      child: HudPanel(
        brackets: false,
        padding: EdgeInsets.zero,
        accent: d.isCurrent ? theme.colorScheme.primary : null,
        selected: d.isCurrent,
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            InkWell(
              onTap: () => setState(() => _expanded = !_expanded),
              child: Padding(
                padding: const EdgeInsets.fromLTRB(16, 12, 8, 12),
                child: Row(
                  children: [
                    _deviceIcon(d, theme),
                    const SizedBox(width: 12),
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Row(
                            children: [
                              Flexible(
                                child: Text(
                                  d.name,
                                  style: theme.textTheme.titleMedium,
                                  overflow: TextOverflow.ellipsis,
                                ),
                              ),
                              const SizedBox(width: 8),
                              StatusChip(
                                status: d.connected
                                    ? HudStatus.online
                                    : HudStatus.offline,
                                compact: true,
                              ),
                              if (widget.isCloudServer) ...[
                                const SizedBox(width: 8),
                                Icon(Icons.cloud_outlined, size: 16, color: theme.colorScheme.primary),
                              ],
                              if (d.isCurrent) ...[
                                const SizedBox(width: 8),
                                Container(
                                  padding: const EdgeInsets.symmetric(
                                    horizontal: 6,
                                    vertical: 1,
                                  ),
                                  decoration: BoxDecoration(
                                    color: theme.colorScheme.primaryContainer,
                                    borderRadius: BorderRadius.circular(4),
                                  ),
                                  child: Text(
                                    'THIS DEVICE',
                                    style: theme.textTheme.labelSmall?.copyWith(
                                      fontSize: 10.5,
                                      letterSpacing: 1.2,
                                      color: theme.colorScheme.primary,
                                    ),
                                  ),
                                ),
                              ],
                            ],
                          ),
                          const SizedBox(height: 2),
                          Text(
                            [
                              if (d.subtitleParts.isNotEmpty) d.subtitleParts,
                              d.lastSeenLabel,
                            ].join(' · '),
                            style: theme.textTheme.bodySmall,
                          ),
                        ],
                      ),
                    ),
                    Icon(
                      _expanded ? Icons.expand_less : Icons.expand_more,
                      color: theme.colorScheme.outline,
                    ),
                  ],
                ),
              ),
            ),
            if (_expanded)
              Container(
                color: theme.colorScheme.surfaceContainerHighest.withValues(
                  alpha: 0.3,
                ),
                padding: const EdgeInsets.fromLTRB(16, 4, 16, 8),
                child: Column(
                  children: [
                    SwitchListTile.adaptive(
                      contentPadding: EdgeInsets.zero,
                      dense: true,
                      title: const Text('Notifications'),
                      value: widget.settings.getDeviceNotifications(d.id),
                      onChanged: (v) =>
                          widget.settings.setDeviceNotifications(d.id, v),
                    ),
                    SwitchListTile.adaptive(
                      contentPadding: EdgeInsets.zero,
                      dense: true,
                      title: const Text('Auto-connect on startup'),
                      value: widget.settings.getDeviceAutoConnect(d.id),
                      onChanged: (v) =>
                          widget.settings.setDeviceAutoConnect(d.id, v),
                    ),
                    if (hasActions) ...[
                      const SizedBox(height: 4),
                      Row(
                        mainAxisAlignment: MainAxisAlignment.end,
                        children: [
                          if (widget.onDisconnect != null)
                            TextButton.icon(
                              onPressed: widget.onDisconnect,
                              icon: const Icon(Icons.link_off, size: 18),
                              label: const Text('Disconnect'),
                            ),
                          if (widget.onRemove != null)
                            TextButton.icon(
                              onPressed: widget.onRemove,
                              icon: Icon(
                                Icons.delete_outline,
                                size: 18,
                                color: theme.colorScheme.error,
                              ),
                              label: Text(
                                'Remove',
                                style: TextStyle(
                                  color: theme.colorScheme.error,
                                ),
                              ),
                            ),
                        ],
                      ),
                    ],
                  ],
                ),
              ),
          ],
        ),
      ),
    );
  }

  Widget _deviceIcon(DeviceInfo d, ThemeData theme) {
    final p = d.platform.toLowerCase();
    IconData icon;
    if (p.contains('ios') || p.contains('android')) {
      icon = Icons.smartphone;
    } else if (p.contains('macos') ||
        p.contains('windows') ||
        p.contains('linux')) {
      icon = Icons.laptop;
    } else if (d.deviceType.toLowerCase().contains('mobile')) {
      icon = Icons.smartphone;
    } else {
      icon = Icons.devices_other;
    }

    return Container(
      width: 40,
      height: 40,
      decoration: BoxDecoration(
        color: d.connected
            ? theme.colorScheme.primaryContainer
            : theme.colorScheme.surfaceContainerHighest,
        borderRadius: BorderRadius.circular(10),
      ),
      child: Icon(
        icon,
        color: d.connected
            ? theme.colorScheme.onPrimaryContainer
            : theme.colorScheme.outline,
        size: 22,
      ),
    );
  }
}
