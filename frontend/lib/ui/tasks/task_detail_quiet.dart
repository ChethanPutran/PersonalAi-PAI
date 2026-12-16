/// The quiet look's task details (boards TaskDetail and PhoneTaskDetail, PAI-FE-011).
///
/// Desktop: a header with the way back and the task's controls; the state, title and where it runs; "What went
/// wrong" while it failed or waits to retry; its parameters (formatted or raw) and result; beside them Overview,
/// Timing, the ids and the way to the request's timeline. Phone: the same facts as grouped lists under a large
/// tile and title.
library;

import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';

import '../../tasks/task.dart';
import '../home/home_quiet.dart' show taskTile;
import '../theme/theme.dart';
import '../widgets/pai/pai.dart';
import 'activity_quiet.dart' show activityButton, activityPill, activityState;
import 'retry_countdown.dart';

/// "14:02:11", local time.
String taskClock(DateTime t) {
  final l = t.toLocal();
  String two(int v) => v.toString().padLeft(2, '0');
  return '${two(l.hour)}:${two(l.minute)}:${two(l.second)}';
}

/// "820 ms", "42s", "1m 4s", "2h 3m".
String taskDuration(Duration d) {
  if (d.inMilliseconds < 1000) return '${d.inMilliseconds} ms';
  if (d.inSeconds < 60) return '${d.inSeconds}s';
  if (d.inMinutes < 60) return '${d.inMinutes}m ${d.inSeconds % 60}s';
  return '${d.inHours}h ${d.inMinutes % 60}m';
}

/// "Normal", "Chat": an enum name as a word.
String _word(String name) => name.isEmpty ? name : name[0].toUpperCase() + name.substring(1);

/// The quiet task details. Stateless about the task: [TaskDetailScreen] owns loading, the live feed and the actions,
/// and passes null for an action the server does not offer.
class QuietTaskDetail extends StatefulWidget {
  const QuietTaskDetail({
    super.key,
    required this.task,
    required this.onBack,
    required this.onRefresh,
    this.goal,
    this.deviceName,
    this.backLabel = 'Activity',
    this.loading = false,
    this.offline = false,
    this.onPause,
    this.onResume,
    this.onCancel,
    this.onOpenTimeline,
  });

  final Task task;

  /// The request's goal, the user's own words ("part of “Find the 3 largest logs…”").
  final String? goal;
  final String? Function(String? id)? deviceName;

  /// Where back goes: "Activity", or "Request" when opened from a request's timeline.
  final String backLabel;
  final VoidCallback onBack;
  final Future<void> Function() onRefresh;
  final bool loading;

  /// The live feed is down: the page may be stale.
  final bool offline;
  final VoidCallback? onPause;

  /// Resume, or review the approval while the task waits for the user.
  final VoidCallback? onResume;
  final VoidCallback? onCancel;
  final VoidCallback? onOpenTimeline;

  @override
  State<QuietTaskDetail> createState() => _QuietTaskDetailState();
}

class _QuietTaskDetailState extends State<QuietTaskDetail> {
  bool _raw = false;
  bool _technical = false;

  Task get _t => widget.task;

  /// The list's words for the state, except a finished task reads "Completed" here, as on the board.
  (String, Color) _state(BuildContext context) {
    final (label, color) = activityState(context, _t);
    return _t.status == TaskStatus.completed ? ('Completed', color) : (label, color);
  }

