import 'package:cross_file/cross_file.dart';
import 'package:desktop_drop/desktop_drop.dart';
import 'package:flutter/material.dart';

import '../theme/theme.dart';
import 'chat_quiet.dart' show QuietDropHint;

/// Lets files be dropped anywhere on the chat (desktop and web; a no-op where the platform has no drag and drop).
/// While files are over it, a hint says where they will go. [enabled] false ignores drops (e.g. while a reply streams).
class ChatDropZone extends StatefulWidget {
  const ChatDropZone({super.key, required this.child, required this.onFiles, this.enabled = true});
  final Widget child;
  final bool enabled;
  final void Function(List<XFile> files) onFiles;

  @override
  State<ChatDropZone> createState() => _ChatDropZoneState();
}

class _ChatDropZoneState extends State<ChatDropZone> {
  bool _over = false;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    return DropTarget(
      enable: widget.enabled,
      onDragEntered: (_) => setState(() => _over = true),
      onDragExited: (_) => setState(() => _over = false),
      onDragDone: (d) {
        setState(() => _over = false);
        if (d.files.isNotEmpty) widget.onFiles(d.files);
      },
      child: Stack(
        children: [
          widget.child,
          if (_over && !context.design.brackets)
            const Positioned.fill(left: 8, top: 8, right: 8, bottom: 8, child: IgnorePointer(child: QuietDropHint()))
          else if (_over)
            Positioned.fill(
              child: IgnorePointer(
                child: Container(
                  key: const Key('drop-hint'),
                  margin: const EdgeInsets.all(PaiSpacing.sm),
                  decoration: BoxDecoration(
                    color: scheme.primary.withValues(alpha: 0.12),
                    border: Border.all(color: scheme.primary, width: 2),
                    borderRadius: BorderRadius.circular(PaiRadii.md),
                  ),
                  alignment: Alignment.center,
                  child: Text(
                    'Drop files to attach',
                    style: Theme.of(context).textTheme.titleMedium?.copyWith(color: scheme.primary),
                  ),
                ),
              ),
            ),
        ],
      ),
    );
  }
}
