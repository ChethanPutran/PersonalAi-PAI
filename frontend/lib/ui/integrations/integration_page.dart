import 'dart:async';

import 'package:flutter/material.dart';

import '../../integrations/integration.dart';
import '../../integrations/integrations_api.dart';
import '../theme/theme.dart';
import '../widgets/confirm_dialog.dart';
import '../widgets/pai/pai.dart';
import 'integration_scaffold.dart';
import 'integration_sign_in.dart';
import 'integration_token_dialog.dart';

/// One connected service: whose account, what PAI may do there (a switch for each), a new token, and Disconnect.
class IntegrationPage extends StatefulWidget {
  const IntegrationPage({
    super.key,
    required this.service,
    required this.connection,
    required this.api,
    this.openBrowser = openInBrowser,
  });
  final Integration service;
  final IntegrationConnection connection;
  final IntegrationsApi api;
  final BrowserLauncher openBrowser;

  @override
  State<IntegrationPage> createState() => _IntegrationPageState();
}

class _IntegrationPageState extends State<IntegrationPage> {
  List<IntegrationTool>? _tools; // null until the first answer
  bool _failed = false;
  bool _looking = false;
  final _switching = <String>{};
  late IntegrationConnection _connection = widget.connection;
  late final AppLifecycleListener _lifecycle; // back from the browser, the user may have signed in again

  bool get _signsIn => widget.service.auth == IntegrationAuth.oauth;

  @override
  void initState() {
    super.initState();
    _lifecycle = AppLifecycleListener(onResume: () => unawaited(_refresh()));
    unawaited(_load());
  }

  @override
  void dispose() {
    _lifecycle.dispose();
    super.dispose();
  }

  /// How the connection stands now, and what PAI can do with it.
  Future<void> _refresh() async {
    try {
      final services = (await widget.api.list()).services;
      final now = services.where((s) => s.id == widget.service.id).firstOrNull?.connection;
      if (now != null && mounted) setState(() => _connection = now);
    } catch (_) {
      // the page keeps what it shows; loading the actions below says what is wrong
    }
    if (mounted) await _load();
  }

  Future<void> _load() async {
    List<IntegrationTool>? tools;
    try {
      tools = await widget.api.tools(_connection.id);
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
      await widget.api.setToolEnabled(_connection.id, tool.name, enabled: on);
    } catch (_) {
      if (mounted) _snack("Couldn't change that. Try again.");
    }
    await _load();
    if (mounted) setState(() => _switching.remove(tool.name));
  }

  Future<void> _lookAgain() async {
    setState(() => _looking = true);
    String? problem;
    try {
      await widget.api.lookAgain(_connection.id);
    } on IntegrationRefusedException catch (e) {
      problem = e.message;
    } catch (_) {
      problem = "Couldn't reach PAI. Try again.";
    }
    if (!mounted) return;
    _snack(problem ?? 'Up to date. New and changed actions are switched off.');
    await _refresh();
    if (mounted) setState(() => _looking = false);
  }

  Future<void> _newToken() async {
    final done = await showIntegrationTokenDialog(
      context,
      widget.service,
      submit: (token) => widget.api.replaceToken(_connection.id, token),
    );
    if (!done || !mounted) return;
    await _refresh();
  }

  Future<void> _disconnect() async {
    final name = widget.service.name;
    final sure = await confirmDestructive(
      context,
      title: 'Disconnect $name?',
      message:
          'PAI forgets ${_signsIn ? 'the sign-in' : 'the token'} and can no longer use $name. Skills and schedules that use it will stop working.',
      confirmLabel: 'Disconnect',
    );
    if (!sure || !mounted) return;
    try {
      await widget.api.disconnect(_connection.id);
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
    final account = _connection.account;
    return IntegrationScaffold(
      title: widget.service.name,
      children: [
        Text(widget.service.description, style: muted),
        if (account.isNotEmpty) Text('Connected as $account.', style: muted),
        if (_connection.needsReconnect)
          Padding(
            padding: const EdgeInsets.only(top: PaiSpacing.sm),
            child: Text(
              _signsIn
                  ? 'The sign-in at ${widget.service.name} has ended, so PAI cannot use it. Sign in again.'
                  : '${widget.service.name} no longer accepts the token, so PAI cannot use it. Give it a new one.',
              key: const Key('integration-reconnect'),
              style: muted.copyWith(color: p.amber),
            ),
          ),
        if (widget.service.custom)
          Padding(
            padding: const EdgeInsets.only(top: PaiSpacing.sm),
            child: Text(
              'PAI did not check this server. The texts below are its own. Read them, then switch on only what you need.',
              key: const Key('integration-custom'),
              style: muted,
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
        if (widget.service.custom)
          Align(
            alignment: Alignment.centerLeft,
            child: TextButton(
              key: const Key('integration-look-again'),
              onPressed: _looking ? null : () => unawaited(_lookAgain()),
              child: Text(_looking ? 'Asking the server…' : 'Look for new actions'),
            ),
          ),
        if (widget.service.auth == IntegrationAuth.token)
          Align(
            alignment: Alignment.centerLeft,
            child: TextButton(
              key: const Key('integration-new-token'),
              onPressed: () => unawaited(_newToken()),
              child: const Text('Use a new token'),
            ),
          ),
        if (_signsIn)
          Align(
            alignment: Alignment.centerLeft,
            child: TextButton(
              key: const Key('integration-sign-in-again'),
              onPressed: () =>
                  unawaited(signInToIntegration(context, widget.api, widget.service, open: widget.openBrowser)),
              child: const Text('Sign in again'),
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