  String? _device(String? id) => id == null ? null : (widget.deviceName?.call(id) ?? id);

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    if (paiIsPhone(context)) {
      return ColoredBox(
        color: d.grouped,
        child: SafeArea(bottom: false, child: _phone(context)),
      );
    }
    return ColoredBox(
      color: d.base,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          PaiPageHeader(title: 'Task', leading: _back(context, phone: false), actions: _controls(context)),
          Expanded(
            child: RefreshIndicator(
              onRefresh: widget.onRefresh,
              child: LayoutBuilder(
                builder: (context, box) {
                  final side = box.maxWidth >= 860;
                  final main = _main(context);
                  if (!side) {
                    return ListView(
                      padding: const EdgeInsets.fromLTRB(32, 26, 32, 32),
                      children: [...main, const SizedBox(height: 24), ..._side(context)],
                    );
                  }
                  return SingleChildScrollView(
                    physics: const AlwaysScrollableScrollPhysics(),
                    padding: const EdgeInsets.fromLTRB(32, 26, 32, 32),
                    child: Row(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Expanded(
                          child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: main),
                        ),
                        const SizedBox(width: 24),
                        SizedBox(
                          width: 320,
                          child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: _side(context)),
                        ),
                      ],
                    ),
                  );
                },
              ),
            ),
          ),
        ],
      ),
    );
  }

  // ------------------------------------------------------------------ header

  Widget _back(BuildContext context, {required bool phone}) {
    final d = context.design;
    return Semantics(
      button: true,
      label: 'Back to ${widget.backLabel}',
      excludeSemantics: true,
      child: InkWell(
        key: const Key('task-back'),
        borderRadius: BorderRadius.circular(8),
        onTap: widget.onBack,
        child: SizedBox(
          height: phone ? 44 : 30,
          child: Padding(
            padding: EdgeInsets.symmetric(horizontal: phone ? 0 : 4),
            child: Row(
              mainAxisSize: MainAxisSize.min,
              children: [
                PaiIcon(
                  PaiGlyphs.chevronLeft,
                  size: phone ? 22 : 16,
                  color: d.accentText,
                  strokeWidth: phone ? 2.2 : 1.75,
                ),
                const SizedBox(width: 2),
                Text(
                  widget.backLabel,
                  style: TextStyle(fontSize: phone ? 16 : 13, fontWeight: FontWeight.w500, color: d.accentText),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }

  List<Widget> _controls(BuildContext context) {
    final p = context.pai;
    Widget button(String label, VoidCallback onTap, Key key, {Color? color}) => SizedBox(
      width: label.length > 7 ? 116 : 76,
      child: activityButton(context, label, onTap, key: key, color: color),
    );
    return [
      if (widget.loading)
        const SizedBox.square(dimension: 16, child: CircularProgressIndicator(strokeWidth: 2))
      else
        PaiIconButton(
          key: const Key('task-refresh'),
          glyph: PaiGlyphs.refresh,
          tooltip: 'Refresh',
          onPressed: () => unawaited(widget.onRefresh()),
        ),
      if (widget.onPause != null) button('Pause', widget.onPause!, const Key('task-pause')),
      if (widget.onResume != null)
        button(
          _t.awaitingConfirmation ? 'Review' : 'Resume',
          widget.onResume!,
          const Key('task-resume'),
          color: context.design.accentText,
        ),
      if (widget.onCancel != null) button('Cancel', widget.onCancel!, const Key('task-cancel'), color: p.red),
    ];
  }

  // ------------------------------------------------------------------ the main column (desktop)

  String get _goalShort {
    final g = widget.goal!.trim();
    return g.length > 44 ? '${g.substring(0, 42).trimRight()}…' : g;
  }

  List<Widget> _main(BuildContext context) {
    final p = context.pai;
    final (label, color) = _state(context);
    final device = _device(_t.deviceId);
    final attempt = _t.retry?.attempt ?? _t.retryCount;
    final max = _t.retry?.maxAttempts ?? _t.maxRetries;
    final meta = [
      ?_t.capability,
      if (device != null) 'on $device',
      if (widget.goal != null && widget.goal!.trim().isNotEmpty) 'part of “$_goalShort”',
    ].join(' · ');
    return [
      if (widget.offline) ...[_offline(context), const SizedBox(height: 14)],
      Row(
        children: [
          activityPill(context, label, color),
          if (attempt > 0 && max > 0) ...[const SizedBox(width: 8), _chip(context, 'RETRY $attempt OF $max')],
        ],
      ),
      const SizedBox(height: 10),
      Text(
        _t.title,
        key: const Key('task-title'),
        style: TextStyle(fontSize: 24, fontWeight: FontWeight.w700, letterSpacing: -0.5, color: p.strong),
      ),
      if (meta.isNotEmpty) ...[
        const SizedBox(height: 6),
        Text(
          meta,
          key: const Key('task-meta'),
          style: TextStyle(fontSize: 13.5, color: p.muted),
        ),
      ],
      ..._notes(context),
      if (_wentWrong) ...[const SizedBox(height: 16), _problem(context)],
      const SizedBox(height: 22),
      Row(
        children: [
          Expanded(child: _heading(context, 'Parameters')),
          if (_t.parameters.isNotEmpty) _rawToggle(context),
        ],
      ),
      const SizedBox(height: 8),
      if (_t.parameters.isEmpty)
        _empty(context, 'This task takes no parameters.')
      else if (_raw)
        _code(context, _pretty(_t.parameters), key: const Key('task-parameters-raw'))
      else
        _parameters(context),
      const SizedBox(height: 22),
      _heading(context, 'Result'),
      const SizedBox(height: 8),
      _result(context),
    ];
  }

  Widget _offline(BuildContext context) {
    final p = context.pai;
    return Container(
      key: const Key('task-offline'),
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 9),
      decoration: BoxDecoration(color: p.amber.withValues(alpha: 0.11), borderRadius: BorderRadius.circular(10)),
      child: Row(
        children: [
          PaiIcon(PaiGlyphs.wifiOff, size: 15, color: p.amber),
          const SizedBox(width: 8),
          Expanded(
            child: Text(
              'Live updates are paused. Pull down or press refresh to update this page.',
              style: TextStyle(fontSize: 13, color: p.strong),
            ),
          ),
        ],
      ),
    );
  }

  /// Why a control is missing, or what a cancel left behind: one muted line each.
  List<Widget> _notes(BuildContext context) {
    final p = context.pai;
    final notes = [
      if (_t.pauseBlocked && (_t.controlBlockedReason ?? '').isNotEmpty)
        ("Pause isn't available: ${_t.controlBlockedReason}", const Key('pause-blocked-note')),
      if (_t.cancelAbandoned)
        (
          'Cancelled here, but the device may still finish what it started; it is no longer waited for.',
          const Key('task-abandoned-note'),
        ),
    ];
    return [
      for (final (text, key) in notes) ...[
        const SizedBox(height: 10),
        Text(
          text,
          key: key,
          style: TextStyle(fontSize: 13, height: 1.4, color: p.muted),
        ),
      ],
    ];
  }

  Widget _chip(BuildContext context, String text) => Container(
    padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 4),
    decoration: BoxDecoration(color: context.design.field, borderRadius: BorderRadius.circular(20)),
    child: Text(
      text,
      style: TextStyle(fontSize: 11.5, fontWeight: FontWeight.w600, letterSpacing: 0.6, color: context.pai.muted),
    ),
  );

  Widget _heading(BuildContext context, String text) => Semantics(
    header: true,
    child: Text(
      text,
      style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: context.pai.strong),
    ),
  );

  // ------------------------------------------------------------------ what went wrong

  bool get _wentWrong =>
      _t.status == TaskStatus.failed ||
      (_t.isRetrying && (_t.retry?.lastError ?? _t.error ?? '').isNotEmpty) ||
      (_t.status != TaskStatus.completed && (_t.error ?? '').isNotEmpty);

  Widget _problem(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final info = _t.errorInfo;
    final message = info?.message ?? (_t.isRetrying ? _t.retry?.lastError : null) ?? taskFailureText(_t);
    final raw = info?.raw ?? _t.error;
    final technical = raw != null && raw.trim().isNotEmpty && raw.trim() != message.trim();
    return Container(
      key: const Key('task-problem'),
      padding: const EdgeInsets.fromLTRB(16, 14, 16, 12),
      decoration: BoxDecoration(
        color: Color.alphaBlend(p.red.withValues(alpha: d.isDark ? 0.14 : 0.08), d.raised),
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: p.red.withValues(alpha: 0.35)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            'What went wrong',
            style: TextStyle(fontSize: 14, fontWeight: FontWeight.w600, color: p.strong),
          ),
          const SizedBox(height: 6),
          SelectableText(
            message,
            key: const Key('task-error-message'),
            style: TextStyle(fontSize: 14.5, height: 1.4, color: p.strong),
          ),
          if (info?.hint != null || _t.isRetrying) ...[
            const SizedBox(height: 8),
            _t.isRetrying && _t.retry != null
                ? _NextAttempt(retry: _t.retry!, hint: info?.hint)
                : Text(
                    info?.hint ?? 'PAI tries again by itself.',
                    key: const Key('task-error-hint'),
                    style: TextStyle(fontSize: 13, height: 1.45, color: p.muted),
                  ),
          ],
          if (technical) ...[
            const SizedBox(height: 8),
            InkWell(
              key: const Key('task-technical'),
              borderRadius: BorderRadius.circular(6),
              onTap: () => setState(() => _technical = !_technical),
              child: Padding(
                padding: const EdgeInsets.symmetric(vertical: 4),
                child: Row(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    AnimatedRotation(
                      turns: _technical ? 0.25 : 0,
                      duration: PaiMotion.durationOf(context, PaiMotion.quick),
                      child: PaiIcon(PaiGlyphs.chevronRight, size: 13, color: p.muted),
                    ),
                    const SizedBox(width: 6),
                    Text(
                      'TECHNICAL DETAILS',
                      style: TextStyle(fontSize: 11.5, fontWeight: FontWeight.w600, letterSpacing: 0.6, color: p.muted),
                    ),
                  ],
                ),
              ),
            ),
            if (_technical) ...[
              const SizedBox(height: 6),
              SelectableText(
                raw,
                key: const Key('task-error-raw'),
                style: PaiText.mono(size: 12, color: p.strong),
              ),
            ],
          ],
        ],
      ),
    );
  }

  // ------------------------------------------------------------------ parameters and result

  static String _pretty(Object? data) {
    try {
      return const JsonEncoder.withIndent('  ').convert(data);
    } on JsonUnsupportedObjectError {
      return data.toString();
    }
  }

  Widget _rawToggle(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    Widget part(String label, bool raw) {
      final on = _raw == raw;
      return Semantics(
        button: true,
        selected: on,
        child: InkWell(
          key: Key('task-parameters-${raw ? 'raw' : 'formatted'}-toggle'),
          borderRadius: BorderRadius.circular(6),
          onTap: () => setState(() => _raw = raw),
          child: Container(
            padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
            decoration: BoxDecoration(
              color: on ? d.raised : Colors.transparent,
              borderRadius: BorderRadius.circular(6),
              boxShadow: on
                  ? [BoxShadow(color: Colors.black.withValues(alpha: d.isDark ? 0.3 : 0.08), blurRadius: 2)]
                  : null,
            ),
            child: Text(
              label,
              style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: on ? p.strong : p.muted),
            ),
          ),
        ),
      );
    }

    return Container(
      padding: const EdgeInsets.all(2),
      decoration: BoxDecoration(color: d.field, borderRadius: BorderRadius.circular(8)),
      child: Row(mainAxisSize: MainAxisSize.min, children: [part('Formatted', false), part('Raw', true)]),
    );
  }

  /// One row per parameter: device ids by their names, paths and anything structured in monospace.
  Widget _parameters(BuildContext context) {
    final p = context.pai;
    final rows = <Widget>[];
    for (final e in _t.parameters.entries) {
      final v = e.value;
      final String text;
      var mono = false;
      if (v is String) {
        final device = e.key.endsWith('device') || e.key.endsWith('device_id') ? _device(v) : null;
        text = device ?? v;
        mono = device == null && (v.startsWith('/') || v.startsWith('~') || v.contains(r'\'));
      } else {
        text = v is Map || v is List ? jsonEncode(v) : '$v';
        mono = v is Map || v is List;
      }
      rows.add(
        Padding(
          key: Key('task-param-${e.key}'),
          padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 9),
          child: Row(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              SizedBox(
                width: 122,
                child: Text(e.key, style: TextStyle(fontSize: 13, color: p.muted)),
              ),
              Expanded(
                child: SelectableText(
                  text,
                  style: mono ? PaiText.mono(size: 12.5, color: p.strong) : TextStyle(fontSize: 13.5, color: p.strong),
                ),
              ),
            ],
          ),
        ),
      );
    }
    return _box(context, rows);
  }

  Widget _result(BuildContext context) {
    final p = context.pai;
    final r = _t.result;
    if (r == null) {
      return _empty(
        context,
        _t.status.isTerminal ? 'This task left no result.' : 'No result yet. It appears here when the task finishes.',
      );
    }
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        if (!r.success && (r.error ?? '').isNotEmpty) ...[
          Text(r.error!, style: TextStyle(fontSize: 13.5, color: p.red)),
          const SizedBox(height: 8),
        ],
        if (r.output != null)
          _code(context, r.output is String ? r.output as String : _pretty(r.output), key: const Key('task-result'))
        else
          _empty(context, r.success ? 'Finished with nothing to show.' : 'No output.'),
      ],
    );
  }

  Widget _empty(BuildContext context, String text) {
    final d = context.design;
    return CustomPaint(
      painter: _DashedBorder(color: d.hairlineStrong, radius: 12),
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 14),
        child: Text(text, style: TextStyle(fontSize: 13.5, color: context.pai.muted)),
      ),
    );
  }

  Widget _code(BuildContext context, String text, {Key? key}) {
    final d = context.design;
    final phone = paiIsPhone(context);
    return Container(
      key: key,
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: phone ? d.raised : d.grouped,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: d.hairline),
      ),
      child: SelectableText(text, style: PaiText.mono(size: 12.5, color: context.pai.strong)),
    );
  }

  /// A rounded box with hairlines between [rows].
  Widget _box(BuildContext context, List<Widget> rows) {
    final d = context.design;
    final phone = paiIsPhone(context);
    return Container(
      decoration: BoxDecoration(
        color: phone ? d.raised : d.grouped,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: d.hairline),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          for (var i = 0; i < rows.length; i++) ...[
            if (i > 0) Divider(height: 1, thickness: 1, color: d.hairline, indent: phone ? 16 : 0),
            rows[i],
          ],
        ],
      ),
    );
  }

  // ------------------------------------------------------------------ the facts (desktop side, phone groups)

  List<(String, String)> get _overview => [
    if (_t.capability != null) ('Capability', _t.capability!),
    ('Plugin', _t.plugin ?? 'Built into PAI'),
    if (_t.deviceId != null) ('Device', _device(_t.deviceId)!),
    if ((_t.executorId ?? '').isNotEmpty) ('Executor', _t.executorId!),
    (
      'Source',
      switch (_t.source) {
        TaskSource.user => 'You',
        TaskSource.agent => 'An agent',
        TaskSource.system => 'PAI',
        TaskSource.plugin => 'A plugin',
        TaskSource.scheduled => 'An automation',
      },
    ),
    ('Priority', _word(_t.priority.name)),
  ];

  List<(String, String)> get _timing {
    final started = _t.startedAt;
    final end = _t.completedAt ?? (_t.status.isTerminal ? null : PaiClock.now());
    return [
      ('Created', taskClock(_t.createdAt)),
      if (started != null) ('Started', taskClock(started)),
      if (_t.completedAt != null) ('Finished', taskClock(_t.completedAt!)),
      if (started != null && end != null) ('Duration', taskDuration(end.difference(started))),
      if (_t.timeout > 0) ('Timeout', '${_t.timeout.round()}s'),
      if (_t.maxRetries > 0)
        ('Retries', '${_t.retry?.attempt ?? _t.retryCount} / ${_t.retry?.maxAttempts ?? _t.maxRetries}'),
    ];
  }

  Widget _facts(BuildContext context, String key, List<(String, String)> rows) {
    final p = context.pai;
    final phone = paiIsPhone(context);
    return KeyedSubtree(
      key: Key('task-$key'),
      child: _box(context, [
        for (final (label, value) in rows)
          Padding(
            padding: EdgeInsets.symmetric(horizontal: phone ? 16 : 12, vertical: phone ? 11 : 8),
            child: Row(
              children: [
                Text(
                  label,
                  style: TextStyle(fontSize: phone ? 15 : 13, color: phone ? p.strong : p.muted),
                ),
                const SizedBox(width: 12),
                Expanded(
                  child: Text(
                    value,
                    textAlign: TextAlign.right,
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(fontSize: phone ? 15 : 13, fontWeight: FontWeight.w600, color: p.strong),
                  ),
                ),
              ],
            ),
          ),
      ]),
    );
  }

  Widget _groupLabel(BuildContext context, String text) => Padding(
    padding: const EdgeInsets.only(left: 4, bottom: 8),
    child: Text(
      text,
      style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: context.pai.muted),
    ),
  );

  List<Widget> _side(BuildContext context) {
    final d = context.design;
    final ids = [_t.id, ?_t.requestId].join(' · ');
    return [
      _groupLabel(context, 'Overview'),
      _facts(context, 'overview', _overview),
      const SizedBox(height: 18),
      _groupLabel(context, 'Timing'),
      _facts(context, 'timing', _timing),
      const SizedBox(height: 18),
      _groupLabel(context, 'Task ID'),
      Container(
        padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 9),
        decoration: BoxDecoration(
          color: d.grouped,
          borderRadius: BorderRadius.circular(10),
          border: Border.all(color: d.hairline),
        ),
        child: SelectableText(
          ids,
          key: const Key('task-ids'),
          style: PaiText.mono(size: 12, color: context.pai.muted),
        ),
      ),
      if (widget.onOpenTimeline != null) ...[
        const SizedBox(height: 14),
        activityButton(context, 'Open request timeline', widget.onOpenTimeline!, key: const Key('task-open-timeline')),
      ],
    ];
  }

  // ------------------------------------------------------------------ phone

  Widget _phone(BuildContext context) {
    final p = context.pai;
    final (label, color) = _state(context);
    final (glyph, tile) = taskTile(_t);
    final controls = [
      if (widget.onResume != null)
        PaiPillButton(
          key: const Key('task-resume'),
          label: _t.awaitingConfirmation ? 'Review' : 'Resume',
          onPressed: widget.onResume,
          height: 44,
          radius: 12,
        ),
      if (widget.onPause != null)
        PaiPillButton(
          key: const Key('task-pause'),
          label: 'Pause',
          onPressed: widget.onPause,
          filled: false,
          height: 44,
          radius: 12,
        ),
      if (widget.onCancel != null)
        activityButton(context, 'Cancel', widget.onCancel!, key: const Key('task-cancel'), color: p.red),
    ];
    return RefreshIndicator(
      onRefresh: widget.onRefresh,
      child: ListView(
        padding: const EdgeInsets.fromLTRB(20, 0, 20, 28),
        children: [
          Align(alignment: Alignment.centerLeft, child: _back(context, phone: true)),
          const SizedBox(height: 8),
          Row(
            children: [
              PaiTile(glyph, color: tile, size: 52),
              const SizedBox(width: 14),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      _t.title,
                      key: const Key('task-title'),
                      style: TextStyle(fontSize: 22, fontWeight: FontWeight.w700, letterSpacing: -0.4, color: p.strong),
                    ),
                    const SizedBox(height: 6),
                    activityPill(context, label, color),
                  ],
                ),
              ),
            ],
          ),
          if (widget.offline) ...[const SizedBox(height: 14), _offline(context)],
          ..._notes(context),
          if (_wentWrong) ...[const SizedBox(height: 16), _problem(context)],
          const SizedBox(height: 22),
          _groupLabel(context, 'Overview'),
          _facts(context, 'overview', _overview),
          const SizedBox(height: 22),
          _groupLabel(context, 'Execution'),
          _facts(context, 'timing', _timing),
          if (_t.parameters.isNotEmpty) ...[
            const SizedBox(height: 22),
            _groupLabel(context, 'Parameters'),
            _code(context, _pretty(_t.parameters), key: const Key('task-parameters-raw')),
          ],
          const SizedBox(height: 22),
          _groupLabel(context, 'Result'),
          _result(context),
          if (widget.onOpenTimeline != null) ...[
            const SizedBox(height: 22),
            activityButton(
              context,
              'Open request timeline',
              widget.onOpenTimeline!,
              key: const Key('task-open-timeline'),
            ),
          ],
          if (controls.isNotEmpty) ...[
            const SizedBox(height: 12),
            for (final c in controls) ...[SizedBox(height: 44, child: c), const SizedBox(height: 8)],
          ],
        ],
      ),
    );
  }
}

