import 'package:flutter/material.dart';

import '../../tasks/task.dart';
import '../home/home_quiet.dart' show HomeNeedsYouCard, taskTile;
import '../plugins/permissions/approval_words.dart';
import '../theme/theme.dart';
import '../widgets/pai/pai.dart';

/// The quiet look's Activity (PAI-FE-011, boards Activity and PhoneActivity).
///
/// Desktop: a header with filters (All, Needs you, Running, Done, Failed, each with its count) and a search box,
/// the tasks grouped by day, and beside them the selected task: what was asked, its approval when it waits for one
/// (Approve once / Deny right there), the steps of its request, and Details / Timeline / Cancel. Narrower screens
/// list the tasks and open a task's page; phones also show the approvals first as cards and the filters as chips.
/// Everything here is drawn from the tasks the screen already has; nothing is approved without a tap.

/// A filter of the list.
enum ActivityFilter {
  all('All'),
  needsYou('Needs you'),
  running('Running'),
  done('Done'),
  failed('Failed');

  const ActivityFilter(this.label);
  final String label;

  /// Whether [t] belongs under this filter.
  bool matches(Task t) => switch (this) {
    ActivityFilter.all => true,
    ActivityFilter.needsYou => t.awaitingConfirmation,
    ActivityFilter.running => t.status.isActive && !t.awaitingConfirmation,
    ActivityFilter.done => t.status == TaskStatus.completed,
    ActivityFilter.failed => t.status == TaskStatus.failed || t.status == TaskStatus.cancelled,
  };
}

/// The words and colour of a task's state at the right of its row ("Needs you" in amber, "Done" in green...).
(String, Color) activityState(BuildContext context, Task t) {
  final p = context.pai;
  if (t.awaitingConfirmation) return ('Needs you', p.amber);
  return switch (t.status) {
    TaskStatus.running => ('Running', context.design.accentText),
    TaskStatus.retrying => ('Retrying', p.amber),
    TaskStatus.paused => ('Paused', p.muted),
    TaskStatus.queued || TaskStatus.created || TaskStatus.initialized => ('Queued', p.muted),
    TaskStatus.completed => ('Done', p.green),
    TaskStatus.failed => ('Failed', p.red),
    TaskStatus.cancelled => ('Cancelled', p.muted),
  };
}

String _hm(DateTime t) {
  final l = t.toLocal();
  return '${l.hour.toString().padLeft(2, '0')}:${l.minute.toString().padLeft(2, '0')}';
}

/// "just now", "4 min ago", "2 h ago", "3 d ago".
String activityAgo(DateTime t) {
  final d = PaiClock.now().difference(t);
  if (d.inSeconds < 60) return 'just now';
  if (d.inMinutes < 60) return '${d.inMinutes} min ago';
  if (d.inHours < 24) return '${d.inHours} h ago';
  return '${d.inDays} d ago';
}

/// The other tasks of [t]'s request, oldest first ([t] alone when it has no request id).
List<Task> requestSteps(Task t, List<Task> all) {
  final rid = t.requestId;
  if (rid == null || rid.isEmpty) return [t];
  return [
    for (final x in all)
      if (x.requestId == rid) x,
  ]..sort((a, b) => a.createdAt.compareTo(b.createdAt));
}

/// The second line of a row: where, and when or what it waits for.
String activityDetail(Task t, List<Task> all, String? device) {
  final steps = requestSteps(t, all);
  final i = steps.indexWhere((x) => x.id == t.id);
  String detail;
  if (t.awaitingConfirmation) {
    detail = activityAgo(t.createdAt);
  } else {
    switch (t.status) {
      case TaskStatus.running:
        detail = steps.length > 1
            ? 'step ${i + 1} of ${steps.length}'
            : 'started ${activityAgo(t.startedAt ?? t.createdAt)}';
      case TaskStatus.paused:
        detail = 'paused';
      case TaskStatus.retrying:
        detail = 'retrying soon';
      case TaskStatus.queued || TaskStatus.created || TaskStatus.initialized:
        final before = i > 0 ? steps.sublist(0, i).lastWhere((x) => x.status.isActive, orElse: () => t) : t;
        detail = identical(before, t) ? 'queued' : 'after ${before.title}';
      case TaskStatus.completed || TaskStatus.failed || TaskStatus.cancelled:
        detail = _hm(t.completedAt ?? t.createdAt);
    }
  }
  return device == null ? detail[0].toUpperCase() + detail.substring(1) : '$device · $detail';
}

