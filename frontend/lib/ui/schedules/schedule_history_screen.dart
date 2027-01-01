import 'package:flutter/material.dart';

import '../../models/schedule.dart';
import '../../schedules/schedule_runs.dart';
import '../../schedules/schedule_service.dart';
import '../../tasks/task.dart';
import '../../tasks/task_service.dart';
import '../tasks/task_detail_screen.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';
import '../widgets/pai/pai.dart';
import 'consent_widgets.dart';
import 'scheduled_script_view.dart';

part 'schedule_history_quiet.dart';

class ScheduleHistoryScreen extends StatefulWidget {
  final Schedule schedule;
  final ScheduleService scheduleService;
  final TaskService taskService;

  const ScheduleHistoryScreen({
    super.key,
    required this.schedule,
    required this.scheduleService,
    required this.taskService,
    this.deviceLabel,
    this.deviceName,
    this.onEdit,
    this.onRunNow,
    this.onToggle,
    this.onApprove,
    this.onRevoke,
  });

  /// The target device's name ("Pixel 8"); the quiet look shows it.
  final String? deviceLabel;

  /// The name of any of the user's devices: a script can work on several.
  final DeviceName? deviceName;

  /// The Automations screen's own actions (editor dialog, on/off, approve, revoke), so this page changes a schedule
  /// exactly as the list does. Null hides the control (quiet look only; the HUD page has none).
  final Future<void> Function(Schedule)? onEdit;

  /// "Run now" (one run outside the timetable); the Automations screen says what happened.
  final Future<void> Function(Schedule)? onRunNow;
  final Future<void> Function(Schedule)? onToggle;
  final Future<void> Function(Schedule)? onApprove;
  final Future<void> Function(Schedule)? onRevoke;

  @override
  State<ScheduleHistoryScreen> createState() => _ScheduleHistoryScreenState();
}

class _ScheduleHistoryScreenState extends State<ScheduleHistoryScreen> {
  List<ScheduleRun> _runs = const [];
  bool _loading = true;
  String? _error;

  String? _openRun; // the run opened in place: always in the quiet look, one with several steps in the HUD look

  // Quiet look: the schedule as last read (actions on this page change it).
  late Schedule _quietSchedule = widget.schedule;
  bool _runningNow = false; // a phone "Run now" in flight

  void _set(VoidCallback change) => setState(change);

  /// What a script does and last printed; null for anything else.
  Widget? _script(Schedule s) => switch (s.script) {
    null => null,
    final script => ScheduledScriptView(
      script: script,
      deviceName: widget.deviceName ?? (id) => id,
      said: s.lastRunSaid,
    ),
  };

  /// The steps of a run that has several, to open one.
  Widget _runSteps(BuildContext context, ScheduleRun run, void Function(Task) open) => Column(
    key: Key('run-steps-${run.task.id}'),
    crossAxisAlignment: CrossAxisAlignment.stretch,
    children: [
      for (final t in run.steps)
        InkWell(
          key: Key('run-step-${t.id}'),
          onTap: () => open(t),
          child: Padding(
            padding: const EdgeInsets.symmetric(vertical: 8),
            child: Row(
              children: [
                Icon(
                  switch (t.status) {
                    TaskStatus.completed => Icons.check,
                    TaskStatus.failed => Icons.close,
                    _ => Icons.remove,
                  },
                  size: 16,
                  semanticLabel: t.status.name,
                  color: switch (t.status) {
                    TaskStatus.completed => context.pai.green,
                    TaskStatus.failed => context.pai.red,
                    _ => context.pai.muted,
                  },
                ),
                const SizedBox(width: 8),
                Expanded(
                  child: Text(t.title, style: TextStyle(fontSize: 13.5, color: context.pai.strong)),
                ),
              ],
            ),
          ),
        ),
    ],
  );

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    setState(() {
      _loading = true;
      _error = null;
    });
    try {
      final list = await widget.scheduleService.getRuns(widget.schedule.id);
      if (!mounted) return;
      setState(() {
        _runs = list;
        _loading = false;
      });
    } catch (e, st) {
      debugPrint('[ScheduleHistory] load failed: ${e.runtimeType}: $e');
      debugPrintStack(stackTrace: st, label: '[ScheduleHistory] load', maxFrames: 8);
      if (!mounted) return;
      setState(() {
        _error = e.toString();
        _loading = false;
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    if (!context.design.brackets) return _quietBuild(context);
    return HudScaffold(
      appBar: HudAppBar(titleWidget: Text('History · ${widget.schedule.title}')),
      body: RefreshIndicator(onRefresh: _load, child: _buildBody()),
    );
  }

  /// Same vocabulary as the list card: what it runs, approval state, last outcome.
  Widget _summary(BuildContext context) {
    final sch = widget.schedule;
    final text = Theme.of(context).textTheme;
    final p = context.pai;
    final consent = sch.consentStatus(PaiClock.now());
    return HudPanel(
      brackets: false,
      padding: const EdgeInsets.all(PaiSpacing.md),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Wrap(
            spacing: PaiSpacing.sm,
            runSpacing: 4,
            crossAxisAlignment: WrapCrossAlignment.center,
            children: [
              Icon(sch.isReminder ? Icons.alarm : Icons.bolt, size: 18, color: p.cyan),
              Text(sch.actionLabel, style: sch.isReminder ? text.titleSmall : PaiText.mono(size: 13, color: p.strong)),
              if (!sch.isReminder) RiskChip(sch.risk),
              if (consent != ConsentStatus.notRequired) ConsentChip(status: consent, expiresAt: sch.consent.expiresAt),
            ],
          ),
          const SizedBox(height: 4),
          Text(sch.repeatLabel, style: text.bodySmall?.copyWith(color: p.muted)),
          if (_script(sch) case final script?) ...[const SizedBox(height: PaiSpacing.md), script],
        ],
      ),
    );
  }

