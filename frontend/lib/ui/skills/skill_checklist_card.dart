import 'package:flutter/material.dart';

import '../../chat/request_progress.dart';
import '../../skills/skill_checklist.dart';
import '../theme/theme.dart';

/// The steps of the skill a request runs, live: its name, "2 of 4 done", and every step with its mark. Draws nothing
/// for an ordinary request. The tool calls inside a step stay in the activity feed under it.
class SkillChecklistCard extends StatelessWidget {
  const SkillChecklistCard({super.key, required this.progress});
  final RequestProgress progress;

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: progress,
    builder: (context, _) {
      final skill = progress.skill;
      if (skill == null || skill.steps.isEmpty) return const SizedBox.shrink();
      final d = context.design;
      final p = context.pai;
      return Container(
        key: const Key('skill-checklist'),
        margin: const EdgeInsets.only(bottom: PaiSpacing.md),
        padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
        decoration: BoxDecoration(
          color: d.raised,
          borderRadius: BorderRadius.circular(12),
          border: Border.all(color: d.hairline),
        ),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Row(
              children: [
                Expanded(
                  child: Text(
                    skill.name,
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(fontSize: 13.5, fontWeight: FontWeight.w600, color: p.strong),
                  ),
                ),
                const SizedBox(width: 8),
                Text(
                  '${skill.finishedCount} of ${skill.steps.length} done',
                  key: const Key('skill-checklist-count'),
                  style: TextStyle(fontSize: 12, color: p.muted),
                ),
              ],
            ),
            const SizedBox(height: 6),
            for (final step in skill.steps) _StepLine(step, live: !progress.finished),
          ],
        ),
      );
    },
  );
}

class _StepLine extends StatelessWidget {
  const _StepLine(this.step, {required this.live});
  final SkillChecklistStep step;

  /// The request still runs; afterwards an unfinished step shows no spinner.
  final bool live;

  static String _spoken(SkillStepState s) => switch (s) {
    SkillStepState.pending => 'waiting',
    SkillStepState.planning || SkillStepState.running => 'running',
    SkillStepState.done => 'done',
    SkillStepState.failed => 'failed',
    SkillStepState.skipped => 'skipped',
    SkillStepState.unknown => 'unknown',
  };

  @override
  Widget build(BuildContext context) {
    final p = context.pai;
    final failed = step.state == SkillStepState.failed;
    final quiet = step.state == SkillStepState.pending || step.state == SkillStepState.skipped;
    final active = step.state == SkillStepState.running || step.state == SkillStepState.planning;
    final Widget mark = switch (step.state) {
      SkillStepState.done => Icon(Icons.check_circle, size: 16, color: p.green),
      SkillStepState.failed => Icon(Icons.error_outline, size: 16, color: p.red),
      SkillStepState.skipped => Icon(Icons.remove_circle_outline, size: 16, color: p.faint),
      _ when active && live => const SizedBox.square(dimension: 14, child: CircularProgressIndicator(strokeWidth: 2)),
      _ => Icon(Icons.circle_outlined, size: 16, color: p.faint),
    };
    return Semantics(
      label: 'Step ${step.number}, ${_spoken(step.state)}: ${step.title}',
      excludeSemantics: true,
      child: Padding(
        key: Key('skill-step-${step.number}'),
        padding: const EdgeInsets.symmetric(vertical: 4),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            SizedBox(width: 16, height: 18, child: Center(child: mark)),
            const SizedBox(width: 10),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(step.title, style: TextStyle(fontSize: 13.5, height: 1.35, color: quiet ? p.muted : p.strong)),
                  if (step.note != null)
                    Text(step.note!, style: TextStyle(fontSize: 12, height: 1.35, color: failed ? p.red : p.muted)),
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }
}

/// How to answer a skill that stopped at a checkpoint, under the reply that shows the result.
class SkillCheckpointBar extends StatelessWidget {
  const SkillCheckpointBar({
    super.key,
    required this.onContinue,
    required this.onStop,
    this.onChange,
    this.enabled = true,
  });
  final VoidCallback onContinue;
  final VoidCallback onStop;

  /// Null when the step always gives the same result.
  final VoidCallback? onChange;
  final bool enabled;

  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.only(top: PaiSpacing.sm),
    child: Wrap(
      spacing: PaiSpacing.sm,
      runSpacing: PaiSpacing.xs,
      children: [
        FilledButton(
          key: const Key('skill-continue'),
          onPressed: enabled ? onContinue : null,
          child: const Text('Continue'),
        ),
        if (onChange != null)
          TextButton(
            key: const Key('skill-change'),
            onPressed: enabled ? onChange : null,
            child: const Text('Change it…'),
          ),
        TextButton(key: const Key('skill-stop'), onPressed: enabled ? onStop : null, child: const Text('Stop here')),
      ],
    ),
  );
}
