import 'dart:async';

import 'package:flutter/material.dart';

import '../../integrations/integrations_api.dart';
import '../theme/theme.dart';

/// Asks for the name, address and token of an MCP server and adds it. It stays open, with the reason, until the server
/// answers. True when it was added.
Future<bool> showAddServerDialog(BuildContext context, IntegrationsApi api) async =>
    await showDialog<bool>(
      context: context,
      builder: (_) => _AddServerDialog(api: api),
    ) ??
    false;

class _AddServerDialog extends StatefulWidget {
  const _AddServerDialog({required this.api});
  final IntegrationsApi api;

  @override
  State<_AddServerDialog> createState() => _AddServerDialogState();
}

class _AddServerDialogState extends State<_AddServerDialog> {
  final _name = TextEditingController(), _url = TextEditingController(), _token = TextEditingController();
  bool _busy = false;
  String? _error;

  @override
  void dispose() {
    for (final field in [_name, _url, _token]) {
      field.dispose();
    }
    super.dispose();
  }

  bool get _ready => !_busy && _name.text.trim().isNotEmpty && _url.text.trim().isNotEmpty;

  Future<void> _add() async {
    if (!_ready) return;
    setState(() {
      _busy = true;
      _error = null;
    });
    final token = _token.text.trim();
    String? error;
    try {
      await widget.api.addServer(name: _name.text.trim(), url: _url.text.trim(), token: token.isEmpty ? null : token);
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

  Widget _field(String key, TextEditingController controller, String label, {String? hint, bool secret = false}) =>
      Padding(
        padding: const EdgeInsets.only(bottom: PaiSpacing.md),
        child: TextField(
          key: Key('add-server-$key'),
          controller: controller,
          autofocus: key == 'name',
          obscureText: secret,
          autocorrect: false,
          enableSuggestions: false,
          onChanged: (_) => setState(() {}),
          onSubmitted: (_) => unawaited(_add()),
          decoration: InputDecoration(labelText: label, hintText: hint),
        ),
      );

  @override
  Widget build(BuildContext context) {
    final p = context.pai;
    final small = TextStyle(fontSize: 12.5, height: 1.45, color: p.muted);
    return AlertDialog(
      title: const Text('Add a server'),
      content: SizedBox(
        width: 420,
        child: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              _field('name', _name, 'Name'),
              _field('url', _url, 'Address', hint: 'https://example.com/mcp'),
              _field('token', _token, 'Token, if it needs one', secret: true),
              if (_error != null)
                Padding(
                  padding: const EdgeInsets.only(bottom: PaiSpacing.md),
                  child: Text(
                    _error!,
                    key: const Key('add-server-error'),
                    style: small.copyWith(color: p.red),
                  ),
                ),
              Text(
                'PAI tries it now. Only you can use it, its actions start switched off, and PAI asks before each one. '
                'What you ask it to do there is sent to that server.',
                style: small,
              ),
            ],
          ),
        ),
      ),
      actions: [
        TextButton(onPressed: _busy ? null : () => Navigator.of(context).pop(false), child: const Text('Cancel')),
        FilledButton(
          key: const Key('add-server-submit'),
          onPressed: _ready ? () => unawaited(_add()) : null,
          child: Text(_busy ? 'Trying it…' : 'Add'),
        ),
      ],
    );
  }
}