  Widget _buildBody() {
    if (_loading) return const HudSkeletonList(count: 4);
    if (_error != null) {
      return LayoutBuilder(
        builder: (context, box) => ListView(
          children: [
            SizedBox(
              height: box.maxHeight,
              child: HudErrorState(title: 'Failed to load history', details: _error, onRetry: _load),
            ),
          ],
        ),
      );
    }
    if (_runs.isEmpty) {
      return ListView(
        padding: const EdgeInsets.all(PaiSpacing.lg),
        children: [
          _summary(context),
          const SizedBox(height: PaiSpacing.xl),
          const SizedBox(
            height: 260,
            child: HudEmptyState(
              icon: Icons.history,
              title: 'No firings yet',
              message: 'Each time this fires, its task will appear here.',
            ),
          ),
        ],
      );
    }

    return ListView.separated(
      padding: const EdgeInsets.all(PaiSpacing.lg),
      itemCount: _runs.length + 1,
      separatorBuilder: (_, _) => const SizedBox(height: PaiSpacing.sm),
      itemBuilder: (_, i) {
        if (i == 0) return _summary(context);
        final run = _runs[i - 1];
        final t = run.task;
        void open(Task step) => Navigator.of(context).push(
          MaterialPageRoute<void>(
            builder: (_) => TaskDetailScreen(initialTask: step, service: widget.taskService),
          ),
        );
        final several = run.steps.length > 1;
        final shown = several && _openRun == t.id;
        return HudPanel(
          brackets: false,
          padding: const EdgeInsets.symmetric(horizontal: PaiSpacing.md, vertical: PaiSpacing.sm),
          semanticLabel: 'Run ${_fmt(t.createdAt)}, ${t.status.name}',
          onTap: several ? () => _set(() => _openRun = shown ? null : t.id) : () => open(t),
          child: Column(
            children: [
              Row(
                children: [
                  Expanded(
                    child: Text(_fmt(t.createdAt), style: PaiText.mono(size: 13, color: context.pai.strong)),
                  ),
                  StatusChip(status: HudStatusX.fromTaskStatus(t.status.name), compact: true),
                  const SizedBox(width: PaiSpacing.sm),
                  Icon(shown ? Icons.expand_more : Icons.chevron_right, color: context.pai.muted),
                ],
              ),
              if (shown) _runSteps(context, run, open),
            ],
          ),
        );
      },
    );
  }

  String _fmt(DateTime d) {
    final l = d.toLocal();
    return '${l.year}-${l.month.toString().padLeft(2, '0')}-'
        '${l.day.toString().padLeft(2, '0')} '
        '${l.hour.toString().padLeft(2, '0')}:'
        '${l.minute.toString().padLeft(2, '0')}';
  }
}