/// "Home server may be busy or asleep. PAI tries again by itself; the next attempt starts in 42 s.", ticking.
class _NextAttempt extends StatefulWidget {
  const _NextAttempt({required this.retry, this.hint});
  final TaskRetry retry;
  final String? hint;

  @override
  State<_NextAttempt> createState() => _NextAttemptState();
}

class _NextAttemptState extends State<_NextAttempt> {
  Timer? _ticker;

  @override
  void initState() {
    super.initState();
    _ticker = Timer.periodic(const Duration(seconds: 1), (_) {
      if (!mounted) return;
      setState(() {});
      final at = widget.retry.nextRetryAt;
      if (at == null || !at.isAfter(PaiClock.now())) _ticker?.cancel();
    });
  }

  @override
  void dispose() {
    _ticker?.cancel();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final at = widget.retry.nextRetryAt;
    final left = at?.difference(PaiClock.now());
    final when = left == null
        ? 'PAI tries again by itself soon.'
        : left > Duration.zero
        ? 'PAI tries again by itself; the next attempt starts in ${RetryCountdown.formatRemaining(left)}.'
        : 'PAI is trying again now.';
    final hint = widget.hint?.trim();
    return Text(
      hint == null || hint.isEmpty ? when : '$hint $when',
      key: const Key('task-next-attempt'),
      style: TextStyle(fontSize: 13, height: 1.45, color: context.pai.muted),
    );
  }
}

/// A dashed rounded outline: the empty Result box.
class _DashedBorder extends CustomPainter {
  _DashedBorder({required this.color, required this.radius});
  final Color color;
  final double radius;

  @override
  void paint(Canvas canvas, Size size) {
    final paint = Paint()
      ..color = color
      ..style = PaintingStyle.stroke
      ..strokeWidth = 1;
    final path = Path()..addRRect(RRect.fromRectAndRadius(Offset.zero & size, Radius.circular(radius)).deflate(0.5));
    for (final metric in path.computeMetrics()) {
      for (double at = 0; at < metric.length; at += 7) {
        canvas.drawPath(metric.extractPath(at, at + 4), paint);
      }
    }
  }

  @override
  bool shouldRepaint(_DashedBorder old) => old.color != color || old.radius != radius;
}
