import 'dart:async';

import 'package:flutter/material.dart';

import '../../skills/skill.dart';
import '../../skills/skill_draft.dart';
import '../../skills/skills_api.dart';
import '../theme/theme.dart';
import '../widgets/confirm_dialog.dart';
import '../widgets/hud/hud.dart';
import '../widgets/pai/pai.dart';
import 'skill_editor.dart';

/// One skill: what it does, its steps and last runs (a guide has neither), on/off and, for the user's own, edit and
/// delete. One that comes with PAI is changed through a copy. Pops `true` when the user wants to run it.
class SkillPage extends StatefulWidget {
  const SkillPage({super.key, required this.skill, required this.api, this.onSchedule});
  final Skill skill;
  final SkillsApi api;
  final void Function(BuildContext context, Skill skill)? onSchedule;

  @override
  State<SkillPage> createState() => _SkillPageState();
}

class _SkillPageState extends State<SkillPage> {
  late bool _enabled = widget.skill.enabled;
  List<SkillRun> _runs = const [];
  bool _runsFailed = false;
  bool _busy = false;

  Skill get _skill => widget.skill;

  @override
  void initState() {
    super.initState();
    unawaited(_loadRuns());
  }

  Future<void> _loadRuns() async {
    try {
      final runs = await widget.api.runs(_skill.id);
      if (mounted) setState(() => _runs = runs);
    } catch (_) {
      if (mounted) setState(() => _runsFailed = true);
    }
  }

  void _snack(String text) => ScaffoldMessenger.maybeOf(context)?.showSnackBar(SnackBar(content: Text(text)));

