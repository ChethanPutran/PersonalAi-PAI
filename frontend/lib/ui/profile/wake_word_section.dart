import 'package:flutter/material.dart';

import '../../core/api/api_client.dart';
import '../../services/voice/wake_word.dart';
import '../theme/theme.dart';
import '../widgets/pai/pai.dart';

part 'wake_word_section_quiet.dart';

/// "Wake word" in Profile → Preferences: pick one of the words openWakeWord ships (or one an admin added), or ask for a
/// phrase of your own. An admin trains custom words; the request list shows where each one stands.
class WakeWordSection extends StatefulWidget {
  final WakeWordService service;

  /// Whether this device can listen for the word (the detector's `supported`).
  final bool listeningSupported;
  const WakeWordSection({super.key, required this.service, this.listeningSupported = false});

  @override
  State<WakeWordSection> createState() => _WakeWordSectionState();
}

class _WakeWordSectionState extends State<WakeWordSection> {
  WakeWordCatalog? _catalog;
  WakeWordChoice _choice = const WakeWordChoice();
  String? _error;
  bool _loading = true;

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    setState(() {
      _loading = true;
      _error = null;
    });
    try {
      final catalog = await widget.service.load();
      final choice = await WakeWordChoiceStore.load();
      if (!mounted) return;
      setState(() {
        _catalog = catalog;
        _choice = choice;
        _loading = false;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _error = 'Could not load wake words.';
        _loading = false;
      });
    }
  }

  void _set(WakeWordChoice c) {
    setState(() => _choice = c);
    WakeWordChoiceStore.save(c);
  }

  Future<void> _askForOwn() async {
    final quiet = !context.design.brackets;
    final phrase = await showDialog<String>(
      context: context,
      builder: (_) => quiet ? const _QuietPhraseDialog() : const _PhraseDialog(),
    );
    if (phrase == null || phrase.trim().isEmpty) return;
    try {
      await widget.service.request(phrase.trim());
      await _load();
    } on ApiException catch (e) {
      final body = e.body;
      final reason = body is Map && body['detail'] is String ? body['detail'] as String : 'The request was refused.';
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(reason)));
    } catch (_) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text('Could not send the request.')));
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    if (!context.design.brackets) return _quietBuild(context);
    if (_loading) {
      return const Padding(padding: EdgeInsets.all(16), child: LinearProgressIndicator());
    }
    final catalog = _catalog;
    if (_error != null || catalog == null) {
      return ListTile(
        title: Text(_error ?? 'Wake words are unavailable.'),
        trailing: TextButton(onPressed: _load, child: const Text('Retry')),
      );
    }
    if (!catalog.enabled) {
      return const ListTile(title: Text('Wake words are turned off on this server.'));
    }
    final words = catalog.words;
    final selected = words.any((w) => w.id == _choice.wordId) ? _choice.wordId : null;
    final theme = Theme.of(context);
    return Padding(
      padding: const EdgeInsets.fromLTRB(16, 0, 16, 16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          SwitchListTile(
            key: const Key('wake-enabled'),
            contentPadding: EdgeInsets.zero,
            title: const Text('Listen for a wake word'),
            subtitle: Text(
              widget.listeningSupported
                  ? 'Heard on this device only while the app is open; the audio is scored here and never sent or stored.'
                  : 'This device cannot listen for a wake word. Your choice is saved for devices that can.',
            ),
            value: _choice.enabled,
            onChanged: (v) => _set(_choice.copyWith(enabled: v)),
          ),
          DropdownButtonFormField<String>(
            key: const Key('wake-word'),
            initialValue: selected,
            decoration: const InputDecoration(labelText: 'Wake word'),
            items: [
              for (final w in words)
                DropdownMenuItem(value: w.id, child: Text(w.custom ? '${w.label} (custom)' : w.label)),
            ],
            onChanged: (id) => id == null ? null : _set(_choice.copyWith(wordId: id)),
          ),
          const SizedBox(height: 8),
          Align(
            alignment: Alignment.centerLeft,
            child: TextButton.icon(
              key: const Key('wake-ask'),
              onPressed: _askForOwn,
              icon: const Icon(Icons.add),
              label: const Text('Ask for my own wake word'),
            ),
          ),
          for (final r in catalog.requests)
            ListTile(
              dense: true,
              contentPadding: EdgeInsets.zero,
              title: Text(r.phrase),
              subtitle: Text(switch (r.status) {
                'done' => 'Ready: pick it in the list above.${r.note.isEmpty ? '' : ' ${r.note}'}',
                'rejected' => 'Not possible.${r.note.isEmpty ? '' : ' ${r.note}'}',
                _ => 'Waiting for an administrator to train it.',
              }, style: theme.textTheme.bodySmall),
            ),
        ],
      ),
    );
  }
}

/// Owns its text controller, so the controller is disposed only when the dialog is really gone (after its closing animation).
class _PhraseDialog extends StatefulWidget {
  const _PhraseDialog();

  @override
  State<_PhraseDialog> createState() => _PhraseDialogState();
}

class _PhraseDialogState extends State<_PhraseDialog> {
  final _controller = TextEditingController();

  @override
  void dispose() {
    _controller.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    return AlertDialog(
      title: const Text('Ask for your own wake word'),
      content: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Text(
            'Type the phrase you want, e.g. "Hey Nova". An administrator trains it for you and adds it to '
            'this list; the request shows here until it is ready.',
          ),
          const SizedBox(height: 12),
          TextField(
            key: const Key('wake-phrase'),
            controller: _controller,
            maxLength: 40,
            decoration: const InputDecoration(labelText: 'Phrase'),
          ),
        ],
      ),
      actions: [
        TextButton(onPressed: () => Navigator.pop(context), child: const Text('Cancel')),
        FilledButton(onPressed: () => Navigator.pop(context, _controller.text), child: const Text('Send request')),
      ],
    );
  }
}
