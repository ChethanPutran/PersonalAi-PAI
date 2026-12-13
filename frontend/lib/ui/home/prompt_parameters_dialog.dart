import 'package:flutter/material.dart';

import '../../home/prompt_template.dart';
import '../theme/theme.dart';

/// Asks for the blanks of [template] and returns the finished request, or null when the user cancels.
Future<String?> showPromptParametersDialog(BuildContext context, PromptTemplate template) {
  return showDialog<String>(
    context: context,
    builder: (_) => _PromptParametersDialog(template: template),
  );
}

class _PromptParametersDialog extends StatefulWidget {
  const _PromptParametersDialog({required this.template});

  final PromptTemplate template;

  @override
  State<_PromptParametersDialog> createState() => _PromptParametersDialogState();
}

class _PromptParametersDialogState extends State<_PromptParametersDialog> {
  late final Map<String, TextEditingController> _controllers = {
    for (final name in widget.template.placeholders) name: TextEditingController(),
  };

  @override
  void dispose() {
    for (final controller in _controllers.values) {
      controller.dispose();
    }
    super.dispose();
  }

  Map<String, String> get _values => {for (final e in _controllers.entries) e.key: e.value.text};

  String? get _filled => widget.template.fill(_values);

  @override
  Widget build(BuildContext context) {
    return AlertDialog(
      title: const Text('Fill in the blanks'),
      content: SingleChildScrollView(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(widget.template.text, style: TextStyle(color: context.pai.muted)),
            const SizedBox(height: PaiSpacing.md),
            for (final entry in _controllers.entries)
              Padding(
                padding: const EdgeInsets.only(bottom: PaiSpacing.sm),
                child: TextField(
                  key: Key('param-${entry.key}'),
                  controller: entry.value,
                  autofocus: entry.key == _controllers.keys.first,
                  maxLength: PromptTemplate.maxValueChars,
                  decoration: InputDecoration(labelText: entry.key, counterText: ''),
                  onChanged: (_) => setState(() {}),
                ),
              ),
          ],
        ),
      ),
      actions: [
        TextButton(onPressed: () => Navigator.of(context).pop(), child: const Text('Cancel')),
        FilledButton(
          key: const Key('param-use'),
          onPressed: _filled == null ? null : () => Navigator.of(context).pop(_filled),
          child: const Text('Use'),
        ),
      ],
    );
  }
}
