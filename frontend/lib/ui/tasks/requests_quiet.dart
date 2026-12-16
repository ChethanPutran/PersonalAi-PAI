/// The quiet look's request timeline (boards RequestTimeline and PhoneRequestTimeline, PAI-FE-011).
///
/// Desktop: the user's requests on the left (goal and a coloured state), the selected one on the right: its state,
/// the goal as the title, when it was asked and for how long it has run, the next attempt while a step waits to
/// retry, and its steps stage by stage with where each ran and how long it took. Phone: the request list, then one
/// request as a page: a steps card drawn as a timeline, the request's facts, and Pause / Cancel.
library;

import 'dart:async';

import 'package:flutter/material.dart';

import '../../tasks/request_timeline.dart';
import '../../tasks/task.dart';
import '../../tasks/task_event_stream.dart';
import '../../tasks/task_events.dart';
import '../../tasks/task_service.dart';
import '../theme/theme.dart';
import '../widgets/pai/pai.dart';
import 'activity_quiet.dart' show activityButton, activityPill;
import 'retry_countdown.dart';
import 'task_detail_quiet.dart' show taskClock;

/// "0.8 s", "12 ms", "1 m 04 s": how long a step ran, as the boards write it.
String stepDuration(Duration d) {
  if (d.inMilliseconds < 100) return '${d.inMilliseconds} ms';
  if (d.inSeconds < 60) return '${(d.inMilliseconds / 1000).toStringAsFixed(1)} s';
  return '${d.inMinutes} m ${(d.inSeconds % 60).toString().padLeft(2, '0')} s';
}

/// What a request's state reads as, and its colour. A request with a step waiting for the user reads "Needs
/// approval" whatever its plan says.
(String, Color) requestState(BuildContext context, String status, {bool needsYou = false}) {
  final p = context.pai;
  if (needsYou) return ('Needs approval', p.amber);
  return switch (status) {
    'completed' => ('Completed', p.green),
    'failed' => ('Failed', p.red),
    'cancelled' => ('Cancelled', p.muted),
    'created' || 'executing' || 'running' || 'pending' => ('Running', context.design.accentText),
    '' => ('Unknown', p.muted),
    _ => (status[0].toUpperCase() + status.substring(1).replaceAll('_', ' '), p.muted),
  };
}

/// The quiet requests screen. It owns its loading: the list once (and on refresh), the selected request's timeline,
/// and the user's tasks to say where and for how long each step ran.
class QuietRequests extends StatefulWidget {
  const QuietRequests({
    super.key,
    required this.service,
    this.deviceName,
    this.initialRequestId,
    this.live,
    this.onOpenTask,
    this.onBack,
  });

  final TaskService service;
  final String? Function(String? id)? deviceName;

  /// The request to show first (opened from a task or the Activity pane).
  final String? initialRequestId;

  /// The live task feed: steps update while the page is open.
  final TaskLiveFeed? live;

  /// Opens a step's task.
  final void Function(Task task)? onOpenTask;

  /// Back to Activity; null hides the link.
  final VoidCallback? onBack;

  @override
  State<QuietRequests> createState() => _QuietRequestsState();
}

class _QuietRequestsState extends State<QuietRequests> {
  List<RequestSummary>? _requests;
  bool _listFailed = false;
  String? _selected;

  /// The selected request's timeline; null while it loads.
  RequestTimeline? _timeline;
  bool _timelineFailed = false;

  /// The user's tasks by id, for the steps' devices, durations and retries.
  Map<String, Task> _tasks = {};

  /// Phone: whether a request is open (the list is shown otherwise).
  bool _phoneOpen = false;

  StreamSubscription<TaskStreamEvent>? _events;
  StreamSubscription<TaskStreamConnection>? _connection;
  bool _offline = false;
  Timer? _ticker;

  @override
  void initState() {
    super.initState();
    _selected = widget.initialRequestId;
    _phoneOpen = widget.initialRequestId != null;
    final live = widget.live;
    if (live != null) {
      _offline = live.state == TaskStreamConnection.offline;
      _events = live.events.listen((e) {
        if (e is TaskUpdated && mounted) setState(() => _tasks = {..._tasks, e.task.id: e.task});
      });
      _connection = live.connection.listen((c) {
        if (mounted) setState(() => _offline = c == TaskStreamConnection.offline);
      });
    }
    // "running for 1 m 20 s" and the retry countdown move on their own.
    _ticker = Timer.periodic(const Duration(seconds: 1), (_) {
      if (mounted && _hasActive) setState(() {});
    });
    unawaited(_load());
  }

