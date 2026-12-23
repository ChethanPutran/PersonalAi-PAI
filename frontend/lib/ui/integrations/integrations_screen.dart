import 'dart:async';

import 'package:flutter/material.dart';

import '../../integrations/integration.dart';
import '../../integrations/integrations_api.dart';
import '../theme/theme.dart';
import '../widgets/pai/pai.dart';
import 'integration_page.dart';
import 'integration_scaffold.dart';
import 'integration_token_dialog.dart';

/// The outside services PAI can use for the user: which are connected, and connecting one (PAI-PLG-019).
class IntegrationsScreen extends StatefulWidget {
  const IntegrationsScreen({super.key, required this.api});
  final IntegrationsApi api;

  @override
  State<IntegrationsScreen> createState() => _IntegrationsScreenState();
}

class _IntegrationsScreenState extends State<IntegrationsScreen> {
  List<Integration>? _services; // null until the first answer
  String? _error;
  String? _connecting; // the service being connected without a token

  @override
  void initState() {
    super.initState();
    unawaited(_load());
  }

  Future<void> _load() async {
    List<Integration> services = _services ?? const [];
    String? error;
    try {
      services = await widget.api.list();
    } on IntegrationsDisabledException {
      services = const [];
      error = 'Integrations are switched off on this server.';
    } catch (_) {
      error = "Couldn't load your integrations. Check your connection and try again.";
    }
    if (!mounted) return;
    setState(() {
      _services = services;
      _error = error;
    });
  }

  Future<void> _connect(Integration service) async {
    if (service.auth == IntegrationAuth.token) {
      final done = await showIntegrationTokenDialog(
        context,
        service,
        submit: (token) => widget.api.connect(service.id, token: token),
      );
      if (done && mounted) await _load();
      return;
    }
    setState(() => _connecting = service.id);
    String? problem;
    try {
      await widget.api.connect(service.id);
    } on IntegrationRefusedException catch (e) {
      problem = e.message;
    } catch (_) {
      problem = "Couldn't connect ${service.name}. Try again.";
    }
    if (!mounted) return;
    setState(() => _connecting = null);
    if (problem != null) {
      ScaffoldMessenger.maybeOf(context)?.showSnackBar(SnackBar(content: Text(problem)));
    }
    await _load();
  }

  Future<void> _open(Integration service, IntegrationConnection connection) async {
    await Navigator.of(context).push<void>(
      MaterialPageRoute(
        builder: (_) => IntegrationPage(service: service, connection: connection, api: widget.api),
      ),
    );
    if (mounted) await _load(); // tools, token or the whole connection may have changed there
  }

  Widget _row(Integration service) {
    final connection = service.connection;
    final busy = _connecting == service.id;
    final canConnect = connection == null && service.auth != IntegrationAuth.unknown;
    final subtitle = switch (connection) {
      null when service.auth == IntegrationAuth.unknown => 'Update the app to connect this one',
      null => service.description,
      IntegrationConnection(needsReconnect: true) => 'Needs a new token',
      IntegrationConnection(:final account, :final toolsOn, :final toolsTotal) => [
        account.isEmpty ? 'Connected' : 'Connected as $account',
        '$toolsOn of $toolsTotal actions on',
      ].join(' · '),
    };
    return PaiRow(
      key: Key('integration-${service.id}'),
      title: service.name,
      subtitle: subtitle,
      subtitleLines: 2,
      subtitleColor: connection?.needsReconnect ?? false ? context.pai.amber : null,
      trailing: canConnect
          ? PaiPillButton(
              key: Key('integration-connect-${service.id}'),
              label: busy ? 'Connecting…' : 'Connect',
              onPressed: _connecting == null ? () => unawaited(_connect(service)) : null,
            )
          : null,
      chevron: connection != null,
      onTap: connection == null ? null : () => unawaited(_open(service, connection)),
    );
  }

  @override
  Widget build(BuildContext context) {
    final muted = TextStyle(fontSize: 13.5, height: 1.45, color: context.pai.muted);
    final services = _services;
    return IntegrationScaffold(
      title: 'Integrations',
      children: [
        Text('Services PAI can use for you. It uses only what you connect here.', style: muted),
        const SizedBox(height: PaiSpacing.lg),
        if (services == null) const Center(child: CircularProgressIndicator(strokeWidth: 2)),
        if (_error != null) ...[
          Text(_error!, key: const Key('integrations-error'), style: muted),
          const SizedBox(height: PaiSpacing.md),
          Align(
            alignment: Alignment.centerLeft,
            child: PaiPillButton(
              key: const Key('integrations-retry'),
              label: 'Try again',
              onPressed: () => unawaited(_load()),
            ),
          ),
          const SizedBox(height: PaiSpacing.lg),
        ],
        if (services != null && services.isNotEmpty)
          PaiGroup(dividerIndent: 14, children: [for (final s in services) _row(s)]),
      ],
    );
  }
}
