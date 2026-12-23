import 'package:flutter/foundation.dart';

import 'skill_draft.dart';

/// Who wrote a skill.
enum SkillSource {
  user('user'),
  builtin('builtin'),
  unknown('');

  const SkillSource(this.wire);
  final String wire;

  static SkillSource fromWire(Object? raw) => values.firstWhere((v) => v.wire == raw, orElse: () => unknown);
}

/// How a run of a skill stands.
enum SkillRunStatus {
  running('running', 'Running'),
  waiting('waiting', 'Waiting for you'),
  completed('completed', 'Done'),
  failed('failed', 'Failed'),
  stopped('stopped', 'Stopped'),
  unknown('', 'Unknown');

  const SkillRunStatus(this.wire, this.label);
  final String wire;
  final String label;

  static SkillRunStatus fromWire(Object? raw) => values.firstWhere((v) => v.wire == raw, orElse: () => unknown);
}

String _str(Object? v) => v is String ? v.trim() : '';
List<Object?> _list(Object? v) => v is List ? v : const [];
DateTime? _time(Object? v) => v is String ? DateTime.tryParse(v) : null;

/// A value the user gives when starting a skill.
@immutable
class SkillParameter {
  const SkillParameter({required this.name, this.description = '', this.required = false, this.defaultValue});

  final String name;
  final String description;
  final bool required;

  /// Used when the field is left empty; null = none.
  final String? defaultValue;

  /// The field must be filled in before the skill can start.
  bool get mustFill => required && defaultValue == null;

  static SkillParameter? tryParse(Object? raw) {
    if (raw is! Map || _str(raw['name']).isEmpty) return null;
    return SkillParameter(
      name: _str(raw['name']),
      description: _str(raw['description']),
      required: raw['required'] == true,
      defaultValue: raw['default']?.toString(),
    );
  }
}

/// One step, in the user's words or as one fixed tool call.
@immutable
class SkillStep {
  const SkillStep({required this.id, required this.label, this.tool, this.checkpoint = ''});

  final String id;
  final String label;

  /// The capability a fixed step calls; null when PAI plans the step from its words.
  final String? tool;

  /// The question the run stops with after this step; empty = it goes straight on.
  final String checkpoint;

  static SkillStep? tryParse(Object? raw) {
    if (raw is! Map) return null;
    final id = _str(raw['id']), say = _str(raw['say']), tool = _str(raw['do']);
    if (id.isEmpty) return null;
    return SkillStep(
      id: id,
      label: say.isNotEmpty ? say : (tool.isNotEmpty ? tool : id),
      tool: tool.isEmpty ? null : tool,
      checkpoint: _str(raw['checkpoint']),
    );
  }
}

/// One run of a skill.
@immutable
class SkillRun {
  const SkillRun({required this.id, required this.status, this.currentStep, this.startedAt, this.finishedAt});

  final String id;
  final SkillRunStatus status;

  /// The last step that started, counted from 1.
  final int? currentStep;
  final DateTime? startedAt;
  final DateTime? finishedAt;

  static SkillRun? tryParse(Object? raw) {
    if (raw is! Map || _str(raw['id']).isEmpty) return null;
    return SkillRun(
      id: _str(raw['id']),
      status: SkillRunStatus.fromWire(raw['status']),
      currentStep: raw['current_step'] is int ? raw['current_step'] as int : null,
      startedAt: _time(raw['started_at']),
      finishedAt: _time(raw['finished_at']),
    );
  }

  /// "Done", "Failed at step 2".
  String get outcome =>
      status == SkillRunStatus.failed && currentStep != null ? 'Failed at step $currentStep' : status.label;
}

/// What a message would do with the user's skills.
@immutable
class SkillMatch {
  const SkillMatch({this.starts, this.guides = const [], this.unavailable = const {}});

  /// The process it starts, by name.
  final String? starts;

  /// The guides PAI would read for it, best first.
  final List<String> guides;

  /// Guides that fit but need something the user does not have: name -> what.
  final Map<String, List<String>> unavailable;

