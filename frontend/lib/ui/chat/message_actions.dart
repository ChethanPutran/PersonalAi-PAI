import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../theme/theme.dart';
import '../widgets/pai/pai.dart';

/// The buttons under a chat message: Copy, and on the user's own messages Edit.
///
/// Edit puts the text back in the composer under an [EditingBar]. Sending it deletes the old message and everything
/// after it, and the chat goes on from the new text (ISS-0507). What PAI already did is not undone.
class MessageActions extends StatefulWidget {
  const MessageActions({super.key, required this.text, this.onEdit, this.alignEnd = false});

  /// The message as written (a reply's markdown source).
  final String text;

  /// Null on PAI's messages.
  final VoidCallback? onEdit;

  /// Under the user's messages the buttons sit on the right, like the bubble.
  final bool alignEnd;

  @override
  State<MessageActions> createState() => _MessageActionsState();
}

class _MessageActionsState extends State<MessageActions> {
  static const _copiedFor = Duration(seconds: 2);
  Timer? _reset;
  bool _copied = false;

  @override
  void dispose() {
    _reset?.cancel();
    super.dispose();
  }

  Future<void> _copy() async {
    try {
      await Clipboard.setData(ClipboardData(text: widget.text));
    } on PlatformException {
      if (mounted) {
        ScaffoldMessenger.maybeOf(context)?.showSnackBar(const SnackBar(content: Text("Couldn't copy the message.")));
      }
      return;
    }
    if (!mounted) return;
    setState(() => _copied = true);
    _reset?.cancel();
    _reset = Timer(_copiedFor, () => setState(() => _copied = false));
  }

  @override
  Widget build(BuildContext context) {
    return Row(
      mainAxisAlignment: widget.alignEnd ? MainAxisAlignment.end : MainAxisAlignment.start,
      children: [
        PaiIconButton(
          key: const Key('message-copy'),
          glyph: _copied ? PaiGlyphs.check : PaiGlyphs.copy,
          tooltip: _copied ? 'Copied' : 'Copy',
          onPressed: _copy,
          size: 28,
          iconSize: 15,
          round: false,
        ),
        if (widget.onEdit != null)
          PaiIconButton(
            key: const Key('message-edit'),
            glyph: PaiGlyphs.edit,
            tooltip: 'Edit',
            onPressed: widget.onEdit,
            size: 28,
            iconSize: 15,
            round: false,
          ),
      ],
    );
  }
}

/// Above the composer while a sent message is being edited: what sending will do, and the way out.
class EditingBar extends StatelessWidget {
  const EditingBar({super.key, required this.hadFiles, required this.onCancel});

  /// The message was sent with files, which are gone from the server once it was answered.
  final bool hadFiles;
  final VoidCallback onCancel;

  @override
  Widget build(BuildContext context) {
    final muted = context.pai.muted;
    return Padding(
      key: const Key('editing-bar'),
      padding: const EdgeInsets.only(bottom: 6),
      child: Row(
        children: [
          Expanded(
            child: Text(
              'Editing your message. Sending it deletes everything below it.'
              '${hadFiles ? ' Attach its files again if they are still needed.' : ''}',
              style: Theme.of(context).textTheme.bodySmall?.copyWith(color: muted),
            ),
          ),
          TextButton(key: const Key('editing-cancel'), onPressed: onCancel, child: const Text('Cancel')),
        ],
      ),
    );
  }
}