/// A state pill: a dot and the state's words on a tint of its colour ("Needs you", "Retrying").
Widget activityPill(BuildContext context, String label, Color color) => Container(
  padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 4),
  decoration: BoxDecoration(color: color.withValues(alpha: 0.13), borderRadius: BorderRadius.circular(20)),
  child: Row(
    mainAxisSize: MainAxisSize.min,
    children: [
      Container(
        width: 6,
        height: 6,
        decoration: BoxDecoration(color: color, shape: BoxShape.circle),
      ),
      const SizedBox(width: 6),
      Text(
        label,
        style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: color),
      ),
    ],
  ),
);

/// An outlined 34 px button on the raised surface (Details, Timeline, Cancel); [color] for its words.
Widget activityButton(BuildContext context, String label, VoidCallback onTap, {Key? key, Color? color}) {
  final d = context.design;
  return Material(
    color: d.raised,
    shape: RoundedRectangleBorder(
      borderRadius: BorderRadius.circular(8),
      side: BorderSide(color: d.hairlineStrong),
    ),
    child: InkWell(
      key: key,
      onTap: onTap,
      borderRadius: BorderRadius.circular(8),
      child: SizedBox(
        height: 34,
        child: Center(
          child: Text(
            label,
            style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: color ?? context.pai.strong),
          ),
        ),
      ),
    ),
  );
}

/// "Today", "Yesterday" or "23 Nov".
/// Where a task stands in the list: waiting for the user first, then running, paused, queued, done, failed.
int _rank(Task t) {
  if (t.awaitingConfirmation) return 0;
  return switch (t.status) {
    TaskStatus.running || TaskStatus.retrying => 1,
    TaskStatus.paused => 2,
    TaskStatus.created || TaskStatus.initialized || TaskStatus.queued => 3,
    TaskStatus.completed => 4,
    TaskStatus.failed || TaskStatus.cancelled => 5,
  };
}

DateTime _dayOf(DateTime t) {
  final l = t.toLocal();
  return DateTime(l.year, l.month, l.day);
}

/// The Activity order: newest day first; inside a day by [_rank], newest first.
int activityOrder(Task a, Task b) {
  final day = _dayOf(b.createdAt).compareTo(_dayOf(a.createdAt));
  if (day != 0) return day;
  final rank = _rank(a).compareTo(_rank(b));
  if (rank != 0) return rank;
  return b.createdAt.compareTo(a.createdAt);
}

String activityDay(DateTime t) {
  const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  final l = t.toLocal();
  final n = PaiClock.now().toLocal();
  final today = DateTime(n.year, n.month, n.day);
  final day = DateTime(l.year, l.month, l.day);
  final diff = today.difference(day).inDays;
  if (diff == 0) return 'Today';
  if (diff == 1) return 'Yesterday';
  return '${l.day} ${months[l.month - 1]}';
}

/// The quiet Activity screen (see the library comment).
class QuietActivity extends StatefulWidget {
  const QuietActivity({
    super.key,
    required this.tasks,
    required this.loaded,
    required this.onRefresh,
    required this.onOpen,
    required this.onReview,
    required this.onApproveOnce,
    required this.onDeny,
    required this.onCancel,
    this.onOpenTimeline,
    this.error,
    this.offline = false,
    this.deviceName,
    this.goalOf,
  });

  final List<Task> tasks;

  /// The first load finished (with or without tasks).
  final bool loaded;
  final String? error;

