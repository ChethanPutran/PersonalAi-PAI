import 'package:flutter/material.dart';

import '../../cloud_server/cloud_server.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';
import '../widgets/pai/pai.dart';

part 'cloud_server_section_quiet.dart';

String _idleLabel(int minutes) {
  if (minutes < 60) return '$minutes minutes';
  if (minutes == 60) return '1 hour';
  if (minutes % 60 == 0) return '${minutes ~/ 60} hours';
  return '$minutes minutes';
}

HudStatus _hudStatus(CloudServer s) => switch (s.status) {
  'running' => s.deviceOnline ? HudStatus.online : HudStatus.queued,
  'creating' || 'starting' => HudStatus.queued,
  'stopping' || 'destroying' => HudStatus.retrying,
  'failed' => HudStatus.failed,
  _ => HudStatus.offline,
};

/// "Cloud server" in Profile → Devices: create the one PAI-run server, see its state, start / stop / remove it, and
/// change what the owner lets happen on it. Hidden when this PAI does not offer cloud servers.
class CloudServerSection extends StatelessWidget {
  const CloudServerSection({super.key, required this.controller});
  final CloudServerController controller;

  @override
  Widget build(BuildContext context) {
    if (!context.design.brackets) return _QuietCloudServer(controller: controller);
    return ListenableBuilder(
      listenable: controller,
      builder: (context, _) {
        if (!controller.loaded) {
          return const Padding(
            padding: EdgeInsets.all(PaiSpacing.lg),
            child: Center(child: SizedBox(width: 22, height: 22, child: CircularProgressIndicator(strokeWidth: 2))),
          );
        }
        if (!controller.enabled) return const SizedBox.shrink();
        final server = controller.server;
        return Padding(
          padding: const EdgeInsets.symmetric(horizontal: PaiSpacing.lg, vertical: PaiSpacing.xs),
          child: HudPanel(
            brackets: false,
            padding: const EdgeInsets.all(PaiSpacing.md),
            child: server == null ? _Empty(controller: controller) : _Card(controller: controller, server: server),
          ),
        );
      },
    );
  }
}

class _Empty extends StatelessWidget {
  const _Empty({required this.controller});
  final CloudServerController controller;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Row(
          children: [
            Icon(Icons.cloud_outlined, color: theme.colorScheme.primary),
            const SizedBox(width: 10),
            Text('Cloud server', style: theme.textTheme.titleMedium),
          ],
        ),
        const SizedBox(height: 8),
        Text(
          'Run heavy tasks on a server PAI keeps for you, so they do not depend on this phone or laptop. '
          'You can have one. It stops by itself when idle and keeps its files.',
          style: theme.textTheme.bodySmall?.copyWith(color: context.pai.muted),
        ),
        if (controller.error != null) _ErrorText(controller.error!),
        const SizedBox(height: 12),
        GlowButton(
          key: const Key('cloud-server-create'),
          label: 'Create cloud server',
          icon: Icons.add,
          expanded: true,
          onPressed: controller.options == null ? null : () => showCreateCloudServerSheet(context, controller),
        ),
      ],
    );
  }
}

class _ErrorText extends StatelessWidget {
  const _ErrorText(this.text);
  final String text;
  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.only(top: 8),
    child: Text(
      text,
      key: const Key('cloud-server-error'),
      style: TextStyle(color: Theme.of(context).colorScheme.error),
    ),
  );
}

class _Card extends StatelessWidget {
  const _Card({required this.controller, required this.server});
  final CloudServerController controller;
  final CloudServer server;

