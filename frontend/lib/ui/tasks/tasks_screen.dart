import '../widgets/back_to_top.dart';
import 'dart:async';

import 'package:flutter/material.dart';
import 'package:pai_mobile/ui/tasks/task_detail_screen.dart';

import '../../../core/pai_links.dart';
import '../../../tasks/answered_elsewhere.dart';
import '../../../tasks/task.dart';
import '../plugins/permissions/confirmation_dialog.dart';
import '../../../tasks/task_event_stream.dart';
import '../../../tasks/task_events.dart';
import '../../../tasks/task_service.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';
import '../../plugins/permissions/permission_models.dart';
import 'activity_quiet.dart';
import 'live_feed_notice.dart';
import 'requests_screen.dart';
import 'retry_countdown.dart';

/// The user's tasks, kept current by a server push — there is NO polling.
///
/// One `GET /tasks` on open; after that every change arrives on [live] as a full task snapshot
/// and is upserted into the list (a task created while the screen is open — e.g. a scheduled
/// plugin run — just appears). If the server says it could not replay what we missed
/// ([TaskStreamResync]) the list reloads once.
class TasksScreen extends StatefulWidget {
  final TaskService service;

  /// The live feed (see [TaskEventStream]). Null = no push (the screen still works with
  /// pull-to-refresh and refreshes itself after the actions it performs).
  final TaskLiveFeed? live;

  /// A device's display name by id, passed on to the task page.
  final String? Function(String? id)? deviceName;

  /// "Open this task" / "review this approval" from search or a notification (quiet look); null = none.
  final PaiLinks? links;

  const TasksScreen({super.key, required this.service, this.live, this.deviceName, this.links});

  @override
  State<TasksScreen> createState() => _TasksScreenState();
}

class _TasksScreenState extends State<TasksScreen> {
  List<Task> tasks = [];

  StreamSubscription<TaskStreamEvent>? _eventSub;
  StreamSubscription<TaskStreamConnection>? _connSub;
  TaskStreamConnection _conn = TaskStreamConnection.connected;

  bool _loading = false;
  bool _refreshPending = false;
  bool _loadedOnce = false;

  /// Events that arrive while a GET is in flight. The GET snapshot may predate them, so they
  /// are re-applied on top of it when it lands.
  final List<Task> _duringLoad = [];

  String? _error;

  /// What the user asked, by request id (the quiet look quotes it beside a task). Read with the list; a failure
  /// leaves the quotes out.
  Map<String, String> _goals = {};

  @override
  void initState() {
    super.initState();

    final live = widget.live;
    if (live != null) {
      _conn = live.state;
      _eventSub = live.events.listen(
        _onLiveEvent,
        onError: (Object e) {
          debugPrint('[TasksScreen] live feed error: $e');
        },
      );
      _connSub = live.connection.listen((c) {
        if (mounted && c != _conn) setState(() => _conn = c);
      });
    }

    // The one initial synchronization.
    load();
    widget.links?.addListener(_onLink);
  }

  @override
  void dispose() {
    widget.links?.removeListener(_onLink);
    _eventSub?.cancel();
    _connSub?.cancel();
    super.dispose();
  }

  /// Opens the task (or its approval) a search result or a notification asked for, once the list has it. A task the
  /// list does not hold (older than the list) is read on its own; one that cannot be read is left alone.
  void _onLink() {
    final links = widget.links;
    if (links == null || !mounted || !_loadedOnce || context.design.brackets) return;
    final link = links.take(const {PaiLinkKind.task, PaiLinkKind.approval});
    if (link == null) return;
    final task = tasks.where((t) => t.id == link.id).firstOrNull;
    if (task != null) {
      unawaited(link.kind == PaiLinkKind.approval ? _resumeTask(task) : _openTask(task));
      return;
    }
    unawaited(() async {
      try {
        final fetched = await widget.service.getTask(link.id);
        if (!mounted) return;
        await (link.kind == PaiLinkKind.approval ? _resumeTask(fetched) : _openTask(fetched));
      } on Object catch (e) {
        debugPrint('[TasksScreen] linked task ${link.id} not opened: $e');
      }
    }());
  }

  void _onLiveEvent(TaskStreamEvent event) {
    switch (event) {
      case TaskUpdated(:final task, :final seq, event: final name):
        debugPrint('[TasksScreen] $name #$seq ${task.id} → ${task.status.name}');
        if (_loading) _duringLoad.add(task);
        if (mounted) setState(() => tasks = upsertTask(tasks, task));
        final rid = task.requestId;
        if (rid != null && rid.isNotEmpty && !_goals.containsKey(rid)) unawaited(_loadGoals());
      case TaskStreamResync(:final reason):
        debugPrint('[TasksScreen] resync ($reason) → reloading once');
        load();
      case TaskStreamReady():
        break;
    }
  }

