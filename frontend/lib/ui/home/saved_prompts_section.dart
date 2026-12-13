import 'package:flutter/material.dart';

import '../../home/prompt_template.dart';
import '../../home/saved_prompts_controller.dart';
import '../theme/theme.dart';
import 'prompt_parameters_dialog.dart';

/// "Saved prompts" on Home: the user's own kept requests. Tapping one puts it into the input (it is never sent by
/// itself); the trash icon deletes it. Shows nothing until the first load succeeds, and says so when a load failed.
class SavedPromptsSection extends StatelessWidget {
  /// Creates the section.
  const SavedPromptsSection({super.key, required this.controller, required this.onUse});

  /// Where the prompts come from.
  final SavedPromptsController controller;

  /// Puts a prompt's text into the input.
  final ValueChanged<String> onUse;

  @override
  Widget build(BuildContext context) {
    return ListenableBuilder(
      listenable: controller,
      builder: (context, _) {
        final muted = context.pai.muted;
        final prompts = controller.prompts;
        final error = controller.error;
        if (!controller.isLoaded && error == null) return const SizedBox.shrink();
        return Column(
          key: const Key('saved-prompts'),
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text('Saved prompts', style: Theme.of(context).textTheme.titleSmall),
            const SizedBox(height: PaiSpacing.sm),
            if (error != null)
              Text(
                error,
                key: const Key('saved-prompts-error'),
                style: TextStyle(color: muted),
              ),
            if (controller.isLoaded && prompts.isEmpty)
              Text(
                'Nothing saved yet. Type a request and tap the bookmark to keep it.',
                key: const Key('saved-prompts-empty'),
                style: TextStyle(color: muted),
              ),
            for (final prompt in prompts)
              ListTile(
                key: Key('saved-${prompt.id}'),
                dense: true,
                contentPadding: EdgeInsets.zero,
                leading: const Icon(Icons.bookmark_outline, size: 18),
                title: Text(prompt.title, maxLines: 1, overflow: TextOverflow.ellipsis),
                subtitle: prompt.title == prompt.text
                    ? null
                    : Text(
                        prompt.text,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(color: muted),
                      ),
                trailing: IconButton(
                  key: Key('saved-delete-${prompt.id}'),
                  tooltip: 'Delete',
                  icon: const Icon(Icons.delete_outline, size: 18),
                  onPressed: () => controller.delete(prompt),
                ),
                onTap: () async {
                  var text = prompt.text;
                  final template = PromptTemplate.parse(prompt.text);
                  if (template.hasPlaceholders) {
                    final filled = await showPromptParametersDialog(context, template);
                    if (filled == null) return; // cancelled: nothing changes and the use is not recorded
                    text = filled;
                  }
                  onUse(text);
                  controller.markUsed(prompt);
                },
              ),
          ],
        );
      },
    );
  }
}