  Future<void> _confirmRemove(BuildContext context) async {
    final ok = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('Remove cloud server?'),
        content: Text(
          '"${server.name}" will be deleted together with everything saved on it (files and installed '
          'plugins) and its device entry. This cannot be undone.',
        ),
        actions: [
          TextButton(onPressed: () => Navigator.pop(ctx, false), child: const Text('Cancel')),
          FilledButton(
            key: const Key('cloud-server-remove-confirm'),
            style: FilledButton.styleFrom(backgroundColor: Theme.of(ctx).colorScheme.error),
            onPressed: () => Navigator.pop(ctx, true),
            child: const Text('Remove'),
          ),
        ],
      ),
    );
    if (ok == true) await controller.remove();
  }

  Future<void> _showLogs(BuildContext context) async {
    final text = await controller.logs();
    if (text == null || !context.mounted) return;
    await showDialog<void>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('Server output'),
        content: SizedBox(
          width: double.maxFinite,
          child: SingleChildScrollView(
            child: SelectableText(
              text.trim().isEmpty ? 'Nothing printed yet.' : text,
              key: const Key('cloud-server-logs'),
              style: const TextStyle(fontFamily: 'monospace', fontSize: 12),
            ),
          ),
        ),
        actions: [TextButton(onPressed: () => Navigator.pop(ctx), child: const Text('Close'))],
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final busy = controller.working || server.isBusy;
    final idle = {...?controller.options?.idleChoices, server.idleTimeoutMinutes}.toList()..sort();
    return Column(
      key: const Key('cloud-server-card'),
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Row(
          children: [
            Icon(Icons.cloud_outlined, color: theme.colorScheme.primary),
            const SizedBox(width: 10),
            Expanded(
              child: Text(server.name, style: theme.textTheme.titleMedium, overflow: TextOverflow.ellipsis),
            ),
            StatusChip(status: _hudStatus(server), label: server.statusLabel, compact: true),
          ],
        ),
        const SizedBox(height: 6),
        if (server.resources != null) Text(server.resources!.label, style: theme.textTheme.bodySmall),
        if (server.error != null && server.status != 'running') _ErrorText(server.error!),
        if (controller.error != null) _ErrorText(controller.error!),
        const SizedBox(height: 10),
        Wrap(
          spacing: 8,
          runSpacing: 8,
          children: [
            if (server.canStart)
              GlowButton(
                key: const Key('cloud-server-start'),
                label: 'Start',
                icon: Icons.play_arrow,
                dense: true,
                loading: controller.working,
                onPressed: busy ? null : controller.start,
              ),
            if (server.canStop)
              GlowButton(
                key: const Key('cloud-server-stop'),
                label: 'Stop',
                icon: Icons.stop,
                dense: true,
                variant: GlowVariant.outline,
                loading: controller.working,
                onPressed: busy ? null : controller.stop,
              ),
            GlowButton(
              key: const Key('cloud-server-logs-button'),
              label: 'Output',
              icon: Icons.notes,
              dense: true,
              variant: GlowVariant.ghost,
              onPressed: () => _showLogs(context),
            ),
            GlowButton(
              key: const Key('cloud-server-remove'),
              label: 'Remove',
              icon: Icons.delete_outline,
              dense: true,
              variant: GlowVariant.danger,
              onPressed: server.canRemove && !controller.working ? () => _confirmRemove(context) : null,
            ),
          ],
        ),
        const Divider(height: 28),
        Row(
          children: [
            const Expanded(child: Text('Stop automatically after')),
            DropdownButton<int>(
              key: const Key('cloud-server-idle'),
              value: server.idleTimeoutMinutes,
              items: [for (final m in idle) DropdownMenuItem(value: m, child: Text(_idleLabel(m)))],
              onChanged: busy ? null : (m) => m == null ? null : controller.update(idleTimeoutMinutes: m),
            ),
          ],
        ),
        Text(
          'When nothing has run on it for that long. Its files are kept; Start brings it back.',
          style: theme.textTheme.bodySmall?.copyWith(color: context.pai.muted),
        ),
        if (server.limitHours != null) ...[
          const SizedBox(height: 6),
          Text(
            key: const Key('cloud-server-usage'),
            server.quotaExceeded
                ? 'You have used all ${_hours(server.limitHours!)} of server time this month. It can start again next month.'
                : 'Used ${_hours(server.usedHours)} of ${_hours(server.limitHours!)} this month.',
            style: theme.textTheme.bodySmall?.copyWith(color: context.pai.muted),
          ),
        ],
        const SizedBox(height: 8),
        if (controller.switches != null) _Switches(controller: controller, switches: controller.switches!),
      ],
    );
  }
}

class _Switches extends StatelessWidget {
  const _Switches({required this.controller, required this.switches});
  final CloudServerController controller;
  final CloudSwitches switches;

  @override
  Widget build(BuildContext context) {
    Widget tile(String key, String title, String subtitle, bool value, String which) => SwitchListTile(
      key: Key('cloud-switch-$key'),
      contentPadding: EdgeInsets.zero,
      dense: true,
      title: Text(title),
      subtitle: Text(subtitle),
      value: value,
      onChanged: controller.working ? null : (v) => controller.setSwitch(which, v),
    );
    return Column(
      children: [
        tile(
          'install',
          'Let PAI install plugins on it',
          'Remote plugin install from your other devices, schedules and agents.',
          switches.remoteInstall,
          'install',
        ),
        tile(
          'invoke',
          'Let PAI run tasks on it',
          'Remote plugin use. Off means nothing runs there.',
          switches.remoteInvoke,
          'invoke',
        ),
        tile(
          'terminal',
          'Allow a live terminal',
          'Open a shell on it from the app. Asks for your password every time.',
          switches.terminal,
          'terminal',
        ),
        tile(
          'logs',
          'Allow live log streaming',
          'Lets lines of files on the server leave it, to your app.',
          switches.logStreaming,
          'logs',
        ),
      ],
    );
  }
}

/// The create form: name, size, auto-stop and the four switches. Returns true when the server was created.
Future<bool?> showCreateCloudServerSheet(BuildContext context, CloudServerController controller) {
  return showModalBottomSheet<bool>(
    useRootNavigator: true,
    context: context,
    isScrollControlled: true,
    showDragHandle: true,
    builder: (_) => CreateCloudServerSheet(controller: controller),
  );
}

