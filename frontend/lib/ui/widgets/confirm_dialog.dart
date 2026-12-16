import 'package:flutter/material.dart';

import '../theme/theme.dart';
import 'pai/pai_dialog.dart';

/// Ask before something that cannot be undone. Returns true only on an explicit confirm. In the quiet look it is
/// the boards' small card (an action sheet on a phone) with an optional [eyebrow] ("Notes · Delete").
Future<bool> confirmDestructive(
  BuildContext context, {
  required String title,
  required String message,
  required String confirmLabel,
  String? eyebrow,
  String cancelLabel = 'Cancel',
}) async {
  if (!context.design.brackets) {
    return showQuietConfirm(
      context,
      eyebrow: eyebrow,
      title: title,
      message: message,
      confirmLabel: confirmLabel,
      cancelLabel: cancelLabel,
    );
  }
  final ok = await showDialog<bool>(
    context: context,
    builder: (ctx) => AlertDialog(
      title: Text(title),
      content: Text(message),
      actions: [
        TextButton(
          key: const Key('destructive-cancel'),
          onPressed: () => Navigator.pop(ctx, false),
          child: Text(cancelLabel),
        ),
        FilledButton(
          key: const Key('destructive-confirm'),
          style: FilledButton.styleFrom(backgroundColor: Theme.of(ctx).colorScheme.error),
          onPressed: () => Navigator.pop(ctx, true),
          child: Text(confirmLabel),
        ),
      ],
    ),
  );
  return ok == true;
}