  static SkillMatch parse(Object? raw) {
    if (raw is! Map) throw const FormatException('unexpected dry run response');
    final missing = raw['unavailable'];
    return SkillMatch(
      starts: _str(raw['starts']).isEmpty ? null : _str(raw['starts']),
      guides: _list(raw['guides']).whereType<String>().toList(),
      unavailable: {
        if (missing is Map)
          for (final e in missing.entries) e.key.toString(): _list(e.value).whereType<String>().toList(),
      },
    );
  }
}

/// A step-by-step process the user can start by name, or a guide PAI reads when it fits (design PAI-ORCH-023).
@immutable
class Skill {
  const Skill({
    required this.id,
    required this.slug,
    required this.name,
    required this.source,
    this.description = '',
    this.guidance = '',
    this.enabled = true,
    this.isGuide = false,
    this.isCopy = false,
    this.updateAvailable = false,
    this.mostlyFails = false,
    this.parameters = const [],
    this.steps = const [],
    this.needs = const [],
    this.lastRun,
    this.content = const {},
  });

  final String id;

  /// The skill as the server sent it, for the editor (`SkillDraft.fromJson`).
  final Map<String, Object?> content;

  /// The short name it is started with (`/run <slug>`).
  final String slug;
  final String name;
  final SkillSource source;
  final String description;
  final String guidance;
  final bool enabled;

  /// Advice without steps: there is nothing to run.
  final bool isGuide;

  /// The user's own copy of a skill that comes with PAI; deleting it brings PAI's back.
  final bool isCopy;

  /// PAI has a newer version of the skill this one was copied from.
  final bool updateAvailable;

  /// More than half of the last runs of this version failed.
  final bool mostlyFails;
  final List<SkillParameter> parameters;
  final List<SkillStep> steps;

  /// What is missing to run it now (plugins or tools that are off, not installed or offline).
  final List<String> needs;
  final SkillRun? lastRun;

  bool get isMine => source == SkillSource.user;
  bool get canRun => !isGuide && enabled && needs.isEmpty;

  /// Its last run stopped at a checkpoint and goes on when the user says so.
  bool get isWaiting => lastRun?.status == SkillRunStatus.waiting;

  /// The chat message that lets the waiting run go on.
  String get continueMessage => '/skill continue $slug';

  /// Null when [raw] is not a usable skill: such a row is dropped, never guessed at.
  static Skill? tryParse(Object? raw) {
    if (raw is! Map) return null;
    final id = _str(raw['id']), slug = _str(raw['slug']);
    if (id.isEmpty || slug.isEmpty) return null;
    return Skill(
      id: id,
      slug: slug,
      name: _str(raw['name']).isEmpty ? slug : _str(raw['name']),
      source: SkillSource.fromWire(raw['source']),
      description: _str(raw['description']),
      guidance: _str(raw['body']),
      enabled: raw['enabled'] != false,
      isGuide: raw['kind'] == SkillDraft.guideKind,
      isCopy: _str(raw['forked_from']).isNotEmpty,
      updateAvailable: raw['update_available'] == true,
      mostlyFails: raw['mostly_fails'] == true,
      parameters: [for (final p in _list(raw['parameters'])) ?SkillParameter.tryParse(p)],
      steps: [for (final s in _list(raw['steps'])) ?SkillStep.tryParse(s)],
      needs: [
        for (final n in _list(raw['needs']))
          if (n is String) n,
      ],
      lastRun: SkillRun.tryParse(raw['last_run']),
      content: {for (final e in raw.entries) e.key.toString(): e.value},
    );
  }

  /// The chat message that starts this skill with [values]; empty values are left out, so the default applies.
  String runMessage([Map<String, String> values = const {}]) => [
    '/run $slug',
    for (final e in values.entries)
      if (e.value.trim().isNotEmpty) _quote('${e.key}=${e.value.trim()}'),
  ].join(' ');

  static final _plain = RegExp(r'^[\w@%+=:,./-]+$');

  /// Quoted as a shell word, which is how the server splits a `/run` message.
  static String _quote(String word) => _plain.hasMatch(word) ? word : "'${word.replaceAll("'", "'\"'\"'")}'";
}
