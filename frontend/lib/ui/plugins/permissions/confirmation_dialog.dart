import 'dart:async';
import 'dart:ui' show ImageFilter;

import 'package:flutter/material.dart';

import '../../../plugins/permissions/permission_models.dart';
import '../../theme/theme.dart';
import '../../widgets/pai/pai.dart';
import 'approval_words.dart';
import 'permission_widgets.dart';

/// Sends the user's approval to the server. Throw [ConfirmationException] (or anything else)
/// to keep the dialog open and show the message inline.
typedef ConfirmCallback = Future<void> Function(ConfirmationDecision decision);
typedef DenyCallback = Future<void> Function();

/// The ONE approval dialog — used by chat prompts and the plugin tester.
///
/// Returns true if the user approved (and [onConfirm] succeeded), false if they denied.
/// It never approves on its own: the safest action (Deny) has the initial focus, "Allow once"
/// is preselected, and only scopes the server allows are ever offered. When [answeredElsewhere] completes, it closes
/// without answering (false).
Future<bool> showConfirmationDialog(
  BuildContext context, {
  required ConfirmationRequest request,
  required ConfirmCallback onConfirm,
  required DenyCallback onDeny,
  Set<ConfirmationScope>? limitScopes,
  Future<void>? answeredElsewhere,
}) async {
  final shown = limitScopes == null ? request : request.restrictedTo(limitScopes);
  // The quiet look on a phone: a bottom sheet (board PhoneApproval). It cannot be swiped away: the user answers.
  if (!context.design.brackets && paiIsPhone(context)) {
    final result = await showModalBottomSheet<bool>(
      useRootNavigator: true,
      context: context,
      isScrollControlled: true,
      isDismissible: false,
      enableDrag: false,
      useSafeArea: true,
      showDragHandle: false,
      backgroundColor: context.design.base,
      barrierColor: Colors.black.withValues(alpha: 0.38),
      shape: const RoundedRectangleBorder(borderRadius: BorderRadius.vertical(top: Radius.circular(14))),
      builder: (_) => ConfirmationDialog(
        request: shown,
        onConfirm: onConfirm,
        onDeny: onDeny,
        sheet: true,
        answeredElsewhere: answeredElsewhere,
      ),
    );
    return result == true;
  }
  final result = await showDialog<bool>(
    context: context,
    barrierDismissible: false,
    barrierColor: context.design.brackets ? null : Colors.black.withValues(alpha: 0.32),
    builder: (dialogContext) {
      final dialog = ConfirmationDialog(
        request: shown,
        onConfirm: onConfirm,
        onDeny: onDeny,
        answeredElsewhere: answeredElsewhere,
      );
      if (dialogContext.design.brackets) return dialog;
      // The quiet look softens the page behind (the Approval board), so only the decision is in focus.
      return Stack(
        fit: StackFit.expand,
        children: [
          BackdropFilter(filter: ImageFilter.blur(sigmaX: 6, sigmaY: 6), child: const SizedBox.expand()),
          dialog,
        ],
      );
    },
  );
  return result == true;
}

class ConfirmationDialog extends StatefulWidget {
  const ConfirmationDialog({
    super.key,
    required this.request,
    required this.onConfirm,
    required this.onDeny,
    this.sheet = false,
    this.answeredElsewhere,
  });

  /// Completes when the question was answered on another screen or device: the dialog closes without answering.
  final Future<void>? answeredElsewhere;

  final ConfirmationRequest request;
  final ConfirmCallback onConfirm;
  final DenyCallback onDeny;

  /// Drawn as the phone's bottom sheet (quiet look).
  final bool sheet;

  @override
  State<ConfirmationDialog> createState() => _ConfirmationDialogState();
}

class _ConfirmationDialogState extends State<ConfirmationDialog> {
  ConfirmationScope _scope = ConfirmationScope.once;
  BindingMode _bindingMode = BindingMode.exact;
  final Set<String> _keys = {};
  int _days = kDefaultAlwaysAllowDays;
  bool _busy = false;
  bool _agentTools = false;
  bool _choosing = false; // the question for everything a script reads: picking some of its places
  late final Set<String> _chosen = {for (final place in _r.places) place.id};
  String? _error;

  ConfirmationRequest get _r => widget.request;

