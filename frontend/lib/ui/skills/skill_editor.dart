import 'dart:async';

import 'package:flutter/material.dart';

import '../../skills/skill_draft.dart';
import '../../skills/skills_api.dart';
import '../theme/theme.dart';
import '../widgets/confirm_dialog.dart';
import '../widgets/hud/hud.dart';
import '../widgets/pai/pai.dart';

/// Writes or changes a skill (a process with steps, or a guide): say what it should do and PAI fills the form in, or fill it in by hand. Only Save stores
/// it. What the server's check finds is shown on the step it is about. Pops `true` when saved.
class SkillEditor extends StatefulWidget {
  const SkillEditor({super.key, required this.api, this.start, this.skillId});
  final SkillsApi api;

  /// The content to start from (a draft PAI wrote, or the skill to change); null = an empty form.
  final WrittenDraft? start;

  /// The skill to change; null = a new one.
  final String? skillId;

  @override
  State<SkillEditor> createState() => _SkillEditorState();
}

class _SkillEditorState extends State<SkillEditor> {
  static const _maxSteps = 20, _maxParameters = 12; // the server's limits

  static const _defaultQuestion = 'Does this look right?';

  final _wish = TextEditingController();
  late SkillDraft _draft = widget.start?.draft ?? (SkillDraft()..addStep());
  late List<SkillIssue> _issues = widget.start?.issues ?? const [];
  String? _error;
  bool _writing = false;
  bool _saving = false;
  bool _changed = false;
  int _version = 0; // a draft PAI wrote replaces every field

  bool get _busy => _writing || _saving;
  bool get _isNew => widget.skillId == null;
  bool get _guide => _draft.isGuide;

  /// A form nobody typed in yet: PAI starts from the description alone.
  bool get _blank => _draft.name.trim().isEmpty && _draft.steps.every((s) => s.text.trim().isEmpty && s.tool == null);

  @override
  void dispose() {
    _wish.dispose();
    super.dispose();
  }

  void _edit(VoidCallback change) => setState(() {
    change();
    _changed = true;
  });

  void _refused(Object e, String otherwise) => setState(() {
    _error = e is SkillRefusedException ? e.message : otherwise;
    if (e is SkillRefusedException && e.issues.isNotEmpty) _issues = e.issues;
  });

  Future<void> _write() async {
    setState(() {
      _writing = true;
      _error = null;
    });
    try {
      final written = await widget.api.write(_wish.text, current: _blank ? null : _draft);
      if (!mounted) return;
      _wish.clear();
      _edit(() {
        _draft = written.draft;
        _issues = written.issues;
        _version++;
      });
    } catch (e) {
      if (mounted) _refused(e, "PAI couldn't write it. Check your connection and try again.");
    } finally {
      if (mounted) setState(() => _writing = false);
    }
  }

  Future<void> _save() async {
    setState(() {
      _saving = true;
      _error = null;
    });
    try {
      await widget.api.save(_draft, skillId: widget.skillId);
      if (!mounted) return;
      Navigator.of(context).pop(true);
    } catch (e) {
      if (mounted) _refused(e, "Couldn't save the skill. Check your connection and try again.");
    } finally {
      if (mounted) setState(() => _saving = false);
    }
  }

  Future<void> _leave() async {
    final sure = await confirmDestructive(
      context,
      title: 'Leave without saving?',
      message: 'Your changes to this skill will be lost.',
      confirmLabel: 'Leave',
    );
    if (sure && mounted) Navigator.of(context).pop();
  }

  Widget _field(
    String key,
    String label,
    String value,
    ValueChanged<String> onChanged, {
    String? hint,
    int maxLength = 300,
    int maxLines = 1,
  }) => Padding(
    padding: const EdgeInsets.only(bottom: PaiSpacing.md),
    child: TextFormField(
      key: ValueKey('$key-$_version'),
      initialValue: value,
      enabled: !_busy,
      maxLength: maxLength,
      minLines: 1,
      maxLines: maxLines,
      onChanged: (v) => _edit(() => onChanged(v)),
      decoration: InputDecoration(
        labelText: label,
        hintText: hint,
        counterText: '',
        floatingLabelBehavior: FloatingLabelBehavior.always,
      ),
    ),
  );

