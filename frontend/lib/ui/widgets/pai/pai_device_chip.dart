import 'package:flutter/material.dart';

import '../../../models/device.dart';
import '../../theme/theme.dart';
import 'pai_glyphs.dart';
import 'pai_icons.dart';
import 'pai_list.dart';

/// "Any device": the composer's device chip from the mockups (Home and Assistant).
///
/// Choosing the device a request runs on is not connected to the server yet (owner decision, 2026-12-16): the planner
/// still picks the device. So the chip opens a menu that lists the user's devices, keeps "Any device" selected and
/// says so plainly; nothing chosen here is sent. When `/chat` gains a target device, the selection goes there.
class PaiDeviceChip extends StatelessWidget {
  const PaiDeviceChip({super.key, required this.devices, this.showIcon = false});

  /// The user's devices, read when the menu opens.
  final List<DeviceInfo> Function() devices;

  /// Desktop Home shows a laptop glyph before the label.
  final bool showIcon;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    return MenuAnchor(
      menuChildren: [
        MenuItemButton(
          key: const Key('device-chip-any'),
          leadingIcon: PaiIcon(PaiGlyphs.check, size: 16, color: d.accentText),
          onPressed: () {},
          child: const Text('Any device'),
        ),
        for (final device in devices())
          MenuItemButton(
            key: Key('device-chip-${device.id}'),
            leadingIcon: const SizedBox(width: 16),
            onPressed: null,
            child: Text(device.isCurrent ? '${device.name} (this device)' : device.name),
          ),
        Padding(
          padding: const EdgeInsets.fromLTRB(16, 6, 16, 10),
          child: ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 240),
            child: Text(
              'PAI picks the device for now. Choosing one yourself is coming soon.',
              style: TextStyle(fontSize: 12, color: p.muted),
            ),
          ),
        ),
      ],
      builder: (context, controller, _) => Semantics(
        button: true,
        label: 'Device: any device',
        excludeSemantics: true,
        child: Material(
          color: d.field,
          borderRadius: BorderRadius.circular(14),
          child: InkWell(
            key: const Key('device-chip'),
            borderRadius: BorderRadius.circular(14),
            onTap: () => controller.isOpen ? controller.close() : controller.open(),
            child: ConstrainedBox(
              constraints: BoxConstraints(minHeight: paiIsPhone(context) ? 32 : 28),
              child: Padding(
                padding: const EdgeInsets.symmetric(horizontal: 10),
                child: Row(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    if (showIcon) ...[PaiIcon(PaiGlyphs.laptop, size: 14, color: p.muted), const SizedBox(width: 6)],
                    Text(
                      'Any device',
                      style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w500, color: p.muted),
                    ),
                    const SizedBox(width: 6),
                    PaiIcon(PaiGlyphs.chevronDown, size: 13, color: p.muted),
                  ],
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}
