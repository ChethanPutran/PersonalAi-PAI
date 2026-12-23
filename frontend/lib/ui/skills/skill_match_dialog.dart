import 'dart:async';

import 'package:flutter/material.dart';

import '../../skills/skill.dart';
import '../../skills/skills_api.dart';
import '../theme/theme.dart';

/// Lets the user try a message: which process it would start, or which guides PAI would read for it. Nothing runs.
Future<void> showSkillMatchDialog(BuildContext context, SkillsApi api) => showDialog<void>(
  context: context,
  builder: (_) => _SkillMatchDialog(api: api),
);

class _SkillMatchDialog extends StatefulWidget {
  const _SkillMatchDialog({required this.api});
  final SkillsApi api;

  @override
  State<_SkillMatchDialog> createState() => _SkillMatchDialogState();
}

class _SkillMatchDialogState extends State<_SkillMatchDialog> {
  final _message = TextEditingController();
  SkillMatch? _match;
  bool _busy = false;
  bool _failed = false;

  @override
  void dispose() {
    _message.dispose();
    super.dispose();
  }

  Future<void> _try() async {
    if (_busy || _message.text.trim().isEmpty) return;
    setState(() {
      _busy = true;
      _failed = false;
    });
    try {
      final match = await widget.api.match(_message.text);
      if (mounted) setState(() => _match = match);
    } catch (_) {
      if (mounted) setState(() => _failed = true);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  List<String> get _answer {
    final match = _match;
    if (_failed) return const ["Couldn't check it. Try again."];
    if (match == null) return const [];
    if (match.starts != null) return ['It starts ${match.starts}.'];
    return [
      if (match.guides.isNotEmpty) 'PAI would read: ${match.guides.join(', ')}.',
      for (final e in match.unavailable.entries) '${e.key} fits too, but needs ${e.value.join(', ')}.',
      if (match.guides.isEmpty && match.unavailable.isEmpty)
        'No skill fits. Add a phrase from this message to the one that should.',
    ];
  }

  @override
  Widget build(BuildContext context) => AlertDialog(
    title: const Text('Which skill fits?'),
    content: SizedBox(
      width: 420,
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          TextField(
            key: const Key('skill-match-text'),
            controller: _message,
            autofocus: true,
            minLines: 1,
            maxLines: 4,
            maxLength: 2000,
            onSubmitted: (_) => unawaited(_try()),
            decoration: const InputDecoration(
              counterText: '',
              labelText: 'A message you would send',
              hintText: 'e.g. Write an email to Dana',
              floatingLabelBehavior: FloatingLabelBehavior.always,
            ),
          ),
          for (final line in _answer)
            Padding(
              padding: const EdgeInsets.only(top: PaiSpacing.md),
              child: Text(line, style: TextStyle(height: 1.4, color: _failed ? context.pai.red : null)),
            ),
        ],
      ),
    ),
    actions: [
      TextButton(onPressed: () => Navigator.of(context).pop(), child: const Text('Close')),
      FilledButton(
        key: const Key('skill-match-try'),
        onPressed: _busy ? null : () => unawaited(_try()),
        child: const Text('Try'),
      ),
    ],
  );
}
