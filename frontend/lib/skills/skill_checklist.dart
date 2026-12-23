/// Where one step of a running skill stands (the server's outline step states).
enum SkillStepState {
  pending('pending'),

  /// PAI is working out how to do it.
  planning('expanding'),
  running('running'),
  done('done'),
  failed('failed'),
  skipped('skipped'),
  unknown('');

  const SkillStepState(this.wire);
  final String wire;

  static SkillStepState fromWire(Object? raw) => values.firstWhere((v) => v.wire == raw, orElse: () => unknown);
}

/// One line of the checklist.
class SkillChecklistStep {
  SkillChecklistStep({required this.number, required this.title, required this.state, this.note});

  /// Counted from 1, in the skill's own order.
  final int number;
  final String title;
  SkillStepState state;

  /// Why it failed or was skipped, in the server's words.
  String? note;

  /// Null when [raw] has no step number.
  static SkillChecklistStep? tryParse(Object? raw) {
    if (raw is! Map || raw['step'] is! int) return null;
    final note = raw['note']?.toString().trim() ?? '';
    return SkillChecklistStep(
      number: raw['step'] as int,
      title: raw['title']?.toString() ?? '',
      state: SkillStepState.fromWire(raw['status']),
      note: note.isEmpty ? null : note,
    );
  }
}

/// A skill stopped after a step so the user can look at the result (`skill.waiting`).
class SkillCheckpoint {
  const SkillCheckpoint({required this.question, this.canChange = false});
  final String question;

  /// The step can be done again another way (a fixed step always gives the same result).
  final bool canChange;
}

/// The steps of the skill a request runs, live (`skill.run` and `skill.step` frames of `POST /chat/stream`).
class SkillChecklist {
  SkillChecklist({required this.name, required this.steps});

  final String name;
  final List<SkillChecklistStep> steps;

  /// What the run waits for the user to answer; null while it does not wait.
  SkillCheckpoint? checkpoint;

  int get finishedCount => steps.where((s) => s.state == SkillStepState.done).length;

  /// Applies a changed step; one that is not on the list is ignored.
  void update(SkillChecklistStep changed) {
    for (final s in steps) {
      if (s.number != changed.number) continue;
      s
        ..state = changed.state
        ..note = changed.note;
    }
  }
}
