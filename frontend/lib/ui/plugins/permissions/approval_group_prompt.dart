import 'dart:async';

import 'package:flutter/material.dart';

import '../../../plugins/permissions/approval_group.dart';
import '../../../plugins/permissions/permission_models.dart';
import '../../theme/theme.dart';
import '../../widgets/pai/pai.dart';
import 'approval_words.dart';

/// Sends the user's answer. Throw [ConfirmationException] (or anything else) to keep the question open and show why.
typedef AnswerGroupCallback = Future<void> Function({required List<String> approve, required List<String> decline});

/// How long "Allow" stays off when the question appears. It can take the place of a question about one step: a tap that
/// was meant for that one must not allow these.
const Duration kGroupReadyAfter = Duration(milliseconds: 600);

/// The question about several steps in the HUD look, above the chat. It follows [current] while it is open: a step that
/// was answered elsewhere leaves the list, and when nothing is left (or another question came) the dialog closes.
Future<void> showApprovalGroupDialog(
  BuildContext context, {
  required Listenable changes,
  required ApprovalGroup? Function() current,
  required AnswerGroupCallback onAnswer,
}) async {
  final first = current();
  if (first == null) return;
  await showDialog<void>(
    context: context,
    barrierDismissible: false,
    builder: (_) => _GroupDialog(first: first, changes: changes, current: current, onAnswer: onAnswer),
  );
}

class _GroupDialog extends StatefulWidget {
  const _GroupDialog({required this.first, required this.changes, required this.current, required this.onAnswer});

  final ApprovalGroup first;
  final Listenable changes;
  final ApprovalGroup? Function() current;
  final AnswerGroupCallback onAnswer;

  @override
  State<_GroupDialog> createState() => _GroupDialogState();
}

class _GroupDialogState extends State<_GroupDialog> {
  late ApprovalGroup _group = widget.first;

  @override
  void initState() {
    super.initState();
    widget.changes.addListener(_changed);
  }

  @override
  void dispose() {
    widget.changes.removeListener(_changed);
    super.dispose();
  }

  void _changed() {
    if (!mounted) return;
    final now = widget.current();
    if (now != null && now.id == _group.id) {
      setState(() => _group = now);
      return;
    }
    final route = ModalRoute.of(context);
    if (route != null && route.isActive) Navigator.of(context).removeRoute(route);
  }

  @override
  Widget build(BuildContext context) => ApprovalGroupPrompt(group: _group, onAnswer: widget.onAnswer);
}

/// One question for several steps that wait (PAI-ORCH-045, 4.2): a line per step with a box to tick, what is hard to
/// undo first, "No to all" and "Allow". In the HUD look it is a dialog, in the quiet look a card in the conversation.
/// The boxes the user changed stay as they are when another step leaves the question.
class ApprovalGroupPrompt extends StatefulWidget {
  const ApprovalGroupPrompt({super.key, required this.group, required this.onAnswer});

  final ApprovalGroup group;
  final AnswerGroupCallback onAnswer;

  @override
  State<ApprovalGroupPrompt> createState() => _ApprovalGroupPromptState();
}

class _ApprovalGroupPromptState extends State<ApprovalGroupPrompt> {
  final Set<String> _declined = {};
  bool _busy = false;
  bool _ready = false;
  String? _error;
  late final Timer _arm;

  @override
  void initState() {
    super.initState();
    _arm = Timer(kGroupReadyAfter, () => setState(() => _ready = true));
  }

  @override
  void dispose() {
    _arm.cancel();
    super.dispose();
  }

  List<ApprovalItem> get _items => widget.group.items;
  List<String> get _ids => [for (final item in _items) item.taskId];
  List<String> get _ticked => [
    for (final id in _ids)
      if (!_declined.contains(id)) id,
  ];