  @override
  void initState() {
    super.initState();
    unawaited(widget.answeredElsewhere?.then((_) => _closeUnanswered()));
    // Start from the server's suggested binding (usually "exact").
    _bindingMode = _r.defaultBinding.mode;
    _keys.addAll(_r.defaultBinding.keys);
    _keys.addAll(_r.requiredBindingKeys);
    if (_pinned && _bindingMode == BindingMode.any) _bindingMode = BindingMode.keys;
    if (_bindingMode == BindingMode.keys && _r.parameterNames.isEmpty) _bindingMode = BindingMode.exact;
  }

  void _closeUnanswered() {
    if (!mounted || _busy) return; // busy: the answer given here closes it
    final route = ModalRoute.of(context);
    if (route != null && route.isActive) Navigator.of(context).removeRoute(route, false);
  }

  bool get _showBinding => _scope != ConfirmationScope.once && _r.canBindParams;
  bool get _hasParams => _r.parametersSummary.isNotEmpty;
  bool get _pinned => _r.requiredBindingKeys.isNotEmpty; // e.g. shell: the command is always pinned

  ParamBinding get _binding => switch (_bindingMode) {
    BindingMode.any => ParamBinding.any,
    BindingMode.exact => ParamBinding.exact,
    BindingMode.keys => ParamBinding(
      mode: BindingMode.keys,
      // keep the parameter order the server showed
      keys: [
        for (final n in _r.parameterNames)
          if (_keys.contains(n)) n,
      ],
    ),
  };

  bool get _reading => _r.places.isNotEmpty;
  bool get _valid => _reading ? _chosen.isNotEmpty : !(_showBinding && _bindingMode == BindingMode.keys && _keys.isEmpty);

  ConfirmationDecision get _decision => switch (_scope) {
    ConfirmationScope.once => ConfirmationDecision.once(
      places: _reading
          ? [
              for (final place in _r.places)
                if (_chosen.contains(place.id)) place.id,
            ]
          : null,
    ),
    ConfirmationScope.session => ConfirmationDecision.session(
      binding: _r.canBindParams ? _binding : null,
      agentTools: _agentTools && _r.agentTools.isNotEmpty,
    ),
    ConfirmationScope.always => ConfirmationDecision.always(binding: _r.canBindParams ? _binding : null, days: _days),
  };

  String get _allowLabel => _reading ? _readLabel : _scopeAllowLabel;
  String get _readLabel => _choosing ? 'Allow selected' : 'Allow';

  String get _scopeAllowLabel => switch (_scope) {
    ConfirmationScope.once => 'Allow once',
    ConfirmationScope.session => 'Allow for this session',
    ConfirmationScope.always => 'Always allow',
  };

