import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../widgets/pai/pai.dart';

/// The buttons under a chat message: Copy, and on the user's own messages Edit.
///
/// Edit only puts the text back in the composer. The sent message stays as it is: PAI has already acted on it, so the
/// changed text goes out as a new request.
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
            tooltip: 'Edit and send again',
            onPressed: widget.onEdit,
            size: 28,
            iconSize: 15,
            round: false,
          ),
      ],
    );
  }
}