  /// True when nothing will tell us about the result of an action (no feed, or it is down), so
  /// the screen refreshes itself once instead of leaving stale state.
  bool get _needsManualRefresh => widget.live == null || widget.live!.state != TaskStreamConnection.connected;

  /// Fetches the full list. Concurrent calls coalesce into one extra refresh.
  Future<void> load() async {
    if (_loading) {
      _refreshPending = true;
      return;
    }

    _loading = true;

    if (mounted) {
      setState(() {
        _error = null;
      });
    }

    try {
      do {
        _refreshPending = false;
        _duringLoad.clear();

        final result = await widget.service.getTasks();

        if (!mounted) return;

        var merged = sortTasks(result);
        for (final t in _duringLoad) {
          merged = upsertTask(merged, t);
        }
        _duringLoad.clear();

        setState(() {
          tasks = merged;
          _loadedOnce = true;
          _error = null;
        });
        unawaited(_loadGoals());
      } while (_refreshPending && mounted);
      if (mounted) _onLink();
    } catch (e, st) {
      debugPrint('[TasksScreen] Load failed: ${e.runtimeType}: $e');
      debugPrintStack(stackTrace: st, label: '[TasksScreen] load', maxFrames: 10);

      if (!mounted) return;

      setState(() {
        _error = e.toString();
        _loadedOnce = true;
      });
    } finally {
      _loading = false;
    }
  }

  bool _goalsLoading = false;

  /// Reads the recent requests' goals (quiet look only; the HUD look does not show them).
  Future<void> _loadGoals() async {
    if (_goalsLoading || !mounted || context.design.brackets) return;
    _goalsLoading = true;
    try {
      final requests = await widget.service.getRecentRequests();
      if (mounted) setState(() => _goals = {for (final r in requests) r.requestId: r.goal});
    } on Object catch (e) {
      debugPrint('[TasksScreen] goals not loaded: $e');
    } finally {
      _goalsLoading = false;
    }
  }

  /// Approve once / Deny from the quiet pane. Errors are shown; the confirming event updates the list.
  Future<void> _decide(String label, Future<void> Function() op) async {
    try {
      await op();
      if (_needsManualRefresh) await load();
    } on ConfirmationException catch (e) {
      _showError(e.message);
    } on Object catch (e) {
      debugPrint('[TasksScreen] $label failed: $e');
      _showError('$label failed: $e');
    }
  }

  Future<void> _openTimeline(String requestId) => Navigator.of(context).push<void>(
    MaterialPageRoute<void>(
      builder: (_) => RequestsScreen(
        service: widget.service,
        deviceName: widget.deviceName,
        initialRequestId: requestId,
        live: widget.live,
        onOpenTask: (t) => _openTask(t, backLabel: 'Request'),
      ),
    ),
  );

  Future<void> _control(String label, Future<void> Function(String) op, Task task) async {
    try {
      await op(task.id);
      // Never optimistic: the confirming event updates the card. Only when no event can arrive
      // (no feed / feed down) do we fetch once.
      if (_needsManualRefresh) await load();
    } on TaskControlException catch (e) {
      debugPrint('[TasksScreen] $label refused (${e.code}): ${e.message}');
      _showError(e.message);
    } catch (e, st) {
      debugPrint('[TasksScreen] $label failed: ${e.runtimeType}: $e');
      debugPrintStack(stackTrace: st, label: '[TasksScreen] $label', maxFrames: 8);
      _showError('$label failed: $e');
    }
  }

  Future<void> _pauseTask(Task task) => _control('Pause', widget.service.pause, task);

  /// A task waiting for approval opens the approval dialog (scopes, "also the agent's tools"); a bare
  /// resume would approve this one run only and the agent would ask again for the next step.
  Future<void> _resumeTask(Task task) async {
    final request = task.confirmation;
    if (task.awaitingConfirmation && request != null) {
      final answered = AnsweredElsewhere(live: widget.live, service: widget.service, taskId: task.id);
      await showConfirmationDialog(
        context,
        request: request,
        onConfirm: (d) => widget.service.confirm(task.id, d),
        onDeny: () => widget.service.deny(task.id),
        answeredElsewhere: answered.future,
      );
      answered.cancel();
      if (_needsManualRefresh && mounted) await load();
      return;
    }
    await _control('Resume', widget.service.resume, task);
  }

  Future<void> _cancelTask(Task task) => _control('Cancel', widget.service.cancel, task);