  Future<void> _confirm() async {
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      await widget.onConfirm(_decision);
      if (mounted) Navigator.of(context).pop(true);
    } on ConfirmationException catch (e) {
      debugPrint('[ConfirmationDialog] server rejected approval: ${e.code} ${e.message}');
      if (mounted) setState(() => _error = e.message);
    } catch (e, st) {
      debugPrint('[ConfirmationDialog] sending approval failed: $e');
      debugPrintStack(stackTrace: st, label: '[ConfirmationDialog] confirm', maxFrames: 6);
      if (mounted) setState(() => _error = 'Could not send your decision: $e');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _deny() async {
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      await widget.onDeny();
      if (mounted) Navigator.of(context).pop(false);
    } catch (e, st) {
      debugPrint('[ConfirmationDialog] deny failed: $e');
      debugPrintStack(stackTrace: st, label: '[ConfirmationDialog] deny', maxFrames: 6);
      if (mounted) setState(() => _error = 'Could not send your decision: $e');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  // ------------------------------------------------------------------ pieces

  /// What a script wants to read, by device; with [_choosing], each with a box to tick.
  Widget _places() {
    final p = context.pai;
    final devices = {for (final place in _r.places) place.deviceName};
    final style = PaiText.mono(size: 13, color: p.strong);
    return Column(
      key: const Key('read-places'),
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        for (final device in devices) ...[
          Padding(
            padding: const EdgeInsets.only(top: PaiSpacing.xs, bottom: 2),
            child: Text(device, style: Theme.of(context).textTheme.bodySmall?.copyWith(color: p.muted)),
          ),
          for (final place in _r.places.where((one) => one.deviceName == device))
            if (_choosing)
              CheckboxListTile(
                key: Key('place-${place.id}'),
                dense: true,
                contentPadding: EdgeInsets.zero,
                controlAffinity: ListTileControlAffinity.leading,
                title: Text(place.text, style: style),
                value: _chosen.contains(place.id),
                onChanged: _busy
                    ? null
                    : (v) => setState(() => v == true ? _chosen.add(place.id) : _chosen.remove(place.id)),
              )
            else
              Padding(
                padding: const EdgeInsets.only(bottom: 4),
                child: SelectableText(place.text, style: style),
              ),
        ],
        if (!_choosing && _r.places.length > 1)
          TextButton(
            key: const Key('read-choose'),
            onPressed: _busy ? null : () => setState(() => _choosing = true),
            child: const Text('Choose…'),
          ),
      ],
    );
  }

  Widget _row(String label, Widget value) => Padding(
    padding: const EdgeInsets.only(bottom: PaiSpacing.sm),
    child: Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        SizedBox(
          width: 84,
          child: Text(label, style: Theme.of(context).textTheme.bodySmall?.copyWith(color: context.pai.muted)),
        ),
        Expanded(child: value),
      ],
    ),
  );

  Widget _paramList() {
    if (!_hasParams) {
      return Text('none', style: TextStyle(color: context.pai.muted));
    }
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        for (final p in _r.parametersSummary)
          Padding(
            padding: const EdgeInsets.only(bottom: 2),
            child: SelectableText.rich(
              TextSpan(
                children: [
                  TextSpan(
                    text: '${p.name}: ',
                    style: PaiText.mono(size: 12, color: context.pai.muted),
                  ),
                  TextSpan(
                    text: p.valuePreview,
                    style: PaiText.mono(size: 12, color: context.pai.strong),
                  ),
                ],
              ),
            ),
          ),
      ],
    );
  }

  Widget _riskNote() {
    final elevated = _r.risk.isElevated;
    final onlyOnce = _r.allowsOnly;
    if (!elevated && !onlyOnce) return const SizedBox.shrink();
    final c = elevated ? context.pai.red : context.pai.muted;
    final text = StringBuffer();
    if (_r.risk == ConfirmationRisk.critical) {
      text.write('Critical risk — review the details above carefully before approving. ');
    } else if (_r.risk == ConfirmationRisk.high) {
      text.write('High risk — this can change or expose data on the device. ');
    }
    if (onlyOnce) {
      text.write('For safety this action is approved one time at a time.');
    }
    return Container(
      key: const Key('risk-note'),
      margin: const EdgeInsets.only(bottom: PaiSpacing.md),
      padding: const EdgeInsets.all(PaiSpacing.md),
      decoration: BoxDecoration(
        color: c.withValues(alpha: 0.10),
        border: Border.all(color: c.withValues(alpha: 0.45)),
        borderRadius: BorderRadius.circular(PaiRadii.md),
      ),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Icon(elevated ? Icons.warning_amber_rounded : Icons.info_outline, size: 18, color: c),
          const SizedBox(width: PaiSpacing.sm),
          Expanded(
            child: Text(
              text.toString().trim(),
              style: Theme.of(context).textTheme.bodySmall?.copyWith(color: context.pai.strong),
            ),
          ),
        ],
      ),
    );
  }

  Widget _scopeChoices() {
    final tiles = <Widget>[
      _ChoiceTile(
        key: const Key('scope-once'),
        selected: _scope == ConfirmationScope.once,
        title: 'Allow once',
        subtitle: 'Run it now. Ask again next time.',
        onTap: _busy ? null : () => setState(() => _scope = ConfirmationScope.once),
      ),
      if (_r.allows(ConfirmationScope.session))
        _ChoiceTile(
          key: const Key('scope-session'),
          selected: _scope == ConfirmationScope.session,
          title: 'Allow for this session',
          subtitle: 'No more questions until you sign out or restart the app.',
          onTap: _busy ? null : () => setState(() => _scope = ConfirmationScope.session),
        ),
      if (_r.allows(ConfirmationScope.always))
        _ChoiceTile(
          key: const Key('scope-always'),
          selected: _scope == ConfirmationScope.always,
          title: 'Always allow…',
          subtitle: 'Remember this. You can revoke it under Permissions.',
          onTap: _busy ? null : () => setState(() => _scope = ConfirmationScope.always),
        ),
    ];
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: tiles);
  }

  /// One question for the whole agent: approve its other tools for this session too.
  Widget _agentToolsChoice() {
    return CheckboxListTile(
      key: const Key('agent-tools'),
      dense: true,
      contentPadding: EdgeInsets.zero,
      controlAffinity: ListTileControlAffinity.leading,
      title: const Text('Also allow the agent\'s other tools for this session'),
      subtitle: Text(
        _r.agentTools.join(', '),
        maxLines: 3,
        overflow: TextOverflow.ellipsis,
        style: PaiText.mono(size: 11, color: context.pai.muted),
      ),
      value: _agentTools,
      onChanged: _busy ? null : (v) => setState(() => _agentTools = v == true),
    );
  }

  Widget _bindingChoices() {
    final text = Theme.of(context).textTheme;
    return Column(
      key: const Key('binding-section'),
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        const SizedBox(height: PaiSpacing.md),
        Text('Applies to', style: text.labelLarge),
        const SizedBox(height: PaiSpacing.xs),
        _ChoiceTile(
          key: const Key('binding-exact'),
          selected: _bindingMode == BindingMode.exact,
          title: _hasParams ? 'Only with these exact parameters' : 'Only with no parameters',
          onTap: _busy ? null : () => setState(() => _bindingMode = BindingMode.exact),
        ),
        if (_hasParams)
          _ChoiceTile(
            key: const Key('binding-keys'),
            selected: _bindingMode == BindingMode.keys,
            title: 'Only these parameters…',
            subtitle: 'Any values for the ones you pick; the rest must match.',
            onTap: _busy ? null : () => setState(() => _bindingMode = BindingMode.keys),
          ),
        if (_bindingMode == BindingMode.keys && _hasParams)
          Padding(
            padding: const EdgeInsets.only(left: PaiSpacing.xl),
            child: Column(
              children: [
                for (final name in _r.parameterNames)
                  CheckboxListTile(
                    key: Key('key-$name'),
                    dense: true,
                    contentPadding: EdgeInsets.zero,
                    controlAffinity: ListTileControlAffinity.leading,
                    title: Text(name, style: PaiText.mono(size: 12, color: context.pai.strong)),
                    value: _keys.contains(name),
                    onChanged: _busy || _r.requiredBindingKeys.contains(name)
                        ? null
                        : (v) => setState(() => v == true ? _keys.add(name) : _keys.remove(name)),
                  ),
                if (_keys.isEmpty)
                  Padding(
                    padding: const EdgeInsets.only(bottom: PaiSpacing.xs),
                    child: Align(
                      alignment: Alignment.centerLeft,
                      child: Text(
                        'Pick at least one parameter.',
                        style: text.bodySmall?.copyWith(color: context.pai.amber),
                      ),
                    ),
                  ),
              ],
            ),
          ),
        if (!_pinned)
          _ChoiceTile(
            key: const Key('binding-any'),
            selected: _bindingMode == BindingMode.any,
            title: 'Any parameters',
            onTap: _busy ? null : () => setState(() => _bindingMode = BindingMode.any),
          ),
        if (!_pinned && _bindingMode == BindingMode.any)
          Padding(
            key: const Key('binding-any-warning'),
            padding: const EdgeInsets.only(left: PaiSpacing.xl, bottom: PaiSpacing.xs),
            child: Text(
              'Broader: this will apply to this action with any parameters, not just the ones '
              'shown above.',
              style: text.bodySmall?.copyWith(color: context.pai.amber),
            ),
          ),
      ],
    );
  }

  Widget _expiryChoice() {
    final text = Theme.of(context).textTheme;
    final until = PaiClock.now().add(Duration(days: _days));
    return Column(
      key: const Key('expiry-section'),
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        const SizedBox(height: PaiSpacing.md),
        Text('Keep it for', style: text.labelLarge),
        const SizedBox(height: PaiSpacing.xs),
        SegmentedButton<int>(
          showSelectedIcon: false,
          style: const ButtonStyle(
            minimumSize: WidgetStatePropertyAll(Size(0, 48)),
            padding: WidgetStatePropertyAll(EdgeInsets.symmetric(horizontal: 6)),
          ),
          segments: [
            for (final d in kAlwaysAllowDays)
              ButtonSegment<int>(value: d, label: Text('$d days', maxLines: 1, softWrap: false)),
          ],
          selected: {_days},
          onSelectionChanged: _busy ? null : (s) => setState(() => _days = s.first),
        ),
        const SizedBox(height: PaiSpacing.xs),
        Text('Until ${fullDate(until)}', style: text.bodySmall?.copyWith(color: context.pai.muted)),
      ],
    );
  }

  @override
  Widget build(BuildContext context) {
    if (!context.design.brackets) return _quiet(context);
    final text = Theme.of(context).textTheme;
    final device = _r.deviceName ?? _r.deviceId ?? 'this device';
    return AlertDialog(
      title: Text(_reading ? approvalQuestion(_r) : 'Approve ${_r.capability}?', key: const Key('confirm-title')),
      content: SizedBox(
        width: 440,
        child: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              if (_r.reason != null)
                Padding(
                  padding: const EdgeInsets.only(bottom: PaiSpacing.md),
                  child: Text(_r.reason!, style: text.bodyMedium),
                ),
              if (_reading) ...[
                _places(),
                const SizedBox(height: PaiSpacing.sm),
                Text(readingNote, style: text.bodySmall?.copyWith(color: context.pai.muted)),
              ] else ...[
                _row('Action', Text(_r.capability, style: PaiText.mono(size: 13, color: context.pai.strong))),
                _row('Device', Text(device)),
                for (final f in _r.facts) _row(f.name, Text(f.valuePreview)),
                _row('Risk', Align(alignment: Alignment.centerLeft, child: RiskBadge(_r.risk))),
                _row('Parameters', _paramList()),
                const SizedBox(height: PaiSpacing.xs),
                _riskNote(),
                Text('How long?', style: text.labelLarge),
                const SizedBox(height: PaiSpacing.xs),
                _scopeChoices(),
              ],
              if (_scope == ConfirmationScope.session && _r.agentTools.isNotEmpty) _agentToolsChoice(),
              if (_showBinding) _bindingChoices(),
              if (_scope == ConfirmationScope.always) _expiryChoice(),
              if (_error != null)
                Container(
                  key: const Key('confirm-error'),
                  margin: const EdgeInsets.only(top: PaiSpacing.md),
                  padding: const EdgeInsets.all(PaiSpacing.md),
                  decoration: BoxDecoration(
                    color: context.pai.red.withValues(alpha: 0.10),
                    border: Border.all(color: context.pai.red.withValues(alpha: 0.45)),
                    borderRadius: BorderRadius.circular(PaiRadii.md),
                  ),
                  child: Text(_error!, style: TextStyle(color: context.pai.red)),
                ),
            ],
          ),
        ),
      ),
      actions: [
        TextButton(
          key: const Key('confirm-deny'),
          autofocus: true, // the safest action holds the initial focus
          onPressed: _busy ? null : _deny,
          child: Text(_reading ? 'No' : 'Deny'),
        ),
        FilledButton(
          key: const Key('confirm-allow'),
          onPressed: (_busy || !_valid) ? null : _confirm,
          child: _busy
              ? const SizedBox(width: 18, height: 18, child: CircularProgressIndicator(strokeWidth: 2))
              : Text(_allowLabel),
        ),
      ],
    );
  }

  // ------------------------------------------------------------------ quiet look (boards Approval / PhoneApproval)

  String _scopeLabel(ConfirmationScope scope) => switch (scope) {
    ConfirmationScope.once => 'Just this once',
    ConfirmationScope.session => _pinned ? 'For this session, this exact command' : 'For this session',
    ConfirmationScope.always => 'Always…',
  };

  String _scopeShort(ConfirmationScope scope) => switch (scope) {
    ConfirmationScope.once => 'Just this once',
    ConfirmationScope.session => 'For this session',
    ConfirmationScope.always => 'Always',
  };

  Key _scopeKey(ConfirmationScope scope) => Key('scope-${scope.name}');

  /// The thing being approved: the command in a box, else the parameters as name / value lines.
  Widget? _quietSubject(BuildContext context, {required bool phone}) {
    final d = context.design;
    final p = context.pai;
    final command = approvalSubject(_r);
    final lines = command != null ? [command] : [for (final x in _r.parametersSummary) '${x.name}: ${x.valuePreview}'];
    if (lines.isEmpty) return null;
    return Container(
      key: const Key('confirm-subject'),
      width: double.infinity,
      padding: EdgeInsets.symmetric(horizontal: 14, vertical: phone ? 14 : 12),
      decoration: BoxDecoration(
        color: d.grouped,
        borderRadius: BorderRadius.circular(phone ? 12 : 8),
        border: Border.all(color: d.hairline),
      ),
      child: SelectableText(
        lines.join('\n'),
        style: PaiText.mono(size: phone ? 13 : 13.5, color: p.strong).copyWith(height: 1.6),
      ),
    );
  }

  Widget _quietWarning(BuildContext context) {
    final warn = context.pai.amber;
    final p = context.pai;
    return Container(
      key: const Key('confirm-untrusted'),
      padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
      decoration: BoxDecoration(
        color: Color.alphaBlend(warn.withValues(alpha: 0.11), context.design.raised),
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: warn.withValues(alpha: 0.35)),
      ),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Padding(
            padding: const EdgeInsets.only(top: 1),
            child: PaiIcon(PaiGlyphs.warning, size: 17, color: warn),
          ),
          const SizedBox(width: 10),
          Expanded(
            child: Text.rich(
              TextSpan(
                children: [
                  TextSpan(
                    text: untrustedWarning(_r),
                    style: TextStyle(fontWeight: FontWeight.w600, color: p.strong),
                  ),
                  TextSpan(
                    text: ' Check it before you approve.',
                    style: TextStyle(color: p.muted),
                  ),
                ],
              ),
              style: const TextStyle(fontSize: 13, height: 1.45),
            ),
          ),
        ],
      ),
    );
  }

  Widget _quietRiskPill(BuildContext context) {
    final c = riskColor(context, _r.risk);
    final fg = context.design.isDark ? Color.lerp(c, Colors.white, 0.45)! : c;
    return Container(
      key: const Key('risk-note'),
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
      decoration: BoxDecoration(color: c.withValues(alpha: 0.14), borderRadius: BorderRadius.circular(20)),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          if (widget.sheet) ...[PaiIcon(PaiGlyphs.shield, size: 13, color: fg), const SizedBox(width: 4)],
          Text(
            riskLabel(_r.risk),
            style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: fg),
          ),
        ],
      ),
    );
  }

  /// Desktop: one radio row per scope the server allows.
  Widget _quietScopeRadios(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(
          'Allow',
          style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: p.muted),
        ),
        const SizedBox(height: 4),
        for (final scope in _r.allowedScopes)
          Semantics(
            inMutuallyExclusiveGroup: true,
            selected: _scope == scope,
            button: true,
            label: _scopeLabel(scope),
            excludeSemantics: true,
            child: InkWell(
              key: _scopeKey(scope),
              borderRadius: BorderRadius.circular(6),
              onTap: _busy ? null : () => setState(() => _scope = scope),
              child: SizedBox(
                height: 32,
                child: Row(
                  children: [
                    Container(
                      width: 16,
                      height: 16,
                      decoration: BoxDecoration(
                        shape: BoxShape.circle,
                        border: Border.all(
                          color: _scope == scope ? d.accent : d.hairlineStrong,
                          width: _scope == scope ? 1.5 : 1.25,
                        ),
                      ),
                      alignment: Alignment.center,
                      child: _scope == scope
                          ? Container(
                              width: 8,
                              height: 8,
                              decoration: BoxDecoration(color: d.accent, shape: BoxShape.circle),
                            )
                          : null,
                    ),
                    const SizedBox(width: 10),
                    Text(_scopeLabel(scope), style: TextStyle(fontSize: 14, color: p.strong)),
                  ],
                ),
              ),
            ),
          ),
      ],
    );
  }

  /// Phone: a segmented control of the allowed scopes.
  Widget _quietScopeSegments(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    return Container(
      padding: const EdgeInsets.all(3),
      decoration: BoxDecoration(color: d.field, borderRadius: BorderRadius.circular(12)),
      child: Row(
        children: [
          for (final scope in _r.allowedScopes)
            Expanded(
              child: Semantics(
                inMutuallyExclusiveGroup: true,
                selected: _scope == scope,
                button: true,
                label: _scopeLabel(scope),
                excludeSemantics: true,
                child: GestureDetector(
                  key: _scopeKey(scope),
                  onTap: _busy ? null : () => setState(() => _scope = scope),
                  child: AnimatedContainer(
                    duration: PaiMotion.durationOf(context, PaiMotion.quick),
                    height: 40,
                    alignment: Alignment.center,
                    decoration: BoxDecoration(
                      color: _scope == scope ? d.raised : Colors.transparent,
                      borderRadius: BorderRadius.circular(9),
                      boxShadow: _scope == scope
                          ? const [BoxShadow(color: Color(0x1F000000), blurRadius: 3, offset: Offset(0, 1))]
                          : null,
                    ),
                    child: Text(
                      _scopeShort(scope),
                      style: TextStyle(
                        fontSize: 14,
                        fontWeight: _scope == scope ? FontWeight.w600 : FontWeight.w500,
                        color: _scope == scope ? p.strong : p.muted,
                      ),
                    ),
                  ),
                ),
              ),
            ),
        ],
      ),
    );
  }

  Widget _quietButton({
    required Key key,
    required String label,
    required bool primary,
    required VoidCallback? onPressed,
    required double height,
    bool autofocus = false,
    bool busy = false,
  }) {
    final d = context.design;
    final p = context.pai;
    final radius = BorderRadius.circular(height >= 44 ? 12 : 8);
    return Opacity(
      opacity: onPressed == null && !busy ? 0.5 : 1,
      child: Material(
        color: primary ? d.accent : (widget.sheet ? d.field : d.raised),
        shape: RoundedRectangleBorder(
          borderRadius: radius,
          side: primary || widget.sheet ? BorderSide.none : BorderSide(color: d.hairlineStrong),
        ),
        child: InkWell(
          key: key,
          autofocus: autofocus,
          onTap: onPressed,
          borderRadius: radius,
          focusColor: d.accent.withValues(alpha: 0.12),
          child: SizedBox(
            height: height,
            child: Center(
              child: busy
                  ? SizedBox.square(
                      dimension: 18,
                      child: CircularProgressIndicator(strokeWidth: 2, color: primary ? d.onAccent : d.accentText),
                    )
                  : Text(
                      label,
                      style: TextStyle(
                        fontSize: height >= 44 ? 17 : 14.5,
                        fontWeight: FontWeight.w600,
                        color: primary ? d.onAccent : p.strong,
                      ),
                    ),
            ),
          ),
        ),
      ),
    );
  }

  Widget _quiet(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final phone = widget.sheet;
    final note = approvalNote(_r);
    final subject = _reading ? _places() : _quietSubject(context, phone: phone);
    final children = <Widget>[
      if (phone) ...[
        Center(
          child: Container(
            width: 36,
            height: 5,
            decoration: BoxDecoration(color: d.hairline, borderRadius: BorderRadius.circular(3)),
          ),
        ),
        const SizedBox(height: 18),
        Align(alignment: Alignment.centerLeft, child: _quietRiskPill(context)),
      ] else
        Row(
          children: [
            PaiTile(approvalGlyph(_r.capability), color: riskColor(context, _r.risk), size: 36),
            const SizedBox(width: 10),
            _quietRiskPill(context),
          ],
        ),
      const SizedBox(height: 12),
      Text(
        approvalQuestion(_r),
        key: const Key('confirm-title'),
        style: TextStyle(
          fontSize: phone ? 22 : 19,
          fontWeight: FontWeight.w700,
          letterSpacing: phone ? -0.5 : -0.35,
          height: 1.2,
          color: p.strong,
        ),
      ),
      if (_r.reason != null) ...[
        const SizedBox(height: 8),
        Text(
          _r.reason!,
          style: TextStyle(fontSize: phone ? 15 : 14, height: 1.45, color: p.muted),
        ),
      ],
      if (subject != null) ...[const SizedBox(height: 14), subject],
      if (note != null) ...[
        const SizedBox(height: 12),
        Text(
          note,
          style: TextStyle(fontSize: phone ? 14.5 : 14, height: 1.45, color: p.muted),
        ),
      ],
      if (_r.untrustedInputs.isNotEmpty) ...[const SizedBox(height: 14), _quietWarning(context)],
      if (_r.allowedScopes.length > 1) ...[
        SizedBox(height: phone ? 16 : 14),
        phone ? _quietScopeSegments(context) : _quietScopeRadios(context),
      ],
      if (_scope == ConfirmationScope.session && _r.agentTools.isNotEmpty) _agentToolsChoice(),
      if (_showBinding) _bindingChoices(),
      if (_scope == ConfirmationScope.always) _expiryChoice(),
      if (_error != null) ...[
        const SizedBox(height: 12),
        Text(
          _error!,
          key: const Key('confirm-error'),
          style: TextStyle(fontSize: 13.5, color: p.red),
        ),
      ],
      SizedBox(height: phone ? 16 : 18),
      if (phone) ...[
        _quietButton(
          key: const Key('confirm-allow'),
          label: _reading ? _readLabel : 'Approve',
          primary: true,
          height: 50,
          busy: _busy,
          onPressed: (_busy || !_valid) ? null : _confirm,
        ),
        const SizedBox(height: 10),
        _quietButton(
          key: const Key('confirm-deny'),
          label: _reading ? 'No' : 'Deny',
          primary: false,
          height: 50,
          autofocus: true, // the safest action holds the initial focus
          onPressed: _busy ? null : _deny,
        ),
      ] else
        Row(
          children: [
            Expanded(
              child: _quietButton(
                key: const Key('confirm-deny'),
                label: _reading ? 'No' : 'Deny',
                primary: false,
                height: 36,
                autofocus: true, // the safest action holds the initial focus
                onPressed: _busy ? null : _deny,
              ),
            ),
            const SizedBox(width: 10),
            Expanded(
              child: _quietButton(
                key: const Key('confirm-allow'),
                label: _reading ? _readLabel : 'Approve',
                primary: true,
                height: 36,
                busy: _busy,
                onPressed: (_busy || !_valid) ? null : _confirm,
              ),
            ),
          ],
        ),
      if (_r.risk.isElevated) ...[
        const SizedBox(height: 12),
        Text(
          'Risky steps can only be approved here, never by voice.',
          textAlign: TextAlign.center,
          style: TextStyle(fontSize: 12.5, color: p.muted),
        ),
      ],
    ];
    final body = Column(
      mainAxisSize: MainAxisSize.min,
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: children,
    );
    if (phone) {
      return SingleChildScrollView(padding: const EdgeInsets.fromLTRB(20, 8, 20, 28), child: body);
    }
    return Dialog(
      backgroundColor: d.overlay,
      surfaceTintColor: Colors.transparent,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(16),
        side: BorderSide(color: d.hairline),
      ),
      child: ConstrainedBox(
        constraints: const BoxConstraints(maxWidth: 480),
        child: SingleChildScrollView(padding: const EdgeInsets.all(24), child: body),
      ),
    );
  }
}

