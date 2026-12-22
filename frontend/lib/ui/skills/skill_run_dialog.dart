import 'package:flutter/material.dart';

import '../../skills/skill.dart';
import '../theme/theme.dart';

/// Asks for a skill's values and returns the chat message that starts it, or null when the user cancels.
Future<String?> showSkillRunDialog(BuildContext context, Skill skill) => showDialog<String>(
  context: context,
  builder: (_) => _SkillRunDialog(skill: skill),
);

class _SkillRunDialog extends StatefulWidget {
  const _SkillRunDialog({required this.skill});
  final Skill skill;

  @override
  State<_SkillRunDialog> createState() => _SkillRunDialogState();
}

class _SkillRunDialogState extends State<_SkillRunDialog> {
  static const _maxValueChars = 200; // the server's limit for one value

  late final Map<SkillParameter, TextEditingController> _fields = {
    for (final p in widget.skill.parameters) p: TextEditingController(),
  };

  @override
  void dispose() {
    for (final c in _fields.values) {
      c.dispose();
    }
    super.dispose();
  }

  bool get _complete => _fields.entries.every((e) => !e.key.mustFill || e.value.text.trim().isNotEmpty);

  void _run() {
    if (!_complete) return;
    Navigator.of(context).pop(widget.skill.runMessage({for (final e in _fields.entries) e.key.name: e.value.text}));
  }

  @override
  Widget build(BuildContext context) => AlertDialog(
    title: Text('Run ${widget.skill.name}'),
    content: SizedBox(
      width: 420,
      child: SingleChildScrollView(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            for (final (i, e) in _fields.entries.indexed)
              Padding(
                padding: const EdgeInsets.only(top: PaiSpacing.sm, bottom: PaiSpacing.sm),
                child: TextField(
                  key: Key('skill-param-${e.key.name}'),
                  controller: e.value,
                  autofocus: i == 0,
                  maxLength: _maxValueChars,
                  onChanged: (_) => setState(() {}),
                  onSubmitted: (_) => _run(),
                  decoration: InputDecoration(
                    counterText: '',
                    labelText: e.key.mustFill ? '${e.key.name} (needed)' : e.key.name,
                    helperText: e.key.description.isEmpty ? null : e.key.description,
                    helperMaxLines: 3,
                    hintText: e.key.defaultValue,
                    floatingLabelBehavior: FloatingLabelBehavior.always,
                  ),
                ),
              ),
            const SizedBox(height: PaiSpacing.xs),
            Text(
              'PAI still asks before any step that needs your approval.',
              style: TextStyle(fontSize: 12, color: context.pai.muted),
            ),
          ],
        ),
      ),
    ),
    actions: [
      TextButton(onPressed: () => Navigator.of(context).pop(), child: const Text('Cancel')),
      FilledButton(key: const Key('skill-run-confirm'), onPressed: _complete ? _run : null, child: const Text('Run')),
    ],
  );
}
