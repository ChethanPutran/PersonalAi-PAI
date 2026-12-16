import 'package:flutter/material.dart';

import '../../../plugins/models/plugin_info.dart';
import '../../../plugins/models/plugin_update.dart';
import '../../theme/theme.dart';
import '../../widgets/pai/pai.dart';
import '../plugins_screen.dart' show pluginTile;

/// "What's new" for a plugin update: release notes of every version being skipped and the
/// exact capabilities gained/lost, so the user knows what the update changes before accepting.
///
/// Resolves to true if the user tapped Update. [onUpdate] == null hides the button (read-only).
Future<bool?> showPluginUpdateSheet(
  BuildContext context, {
  required PluginInfo plugin,
  required PluginUpdate update,
  bool canUpdate = true,
  String? deviceName,
}) {
  if (!context.design.brackets) {
    return showPaiDialog<bool>(
      context,
      maxWidth: 500,
      builder: (_) => _QuietUpdate(plugin: plugin, update: update, canUpdate: canUpdate, deviceName: deviceName),
    );
  }
  return showModalBottomSheet<bool>(
    useRootNavigator: true,
    context: context,
    isScrollControlled: true,
    showDragHandle: true,
    builder: (_) => _UpdateSheet(plugin: plugin, update: update, canUpdate: canUpdate),
  );
}

class _UpdateSheet extends StatelessWidget {
  final PluginInfo plugin;
  final PluginUpdate update;
  final bool canUpdate;
  const _UpdateSheet({required this.plugin, required this.update, required this.canUpdate});

  @override
  Widget build(BuildContext context) {
    final text = Theme.of(context).textTheme;
    final blocked = update.blocked;
    final hasUpdate = update.updateAvailable && update.latestVersion != null;

    return SafeArea(
      child: ConstrainedBox(
        constraints: BoxConstraints(maxHeight: MediaQuery.of(context).size.height * 0.85),
        child: ListView(
          shrinkWrap: true,
          padding: const EdgeInsets.fromLTRB(PaiSpacing.lg, 0, PaiSpacing.lg, PaiSpacing.lg),
          children: [
            Text(plugin.name, style: text.titleLarge),
            const SizedBox(height: 2),
            Text(
              hasUpdate ? 'v${update.installedVersion} → v${update.latestVersion}' : 'v${update.installedVersion}',
              style: context.pai.mono(size: 13),
            ),
            if (update.addedCapabilities.isNotEmpty ||
                update.removedCapabilities.isNotEmpty ||
                update.changedCapabilities.isNotEmpty) ...[
              const SizedBox(height: PaiSpacing.md),
              Text('Capabilities', style: text.titleSmall),
              for (final c in update.addedCapabilities)
                _line(context, Icons.add_circle_outline, 'New: $c', PaiColors.green),
              for (final c in update.changedCapabilities)
                _line(context, Icons.change_circle_outlined, 'Changed: $c', null),
              for (final c in update.removedCapabilities)
                _line(context, Icons.remove_circle_outline, 'Removed: $c', PaiColors.red),
            ],
            for (final entry in update.changelog.reversed) ...[
              const SizedBox(height: PaiSpacing.md),
              Text('v${entry.version}', style: text.titleSmall),
              if (entry.isEmpty) Text('No release notes.', style: TextStyle(color: context.pai.muted)),
              if (entry.summary.isNotEmpty) Text(entry.summary),
              for (final f in entry.features) _line(context, Icons.auto_awesome_outlined, f, null),
              for (final f in entry.fixes) _line(context, Icons.build_circle_outlined, f, null),
              for (final b in entry.breaking)
                _line(context, Icons.warning_amber_rounded, 'Breaking: $b', PaiColors.red),
            ],
            if (blocked != null) ...[
              const SizedBox(height: PaiSpacing.md),
              _line(
                context,
                Icons.info_outline,
                'v${blocked.version} is available but not usable here: ${blocked.reason}',
                null,
              ),
            ],
            const SizedBox(height: PaiSpacing.lg),
            Row(
              mainAxisAlignment: MainAxisAlignment.end,
              children: [
                TextButton(onPressed: () => Navigator.of(context).pop(false), child: const Text('Close')),
                if (hasUpdate && canUpdate) ...[
                  const SizedBox(width: PaiSpacing.sm),
                  FilledButton(
                    onPressed: () => Navigator.of(context).pop(true),
                    child: Text('Update to v${update.latestVersion}'),
                  ),
                ],
              ],
            ),
          ],
        ),
      ),
    );
  }

  Widget _line(BuildContext context, IconData icon, String label, Color? color) => Padding(
    padding: const EdgeInsets.only(top: 4),
    child: Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Icon(icon, size: 16, color: color),
        const SizedBox(width: 8),
        Expanded(
          child: Text(label, style: color == null ? null : TextStyle(color: color)),
        ),
      ],
    ),
  );
}

/// Board PluginUpdate / PhonePluginUpdate: the plugin's tile with "v1.1.7 → v1.1.9", "What's new in NAME", the
/// capabilities it gains, changes or loses in a grey box, each version's notes, a newer version that cannot be used
/// here, then Close / Update (Update / Not now stacked on a phone).
class _QuietUpdate extends StatelessWidget {
  const _QuietUpdate({required this.plugin, required this.update, required this.canUpdate, this.deviceName});
  final PluginInfo plugin;
  final PluginUpdate update;
  final bool canUpdate;
  final String? deviceName;

