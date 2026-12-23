import 'dart:async';

import 'package:flutter/material.dart';

import '../../integrations/integration.dart';
import '../../integrations/integrations_api.dart';
import '../theme/theme.dart';

/// Asks for a token and hands it to [submit]. It stays open, with the reason, until the service accepts one. True when
/// it did.
Future<bool> showIntegrationTokenDialog(
  BuildContext context,
  Integration service, {
  required Future<void> Function(String token) submit,
}) async =>
    await showDialog<bool>(
      context: context,
      builder: (_) => _TokenDialog(service: service, submit: submit),
    ) ??
    false;

class _TokenDialog extends StatefulWidget {
  const _TokenDialog({required this.service, required this.submit});
  final Integration service;
  final Future<void> Function(String token) submit;

  @override
  State<_TokenDialog> createState() => _TokenDialogState();
}

class _TokenDialogState extends State<_TokenDialog> {
  final _token = TextEditingController();
  bool _busy = false;
  String? _error;

  @override
  void dispose() {
    _token.dispose();
    super.dispose();
  }

  bool get _ready => !_busy && _token.text.trim().isNotEmpty;

  Future<void> _connect() async {
    if (!_ready) return;
    setState(() {
      _busy = true;
      _error = null;
    });
    String? error;
    try {
      await widget.submit(_token.text.trim());
    } on IntegrationRefusedException catch (e) {
      error = e.message;
    } catch (_) {
      error = "Couldn't reach PAI. Check your connection and try again.";
    }
    if (!mounted) return;
    if (error == null) {
      Navigator.of(context).pop(true);
    } else {
      setState(() {
        _busy = false;
        _error = error;
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    final muted = TextStyle(fontSize: 13.5, height: 1.45, color: context.pai.muted);
    return AlertDialog(
      title: Text('Connect ${widget.service.name}'),
      content: SizedBox(
        width: 420,
        child: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Text(widget.service.description, style: muted),
              const SizedBox(height: PaiSpacing.md),
              Text(widget.service.tokenHelp, style: muted),
              const SizedBox(height: PaiSpacing.md),
              TextField(
                key: const Key('integration-token'),
                controller: _token,
                autofocus: true,
                obscureText: true,
                autocorrect: false,
                enableSuggestions: false,
                onChanged: (_) => setState(() {}),
                onSubmitted: (_) => unawaited(_connect()),
                decoration: InputDecoration(labelText: 'Token', errorText: _error, errorMaxLines: 4),
              ),
              const SizedBox(height: PaiSpacing.sm),
              Text(
                'PAI tries it now, keeps it encrypted on your server and never shows it again.',
                style: TextStyle(fontSize: 12, color: context.pai.muted),
              ),
            ],
          ),
        ),
      ),
      actions: [
        TextButton(onPressed: _busy ? null : () => Navigator.of(context).pop(false), child: const Text('Cancel')),
        FilledButton(
          key: const Key('integration-token-submit'),
          onPressed: _ready ? () => unawaited(_connect()) : null,
          child: Text(_busy ? 'Trying it…' : 'Connect'),
        ),
      ],
    );
  }
}