  Future<void> _send({required List<String> approve, required List<String> decline}) async {
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      await widget.onAnswer(approve: approve, decline: decline);
    } on ConfirmationException catch (e) {
      if (mounted) setState(() => _error = e.message);
    } on Exception catch (e) {
      debugPrint('[ApprovalGroupPrompt] sending the answer failed: $e');
      if (mounted) setState(() => _error = 'Could not send your answer. Try again.');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  VoidCallback? get _no => _busy ? null : () => _send(approve: const [], decline: _ids);

  VoidCallback? get _allow {
    final ticked = _ticked;
    if (_busy || !_ready || ticked.isEmpty) return null;
    return () => _send(
      approve: ticked,
      decline: [
        for (final id in _ids)
          if (_declined.contains(id)) id,
      ],
    );
  }

  String get _title => 'PAI wants to do ${_items.length} thing${_items.length == 1 ? '' : 's'}';
  String get _allowLabel =>
      _ticked.length == _items.length ? 'Allow all ${_items.length}' : 'Allow selected (${_ticked.length})';
  static const _note = 'Only this once. What you leave out does not run; the rest goes on without it.';

  @override
  Widget build(BuildContext context) => context.design.brackets ? _dialog(context) : _card(context);

  Widget _dialog(BuildContext context) {
    final text = Theme.of(context).textTheme;
    return AlertDialog(
      title: Text(_title, key: const Key('group-title')),
      content: SizedBox(
        width: 480,
        child: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(_note, style: text.bodySmall?.copyWith(color: context.pai.muted)),
              ..._lines(context),
            ],
          ),
        ),
      ),
      actions: [
        TextButton(
          key: const Key('group-no'),
          autofocus: true, // the safest answer holds the initial focus
          onPressed: _no,
          child: const Text('No to all'),
        ),
        FilledButton(key: const Key('group-allow'), onPressed: _allow, child: Text(_allowLabel)),
      ],
    );
  }

  Widget _card(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final allow = _allow;
    return Semantics(
      container: true,
      label: 'Approval needed',
      child: Container(
        key: const Key('chat-approval-group'),
        padding: const EdgeInsets.fromLTRB(14, 14, 16, 14),
        decoration: BoxDecoration(
          color: Color.alphaBlend(p.amber.withValues(alpha: d.isDark ? 0.14 : 0.10), d.raised),
          borderRadius: BorderRadius.circular(12),
          border: Border.all(color: p.amber.withValues(alpha: 0.38)),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              _title,
              key: const Key('group-title'),
              style: TextStyle(fontSize: 14.5, fontWeight: FontWeight.w600, color: p.strong),
            ),
            const SizedBox(height: 4),
            Text(_note, style: TextStyle(fontSize: 12.5, height: 1.4, color: p.muted)),
            ..._lines(context),
            const SizedBox(height: 12),
            Wrap(
              spacing: 8,
              runSpacing: 8,
              children: [
                Opacity(
                  opacity: allow == null ? 0.5 : 1,
                  child: PaiPillButton(
                    key: const Key('group-allow'),
                    label: _allowLabel,
                    height: 30,
                    radius: 7,
                    onPressed: allow,
                  ),
                ),
                PaiPillButton(
                  key: const Key('group-no'),
                  label: 'No to all',
                  height: 30,
                  radius: 7,
                  outlined: true,
                  onPressed: _no,
                ),
              ],
            ),
          ],
        ),
      ),
    );
  }

  List<Widget> _lines(BuildContext context) {
    final alone = [..._items.where((item) => item.alone)];
    final rest = [..._items.where((item) => !item.alone)];
    return [
      if (alone.isNotEmpty) _heading(context, 'Hard to undo'),
      for (final item in alone) _line(context, item),
      if (alone.isNotEmpty && rest.isNotEmpty) _heading(context, 'Other changes'),
      for (final item in rest) _line(context, item),
      if (_error != null)
        Padding(
          padding: const EdgeInsets.only(top: PaiSpacing.sm),
          child: Text(
            _error!,
            key: const Key('group-error'),
            style: TextStyle(fontSize: 12.5, color: context.pai.red),
          ),
        ),
    ];
  }

  Widget _heading(BuildContext context, String text) => Padding(
    padding: const EdgeInsets.only(top: PaiSpacing.md),
    child: Text(
      text,
      style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: context.pai.muted),
    ),
  );

  Widget _line(BuildContext context, ApprovalItem item) {
    final d = context.design;
    final p = context.pai;
    final r = item.request;
    final device = r.deviceName ?? r.deviceId;
    final ticked = !_declined.contains(item.taskId);
    final small = TextStyle(fontSize: 12.5, height: 1.4, color: p.muted);
    void toggle() => setState(() => ticked ? _declined.add(item.taskId) : _declined.remove(item.taskId));
    return Padding(
      key: Key('group-line-${item.taskId}'),
      padding: const EdgeInsets.only(top: PaiSpacing.sm),
      child: Material(
        color: d.raised,
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(8),
          side: BorderSide(color: d.hairline),
        ),
        clipBehavior: Clip.antiAlias,
        child: InkWell(
          onTap: _busy ? null : toggle,
          child: Padding(
            padding: const EdgeInsets.fromLTRB(4, 4, 12, 10),
            child: Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Checkbox(
                  key: Key('group-tick-${item.taskId}'),
                  semanticLabel: item.title,
                  value: ticked,
                  onChanged: _busy ? null : (_) => toggle(),
                ),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      const SizedBox(height: 11),
                      Text(
                        item.title,
                        style: TextStyle(fontSize: 14, fontWeight: FontWeight.w600, color: p.strong),
                      ),
                      Text('${r.capability}${device == null ? '' : ' on $device'}', style: small),
                      for (final x in [...r.facts, ...r.parametersSummary]) _value(context, x),
                      if (r.untrustedInputs.isNotEmpty)
                        Padding(
                          padding: const EdgeInsets.only(top: 4),
                          child: Text(
                            untrustedWarning(r),
                            style: small.copyWith(color: p.amber, fontWeight: FontWeight.w500),
                          ),
                        ),
                    ],
                  ),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }

  /// Name and value in two columns, in full: a value of several lines cannot look like another parameter.
  Widget _value(BuildContext context, ParamSummary x) => Padding(
    padding: const EdgeInsets.only(top: 3),
    child: Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        SizedBox(
          width: 76,
          child: Text(x.name, style: PaiText.mono(size: 12, color: context.pai.muted)),
        ),
        const SizedBox(width: 8),
        Expanded(
          child: Text(x.valuePreview, style: PaiText.mono(size: 12, color: context.pai.strong)),
        ),
      ],
    ),
  );
}