  /// The live feed is down: the list may be behind.
  final bool offline;
  final Future<void> Function() onRefresh;

  /// Opens the task's page.
  final ValueChanged<Task> onOpen;

  /// Opens the full approval (dialog or sheet) for a waiting task.
  final ValueChanged<Task> onReview;

  /// Approves a waiting task for this run only, or denies it, straight from the pane.
  final Future<void> Function(Task) onApproveOnce;
  final Future<void> Function(Task) onDeny;
  final ValueChanged<Task> onCancel;

  /// Opens the request timeline of a request id.
  final ValueChanged<String>? onOpenTimeline;
  final String? Function(String? id)? deviceName;

  /// What the user asked, by request id, when known.
  final String? Function(String requestId)? goalOf;

  @override
  State<QuietActivity> createState() => _QuietActivityState();
}

class _QuietActivityState extends State<QuietActivity> {
  ActivityFilter _filter = ActivityFilter.all;
  String _query = '';
  String? _selectedId;
  bool _deciding = false;

  String? _device(String? id) => id == null ? null : (widget.deviceName?.call(id) ?? id);

  List<Task> _visible({bool withoutNeedsYou = false}) {
    final q = _query.trim().toLowerCase();
    return [
      for (final t in widget.tasks)
        if (_filter.matches(t) &&
            !(withoutNeedsYou && _filter == ActivityFilter.all && t.awaitingConfirmation) &&
            (q.isEmpty ||
                t.title.toLowerCase().contains(q) ||
                (t.capability ?? '').toLowerCase().contains(q) ||
                (_device(t.deviceId) ?? '').toLowerCase().contains(q)))
          t,
    ]..sort(activityOrder);
  }

  int _count(ActivityFilter f) => widget.tasks.where(f.matches).length;