  Future<void> _switch(bool on) async {
    setState(() => _busy = true);
    try {
      await widget.api.setEnabled(_skill.id, enabled: on);
      if (mounted) setState(() => _enabled = on);
    } catch (_) {
      if (mounted) _snack("Couldn't change the skill. Try again.");
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _delete() async {
    final sure = await confirmDestructive(
      context,
      title: _skill.isCopy ? "Go back to PAI's version?" : 'Delete this skill?',
      message: _skill.isCopy
          ? "Your changes to “${_skill.name}” and its list of runs will be deleted for good. PAI's own version takes its place."
          : '“${_skill.name}” and its list of runs will be deleted for good.',
      confirmLabel: _skill.isCopy ? 'Go back' : 'Delete',
    );
    if (!sure || !mounted) return;
    try {
      await widget.api.delete(_skill.id);
      if (mounted) Navigator.of(context).pop();
    } catch (_) {
      if (mounted) _snack("Couldn't delete the skill. Try again.");
    }
  }

  /// The list reloads when this page closes, so a saved change goes straight back to it.
  Future<void> _edit(Skill skill) async {
    final saved = await Navigator.of(context).push<bool>(
      MaterialPageRoute(
        builder: (_) => SkillEditor(
          api: widget.api,
          skillId: skill.id,
          start: WrittenDraft(draft: SkillDraft.fromJson(skill.content)),
        ),
      ),
    );
    if ((saved == true || skill != _skill) && mounted) Navigator.of(context).pop();
  }

  /// Makes the user's own copy of a skill that comes with PAI and opens it for editing.
  Future<void> _copy() async {
    setState(() => _busy = true);
    try {
      final copy = await widget.api.copy(_skill.id);
      if (mounted) await _edit(copy);
    } catch (e) {
      if (mounted) _snack(e is SkillRefusedException ? e.message : "Couldn't copy the skill. Try again.");
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  /// Shows what PAI's newer version would change, then takes it or keeps the copy.
  Future<void> _review() async {
    try {
      final changes = await widget.api.originalChanges(_skill.id);
      if (!mounted) return;
      final take = await showDialog<bool>(
        context: context,
        builder: (_) => _OriginalDialog(changes: changes),
      );
      if (take == null) return;
      await widget.api.settleOriginal(_skill.id, take: take);
      if (mounted) Navigator.of(context).pop();
    } catch (_) {
      if (mounted) _snack("Couldn't read PAI's newer version. Try again.");
    }
  }

  static String _when(DateTime? t) {
    if (t == null) return '';
    final l = t.toLocal();
    String two(int n) => n.toString().padLeft(2, '0');
    return '${l.year}-${two(l.month)}-${two(l.day)} ${two(l.hour)}:${two(l.minute)}';
  }

  List<Widget> _running(bool canRun) => [
    const SizedBox(height: PaiSpacing.lg),
    Align(
      alignment: Alignment.centerLeft,
      child: Opacity(
        opacity: canRun ? 1 : 0.45,
        child: PaiPillButton(
          key: const Key('skill-page-run'),
          label: 'Run',
          glyph: PaiGlyphs.play,
          onPressed: canRun ? () => Navigator.of(context).pop(true) : null,
        ),
      ),
    ),
    if (canRun && widget.onSchedule != null)
      Align(
        alignment: Alignment.centerLeft,
        child: TextButton(
          key: const Key('skill-schedule'),
          onPressed: () => widget.onSchedule!(context, _skill),
          child: const Text('Run it on a schedule'),
        ),
      ),
    const SizedBox(height: PaiSpacing.lg),
    const PaiSectionHeader('Steps'),
    const SizedBox(height: PaiSpacing.sm),
    PaiGroup(
      dividerIndent: 14,
      children: [
        for (final (i, s) in _skill.steps.indexed)
          PaiRow(
            key: Key('skill-page-step-${i + 1}'),
            title: '${i + 1}. ${s.label}',
            subtitle: [
              s.tool == null ? 'PAI works out how' : 'Always ${s.tool}',
              if (s.checkpoint.isNotEmpty) 'then waits: ${s.checkpoint}',
            ].join(' · '),
          ),
      ],
    ),
  ];

  List<Widget> _lastRuns(TextStyle muted) => [
    const SizedBox(height: PaiSpacing.lg),
    const PaiSectionHeader('Last runs'),
    const SizedBox(height: PaiSpacing.sm),
    if (_runs.isEmpty)
      Text(_runsFailed ? "Couldn't load the runs." : 'Not run yet.', style: muted)
    else
      PaiGroup(
        dividerIndent: 14,
        children: [for (final r in _runs) PaiRow(title: r.outcome, subtitle: _when(r.startedAt))],
      ),
  ];

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final muted = TextStyle(fontSize: 13.5, height: 1.45, color: p.muted);
    final canRun = _enabled && _skill.canRun;
    final body = ListView(
      padding: EdgeInsets.all(paiIsPhone(context) ? PaiSpacing.lg : 28),
      children: [
        if (_skill.description.isNotEmpty) Text(_skill.description, style: muted),
        if (_skill.needs.isNotEmpty)
          Padding(
            padding: const EdgeInsets.only(top: PaiSpacing.sm),
            child: Text(
              'To ${_skill.isGuide ? 'use' : 'run'} it, PAI needs ${_skill.needs.join(', ')}: switched off, not installed or on a device that is offline.',
              key: const Key('skill-needs'),
              style: muted.copyWith(color: p.amber),
            ),
          ),
        if (_skill.mostlyFails)
          Padding(
            padding: const EdgeInsets.only(top: PaiSpacing.sm),
            child: Text(
              'Most of the last runs failed. Look at the step they stopped at, and change it.',
              key: const Key('skill-mostly-fails'),
              style: muted.copyWith(color: p.amber),
            ),
          ),
        if (_skill.updateAvailable)
          Align(
            alignment: Alignment.centerLeft,
            child: TextButton(
              key: const Key('skill-review'),
              onPressed: () => unawaited(_review()),
              child: const Text("PAI has a newer version of this. See what is different"),
            ),
          ),
        if (!_skill.isGuide) ..._running(canRun),
        if (_skill.guidance.isNotEmpty) ...[
          const SizedBox(height: PaiSpacing.lg),
          const PaiSectionHeader('Guidance'),
          const SizedBox(height: PaiSpacing.sm),
          Text(_skill.guidance, style: muted),
        ],
        if (!_skill.isGuide) ..._lastRuns(muted),
        const SizedBox(height: PaiSpacing.lg),
        PaiGroup(
          dividerIndent: 14,
          children: [
            PaiRow(
              title: _skill.isGuide ? 'PAI may read it' : 'Can be run',
              trailing: Switch(
                key: const Key('skill-enabled'),
                value: _enabled,
                onChanged: _busy ? null : (on) => unawaited(_switch(on)),
              ),
            ),
          ],
        ),
        const SizedBox(height: PaiSpacing.md),
        if (!_skill.isMine)
          Align(
            alignment: Alignment.centerLeft,
            child: TextButton(
              key: const Key('skill-copy'),
              onPressed: _busy ? null : () => unawaited(_copy()),
              child: const Text('Make my own copy to change'),
            ),
          )
        else ...[
          Align(
            alignment: Alignment.centerLeft,
            child: TextButton(
              key: const Key('skill-edit'),
              onPressed: () => unawaited(_edit(_skill)),
              child: Text(_skill.isGuide ? 'Edit guide' : 'Edit skill'),
            ),
          ),
          Align(
            alignment: Alignment.centerLeft,
            child: TextButton(
              key: const Key('skill-delete'),
              onPressed: () => unawaited(_delete()),
              child: Text(
                _skill.isCopy ? "Go back to PAI's version" : 'Delete ${_skill.isGuide ? 'guide' : 'skill'}',
                style: TextStyle(color: p.red),
              ),
            ),
          ),
        ],
      ],
    );
    if (d.brackets) {
      return HudScaffold(
        appBar: HudAppBar(title: _skill.name),
        body: body,
      );
    }
    return Scaffold(
      backgroundColor: paiIsPhone(context) ? d.grouped : d.base,
      body: SafeArea(
        bottom: false,
        child: Column(
          children: [
            PaiPageHeader(
              title: _skill.name,
              leading: PaiIconButton(
                glyph: PaiGlyphs.back,
                tooltip: 'Back',
                onPressed: () => Navigator.of(context).pop(),
              ),
            ),
            Expanded(child: body),
          ],
        ),
      ),
    );
  }
}

/// PAI's newer version of a copied skill, line by line. Pops `true` to take it, `false` to keep the copy.
class _OriginalDialog extends StatelessWidget {
  const _OriginalDialog({required this.changes});
  final List<String> changes;

  @override
  Widget build(BuildContext context) => AlertDialog(
    title: const Text("PAI's newer version"),
    content: SizedBox(
      width: 520,
      child: SingleChildScrollView(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Text("Taking it replaces your copy. Lines with − go, lines with + come."),
            const SizedBox(height: PaiSpacing.md),
            for (final line in changes)
              Text(
                line.startsWith('-') ? line.replaceFirst('-', '−') : line,
                style: TextStyle(
                  fontSize: 12.5,
                  height: 1.45,
                  color: line.startsWith('+') ? context.pai.green : context.pai.red,
                ),
              ),
          ],
        ),
      ),
    ),
    actions: [
      TextButton(
        key: const Key('skill-original-keep'),
        onPressed: () => Navigator.of(context).pop(false),
        child: const Text('Keep mine'),
      ),
      FilledButton(
        key: const Key('skill-original-take'),
        onPressed: () => Navigator.of(context).pop(true),
        child: const Text("Take PAI's"),
      ),
    ],
  );
}