  @override
  void dispose() {
    _events?.cancel();
    _connection?.cancel();
    _ticker?.cancel();
    super.dispose();
  }

  bool get _hasActive => _tasks.values.any((t) => t.requestId == _selected && t.status.isActive);

  Future<void> _load() async {
    setState(() => _listFailed = false);
    try {
      final requests = await widget.service.getRecentRequests();
      if (!mounted) return;
      setState(() {
        _requests = requests;
        _selected ??= requests.firstOrNull?.requestId;
      });
    } on Object catch (e) {
      debugPrint('[Requests] list failed: $e');
      if (mounted) setState(() => _listFailed = true);
    }
    await _loadSelected();
  }

  Future<void> _loadSelected() async {
    final id = _selected;
    if (id == null) return;
    setState(() {
      _timeline = null;
      _timelineFailed = false;
    });
    try {
      final (timeline, tasks) = await (widget.service.getRequestTimeline(id), widget.service.getTasks()).wait;
      if (!mounted || _selected != id) return;
      setState(() {
        _timeline = timeline;
        _tasks = {for (final t in tasks) t.id: t};
      });
    } on Object catch (e) {
      debugPrint('[Requests] timeline $id failed: $e');
      if (mounted && _selected == id) setState(() => _timelineFailed = true);
    }
  }

  void _select(String id) {
    setState(() {
      _selected = id;
      _phoneOpen = true;
    });
    unawaited(_loadSelected());
  }

  RequestSummary? get _summary => _requests?.where((r) => r.requestId == _selected).firstOrNull;

  List<Task> get _requestTasks => [
    for (final t in _tasks.values)
      if (t.requestId == _selected) t,
  ]..sort((a, b) => a.createdAt.compareTo(b.createdAt));

  Task? _taskOf(TimelineStep s) => s.taskId == null ? null : _tasks[s.taskId];

  String? _device(String? id) => id == null ? null : (widget.deviceName?.call(id) ?? id);