  Future<void> _decide(Future<void> Function(Task) op, Task t) async {
    setState(() => _deciding = true);
    try {
      await op(t);
    } finally {
      if (mounted) setState(() => _deciding = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final width = MediaQuery.sizeOf(context).width;
    final phone = paiIsPhone(context);
    final d = context.design;
    if (phone) {
      return ColoredBox(
        color: d.grouped,
        child: SafeArea(bottom: false, child: _phone(context)),
      );
    }
    final twoPane = width >= PaiBreakpoints.desktop;
    return ColoredBox(
      color: d.base,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          PaiPageHeader(title: 'Activity', actions: [_segments(context), _search(context)]),
          if (widget.offline) _offlineBanner(context),
          Expanded(
            child: twoPane
                ? Row(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      Expanded(child: _list(context, selectable: true)),
                      SizedBox(width: 360, child: _pane(context)),
                    ],
                  )
                : _list(context, selectable: false),
          ),
        ],
      ),
    );
  }

  Widget _offlineBanner(BuildContext context) {
    final warn = context.pai.amber;
    return Container(
      key: const Key('activity-offline'),
      color: warn.withValues(alpha: 0.11),
      padding: const EdgeInsets.symmetric(horizontal: 28, vertical: 9),
      child: Row(
        children: [
          PaiIcon(PaiGlyphs.wifiOff, size: 16, color: warn),
          const SizedBox(width: 8),
          Text(
            'Live updates paused — reconnecting…',
            style: TextStyle(fontSize: 13, fontWeight: FontWeight.w500, color: warn),
          ),
        ],
      ),
    );
  }

  Widget _segments(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    return Container(
      padding: const EdgeInsets.all(2),
      decoration: BoxDecoration(color: d.field, borderRadius: BorderRadius.circular(8)),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          for (final f in ActivityFilter.values)
            Semantics(
              selected: _filter == f,
              button: true,
              label: '${f.label}, ${_count(f)}',
              excludeSemantics: true,
              child: GestureDetector(
                key: Key('activity-filter-${f.name}'),
                onTap: () => setState(() => _filter = f),
                child: Container(
                  height: 26,
                  padding: const EdgeInsets.symmetric(horizontal: 10),
                  decoration: BoxDecoration(
                    color: _filter == f ? d.raised : Colors.transparent,
                    borderRadius: BorderRadius.circular(6),
                    boxShadow: _filter == f
                        ? const [BoxShadow(color: Color(0x1A000000), blurRadius: 2, offset: Offset(0, 1))]
                        : null,
                  ),
                  alignment: Alignment.center,
                  child: Row(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      Text(
                        f.label,
                        style: TextStyle(
                          fontSize: 12.5,
                          fontWeight: _filter == f ? FontWeight.w600 : FontWeight.w500,
                          color: _filter == f ? p.strong : p.muted,
                        ),
                      ),
                      const SizedBox(width: 6),
                      Text('${_count(f)}', style: TextStyle(fontSize: 11.5, color: p.faint)),
                    ],
                  ),
                ),
              ),
            ),
        ],
      ),
    );
  }

  Widget _search(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    return SizedBox(
      width: 200,
      height: 30,
      child: TextField(
        key: const Key('activity-search'),
        onChanged: (v) => setState(() => _query = v),
        style: TextStyle(fontSize: 13, color: p.strong),
        decoration: InputDecoration(
          isDense: true,
          hintText: 'Search',
          hintStyle: TextStyle(fontSize: 13, color: p.faint),
          prefixIcon: Padding(
            padding: const EdgeInsets.only(left: 9, right: 6),
            child: PaiIcon(PaiGlyphs.search, size: 14, color: p.faint),
          ),
          prefixIconConstraints: const BoxConstraints(minWidth: 0, minHeight: 0),
          filled: true,
          fillColor: d.field,
          contentPadding: const EdgeInsets.symmetric(vertical: 8),
          border: OutlineInputBorder(borderRadius: BorderRadius.circular(8), borderSide: BorderSide.none),
        ),
      ),
    );
  }

  Widget? _state(BuildContext context) {
    final p = context.pai;
    if (!widget.loaded) {
      return Center(child: CircularProgressIndicator(strokeWidth: 2, color: context.design.accentText));
    }
    if (widget.error != null && widget.tasks.isEmpty) {
      return Center(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Text(
              'Could not load your activity',
              style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: p.strong),
            ),
            const SizedBox(height: 6),
            Text('Check the connection and try again.', style: TextStyle(fontSize: 13.5, color: p.muted)),
            const SizedBox(height: 12),
            PaiPillButton(label: 'Try again', onPressed: widget.onRefresh, height: 32),
          ],
        ),
      );
    }
    if (widget.tasks.isEmpty) {
      return Center(
        child: Padding(
          padding: const EdgeInsets.all(24),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              PaiTile(PaiGlyphs.activity, color: PaiTileColors.grey, size: 40),
              const SizedBox(height: 12),
              Text(
                'Nothing yet',
                style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: p.strong),
              ),
              const SizedBox(height: 4),
              Text(
                'What PAI does for you shows up here, with anything that needs your approval first.',
                textAlign: TextAlign.center,
                style: TextStyle(fontSize: 13.5, color: p.muted),
              ),
            ],
          ),
        ),
      );
    }
    return null;
  }

  /// The tasks grouped by day ("Today", "Yesterday", "23 Nov").
  List<(String, List<Task>)> _days(List<Task> tasks) {
    final groups = <(String, List<Task>)>[];
    for (final t in tasks) {
      final day = activityDay(t.createdAt);
      if (groups.isEmpty || groups.last.$1 != day) groups.add((day, []));
      groups.last.$2.add(t);
    }
    return groups;
  }

  Widget _dayLabel(BuildContext context, String day, {double left = 4}) => Padding(
    padding: EdgeInsets.only(left: left, bottom: 8),
    child: Text(
      day,
      style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: context.pai.muted),
    ),
  );

  Widget _list(BuildContext context, {required bool selectable}) {
    final state = _state(context);
    if (state != null) return state;
    final p = context.pai;
    final tasks = _visible();
    if (selectable && (_selectedId == null || !widget.tasks.any((t) => t.id == _selectedId))) {
      final first = widget.tasks.where((t) => t.awaitingConfirmation).firstOrNull ?? tasks.firstOrNull;
      _selectedId = first?.id;
    }
    return RefreshIndicator(
      onRefresh: widget.onRefresh,
      child: ListView(
        physics: const AlwaysScrollableScrollPhysics(),
        padding: const EdgeInsets.fromLTRB(28, 22, 28, 28),
        children: [
          if (tasks.isEmpty)
            Padding(
              padding: const EdgeInsets.only(top: 24),
              child: Text(
                _query.isEmpty ? 'Nothing here.' : 'Nothing matches "$_query".',
                textAlign: TextAlign.center,
                style: TextStyle(fontSize: 13.5, color: p.muted),
              ),
            ),
          for (final (day, group) in _days(tasks)) ...[
            _dayLabel(context, day),
            PaiGroup(children: [for (final t in group) _row(context, t, selectable: selectable)]),
            const SizedBox(height: 20),
          ],
        ],
      ),
    );
  }

  Widget _row(BuildContext context, Task t, {required bool selectable}) {
    final (glyph, color) = taskTile(t);
    final (label, labelColor) = activityState(context, t);
    return PaiRow(
      key: Key('activity-task-${t.id}'),
      title: t.title,
      subtitle: activityDetail(t, widget.tasks, _device(t.deviceId)),
      leading: PaiTile(glyph, color: color),
      trailing: Text(
        label,
        style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: labelColor),
      ),
      selected: selectable && t.id == _selectedId,
      chevron: true,
      onTap: () => selectable ? setState(() => _selectedId = t.id) : widget.onOpen(t),
    );
  }

  // ------------------------------------------------------------------ the selected task (desktop)

  Widget _pane(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final t = widget.tasks.where((x) => x.id == _selectedId).firstOrNull;
    final Widget child;
    if (t == null) {
      child = Center(
        child: Text('Pick something to see its steps.', style: TextStyle(fontSize: 13.5, color: p.muted)),
      );
    } else {
      final (label, color) = activityState(context, t);
      final device = _device(t.deviceId);
      final goal = t.requestId == null ? null : widget.goalOf?.call(t.requestId!);
      child = Column(
        key: Key('activity-pane-${t.id}'),
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Expanded(
            child: ListView(
              padding: const EdgeInsets.fromLTRB(22, 26, 22, 16),
              children: [
                Align(alignment: Alignment.centerLeft, child: activityPill(context, label, color)),
                const SizedBox(height: 10),
                Text(
                  t.title,
                  style: TextStyle(fontSize: 20, fontWeight: FontWeight.w700, letterSpacing: -0.4, color: p.strong),
                ),
                const SizedBox(height: 6),
                Text([?device, activityAgo(t.createdAt)].join(' · '), style: TextStyle(fontSize: 13, color: p.muted)),
                if (goal != null && goal.isNotEmpty) ...[
                  const SizedBox(height: 16),
                  Container(
                    key: const Key('activity-goal'),
                    padding: const EdgeInsets.all(14),
                    decoration: BoxDecoration(
                      color: d.raised,
                      borderRadius: BorderRadius.circular(12),
                      border: Border.all(color: d.hairline),
                    ),
                    child: Text('“$goal”', style: TextStyle(fontSize: 14.5, height: 1.45, color: p.strong)),
                  ),
                ],
                if (t.awaitingConfirmation) ...[const SizedBox(height: 16), _approval(context, t)],
                if (t.status == TaskStatus.failed && t.errorInfo != null) ...[
                  const SizedBox(height: 16),
                  Text(t.errorInfo!.oneLine, style: TextStyle(fontSize: 13.5, height: 1.45, color: p.red)),
                ],
                const SizedBox(height: 20),
                Padding(
                  padding: const EdgeInsets.only(left: 4, bottom: 8),
                  child: Text(
                    'Steps',
                    style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: p.muted),
                  ),
                ),
                ActivitySteps(steps: requestSteps(t, widget.tasks)),
              ],
            ),
          ),
          Padding(
            padding: const EdgeInsets.fromLTRB(22, 8, 22, 22),
            child: Row(
              children: [
                Expanded(
                  child: activityButton(context, 'Details', key: const Key('activity-details'), () => widget.onOpen(t)),
                ),
                if (t.requestId != null && widget.onOpenTimeline != null) ...[
                  const SizedBox(width: 8),
                  Expanded(
                    child: activityButton(
                      context,
                      'Timeline',
                      key: const Key('activity-timeline'),
                      () => widget.onOpenTimeline!(t.requestId!),
                    ),
                  ),
                ],
                if (t.canCancel) ...[
                  const SizedBox(width: 8),
                  Expanded(
                    child: activityButton(
                      context,
                      'Cancel',
                      key: const Key('activity-cancel'),
                      () => widget.onCancel(t),
                      color: p.red,
                    ),
                  ),
                ],
              ],
            ),
          ),
        ],
      );
    }
    return DecoratedBox(
      decoration: BoxDecoration(
        color: d.grouped,
        border: Border(left: BorderSide(color: d.hairline)),
      ),
      child: child,
    );
  }

  /// The approval in the pane: what will happen, Approve once / Deny; a request that allows more (this session,
  /// always) offers "More choices…", the full approval.
  Widget _approval(BuildContext context, Task t) {
    final d = context.design;
    final p = context.pai;
    final warn = p.amber;
    final r = t.confirmation!;
    final subject = approvalSubject(r);
    final note = r.reason ?? approvalNote(r);
    return Container(
      key: const Key('activity-approval'),
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: Color.alphaBlend(warn.withValues(alpha: 0.11), d.raised),
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: warn.withValues(alpha: 0.35)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text(
            'This step needs your approval',
            style: TextStyle(fontSize: 14, fontWeight: FontWeight.w600, color: p.strong),
          ),
          if (r.reason == null) ...[
            const SizedBox(height: 6),
            Text(approvalQuestion(r), style: TextStyle(fontSize: 13.5, height: 1.45, color: p.muted)),
          ],
          if (subject != null) ...[
            const SizedBox(height: 6),
            Text(subject, style: PaiText.mono(size: 12.5, color: p.strong)),
          ],
          if (note != null) ...[
            const SizedBox(height: 6),
            Text(note, style: TextStyle(fontSize: 13, height: 1.45, color: p.muted)),
          ],
          if (r.untrustedInputs.isNotEmpty) ...[
            const SizedBox(height: 6),
            Text(
              '${untrustedWarning(r)} Check it before you approve.',
              style: TextStyle(fontSize: 13, height: 1.45, fontWeight: FontWeight.w500, color: warn),
            ),
          ],
          const SizedBox(height: 12),
          Row(
            children: [
              Expanded(
                child: Opacity(
                  opacity: _deciding ? 0.5 : 1,
                  child: PaiPillButton(
                    key: const Key('activity-approve-once'),
                    label: r.places.isEmpty ? 'Approve once' : 'Allow',
                    height: 32,
                    radius: 8,
                    onPressed: _deciding ? null : () => _decide(widget.onApproveOnce, t),
                  ),
                ),
              ),
              const SizedBox(width: 8),
              Expanded(
                child: activityButton(
                  context,
                  'Deny',
                  key: const Key('activity-deny'),
                  _deciding ? () {} : () => _decide(widget.onDeny, t),
                ),
              ),
            ],
          ),
          if (!r.allowsOnly || r.places.length > 1) ...[
            const SizedBox(height: 8),
            Align(
              alignment: Alignment.centerLeft,
              child: PaiLink(r.places.isEmpty ? 'More choices…' : 'Choose…', onTap: () => widget.onReview(t), size: 12.5),
            ),
          ],
        ],
      ),
    );
  }

  // ------------------------------------------------------------------ phone

  Widget _phone(BuildContext context) {
    final state = _state(context);
    final p = context.pai;
    final waiting = widget.tasks.where((t) => t.awaitingConfirmation).toList();
    final showCards = _filter == ActivityFilter.all || _filter == ActivityFilter.needsYou;
    final tasks = _visible(withoutNeedsYou: true).where((t) => !(showCards && t.awaitingConfirmation)).toList();
    return RefreshIndicator(
      onRefresh: widget.onRefresh,
      child: ListView(
        physics: const AlwaysScrollableScrollPhysics(),
        padding: const EdgeInsets.fromLTRB(20, 16, 20, 24),
        children: [
          const PaiLargeTitle('Activity'),
          const SizedBox(height: 14),
          if (widget.offline) ...[_offlineBanner(context), const SizedBox(height: 12)],
          _chips(context),
          const SizedBox(height: 16),
          if (state != null)
            SizedBox(height: 360, child: state)
          else ...[
            if (showCards)
              for (final t in waiting) ...[
                HomeNeedsYouCard(task: t, deviceName: _device(t.deviceId), onReview: () => widget.onReview(t)),
                const SizedBox(height: 12),
              ],
            if (tasks.isEmpty && !(showCards && waiting.isNotEmpty))
              Padding(
                padding: const EdgeInsets.only(top: 24),
                child: Text(
                  'Nothing here.',
                  textAlign: TextAlign.center,
                  style: TextStyle(color: p.muted),
                ),
              ),
            for (final (day, group) in _days(tasks)) ...[
              const SizedBox(height: 6),
              _dayLabel(context, day, left: 16),
              PaiGroup(background: context.design.raised, children: [for (final t in group) _phoneRow(context, t)]),
              const SizedBox(height: 14),
            ],
          ],
        ],
      ),
    );
  }

  Widget _chips(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    return SingleChildScrollView(
      scrollDirection: Axis.horizontal,
      child: Row(
        children: [
          for (final f in ActivityFilter.values) ...[
            Semantics(
              selected: _filter == f,
              button: true,
              label: '${f.label}, ${_count(f)}',
              excludeSemantics: true,
              child: GestureDetector(
                key: Key('activity-filter-${f.name}'),
                onTap: () => setState(() => _filter = f),
                child: Container(
                  height: 36,
                  padding: const EdgeInsets.symmetric(horizontal: 14),
                  decoration: BoxDecoration(
                    color: _filter == f ? p.strong : d.raised,
                    borderRadius: BorderRadius.circular(18),
                    border: Border.all(color: _filter == f ? p.strong : d.hairline),
                  ),
                  alignment: Alignment.center,
                  child: Row(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      Text(
                        f == ActivityFilter.running ? '${f.label} ${_count(f)}' : f.label,
                        style: TextStyle(
                          fontSize: 15,
                          fontWeight: FontWeight.w500,
                          color: _filter == f ? d.base : p.strong,
                        ),
                      ),
                      if (f == ActivityFilter.needsYou && _count(f) > 0) ...[
                        const SizedBox(width: 6),
                        Container(
                          width: 18,
                          height: 18,
                          alignment: Alignment.center,
                          decoration: BoxDecoration(color: p.red, shape: BoxShape.circle),
                          child: Text(
                            '${_count(f)}',
                            style: const TextStyle(fontSize: 11, fontWeight: FontWeight.w700, color: Colors.white),
                          ),
                        ),
                      ],
                    ],
                  ),
                ),
              ),
            ),
            const SizedBox(width: 8),
          ],
        ],
      ),
    );
  }

  Widget _phoneRow(BuildContext context, Task t) {
    final (glyph, color) = taskTile(t);
    final (label, labelColor) = activityState(context, t);
    final steps = requestSteps(t, widget.tasks);
    final running = t.status == TaskStatus.running && steps.length > 1;
    final progress = running ? steps.where((x) => x.status.isTerminal).length / steps.length : null;
    return PaiRow(
      key: Key('activity-task-${t.id}'),
      title: t.title,
      subtitle: activityDetail(t, widget.tasks, _device(t.deviceId)),
      below: progress == null ? null : PaiMiniProgress(value: progress, width: double.infinity),
      leading: PaiTile(glyph, color: color),
      trailing: Text(
        label,
        style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: labelColor),
      ),
      chevron: false,
      onTap: () => widget.onOpen(t),
    );
  }
}