  List<Widget> _issueLines(String? stepId) => [
    for (final i in _issues.where((i) => i.stepId == stepId))
      Padding(
        padding: const EdgeInsets.only(bottom: PaiSpacing.sm),
        child: Text(
          i.message,
          style: TextStyle(fontSize: 12.5, height: 1.4, color: i.isError ? context.pai.red : context.pai.amber),
        ),
      ),
  ];

  Widget _icon(String key, IconData icon, String tooltip, VoidCallback? onPressed) =>
      IconButton(key: Key(key), icon: Icon(icon, size: 18), tooltip: tooltip, onPressed: _busy ? null : onPressed);

  Widget _box({required Widget child}) => Container(
    margin: const EdgeInsets.only(bottom: PaiSpacing.md),
    padding: const EdgeInsets.fromLTRB(14, 4, 6, 4),
    decoration: BoxDecoration(
      color: context.design.raised,
      borderRadius: BorderRadius.circular(12),
      border: Border.all(color: context.design.hairline),
    ),
    child: child,
  );

  Widget _head(String title, List<Widget> actions) => Row(
    children: [
      Expanded(
        child: Text(
          title,
          overflow: TextOverflow.ellipsis,
          style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: context.pai.muted),
        ),
      ),
      ...actions,
    ],
  );

  Widget _step(int i) {
    final step = _draft.steps[i];
    void move(int to) => _edit(() => _draft.steps.insert(to, _draft.steps.removeAt(i)));
    return _box(
      child: Column(
        key: ObjectKey(step),
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          _head(step.tool == null ? 'Step ${i + 1}' : 'Step ${i + 1} · always ${step.tool}', [
            _icon('step-up-$i', Icons.arrow_upward, 'Move up', i == 0 ? null : () => move(i - 1)),
            _icon(
              'step-down-$i',
              Icons.arrow_downward,
              'Move down',
              i == _draft.steps.length - 1 ? null : () => move(i + 1),
            ),
            _icon(
              'step-checkpoint-$i',
              step.checkpoint.isEmpty ? Icons.pause_circle_outline : Icons.pause_circle,
              step.checkpoint.isEmpty ? 'Stop after this step and ask me' : 'Do not stop after this step',
              () => _edit(() => step.checkpoint = step.checkpoint.isEmpty ? _defaultQuestion : ''),
            ),
            _icon('step-remove-$i', Icons.close, 'Remove step', () => _edit(() => _draft.steps.removeAt(i))),
          ]),
          Padding(
            padding: const EdgeInsets.only(right: 8, top: 4),
            child: _field(
              'step-${step.id}',
              step.tool == null ? 'What to do' : 'Label',
              step.text,
              (v) => step.text = v,
              hint: 'e.g. Find my notes of this week',
              maxLines: 4,
            ),
          ),
          for (final name in step.valueNames) _value(step, name),
          if (step.checkpoint.isNotEmpty)
            Padding(
              padding: const EdgeInsets.only(right: 8),
              child: _field(
                'checkpoint-${step.id}',
                'Then stop and ask me',
                step.checkpoint,
                // An emptied field stays open while typing; the button closes it.
                (v) => step.checkpoint = v.isEmpty ? ' ' : v,
                maxLength: 200,
              ),
            ),
          ..._issueLines(step.id),
        ],
      ),
    );
  }

  /// One value a fixed step passes to its tool: typed here, taken from an earlier step, or asked for at every run.
  Widget _value(DraftStep step, String name) {
    final source = step.sourceOf(name, _draft.steps);
    if (source != null || !step.canEdit(name)) {
      return Padding(
        padding: const EdgeInsets.only(bottom: PaiSpacing.md, right: 8),
        child: Text(
          switch (source) {
            null => '$name: ${step.valueText(name)}',
            0 => '$name: the result of a step that was removed',
            _ => '$name: the result of step $source',
          },
          maxLines: 3,
          overflow: TextOverflow.ellipsis,
          style: TextStyle(fontSize: 13, color: context.pai.muted),
        ),
      );
    }
    final askable = !step.valueText(name).contains('{{') && _draft.parameters.length < _maxParameters;
    return Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Expanded(
          child: Padding(
            padding: EdgeInsets.only(right: askable ? 0 : 8),
            child: _field(
              'value-${step.id}-$name',
              name,
              step.valueText(name),
              (v) => step.setValue(name, v),
              maxLength: 4000,
              maxLines: 4,
            ),
          ),
        ),
        if (askable)
          _icon('ask-${step.id}-$name', Icons.help_outline, 'Ask for this at every run', () {
            _edit(() {
              _draft.askFor(step, name);
              _version++; // the field shows the new text
            });
          }),
      ],
    );
  }

  Widget _parameter(int i) {
    final p = _draft.parameters[i];
    return _box(
      child: Column(
        key: ObjectKey(p),
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          _head('Asked for at the start', [
            _icon('param-remove-$i', Icons.close, 'Remove', () => _edit(() => _draft.parameters.removeAt(i))),
          ]),
          Padding(
            padding: const EdgeInsets.only(right: 8, top: 4),
            child: Column(
              children: [
                _field(
                  'param-name-$i',
                  'Name (write {{ name }} in a step)',
                  p.name,
                  (v) => p.name = v,
                  hint: 'e.g. recipient',
                  maxLength: 40,
                ),
                _field('param-about-$i', 'What it is', p.description, (v) => p.description = v),
                _field('param-default-$i', 'Used when left empty', p.defaultValue, (v) => p.defaultValue = v),
                MergeSemantics(
                  child: Row(
                    children: [
                      const Expanded(child: Text('Needed')),
                      Switch(value: p.required, onChanged: _busy ? null : (v) => _edit(() => p.required = v)),
                    ],
                  ),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }

  Widget _describe() => _box(
    child: Padding(
      padding: const EdgeInsets.fromLTRB(0, 8, 8, 8),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          TextField(
            key: const Key('skill-wish'),
            controller: _wish,
            enabled: !_busy,
            minLines: 2,
            maxLines: 5,
            maxLength: 2000,
            onChanged: (_) => setState(() {}),
            decoration: InputDecoration(
              counterText: '',
              labelText: _blank ? 'Describe it and PAI writes it' : 'Say what to change',
              hintText: _blank
                  ? 'e.g. Collect my notes of this week, write a one-page report and save it'
                  : 'e.g. Add a step that checks the disk first',
              floatingLabelBehavior: FloatingLabelBehavior.always,
            ),
          ),
          const SizedBox(height: PaiSpacing.sm),
          Align(
            alignment: Alignment.centerRight,
            child: FilledButton(
              key: const Key('skill-write'),
              onPressed: _busy || _wish.text.trim().length < 8 ? null : () => unawaited(_write()),
              child: Text(_writing ? 'Writing…' : (_blank ? 'Write it for me' : 'Change it')),
            ),
          ),
        ],
      ),
    ),
  );

  /// Steps to run, or advice to read: decided once, when the skill is new.
  Widget _kindChoice() => Column(
    crossAxisAlignment: CrossAxisAlignment.start,
    children: [
      SegmentedButton<bool>(
        key: const Key('skill-kind'),
        segments: const [
          ButtonSegment(value: false, label: Text('Process')),
          ButtonSegment(value: true, label: Text('Guide')),
        ],
        selected: {_guide},
        showSelectedIcon: false,
        onSelectionChanged: _busy ? null : (picked) => _edit(() => _draft.isGuide = picked.single),
      ),
      const SizedBox(height: PaiSpacing.sm),
      Text(
        _guide
            ? 'Advice PAI reads when a request fits it. It has no steps and is never run.'
            : 'Steps PAI does in order when you start it.',
        style: TextStyle(fontSize: 12.5, height: 1.4, color: context.pai.muted),
      ),
    ],
  );

  List<Widget> _stepsAndValues() => [
    const PaiSectionHeader('Steps'),
    const SizedBox(height: PaiSpacing.sm),
    for (var i = 0; i < _draft.steps.length; i++) _step(i),
    Align(
      alignment: Alignment.centerLeft,
      child: TextButton(
        key: const Key('skill-add-step'),
        onPressed: _busy || _draft.steps.length >= _maxSteps ? null : () => _edit(_draft.addStep),
        child: const Text('Add a step'),
      ),
    ),
    const SizedBox(height: PaiSpacing.lg),
    const PaiSectionHeader('Values'),
    const SizedBox(height: PaiSpacing.sm),
    for (var i = 0; i < _draft.parameters.length; i++) _parameter(i),
    Align(
      alignment: Alignment.centerLeft,
      child: TextButton(
        key: const Key('skill-add-param'),
        onPressed: _busy || _draft.parameters.length >= _maxParameters
            ? null
            : () => _edit(() => _draft.parameters.add(DraftParameter())),
        child: const Text('Add a value to ask for'),
      ),
    ),
    const SizedBox(height: PaiSpacing.lg),
  ];

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final what = _guide ? 'guide' : 'skill';
    final title = _isNew ? 'New $what' : 'Edit $what';
    final canSave =
        !_busy &&
        _draft.name.trim().isNotEmpty &&
        (_guide ? _draft.guidance.trim().isNotEmpty : _draft.steps.isNotEmpty);
    final body = ListView(
      padding: EdgeInsets.all(paiIsPhone(context) ? PaiSpacing.lg : 28),
      children: [
        if (_isNew) ...[_kindChoice(), const SizedBox(height: PaiSpacing.lg)],
        if (!_guide) ...[_describe(), const SizedBox(height: PaiSpacing.sm)],
        _field(
          'name',
          'Name',
          _draft.name,
          (v) => _draft.name = v,
          hint: _guide ? 'e.g. Email tone' : 'e.g. Weekly report',
          maxLength: 80,
        ),
        _field(
          'about',
          'What it does and when to use it',
          _draft.description,
          (v) => _draft.description = v,
          maxLines: 3,
        ),
        _field(
          'phrases',
          _guide ? 'Always fits when I say (one phrase a line)' : 'Starts when I say (one phrase a line)',
          _draft.phrases,
          (v) => _draft.phrases = v,
          hint: _guide ? 'e.g. write an email' : 'e.g. weekly report',
          maxLength: 1200,
          maxLines: 5,
        ),
        ..._issueLines(null),
        if (!_guide) ..._stepsAndValues(),
        _field(
          'guidance',
          _guide ? 'What PAI should keep in mind' : 'Guidance for the whole skill',
          _draft.guidance,
          (v) => _draft.guidance = v,
          hint: _guide
              ? 'e.g. Short sentences. No exclamation marks. Sign with my first name.'
              : 'e.g. Keep it under one page',
          maxLength: 3000,
          maxLines: 8,
        ),
        if (_error != null)
          Padding(
            padding: const EdgeInsets.only(bottom: PaiSpacing.md),
            child: Text(
              _error!,
              key: const Key('skill-error'),
              style: TextStyle(color: context.pai.red),
            ),
          ),
        Align(
          alignment: Alignment.centerLeft,
          child: FilledButton(
            key: const Key('skill-save'),
            onPressed: canSave ? () => unawaited(_save()) : null,
            child: Text(_saving ? 'Saving…' : 'Save'),
          ),
        ),
      ],
    );
    return PopScope(
      canPop: !_changed || _saving,
      onPopInvokedWithResult: (popped, _) {
        if (!popped) unawaited(_leave());
      },
      child: d.brackets
          ? HudScaffold(
              appBar: HudAppBar(title: title),
              body: body,
            )
          : Scaffold(
              backgroundColor: paiIsPhone(context) ? d.grouped : d.base,
              body: SafeArea(
                bottom: false,
                child: Column(
                  children: [
                    PaiPageHeader(
                      title: title,
                      leading: PaiIconButton(
                        glyph: PaiGlyphs.back,
                        tooltip: 'Back',
                        onPressed: () => unawaited(Navigator.of(context).maybePop()),
                      ),
                    ),
                    Expanded(child: body),
                  ],
                ),
              ),
            ),
    );
  }
}