  @override
  Widget build(BuildContext context) {
    final pai = context.pai;
    final d = context.design;
    final phone = paiIsPhone(context);
    final blocked = update.blocked;
    final hasUpdate = update.updateAvailable && update.latestVersion != null;
    final (glyph, color) = pluginTile(plugin.id);
    final versions = hasUpdate
        ? 'v${update.installedVersion} → v${update.latestVersion}'
        : 'v${update.installedVersion}';
    final hasCaps =
        update.addedCapabilities.isNotEmpty ||
        update.removedCapabilities.isNotEmpty ||
        update.changedCapabilities.isNotEmpty;
    return PaiDialogBody(
      key: const Key('plugin-update-sheet'),
      primary: hasUpdate && canUpdate
          ? PaiDialogAction(
              'Update to v${update.latestVersion}',
              () => Navigator.of(context).pop(true),
              key: const Key('update-sheet-update'),
            )
          : null,
      secondary: PaiDialogAction(
        phone && hasUpdate && canUpdate ? 'Not now' : 'Close',
        () => Navigator.of(context).pop(false),
        key: const Key('update-sheet-close'),
      ),
      children: [
        Row(
          children: [
            PaiTile(glyph, color: color, size: 40),
            const SizedBox(width: 12),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    phone ? plugin.name : [plugin.name, ?deviceName].join(' · '),
                    style: phone
                        ? TextStyle(fontSize: 17, fontWeight: FontWeight.w600, color: pai.strong)
                        : TextStyle(fontSize: 13, color: pai.muted),
                  ),
                  Text(versions, style: pai.mono(size: 13).copyWith(color: phone ? pai.muted : pai.strong)),
                ],
              ),
            ),
          ],
        ),
        if (!phone) ...[
          const SizedBox(height: 12),
          Text(
            "What's new in ${plugin.name}",
            style: TextStyle(fontSize: 20, fontWeight: FontWeight.w700, color: pai.strong),
          ),
        ],
        if (hasCaps) ...[
          const SizedBox(height: 14),
          Container(
            width: double.infinity,
            padding: const EdgeInsets.fromLTRB(14, 12, 14, 12),
            decoration: BoxDecoration(
              color: d.grouped,
              borderRadius: BorderRadius.circular(10),
              border: Border.all(color: d.hairline),
            ),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  'Capabilities',
                  style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: pai.muted),
                ),
                for (final c in update.addedCapabilities) _cap(context, '+', 'New', c, pai.green),
                for (final c in update.changedCapabilities) _cap(context, '~', 'Changed', c, d.accentText),
                for (final c in update.removedCapabilities) _cap(context, '−', 'Removed', c, pai.red),
              ],
            ),
          ),
        ],
        for (final entry in update.changelog.reversed) ...[
          const SizedBox(height: 16),
          Text(
            'v${entry.version}',
            style: TextStyle(fontSize: 15, fontWeight: FontWeight.w700, color: pai.strong),
          ),
          const SizedBox(height: 4),
          if (entry.isEmpty) Text('No release notes.', style: TextStyle(fontSize: 13.5, color: pai.muted)),
          if (entry.summary.isNotEmpty) _bullet(context, entry.summary),
          for (final f in entry.features) _bullet(context, f),
          for (final f in entry.fixes) _bullet(context, f),
          for (final b in entry.breaking) _bullet(context, 'Breaking: $b', color: pai.red),
        ],
        if (blocked != null) ...[
          const SizedBox(height: 16),
          PaiCallout(
            glyph: PaiGlyphs.warning,
            child: Text.rich(
              TextSpan(
                children: [
                  TextSpan(
                    text: 'v${blocked.version} is available but not usable here: ',
                    style: const TextStyle(fontWeight: FontWeight.w600),
                  ),
                  TextSpan(
                    text: blocked.reason,
                    style: TextStyle(color: pai.muted),
                  ),
                ],
              ),
            ),
          ),
        ],
      ],
    );
  }

  Widget _cap(BuildContext context, String sign, String what, String id, Color color) => Padding(
    padding: const EdgeInsets.only(top: 8),
    child: Row(
      children: [
        Container(
          width: 18,
          height: 18,
          alignment: Alignment.center,
          decoration: BoxDecoration(color: color.withValues(alpha: 0.16), shape: BoxShape.circle),
          child: Text(
            sign,
            style: TextStyle(fontSize: 12, height: 1, fontWeight: FontWeight.w700, color: color),
          ),
        ),
        const SizedBox(width: 8),
        Flexible(
          child: Text.rich(
            TextSpan(
              children: [
                TextSpan(text: '$what: '),
                TextSpan(text: id, style: context.pai.mono(size: 13.5)),
              ],
            ),
            style: TextStyle(fontSize: 14, color: context.pai.strong),
          ),
        ),
      ],
    ),
  );

  Widget _bullet(BuildContext context, String text, {Color? color}) => Padding(
    padding: const EdgeInsets.only(top: 4, left: 4),
    child: Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text('•  ', style: TextStyle(fontSize: 14, color: context.pai.muted)),
        Expanded(
          child: Text(text, style: TextStyle(fontSize: 14, height: 1.45, color: color ?? context.pai.muted)),
        ),
      ],
    ),
  );
}