/// The steps of one request as a vertical line of marks: done, failed, running, waiting for approval, not started.
class ActivitySteps extends StatelessWidget {
  const ActivitySteps({super.key, required this.steps});
  final List<Task> steps;

  static String _duration(Duration d) {
    if (d.inMilliseconds < 1000) return '${d.inMilliseconds} ms';
    if (d.inSeconds < 60) return '${(d.inMilliseconds / 1000).toStringAsFixed(1)} s';
    return '${d.inMinutes} min ${d.inSeconds % 60} s';
  }

  /// The line under a step's title.
  static String detail(Task t) {
    if (t.awaitingConfirmation) return 'Waiting for your approval';
    switch (t.status) {
      case TaskStatus.completed:
        final s = t.startedAt;
        final e = t.completedAt;
        return s != null && e != null ? 'Done in ${_duration(e.difference(s))}' : 'Done';
      case TaskStatus.failed:
        return t.errorInfo?.message ?? 'Failed';
      case TaskStatus.cancelled:
        return 'Cancelled';
      case TaskStatus.running:
        return 'Running';
      case TaskStatus.retrying:
        return 'Retrying soon';
      case TaskStatus.paused:
        return 'Paused';
      case TaskStatus.queued || TaskStatus.created || TaskStatus.initialized:
        return 'Waiting';
    }
  }

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    Widget mark(Task t) {
      Widget disc(Color c, PaiGlyph g) => Container(
        width: 22,
        height: 22,
        decoration: BoxDecoration(color: c, shape: BoxShape.circle),
        alignment: Alignment.center,
        child: PaiIcon(g, size: 12, color: Colors.white, strokeWidth: 3),
      );
      Widget ring(Color c) => Container(
        width: 22,
        height: 22,
        decoration: BoxDecoration(
          shape: BoxShape.circle,
          border: Border.all(color: c, width: 1.5),
        ),
      );
      if (t.awaitingConfirmation) return ring(d.accent);
      return switch (t.status) {
        TaskStatus.completed => disc(const Color(0xFF15803D), PaiGlyphs.check),
        TaskStatus.failed => disc(p.red, PaiGlyphs.close),
        TaskStatus.running || TaskStatus.retrying => SizedBox.square(
          dimension: 22,
          child: Padding(
            padding: const EdgeInsets.all(2),
            child: CircularProgressIndicator(strokeWidth: 2, color: d.accentText),
          ),
        ),
        _ => ring(d.hairlineStrong),
      };
    }

    return Column(
      key: const Key('activity-steps'),
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        for (var i = 0; i < steps.length; i++)
          IntrinsicHeight(
            child: Row(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                SizedBox(
                  width: 22,
                  child: Column(
                    children: [
                      mark(steps[i]),
                      if (i < steps.length - 1) Expanded(child: Container(width: 1.5, color: d.hairlineStrong)),
                    ],
                  ),
                ),
                const SizedBox(width: 10),
                Expanded(
                  child: Padding(
                    padding: EdgeInsets.only(top: 1, bottom: i < steps.length - 1 ? 14 : 0),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          steps[i].title,
                          style: TextStyle(fontSize: 14, fontWeight: FontWeight.w500, color: p.strong),
                        ),
                        const SizedBox(height: 2),
                        Text(detail(steps[i]), style: TextStyle(fontSize: 12.5, color: p.muted)),
                      ],
                    ),
                  ),
                ),
              ],
            ),
          ),
      ],
    );
  }
}
