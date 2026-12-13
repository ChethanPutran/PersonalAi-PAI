import 'package:flutter/material.dart';

import '../../models/device_state.dart';
import '../widgets/hud/hud.dart';

/// The visual status for a device state. Connecting and error borrow the info and failed looks; the label keeps the
/// real state name so nothing is said that the backend did not report.
HudStatus hudStatusForDevice(DeviceState state) => switch (state) {
  DeviceState.online => HudStatus.online,
  DeviceState.offline || DeviceState.unknown => HudStatus.offline,
  DeviceState.connecting => HudStatus.info,
  DeviceState.error => HudStatus.failed,
};

/// A status pill for [state], used by the Devices tab and Home.
class DeviceStateChip extends StatelessWidget {
  /// Creates the pill; [label] replaces the state's name (Home adds the device name).
  const DeviceStateChip({super.key, required this.state, this.label, this.compact = false});

  /// What to show.
  final DeviceState state;

  /// Text to show instead of the state's own label.
  final String? label;

  /// Smaller pill.
  final bool compact;

  @override
  Widget build(BuildContext context) =>
      StatusChip(status: hudStatusForDevice(state), label: label ?? state.label, compact: compact);
}