class CreateCloudServerSheet extends StatefulWidget {
  const CreateCloudServerSheet({super.key, required this.controller});
  final CloudServerController controller;

  @override
  State<CreateCloudServerSheet> createState() => _CreateCloudServerSheetState();
}

class _CreateCloudServerSheetState extends State<CreateCloudServerSheet> {
  late final CloudServerOptions _o = widget.controller.options!;
  final _name = TextEditingController(text: 'My cloud server');
  late String _preset = _o.defaultPreset;
  late int _idle = _o.idleDefault;
  late CloudSwitches _switches = _o.defaults;
  bool _busy = false;
  String? _error;

  @override
  void dispose() {
    _name.dispose();
    super.dispose();
  }

  Future<void> _create() async {
    setState(() {
      _busy = true;
      _error = null;
    });
    final ok = await widget.controller.create(
      name: _name.text,
      preset: _preset,
      idleTimeoutMinutes: _idle,
      switches: _switches,
    );
    if (!mounted) return;
    if (ok) {
      Navigator.pop(context, true);
    } else {
      final message = widget.controller.error ?? 'Could not create the server.';
      widget.controller.clearError(); // shown here, not twice (the card behind the sheet would repeat it)
      setState(() {
        _busy = false;
        _error = message;
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final bottom = MediaQuery.of(context).viewInsets.bottom;
    Widget sw(String key, String title, String sub, bool v, CloudSwitches Function(bool) set) => SwitchListTile(
      key: Key('new-switch-$key'),
      contentPadding: EdgeInsets.zero,
      title: Text(title),
      subtitle: Text(sub),
      value: v,
      onChanged: _busy ? null : (x) => setState(() => _switches = set(x)),
    );
    return Padding(
      padding: EdgeInsets.fromLTRB(PaiSpacing.lg, 0, PaiSpacing.lg, PaiSpacing.lg + bottom),
      child: SingleChildScrollView(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text('New cloud server', style: theme.textTheme.titleLarge),
            const SizedBox(height: 12),
            TextField(
              key: const Key('cloud-name-field'),
              controller: _name,
              maxLength: 80,
              decoration: const InputDecoration(labelText: 'Name'),
              onChanged: (_) => setState(() {}),
            ),
            const SizedBox(height: 4),
            Text('Size', style: theme.textTheme.labelLarge),
            const SizedBox(height: 6),
            Wrap(
              spacing: 8,
              children: [
                for (final p in _o.presets.keys)
                  ChoiceChip(
                    key: Key('cloud-preset-$p'),
                    label: Text(p[0].toUpperCase() + p.substring(1)),
                    selected: _preset == p,
                    onSelected: _busy ? null : (_) => setState(() => _preset = p),
                  ),
              ],
            ),
            const SizedBox(height: 6),
            Text(_o.presets[_preset]!.label, key: const Key('cloud-preset-summary'), style: theme.textTheme.bodySmall),
            const SizedBox(height: 14),
            DropdownButtonFormField<int>(
              key: const Key('cloud-idle-field'),
              initialValue: _idle,
              decoration: const InputDecoration(
                labelText: 'Stop automatically after',
                helperText: 'Idle time. Its files are kept when it stops.',
              ),
              items: [for (final m in _o.idleChoices) DropdownMenuItem(value: m, child: Text(_idleLabel(m)))],
              onChanged: _busy ? null : (m) => setState(() => _idle = m ?? _idle),
            ),
            const SizedBox(height: 10),
            Text('What PAI may do on it', style: theme.textTheme.labelLarge),
            sw(
              'install',
              'Install plugins',
              'From your other devices, schedules and agents.',
              _switches.remoteInstall,
              (x) => _switches.copyWith(remoteInstall: x),
            ),
            sw(
              'invoke',
              'Run tasks',
              'Without this nothing runs on the server.',
              _switches.remoteInvoke,
              (x) => _switches.copyWith(remoteInvoke: x),
            ),
            sw(
              'terminal',
              'Live terminal',
              'A shell you open yourself; asks for your password each time.',
              _switches.terminal,
              (x) => _switches.copyWith(terminal: x),
            ),
            sw(
              'logs',
              'Live log streaming',
              'Lets lines of files on the server reach your app.',
              _switches.logStreaming,
              (x) => _switches.copyWith(logStreaming: x),
            ),
            Text('You can change these later.', style: theme.textTheme.bodySmall?.copyWith(color: context.pai.muted)),
            if (_error != null) _ErrorText(_error!),
            const SizedBox(height: 14),
            GlowButton(
              key: const Key('cloud-create-submit'),
              label: 'Create',
              icon: Icons.cloud_upload_outlined,
              expanded: true,
              loading: _busy,
              onPressed: _busy || _name.text.trim().isEmpty ? null : _create,
            ),
          ],
        ),
      ),
    );
  }
}

String _hours(double h) => '${h == h.roundToDouble() ? h.toInt() : h.toStringAsFixed(1)} h';