  void _showError(String message) {
    if (!mounted) return;

    ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(message)));
  }

  Future<void> _openTask(Task task, {String backLabel = 'Activity'}) async {
    await Navigator.of(context).push(
      MaterialPageRoute(
        builder: (_) => TaskDetailScreen(
          initialTask: task,
          service: widget.service,
          live: widget.live,
          deviceName: widget.deviceName,
          goal: task.requestId == null ? null : _goals[task.requestId],
          backLabel: backLabel,
          onOpenTimeline: _openTimeline,
        ),
      ),
    );
    // No refresh on return: the list received the same events while the detail was open.
    // Without a feed there is nothing pushing, so fetch once.
    if (mounted && widget.live == null) await load();
  }

  @override
  Widget build(BuildContext context) {
    if (!context.design.brackets) {
      return QuietActivity(
        tasks: tasks,
        loaded: _loadedOnce,
        error: _error,
        offline: _conn == TaskStreamConnection.offline,
        onRefresh: load,
        onOpen: _openTask,
        onReview: _resumeTask,
        onApproveOnce: (t) => _decide('Approve', () => widget.service.confirm(t.id, t.confirmation?.approveOnce ?? const ConfirmationDecision.once())),
        onDeny: (t) => _decide('Deny', () => widget.service.deny(t.id)),
        onCancel: _cancelTask,
        onOpenTimeline: _openTimeline,
        deviceName: widget.deviceName,
        goalOf: (id) => _goals[id],
      );
    }
    // The shell already provides the top bar / navigation; this screen adds its own header
    // row with the refresh control so it also works standalone (tests, deep links).
    return HudScaffold(
      appBar: HudAppBar(
        title: 'Activity',
        automaticallyImplyLeading: false,
        actions: [
          HudIconButton(
            key: const Key('open-requests'),
            tooltip: 'Requests',
            icon: Icons.history,
            onPressed: () => Navigator.of(context).push(
              MaterialPageRoute<void>(
                builder: (_) => RequestsScreen(service: widget.service, deviceName: widget.deviceName),
              ),
            ),
          ),
          if (_loading)
            const Padding(
              padding: EdgeInsets.only(right: 8),
              child: Center(child: SizedBox(width: 18, height: 18, child: CircularProgressIndicator(strokeWidth: 2))),
            ),
          HudIconButton(tooltip: 'Refresh', icon: Icons.refresh, onPressed: _loading ? null : load),
          const SizedBox(width: 8),
        ],
      ),
      body: Column(
        children: [
          if (_conn == TaskStreamConnection.offline) const LiveFeedNotice(),
          Expanded(
            child: RefreshIndicator(onRefresh: load, child: _buildBody()),
          ),
        ],
      ),
    );
  }

  Widget _buildBody() {
    // Initial loading.
    if (!_loadedOnce && _loading) {
      return const HudSkeletonList();
    }

    // Loading failed and there is no cached data.
    if (_error != null && tasks.isEmpty) {
      return LayoutBuilder(
        builder: (context, box) => ListView(
          physics: const AlwaysScrollableScrollPhysics(),
          children: [
            SizedBox(
              height: box.maxHeight,
              child: HudErrorState(
                title: 'Failed to load tasks',
                message: 'The task list could not be retrieved from the server.',
                details: _error!,
                onRetry: load,
              ),
            ),
          ],
        ),
      );
    }

    // No tasks.
    if (tasks.isEmpty) {
      return LayoutBuilder(
        builder: (context, box) => ListView(
          physics: const AlwaysScrollableScrollPhysics(),
          children: [
            SizedBox(
              height: box.maxHeight,
              child: const HudEmptyState(
                icon: Icons.task_alt,
                title: 'No tasks yet',
                message:
                    'Ask PAI to do something with a capability '
                    '(e.g. "take a photo") and the task will appear here.',
              ),
            ),
          ],
        ),
      );
    }

    // Tasks available.
    return BackToTop(
      child: Align(
        alignment: Alignment.topCenter,
        child: ConstrainedBox(
          constraints: const BoxConstraints(maxWidth: 860),
          child: ListView.separated(
            physics: const AlwaysScrollableScrollPhysics(),
            padding: const EdgeInsets.all(PaiSpacing.lg),
            itemCount: tasks.length,
            separatorBuilder: (_, _) => const SizedBox(height: PaiSpacing.md),
            itemBuilder: (_, index) {
              final task = tasks[index];
              return TaskCard(
                task: task,
                onTap: () => _openTask(task),
                onPause: () => _pauseTask(task),
                onResume: () => _resumeTask(task),
                onCancel: () => _cancelTask(task),
              );
            },
          ),
        ),
      ),
    );
  }
}

/// One task as a HUD panel: status chip, title, capability/device, timing, failure reason,
/// and the pause / resume / cancel actions that apply to its state.
class TaskCard extends StatelessWidget {
  const TaskCard({
    super.key,
    required this.task,
    required this.onTap,
    required this.onPause,
    required this.onResume,
    required this.onCancel,
  });

