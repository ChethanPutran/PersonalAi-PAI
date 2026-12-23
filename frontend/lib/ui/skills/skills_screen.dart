import 'dart:async';

import 'package:flutter/material.dart';

import '../../skills/skill.dart';
import '../../skills/skill_draft.dart';
import '../../skills/skills_api.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';
import '../widgets/pai/pai.dart';
import 'skill_editor.dart';
import 'skill_match_dialog.dart';
import 'skill_page.dart';
import 'skill_run_dialog.dart';

/// The user's skills (step-by-step processes) and the ones PAI ships: what each does, what it still needs, how it last
/// went, and Run. Running one is a chat message, so its steps, approvals and Stop are in the Assistant.
class SkillsScreen extends StatefulWidget {
  const SkillsScreen({super.key, required this.api, required this.onRun, this.onSchedule});
  final SkillsApi api;

  /// Sends the message that starts a skill to the Assistant.
  final ValueChanged<String> onRun;

  /// Opens the automation editor with a skill chosen. Null = the page offers no schedule.
  final void Function(BuildContext context, Skill skill)? onSchedule;

  @override
  State<SkillsScreen> createState() => _SkillsScreenState();
}

class _SkillsScreenState extends State<SkillsScreen> {
  List<Skill> _skills = const [];
  WrittenDraft? _pending;
  bool _loaded = false;
  bool _off = false;
  String? _error;

  @override
  void initState() {
    super.initState();
    unawaited(_load());
  }

