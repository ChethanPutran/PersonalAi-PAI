import 'package:flutter/material.dart';

import '../../home/plugin_availability.dart';
import '../../home/starter_goals.dart';
import '../theme/theme.dart';

/// "Try asking": ready-made requests under Home's input.
///
/// Goals that can run now are listed first; tapping one puts it into the input (it is never sent by itself). Goals that
/// need a plugin the user has not turned on come after, marked with what they need, and open Capabilities.
class StarterGallery extends StatelessWidget {
  /// Creates the gallery.
  const StarterGallery({
    super.key,
    required this.availability,
    required this.onUse,
    required this.onOpenCapabilities,
    this.goals = kStarterGoals,
    this.readyLimit = 4,
    this.lockedLimit = 3,
  });

  /// What the user has.
  final PluginAvailability availability;

  /// Puts a goal's text into the input.
  final ValueChanged<String> onUse;

  /// Opens the Capabilities tab, where plugins are turned on.
  final VoidCallback onOpenCapabilities;

  /// The goals to choose from.
  final List<StarterGoal> goals;

  /// How many ready goals and locked goals to show at most.
  final int readyLimit;
  final int lockedLimit;

  @override
  Widget build(BuildContext context) {
    return ListenableBuilder(
      listenable: availability.changes,
      builder: (context, _) {
        final split = splitStarters(goals, availability.isAvailable);
        final ready = split.ready.take(readyLimit).toList();
        final locked = split.locked.take(lockedLimit).toList();
        if (ready.isEmpty && locked.isEmpty) return const SizedBox.shrink();
        final muted = context.pai.muted;
        return Column(
          key: const Key('starter-gallery'),
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text('Try asking', style: Theme.of(context).textTheme.titleSmall),
            const SizedBox(height: PaiSpacing.sm),
            for (final goal in ready)
              ListTile(
                key: Key('starter-ready-${goal.text}'),
                dense: true,
                contentPadding: EdgeInsets.zero,
                leading: const Icon(Icons.north_east, size: 18),
                title: Text(goal.text),
                onTap: () => onUse(goal.text),
              ),
            for (final (goal, missing) in locked)
              ListTile(
                key: Key('starter-locked-${goal.text}'),
                dense: true,
                contentPadding: EdgeInsets.zero,
                leading: Icon(Icons.lock_outline, size: 18, color: muted),
                title: Text(goal.text, style: TextStyle(color: muted)),
                subtitle: Text('Needs ${missing.join(' and ')}. Turn it on in Capabilities.'),
                onTap: onOpenCapabilities,
              ),
          ],
        );
      },
    );
  }
}