  final Task task;
  final VoidCallback onTap;
  final VoidCallback onPause;
  final VoidCallback onResume;
  final VoidCallback onCancel;

  static String ago(DateTime t) {
    final d = PaiClock.now().difference(t);
    if (d.inSeconds < 60) return 'just now';
    if (d.inMinutes < 60) return '${d.inMinutes} min ago';
    if (d.inHours < 24) return '${d.inHours} h ago';
    return '${d.inDays} d ago';
  }

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    final text = Theme.of(context).textTheme;
    final status = HudStatusX.fromTaskStatus(task.status.name);
    final failed = task.status == TaskStatus.failed;
    // The server decides what this task's plugin can do (pause is offered only if supported).
    final hasActions = task.canPause || task.canResume || task.canCancel;
    final reduceMotion = MediaQuery.maybeOf(context)?.disableAnimations ?? false;
    final meta = [
      if (task.capability != null) task.capability!,
      if (task.deviceId != null) task.deviceId!,
    ].join('  ·  ');

    return HudPanel(
      onTap: onTap,
      accent: failed ? scheme.error : (status == HudStatus.running ? scheme.primary : null),
      selected: status == HudStatus.running,
      semanticLabel: 'Task ${task.title}, ${status.label}',
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              // Status changes arrive as live events: crossfade the chip instead of snapping.
              AnimatedSwitcher(
                duration: reduceMotion ? Duration.zero : const Duration(milliseconds: 220),
                child: StatusChip(
                  key: ValueKey(task.status),
                  status: status,
                  label: task.isRetrying ? task.retryLabel : task.status.name,
                  compact: true,
                ),
              ),
              const Spacer(),
              Text(ago(task.createdAt), style: context.pai.mono(size: 11, faint: true)),
            ],
          ),
          const SizedBox(height: PaiSpacing.sm),
          Text(task.title, maxLines: 2, overflow: TextOverflow.ellipsis, style: text.titleMedium),
          if (meta.isNotEmpty) ...[
            const SizedBox(height: 2),
            Text(meta, maxLines: 1, overflow: TextOverflow.ellipsis, style: context.pai.mono(size: 12)),
          ],
          if (failed) ...[
            const SizedBox(height: PaiSpacing.sm),
            Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Icon(Icons.error_outline, size: 16, color: scheme.error),
                const SizedBox(width: 6),
                Expanded(
                  child: Text(
                    taskFailureText(task),
                    key: const Key('task-failure-text'),
                    maxLines: 3,
                    overflow: TextOverflow.ellipsis,
                    style: text.bodySmall?.copyWith(color: scheme.error),
                  ),
                ),
              ],
            ),
          ],
          if (task.isRetrying && task.retry != null) ...[
            const SizedBox(height: PaiSpacing.sm),
            RetryCountdown(retry: task.retry!),
          ],
          if (task.cancelAbandoned) ...[const SizedBox(height: PaiSpacing.sm), const AbandonedCancelNote()],
          if (task.status == TaskStatus.running) ...[
            const SizedBox(height: PaiSpacing.md),
            const LinearProgressIndicator(minHeight: 2),
          ],
          if (hasActions) ...[
            const SizedBox(height: PaiSpacing.sm),
            Row(
              mainAxisAlignment: MainAxisAlignment.end,
              children: [
                if (task.canPause) HudIconButton(tooltip: 'Pause', icon: Icons.pause, onPressed: onPause),
                if (task.canResume)
                  HudIconButton(
                    tooltip: task.awaitingConfirmation ? 'Review and approve' : 'Resume',
                    icon: task.awaitingConfirmation ? Icons.verified_user_outlined : Icons.play_arrow,
                    active: true,
                    onPressed: onResume,
                  ),
                if (task.canCancel) ...[
                  const SizedBox(width: PaiSpacing.sm),
                  HudIconButton(tooltip: 'Cancel', icon: Icons.stop, color: scheme.error, onPressed: onCancel),
                ],
              ],
            ),
          ],
        ],
      ),
    );
  }
}

/// Shown on a cancelled task whose device could not confirm it stopped.
class AbandonedCancelNote extends StatelessWidget {
  const AbandonedCancelNote({super.key});

  static const message = 'Stopped waiting — the device may have finished it';

  @override
  Widget build(BuildContext context) {
    final text = Theme.of(context).textTheme;
    final amber = context.pai.amber;
    return Row(
      key: const Key('abandoned-cancel-note'),
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Icon(Icons.info_outline, size: 16, color: amber),
        const SizedBox(width: 6),
        Expanded(
          child: Text(message, style: text.bodySmall?.copyWith(color: amber)),
        ),
      ],
    );
  }
}
