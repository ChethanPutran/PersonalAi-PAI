import 'package:flutter/foundation.dart';

import 'skill.dart';

/// One finding of the server's check about a draft.
@immutable
class SkillIssue {
  const SkillIssue({required this.message, required this.isError, this.stepId});

  final String message;

  /// An error refuses the save; anything else is only worth knowing.
  final bool isError;

  /// The step it is about; null = the skill as a whole.
  final String? stepId;

  static SkillIssue? tryParse(Object? raw) {
    if (raw is! Map || raw['message'] is! String) return null;
    return SkillIssue(
      message: raw['message'] as String,
      isError: raw['level'] == 'error',
      stepId: raw['step'] is String ? raw['step'] as String : null,
    );
  }

  static List<SkillIssue> parseList(Object? raw) => [
    if (raw is List)
      for (final i in raw) ?tryParse(i),
  ];
}

Map<String, Object?> _map(Object? raw) => {
  if (raw is Map)
    for (final e in raw.entries) e.key.toString(): e.value,
};

/// A step being edited. What the editor has no field for (a fixed call's values, order, expectations) is kept as it came.
class DraftStep {
  DraftStep._(this._raw) : text = _raw['say']?.toString() ?? '';
  DraftStep.words(String id, [this.text = '']) : _raw = {'id': id};
  factory DraftStep.fromJson(Object? raw) => DraftStep._(_map(raw));

  final Map<String, Object?> _raw;

  /// The step in words; on a fixed step, only its label.
  String text;

  String get id => _raw['id']?.toString() ?? '';

  /// The tool a fixed step always calls; null for a step in words.
  String? get tool => _raw['do'] is String ? _raw['do']! as String : null;

  Map<String, Object?> toJson() => {..._raw, 'say': text.trim()};
}

/// A parameter being edited.
class DraftParameter {
  DraftParameter({this.name = '', this.description = '', this.required = true, this.defaultValue = ''})
    : _originalDefault = null;

  DraftParameter._(Map<String, Object?> raw)
    : name = raw['name']?.toString() ?? '',
      description = raw['description']?.toString() ?? '',
      required = raw['required'] == true,
      defaultValue = raw['default']?.toString() ?? '',
      _originalDefault = raw['default'];
  factory DraftParameter.fromJson(Object? raw) => DraftParameter._(_map(raw));

  String name;
  String description;
  bool required;
  String defaultValue;

  /// Sent back unchanged when the text was not edited, so a number stays a number.
  final Object? _originalDefault;

  Map<String, Object?> toJson() => {
    'name': name.trim(),
    'description': description.trim(),
    'required': required,
    if (defaultValue.trim().isNotEmpty)
      'default': defaultValue == _originalDefault?.toString() ? _originalDefault : defaultValue.trim(),
  };
}

/// A skill being written or changed: what `POST /skills`, `PUT /skills/{id}` and `POST /skills/draft` take.
class SkillDraft {
  SkillDraft({this.name = '', this.description = '', this.guidance = ''})
    : _kept = const {},
      parameters = [],
      steps = [];

  SkillDraft.fromJson(Map<String, Object?> raw)
    : name = raw['name']?.toString() ?? '',
      description = raw['description']?.toString() ?? '',
      guidance = raw['body']?.toString() ?? '',
      parameters = [
        if (raw['parameters'] is List)
          for (final p in raw['parameters']! as List) DraftParameter.fromJson(p),
      ],
      steps = [
        if (raw['steps'] is List)
          for (final s in raw['steps']! as List) DraftStep.fromJson(s),
      ],
      _kept = {
        for (final key in const ['kind', 'triggers', 'requires'])
          if (raw[key] != null) key: raw[key],
      };

  String name;
  String description;
  String guidance;
  final List<DraftParameter> parameters;
  final List<DraftStep> steps;
  final Map<String, Object?> _kept;

  /// Adds an empty step in words, with an id no other step has.
  void addStep() {
    final used = {for (final s in steps) s.id};
    var n = steps.length + 1;
    while (used.contains('step_$n')) {
      n++;
    }
    steps.add(DraftStep.words('step_$n'));
  }

  Map<String, Object?> toJson() => {
    ..._kept,
    'name': name.trim(),
    'description': description.trim(),
    'body': guidance.trim(),
    'parameters': [for (final p in parameters) p.toJson()],
    'steps': [for (final s in steps) s.toJson()],
  };
}

/// A draft PAI wrote, with what the check says about it.
@immutable
class WrittenDraft {
  const WrittenDraft({required this.draft, this.issues = const []});
  final SkillDraft draft;
  final List<SkillIssue> issues;

  static WrittenDraft? tryParse(Object? raw) {
    if (raw is! Map || raw['draft'] is! Map) return null;
    return WrittenDraft(draft: SkillDraft.fromJson(_map(raw['draft'])), issues: SkillIssue.parseList(raw['issues']));
  }
}

/// What the Skills screen lists.
@immutable
class SkillList {
  const SkillList({this.skills = const [], this.pending});
  final List<Skill> skills;

  /// The draft PAI wrote last (here or in chat), while it is not saved.
  final WrittenDraft? pending;
}