/// One radio-style row: at least 48 dp tall, announced as a mutually exclusive choice.
class _ChoiceTile extends StatelessWidget {
  const _ChoiceTile({super.key, required this.selected, required this.title, this.subtitle, required this.onTap});

  final bool selected;
  final String title;
  final String? subtitle;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) {
    final text = Theme.of(context).textTheme;
    final accent = context.pai.cyan;
    return Semantics(
      inMutuallyExclusiveGroup: true,
      selected: selected,
      button: true,
      enabled: onTap != null,
      label: title,
      excludeSemantics: true,
      onTap: onTap,
      child: InkWell(
        onTap: onTap,
        borderRadius: BorderRadius.circular(PaiRadii.md),
        child: ConstrainedBox(
          constraints: const BoxConstraints(minHeight: 48),
          child: Padding(
            padding: const EdgeInsets.symmetric(vertical: PaiSpacing.xs, horizontal: PaiSpacing.xs),
            child: Row(
              crossAxisAlignment: CrossAxisAlignment.center,
              children: [
                Icon(
                  selected ? Icons.radio_button_checked : Icons.radio_button_unchecked,
                  size: 20,
                  color: selected ? accent : context.pai.muted,
                ),
                const SizedBox(width: PaiSpacing.sm),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        title,
                        style: text.bodyMedium?.copyWith(
                          color: context.pai.strong,
                          fontWeight: selected ? FontWeight.w600 : FontWeight.w400,
                        ),
                      ),
                      if (subtitle != null) Text(subtitle!, style: text.bodySmall?.copyWith(color: context.pai.muted)),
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
}