  Future<void> _load() async {
    try {
      final found = await widget.api.list();
      if (!mounted) return;
      setState(() {
        _skills = found.skills;
        _pending = found.pending;
        _off = false;
        _error = null;
        _loaded = true;
      });
    } on SkillsDisabledException {
      if (!mounted) return;
      setState(() {
        _skills = const [];
        _off = true;
        _error = null;
        _loaded = true;
      });
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _error = "Couldn't load your skills. Check your connection and try again.";
        _loaded = true;
      });
    }
  }

  Future<void> _run(Skill skill) async {
    final message = skill.parameters.isEmpty ? skill.runMessage() : await showSkillRunDialog(context, skill);
    if (message != null && mounted) widget.onRun(message);
  }

  Future<void> _open(Skill skill) async {
    final run = await Navigator.of(context).push<bool>(
      MaterialPageRoute(
        builder: (_) => SkillPage(skill: skill, api: widget.api, onSchedule: widget.onSchedule),
      ),
    );
    if (!mounted) return;
    if (run == true) {
      await _run(skill);
    } else {
      await _load(); // it may have been switched off or deleted there
    }
  }

  /// Opens the editor: empty, or with the draft PAI wrote.
  Future<void> _write([WrittenDraft? from]) async {
    await Navigator.of(context).push<bool>(
      MaterialPageRoute(
        builder: (_) => SkillEditor(api: widget.api, start: from),
      ),
    );
    if (mounted) await _load();
  }

  Future<void> _discard() async {
    try {
      await widget.api.discardDraft();
    } catch (_) {
      if (mounted) {
        ScaffoldMessenger.maybeOf(
          context,
        )?.showSnackBar(const SnackBar(content: Text("Couldn't drop the draft. Try again.")));
      }
    }
    if (mounted) await _load();
  }

  String _subtitle(Skill s) {
    if (!s.enabled) return 'Switched off';
    if (s.needs.isNotEmpty) return 'Needs ${s.needs.join(', ')}';
    if (s.mostlyFails) return 'Fails more often than it works';
    if (s.updateAvailable) return 'PAI has a newer version of this';
    if (s.isGuide) return 'Guide · PAI reads it when it fits';
    final last = s.lastRun;
    final steps = '${s.steps.length} step${s.steps.length == 1 ? '' : 's'}';
    if (s.isWaiting) return '$steps · waiting for you';
    return last == null ? steps : '$steps · last run: ${last.outcome.toLowerCase()}';
  }

  Widget _group(String label, List<Skill> skills) => Column(
    crossAxisAlignment: CrossAxisAlignment.stretch,
    children: [
      PaiSectionHeader(label),
      const SizedBox(height: PaiSpacing.sm),
      PaiGroup(
        children: [
          for (final s in skills)
            PaiRow(
              key: Key('skill-${s.slug}'),
              title: s.name,
              subtitle: _subtitle(s),
              subtitleColor: s.enabled && s.needs.isNotEmpty ? context.pai.amber : null,
              leading: s.isGuide
                  ? const PaiTile(PaiGlyphs.note, color: PaiTileColors.blue)
                  : const PaiTile(PaiGlyphs.play, color: PaiTileColors.green),
              // No button on a skill that cannot run: its page says what is missing.
              trailing: s.canRun
                  ? PaiPillButton(
                      key: Key('skill-run-${s.slug}'),
                      label: s.isWaiting ? 'Continue' : 'Run',
                      onPressed: () => s.isWaiting ? widget.onRun(s.continueMessage) : unawaited(_run(s)),
                    )
                  : null,
              onTap: () => unawaited(_open(s)),
            ),
        ],
      ),
      const SizedBox(height: PaiSpacing.lg),
    ],
  );

  List<Widget> _content(BuildContext context) {
    final muted = TextStyle(fontSize: 13.5, height: 1.45, color: context.pai.muted);
    if (!_loaded) return const [Center(child: CircularProgressIndicator(strokeWidth: 2))];
    if (_off) {
      return [Text('Skills are switched off on this server.', key: const Key('skills-off'), style: muted)];
    }
    final mine = _skills.where((s) => s.isMine).toList();
    final shipped = _skills.where((s) => !s.isMine).toList();
    return [
      if (_error != null)
        Padding(
          padding: const EdgeInsets.only(bottom: PaiSpacing.md),
          child: Text(
            _error!,
            key: const Key('skills-error'),
            style: muted.copyWith(color: context.pai.red),
          ),
        ),
      if (_pending != null) ...[
        PaiGroup(
          children: [
            PaiRow(
              key: const Key('skills-pending'),
              title: _pending!.draft.name,
              subtitle: 'Draft, not saved yet',
              leading: const PaiTile(PaiGlyphs.edit, color: PaiTileColors.orange),
              trailing: PaiIconButton(
                key: const Key('skills-pending-discard'),
                glyph: PaiGlyphs.trash,
                tooltip: 'Drop the draft',
                onPressed: () => unawaited(_discard()),
              ),
              onTap: () => unawaited(_write(_pending)),
            ),
          ],
        ),
        const SizedBox(height: PaiSpacing.lg),
      ],
      if (mine.isNotEmpty) _group('Mine', mine),
      if (shipped.isNotEmpty) _group('From PAI', shipped),
      if (_skills.isNotEmpty)
        Align(
          alignment: Alignment.centerLeft,
          child: TextButton(
            key: const Key('skills-match'),
            onPressed: () => unawaited(showSkillMatchDialog(context, widget.api)),
            child: const Text('Which skill fits a message?'),
          ),
        ),
      if (_skills.isEmpty && _error == null) Text('No skills yet.', key: const Key('skills-empty'), style: muted),
    ];
  }

  Widget? get _newButton => _loaded && !_off
      ? PaiPillButton(key: const Key('skills-new'), label: 'New', glyph: PaiGlyphs.plus, onPressed: _write)
      : null;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final phone = paiIsPhone(context);
    final list = RefreshIndicator(
      onRefresh: _load,
      child: ListView(
        padding: EdgeInsets.all(phone ? PaiSpacing.lg : 28),
        children: [
          if (!d.brackets)
            Padding(
              padding: const EdgeInsets.only(bottom: 18),
              child: PaiLargeTitle(
                'Skills',
                subtitle: 'Processes PAI does step by step, and guides it reads when they fit.',
                trailing: phone ? _newButton : null,
              ),
            ),
          ..._content(context),
        ],
      ),
    );
    if (d.brackets) {
      return HudScaffold(
        appBar: HudAppBar(
          title: 'Skills',
          actions: [
            if (_loaded && !_off)
              HudIconButton(key: const Key('skills-new'), tooltip: 'New skill', icon: Icons.add, onPressed: _write),
            HudIconButton(tooltip: 'Refresh', icon: Icons.refresh, onPressed: _load),
          ],
        ),
        body: list,
      );
    }
    return Scaffold(
      backgroundColor: phone ? d.grouped : d.base,
      body: SafeArea(
        bottom: false,
        child: Column(
          children: [
            if (!phone)
              PaiPageHeader(
                title: 'Skills',
                actions: [
                  PaiIconButton(glyph: PaiGlyphs.refresh, tooltip: 'Refresh', onPressed: _load),
                  ?_newButton,
                ],
              ),
            Expanded(child: list),
          ],
        ),
      ),
    );
  }
}