  bool _needsYou(String requestId) => _tasks.values.any((t) => t.requestId == requestId && t.awaitingConfirmation);

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    if (paiIsPhone(context)) {
      return ColoredBox(
        color: d.grouped,
        child: SafeArea(
          bottom: false,
          child: _phoneOpen && _selected != null ? _phoneRequest(context) : _phoneList(context),
        ),
      );
    }
    return ColoredBox(
      color: d.base,
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Container(
            width: 280,
            decoration: BoxDecoration(
              color: d.base,
              border: Border(right: BorderSide(color: d.hairline)),
            ),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                _listHeader(context),
                Expanded(child: _list(context)),
              ],
            ),
          ),
          Expanded(child: _desktopRequest(context)),
        ],
      ),
    );
  }

  // ------------------------------------------------------------------ the list

  Widget _back(BuildContext context, {required bool phone}) {
    final d = context.design;
    return Semantics(
      button: true,
      label: 'Back to Activity',
      excludeSemantics: true,
      child: InkWell(
        key: const Key('requests-back'),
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
                  'Activity',
                  style: TextStyle(fontSize: phone ? 16 : 13, fontWeight: FontWeight.w500, color: d.accentText),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }

  Widget _listHeader(BuildContext context) {
    final d = context.design;
    return Container(
      height: 52,
      padding: const EdgeInsets.only(left: 16, right: 12),
      decoration: BoxDecoration(
        border: Border(bottom: BorderSide(color: d.hairline)),
      ),
      child: Row(
        children: [
          if (widget.onBack != null) ...[_back(context, phone: false), const SizedBox(width: 8)],
          Expanded(
            child: Semantics(
              header: true,
              child: Text(
                'Requests',
                style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: context.pai.strong),
              ),
            ),
          ),
          PaiIconButton(
            key: const Key('requests-refresh'),
            glyph: PaiGlyphs.refresh,
            tooltip: 'Refresh',
            onPressed: () => unawaited(_load()),
          ),
        ],
      ),
    );
  }

  Widget? _listState(BuildContext context) {
    final p = context.pai;
    final requests = _requests;
    Widget centred(String text, {Widget? action}) => Center(
      child: Padding(
        padding: const EdgeInsets.all(24),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Text(
              text,
              textAlign: TextAlign.center,
              style: TextStyle(fontSize: 13.5, color: p.muted),
            ),
            if (action != null) ...[const SizedBox(height: 10), action],
          ],
        ),
      ),
    );
    if (_listFailed && requests == null) {
      return centred(
        'Your requests could not be loaded.',
        action: PaiPillButton(key: const Key('requests-retry'), label: 'Try again', onPressed: _load, filled: false),
      );
    }
    if (requests == null) return const Center(child: CircularProgressIndicator(strokeWidth: 2));
    if (requests.isEmpty) return centred('What you ask PAI to do will be listed here.');
    return null;
  }

  Widget _list(BuildContext context) {
    final state = _listState(context);
    if (state != null) return state;
    final d = context.design;
    final p = context.pai;
    return RefreshIndicator(
      onRefresh: _load,
      child: ListView(
        padding: const EdgeInsets.all(8),
        children: [
          for (final r in _requests!)
            Builder(
              builder: (context) {
                final (label, color) = requestState(context, r.status, needsYou: _needsYou(r.requestId));
                final selected = r.requestId == _selected;
                return Padding(
                  padding: const EdgeInsets.only(bottom: 2),
                  child: Material(
                    color: selected ? d.selection : Colors.transparent,
                    borderRadius: BorderRadius.circular(8),
                    child: InkWell(
                      key: Key('request-${r.requestId}'),
                      borderRadius: BorderRadius.circular(8),
                      onTap: () => _select(r.requestId),
                      child: Padding(
                        padding: const EdgeInsets.fromLTRB(10, 9, 10, 9),
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text(
                              r.goal.isEmpty ? 'Request' : r.goal,
                              maxLines: 2,
                              overflow: TextOverflow.ellipsis,
                              style: TextStyle(
                                fontSize: 14,
                                height: 1.35,
                                fontWeight: FontWeight.w500,
                                color: p.strong,
                              ),
                            ),
                            const SizedBox(height: 2),
                            Text(label, style: TextStyle(fontSize: 12.5, color: color)),
                          ],
                        ),
                      ),
                    ),
                  ),
                );
              },
            ),
        ],
      ),
    );
  }

  // ------------------------------------------------------------------ one request (desktop)

  Widget _offlineBanner(BuildContext context) {
    final p = context.pai;
    return Container(
      key: const Key('requests-offline'),
      color: p.amber.withValues(alpha: 0.13),
      padding: const EdgeInsets.symmetric(horizontal: 28, vertical: 9),
      child: Row(
        children: [
          PaiIcon(PaiGlyphs.wifiOff, size: 15, color: p.amber),
          const SizedBox(width: 8),
          Text('Live updates paused — reconnecting…', style: TextStyle(fontSize: 13, color: p.amber)),
        ],
      ),
    );
  }

  /// "today 14:02 · running for 1 m 20 s".
  String _when(RequestSummary r) {
    final at = r.createdAt;
    if (at == null) return '';
    final now = PaiClock.now();
    final l = at.toLocal();
    final n = now.toLocal();
    final today = l.year == n.year && l.month == n.month && l.day == n.day;
    final hm = taskClock(at).substring(0, 5);
    final day = today ? 'today $hm' : '${l.day}/${l.month} $hm';
    final tasks = _requestTasks;
    final active = tasks.any((t) => t.status.isActive);
    if (active) return '$day · running for ${stepDuration(now.difference(at))}';
    final ends = [for (final t in tasks) ?t.completedAt];
    if (ends.isEmpty) return day;
    final end = ends.reduce((a, b) => a.isAfter(b) ? a : b);
    return '$day · took ${stepDuration(end.difference(at))}';
  }

  List<String> get _deviceNames => {for (final t in _requestTasks) ?_device(t.deviceId)}.toList();

  Widget _desktopRequest(BuildContext context) {
    final p = context.pai;
    final r = _summary;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        const PaiPageHeader(title: 'Request'),
        if (_offline) _offlineBanner(context),
        Expanded(
          child: r == null
              ? Center(
                  child: Text('Pick a request to see its steps.', style: TextStyle(fontSize: 13.5, color: p.muted)),
                )
              : ListView(
                  key: Key('request-detail-${r.requestId}'),
                  padding: const EdgeInsets.fromLTRB(32, 26, 32, 32),
                  children: [
                    ..._top(context, r, titleSize: 26),
                    const SizedBox(height: 22),
                    Text(
                      'Steps',
                      style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: p.strong),
                    ),
                    const SizedBox(height: 8),
                    _desktopSteps(context),
                  ],
                ),
        ),
      ],
    );
  }

  /// The pill, the goal, when it was asked and the retry card.
  List<Widget> _top(BuildContext context, RequestSummary r, {required double titleSize}) {
    final p = context.pai;
    final (label, color) = requestState(context, r.status, needsYou: _needsYou(r.requestId));
    final when = _when(r);
    final retrying = _requestTasks.where((t) => t.isRetrying && t.retry != null).firstOrNull;
    return [
      Align(alignment: Alignment.centerLeft, child: activityPill(context, label, color)),
      const SizedBox(height: 10),
      Text(
        r.goal.isEmpty ? 'Request' : r.goal,
        key: const Key('request-goal'),
        style: TextStyle(
          fontSize: titleSize,
          height: 1.2,
          fontWeight: FontWeight.w700,
          letterSpacing: -0.6,
          color: p.strong,
        ),
      ),
      if (when.isNotEmpty) ...[
        const SizedBox(height: 8),
        Text(
          when,
          key: const Key('request-when'),
          style: TextStyle(fontSize: 13.5, color: p.muted),
        ),
      ],
      if (retrying != null && !paiIsPhone(context)) ...[const SizedBox(height: 18), _retryCard(context, retrying)],
    ];
  }

  Widget _retryCard(BuildContext context, Task t) {
    final d = context.design;
    final p = context.pai;
    final left = t.retry!.nextRetryAt?.difference(PaiClock.now());
    final head = left == null
        ? 'Retrying soon'
        : left > Duration.zero
        ? 'Next attempt in ${RetryCountdown.formatRemaining(left)}'
        : 'Trying again now';
    final err = t.retry!.lastError ?? t.errorInfo?.message;
    return Container(
      key: const Key('request-retry'),
      padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
      decoration: BoxDecoration(
        color: d.grouped,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: d.hairline),
      ),
      child: Row(
        children: [
          SizedBox.square(
            dimension: 32,
            child: CircularProgressIndicator(strokeWidth: 2, color: d.accentText, backgroundColor: d.hairline),
          ),
          const SizedBox(width: 12),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  head,
                  style: TextStyle(fontSize: 14, fontWeight: FontWeight.w600, color: p.strong),
                ),
                if (err != null && err.isNotEmpty)
                  Text('Last error: $err', style: TextStyle(fontSize: 12.5, color: p.muted)),
              ],
            ),
          ),
        ],
      ),
    );
  }

  Widget? _timelineState(BuildContext context) {
    final p = context.pai;
    if (_timelineFailed) {
      return Row(
        children: [
          Expanded(
            child: Text('The steps could not be loaded.', style: TextStyle(fontSize: 13.5, color: p.muted)),
          ),
          PaiPillButton(key: const Key('timeline-retry'), label: 'Try again', onPressed: _loadSelected, filled: false),
        ],
      );
    }
    final t = _timeline;
    if (t == null) {
      return Text('Loading steps…', style: TextStyle(fontSize: 13.5, color: p.muted));
    }
    if (t.stages.every((s) => s.steps.isEmpty)) {
      return Text('No steps were recorded for this request.', style: TextStyle(fontSize: 13.5, color: p.muted));
    }
    return null;
  }

  String _stageLabel(TimelineStage s) => s.title == 'Planned the next stage' ? 'Stage ${s.stage}' : s.title;

  /// The step's state words and colour: the task's when the app has it (needs you, retrying), else the plan's.
  (String, Color) _stepState(BuildContext context, TimelineStep s, Task? t) {
    final p = context.pai;
    if (t != null && t.awaitingConfirmation) return ('Needs you', p.amber);
    if (t != null && t.isRetrying) return ('Retrying', p.amber);
    return switch (s.state) {
      PlanStepState.running => ('Running', context.design.accentText),
      PlanStepState.completed => ('Done', p.green),
      PlanStepState.failed => ('Failed', p.red),
      _ => (s.state.label, p.muted),
    };
  }

  Duration? _ran(Task? t) {
    final s = t?.startedAt;
    if (t == null || s == null) return null;
    final e = t.completedAt ?? (t.status.isActive ? PaiClock.now() : null);
    return e?.difference(s);
  }

  Widget _mark(BuildContext context, TimelineStep s, Task? t) {
    final d = context.design;
    final p = context.pai;
    Widget disc(Color c, PaiGlyph g) => Container(
      width: 22,
      height: 22,
      decoration: BoxDecoration(color: c, shape: BoxShape.circle),
      alignment: Alignment.center,
      child: PaiIcon(g, size: 12, color: Colors.white, strokeWidth: 3),
    );
    Widget ring(Color c, {double width = 1.5}) => Container(
      width: 22,
      height: 22,
      decoration: BoxDecoration(
        shape: BoxShape.circle,
        border: Border.all(color: c, width: width),
      ),
    );
    if (t != null && (t.awaitingConfirmation || t.isRetrying)) return ring(p.amber);
    return switch (s.state) {
      PlanStepState.completed => disc(const Color(0xFF15803D), PaiGlyphs.check),
      PlanStepState.failed => disc(p.red, PaiGlyphs.close),
      PlanStepState.running => ring(d.accentText),
      _ => ring(d.hairlineStrong),
    };
  }

  Widget _desktopSteps(BuildContext context) {
    final state = _timelineState(context);
    if (state != null) return state;
    final d = context.design;
    final p = context.pai;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        for (final stage in _timeline!.stages)
          if (stage.steps.isNotEmpty) ...[
            Padding(
              padding: const EdgeInsets.only(left: 4, top: 6, bottom: 6),
              child: Text(
                _stageLabel(stage),
                style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: p.muted),
              ),
            ),
            Container(
              decoration: BoxDecoration(
                color: d.grouped,
                borderRadius: BorderRadius.circular(12),
                border: Border.all(color: d.hairline),
              ),
              child: Column(
                children: [
                  for (var i = 0; i < stage.steps.length; i++) ...[
                    if (i > 0) Divider(height: 1, thickness: 1, color: d.hairline, indent: 48),
                    _desktopStep(context, stage.steps[i]),
                  ],
                ],
              ),
            ),
            const SizedBox(height: 10),
          ],
      ],
    );
  }

  Widget _desktopStep(BuildContext context, TimelineStep s) {
    final p = context.pai;
    final t = _taskOf(s);
    final device = _device(s.deviceId ?? t?.deviceId);
    final (label, color) = _stepState(context, s, t);
    final ran = _ran(t);
    final open = t != null && widget.onOpenTask != null ? () => widget.onOpenTask!(t) : null;
    return InkWell(
      key: Key('request-step-${s.id}'),
      onTap: open,
      child: Padding(
        padding: const EdgeInsets.fromLTRB(14, 8, 12, 8),
        child: Row(
          children: [
            _mark(context, s, t),
            const SizedBox(width: 12),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    s.name.isEmpty ? s.id : s.name,
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(fontSize: 14, color: p.strong),
                  ),
                  if (device != null) Text('on $device', style: TextStyle(fontSize: 12.5, color: p.muted)),
                ],
              ),
            ),
            if (ran != null) ...[
              Text(stepDuration(ran), style: TextStyle(fontSize: 12.5, color: p.muted)),
              const SizedBox(width: 18),
            ],
            SizedBox(
              width: 76,
              child: Text(
                label,
                textAlign: TextAlign.right,
                style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: color),
              ),
            ),
            const SizedBox(width: 8),
            PaiIcon(PaiGlyphs.chevronRight, size: 14, color: open == null ? Colors.transparent : p.faint),
          ],
        ),
      ),
    );
  }

  // ------------------------------------------------------------------ phone

  Widget _phoneList(BuildContext context) {
    final state = _listState(context);
    final d = context.design;
    final p = context.pai;
    return RefreshIndicator(
      onRefresh: _load,
      child: ListView(
        padding: const EdgeInsets.fromLTRB(20, 0, 20, 28),
        children: [
          if (widget.onBack != null) Align(alignment: Alignment.centerLeft, child: _back(context, phone: true)),
          const SizedBox(height: 6),
          const PaiLargeTitle('Requests'),
          const SizedBox(height: 18),
          if (state != null)
            SizedBox(height: 240, child: state)
          else
            PaiGroup(
              background: d.raised,
              dividerIndent: 16,
              children: [
                for (final r in _requests!)
                  Builder(
                    builder: (context) {
                      final (label, color) = requestState(context, r.status, needsYou: _needsYou(r.requestId));
                      return PaiRow(
                        key: Key('request-${r.requestId}'),
                        title: r.goal.isEmpty ? 'Request' : r.goal,
                        subtitle: label,
                        subtitleColor: color,
                        chevron: true,
                        onTap: () => _select(r.requestId),
                      );
                    },
                  ),
              ],
            ),
          if (_requests != null && _requests!.isNotEmpty) ...[
            const SizedBox(height: 10),
            Text('Your newest requests first.', style: TextStyle(fontSize: 12.5, color: p.muted)),
          ],
        ],
      ),
    );
  }

  Widget _phoneRequest(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final r = _summary;
    final tasks = _requestTasks;
    final pausable = tasks.where((t) => t.canPause).firstOrNull;
    final cancellable = tasks.where((t) => t.canCancel).toList();
    void back() {
      if (widget.initialRequestId != null && widget.onBack != null) {
        widget.onBack!();
      } else {
        setState(() => _phoneOpen = false);
      }
    }

    return RefreshIndicator(
      onRefresh: _loadSelected,
      child: ListView(
        key: Key('request-detail-$_selected'),
        padding: const EdgeInsets.fromLTRB(20, 0, 20, 28),
        children: [
          Align(
            alignment: Alignment.centerLeft,
            child: Semantics(
              button: true,
              label: 'Back',
              excludeSemantics: true,
              child: InkWell(
                key: const Key('request-back'),
                borderRadius: BorderRadius.circular(8),
                onTap: back,
                child: SizedBox(
                  height: 44,
                  child: Row(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      PaiIcon(PaiGlyphs.chevronLeft, size: 22, color: d.accentText, strokeWidth: 2.2),
                      const SizedBox(width: 2),
                      Text(
                        widget.initialRequestId != null && widget.onBack != null ? 'Activity' : 'Requests',
                        style: TextStyle(fontSize: 16, fontWeight: FontWeight.w500, color: d.accentText),
                      ),
                    ],
                  ),
                ),
              ),
            ),
          ),
          if (_offline) ...[
            const SizedBox(height: 4),
            ClipRRect(borderRadius: BorderRadius.circular(10), child: _offlineBanner(context)),
          ],
          const SizedBox(height: 6),
          if (r != null) ..._top(context, r, titleSize: 26),
          const SizedBox(height: 22),
          Padding(
            padding: const EdgeInsets.only(left: 16, bottom: 8),
            child: Text(
              'Steps',
              style: TextStyle(fontSize: 13, fontWeight: FontWeight.w500, color: p.muted),
            ),
          ),
          Container(
            padding: const EdgeInsets.fromLTRB(16, 16, 16, 6),
            decoration: BoxDecoration(color: d.raised, borderRadius: BorderRadius.circular(12)),
            child: _timelineState(context) ?? _phoneSteps(context),
          ),
          const SizedBox(height: 22),
          Padding(
            padding: const EdgeInsets.only(left: 16, bottom: 8),
            child: Text(
              'Request',
              style: TextStyle(fontSize: 13, fontWeight: FontWeight.w500, color: p.muted),
            ),
          ),
          _phoneFacts(context, r),
          if (pausable != null || cancellable.isNotEmpty) ...[
            const SizedBox(height: 18),
            Row(
              children: [
                if (pausable != null)
                  Expanded(
                    child: SizedBox(
                      height: 48,
                      child: activityButton(
                        context,
                        'Pause',
                        () => unawaited(_control(() => widget.service.pause(pausable.id))),
                        key: const Key('request-pause'),
                      ),
                    ),
                  ),
                if (pausable != null && cancellable.isNotEmpty) const SizedBox(width: 10),
                if (cancellable.isNotEmpty)
                  Expanded(
                    child: SizedBox(
                      height: 48,
                      child: activityButton(
                        context,
                        'Cancel',
                        () => unawaited(
                          _control(() async {
                            for (final t in cancellable) {
                              await widget.service.cancel(t.id);
                            }
                          }),
                        ),
                        key: const Key('request-cancel'),
                        color: p.red,
                      ),
                    ),
                  ),
              ],
            ),
          ],
        ],
      ),
    );
  }

  Future<void> _control(Future<void> Function() op) async {
    try {
      await op();
    } on TaskControlException catch (e) {
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(e.message)));
    }
    if (mounted && (widget.live == null || _offline)) await _loadSelected();
  }

  Widget _phoneFacts(BuildContext context, RequestSummary? r) {
    final p = context.pai;
    final steps = _timeline?.stages.fold<int>(0, (n, s) => n + s.steps.length);
    final rows = [
      if (_deviceNames.isNotEmpty) ('Devices', _deviceNames.join(', ')),
      if (r?.createdAt != null) ('Started', taskClock(r!.createdAt!)),
      if (steps != null) ('Steps', '$steps'),
    ];
    return PaiGroup(
      background: context.design.raised,
      dividerIndent: 16,
      children: [
        for (final (label, value) in rows)
          Padding(
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 12),
            child: Row(
              children: [
                Text(label, style: TextStyle(fontSize: 15, color: p.strong)),
                const SizedBox(width: 12),
                Expanded(
                  child: Text(
                    value,
                    textAlign: TextAlign.right,
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: p.strong),
                  ),
                ),
              ],
            ),
          ),
      ],
    );
  }

  /// The steps as a vertical timeline: mark, title, "capability · device · 1.2 s" or what went wrong, and a
  /// "Retrying soon · 0:12" chip while a step waits to retry.
  Widget _phoneSteps(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final steps = [for (final s in _timeline!.stages) ...s.steps];
    String detail(TimelineStep s, Task? t) {
      if (t != null && t.awaitingConfirmation) return 'Waiting for your approval';
      if (s.state == PlanStepState.failed || (t?.isRetrying ?? false)) {
        return t?.errorInfo?.message ?? t?.retry?.lastError ?? 'Failed';
      }
      if (s.state == PlanStepState.pending) return 'Waiting';
      final ran = _ran(t);
      return [?s.capability, ?_device(s.deviceId ?? t?.deviceId), if (ran != null) stepDuration(ran)].join(' · ');
    }

    return Column(
      key: const Key('request-steps'),
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        for (var i = 0; i < steps.length; i++)
          Builder(
            builder: (context) {
              final s = steps[i];
              final t = _taskOf(s);
              final retry = t != null && t.isRetrying ? t.retry : null;
              return IntrinsicHeight(
                child: Row(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    SizedBox(
                      width: 22,
                      child: Column(
                        children: [
                          _mark(context, s, t),
                          if (i < steps.length - 1)
                            Expanded(
                              child: Container(
                                width: 1.5,
                                margin: const EdgeInsets.symmetric(vertical: 3),
                                color: d.hairlineStrong,
                              ),
                            ),
                        ],
                      ),
                    ),
                    const SizedBox(width: 14),
                    Expanded(
                      child: InkWell(
                        key: Key('request-step-${s.id}'),
                        onTap: t != null && widget.onOpenTask != null ? () => widget.onOpenTask!(t) : null,
                        child: Padding(
                          padding: const EdgeInsets.only(bottom: 14),
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Text(
                                s.name.isEmpty ? s.id : s.name,
                                style: TextStyle(fontSize: 15.5, fontWeight: FontWeight.w500, color: p.strong),
                              ),
                              const SizedBox(height: 2),
                              Text(detail(s, t), style: TextStyle(fontSize: 13, color: p.muted)),
                              if (retry != null) ...[const SizedBox(height: 8), _retryChip(context, retry)],
                            ],
                          ),
                        ),
                      ),
                    ),
                  ],
                ),
              );
            },
          ),
      ],
    );
  }

  Widget _retryChip(BuildContext context, TaskRetry retry) {
    final p = context.pai;
    final left = retry.nextRetryAt?.difference(PaiClock.now());
    final s = left == null || left.isNegative ? 0 : left.inSeconds;
    final clock = '${s ~/ 60}:${(s % 60).toString().padLeft(2, '0')}';
    return Container(
      key: const Key('request-retry-chip'),
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 7),
      decoration: BoxDecoration(color: p.amber.withValues(alpha: 0.14), borderRadius: BorderRadius.circular(8)),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          PaiIcon(PaiGlyphs.clock, size: 14, color: p.amber),
          const SizedBox(width: 6),
          Text(
            left == null ? 'Retrying soon' : 'Retrying soon · $clock',
            style: TextStyle(fontSize: 13.5, fontWeight: FontWeight.w600, color: p.amber),
          ),
        ],
      ),
    );
  }
}
