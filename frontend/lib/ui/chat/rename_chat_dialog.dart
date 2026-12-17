import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../theme/theme.dart';
import '../widgets/pai/pai.dart';

/// The longest chat title the server accepts (`RenameRequest.title`, PATCH /chat/sessions/{id}).
const int maxChatTitleLength = 256;

/// The title to save from what was typed, or null when it cannot be saved (empty or only spaces). Trimmed and cut
/// to [maxChatTitleLength].
String? cleanChatTitle(String typed) {
  final t = typed.trim();
  if (t.isEmpty) return null;
  return t.length > maxChatTitleLength ? t.substring(0, maxChatTitleLength) : t;
}

/// Asks for a chat's new name, starting from [current]. Returns the cleaned title, or null when the user cancelled
/// (Cancel, Esc, a tap outside) or kept the same name. Enter saves. An empty name is refused in place.
/// Quiet look: the boards' small card (a sheet on a phone); HUD: a Material dialog.
Future<String?> showRenameChatDialog(BuildContext context, {required String current}) async {
  final controller = TextEditingController(text: current)
    ..selection = TextSelection(baseOffset: 0, extentOffset: current.length);
  try {
    final result = context.design.brackets
        ? await showDialog<String>(
            context: context,
            builder: (c) => _HudRename(controller: controller),
          )
        : await showPaiDialog<String>(context, maxWidth: 400, builder: (c) => _QuietRename(controller: controller));
    if (result == null || result == current.trim()) return null;
    return result;
  } finally {
    // The route's widgets may still read the controller during the closing animation.
    WidgetsBinding.instance.addPostFrameCallback((_) => controller.dispose());
  }
}

class _QuietRename extends StatefulWidget {
  const _QuietRename({required this.controller});
  final TextEditingController controller;

  @override
  State<_QuietRename> createState() => _QuietRenameState();
}

class _QuietRenameState extends State<_QuietRename> {
  bool _empty = false;

  void _save() {
    final title = cleanChatTitle(widget.controller.text);
    if (title == null) {
      setState(() => _empty = true);
      return;
    }
    Navigator.pop(context, title);
  }

  @override
  Widget build(BuildContext context) {
    final p = context.pai;
    return PaiDialogBody(
      primary: PaiDialogAction('Save', _save, key: const Key('chat-rename-save')),
      secondary: PaiDialogAction('Cancel', () => Navigator.pop(context), key: const Key('chat-rename-cancel')),
      children: [
        Text(
          'Rename chat',
          style: TextStyle(fontSize: 19, fontWeight: FontWeight.w700, color: p.strong),
        ),
        const SizedBox(height: 14),
        PaiTextBox(
          key: const Key('chat-rename-field'),
          controller: widget.controller,
          large: true,
          autofocus: true,
          error: _empty,
          maxLength: maxChatTitleLength,
          semanticLabel: 'Chat name',
          onChanged: (_) {
            if (_empty) setState(() => _empty = false);
          },
          onSubmitted: (_) => _save(),
        ),
        if (_empty) ...[
          const SizedBox(height: 6),
          Text(
            'Give the chat a name.',
            key: const Key('chat-rename-error'),
            style: TextStyle(fontSize: 12.5, color: p.red),
          ),
        ],
      ],
    );
  }
}

class _HudRename extends StatefulWidget {
  const _HudRename({required this.controller});
  final TextEditingController controller;

  @override
  State<_HudRename> createState() => _HudRenameState();
}

class _HudRenameState extends State<_HudRename> {
  bool _empty = false;

  void _save() {
    final title = cleanChatTitle(widget.controller.text);
    if (title == null) {
      setState(() => _empty = true);
      return;
    }
    Navigator.pop(context, title);
  }

  @override
  Widget build(BuildContext context) => AlertDialog(
    title: const Text('Rename chat'),
    content: TextField(
      key: const Key('chat-rename-field'),
      controller: widget.controller,
      autofocus: true,
      inputFormatters: [LengthLimitingTextInputFormatter(maxChatTitleLength)],
      decoration: InputDecoration(errorText: _empty ? 'Give the chat a name.' : null),
      onChanged: (_) {
        if (_empty) setState(() => _empty = false);
      },
      onSubmitted: (_) => _save(),
    ),
    actions: [
      TextButton(
        key: const Key('chat-rename-cancel'),
        onPressed: () => Navigator.pop(context),
        child: const Text('Cancel'),
      ),
      FilledButton(key: const Key('chat-rename-save'), onPressed: _save, child: const Text('Save')),
    ],
  );
}
