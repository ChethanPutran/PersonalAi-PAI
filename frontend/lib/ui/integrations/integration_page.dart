import 'dart:async';

import 'package:flutter/material.dart';

import '../../integrations/integration.dart';
import '../../integrations/integrations_api.dart';
import '../theme/theme.dart';
import '../widgets/confirm_dialog.dart';
import '../widgets/pai/pai.dart';
import 'integration_scaffold.dart';
import 'integration_token_dialog.dart';

/// One connected service: whose account, what PAI may do there (a switch for each), a new token, and Disconnect.
class IntegrationPage extends StatefulWidget {
  const IntegrationPage({super.key, required this.service, required this.connection, required this.api});
  final Integration service;
  final IntegrationConnection connection;
  final IntegrationsApi api;

  @override
  State<IntegrationPage> createState() => _IntegrationPageState();
}

class _IntegrationPageState extends State<IntegrationPage> {
  List<IntegrationTool>? _tools; // null until the first answer
  bool _failed = false;
  final _switching = <String>{};
  late bool _needsReconnect = widget.connection.needsReconnect;

  @override
  void initState() {
    super.initState();
    unawaited(_load());
  }

  Future<void> _load() async {
    List<IntegrationTool>? tools;
    try {
      tools = await widget.api.tools(widget.connection.id);
    } catch (_) {
      tools = null;
    }
    if (!mounted) return;
    setState(() {
      _tools = tools ?? _tools;
      _failed = tools == null;
    });
  }

  void _snack(String text) => ScaffoldMessenger.maybeOf(context)?.showSnackBar(SnackBar(content: Text(text)));

  Future<void> _switch(IntegrationTool tool, bool on) async {
    setState(() => _switching.add(tool.name));
    try {
      await widget.api.setToolEnabled(widget.connection.id, tool.name, enabled: on);
    } catch (_) {
      if (mounted) _snack("Couldn't change that. Try again.");
    }
    await _load();
    if (mounted) setState(() => _switching.remove(tool.name));
  }

  Future<void> _newToken() async {
    final done = await showIntegrationTokenDialog(
      context,
      widget.service,
      submit: (token) => widget.api.replaceToken(widget.connection.id, token),
    );
    if (!done || !mounted) return;
    setState(() => _needsReconnect = false);
    await _load();
  }

  Future<void> _disconnect() async {
    final name = widget.service.name;
    final sure = await confirmDestructive(
      context,
      title: 'Disconnect $name?',
      message: 'PAI forgets the token and can no longer use $name. Skills and schedules that use it will stop working.',
      confirmLabel: 'Disconnect',
    );
    if (!sure || !mounted) return;
    try {
      await widget.api.disconnect(widget.connection.id);
      if (mounted) Navigator.of(context).pop();
    } catch (_) {
      if (mounted) _snack("Couldn't disconnect $name. Try again.");
    }
  }

  List<Widget> _group(ToolEffect effect, List<IntegrationTool> tools) => [
    PaiSectionHeader(effect.heading),
    const SizedBox(height: PaiSpacing.sm),
    PaiGroup(
      dividerIndent: 14,
      children: [
        for (final t in tools)
          PaiRow(
            title: t.label,
            subtitle: t.description,
            subtitleLines: 3,
            trailing: Switch(
              key: Key('integration-tool-${t.name}'),
              value: t.enabled,
              onChanged: _switching.contains(t.name) ? null : (on) => unawaited(_switch(t, on)),
            ),
          ),
      ],
    ),
    const SizedBox(height: PaiSpacing.lg),
  ];

  @override
  Widget build(BuildContext context) {
    final p = context.pai;
    final muted = TextStyle(fontSize: 13.5, height: 1.45, color: p.muted);
    final tools = _tools;
    final account = widget.connection.account;
    return IntegrationScaffold(
      title: widget.service.name,
      children: [
        Text(widget.service.description, style: muted),
        if (account.isNotEmpty) Text('Connected as $account.', style: muted),
        if (_needsReconnect)
          Padding(
            padding: const EdgeInsets.only(top: PaiSpacing.sm),
            child: Text(
              '${widget.service.name} no longer accepts the token, so PAI cannot use it. Give it a new one.',
              key: const Key('integration-reconnect'),
              style: muted.copyWith(color: p.amber),
            ),
          ),
        const SizedBox(height: PaiSpacing.lg),
        if (_failed)
          Padding(
            padding: const EdgeInsets.only(bottom: PaiSpacing.lg),
            child: Text("Couldn't load what PAI can do there.", key: const Key('integration-failed'), style: muted),
          )
        else if (tools == null)
          const Center(child: CircularProgressIndicator(strokeWidth: 2)),
        if (tools != null)
          for (final effect in ToolEffect.values)
            if (tools.any((t) => t.effect == effect)) ..._group(effect, [...tools.where((t) => t.effect == effect)]),
        if (widget.service.auth == IntegrationAuth.token)
          Align(
            alignment: Alignment.centerLeft,
            child: TextButton(
              key: const Key('integration-new-token'),
              onPressed: () => unawaited(_newToken()),
              child: const Text('Use a new token'),
            ),
          ),
        Align(
          alignment: Alignment.centerLeft,
          child: TextButton(
            key: const Key('integration-disconnect'),
            onPressed: () => unawaited(_disconnect()),
            child: Text('Disconnect', style: TextStyle(color: p.red)),
          ),
        ),
      ],
    );
  }
}
