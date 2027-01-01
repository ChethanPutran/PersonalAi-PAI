part of 'schedule_history_screen.dart';

// The quiet look's automation history (boards AutomationHistory and PhoneAutomationHistory, PAI-FE-011): every run
// of one automation with its time, how long it took and how it ended (a failed run opens in place with the reason and
// "Open task"); on desktop its standing approval beside the runs (what it runs, where, the risk, the parameters,
// Revoke) with Edit and Disable. The actions are the Automations screen's own, passed in.

const _hMonths = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const _hWeekdays = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];

String _two(int n) => n.toString().padLeft(2, '0');

/// "Today, 08:00", "Yesterday, 08:00", "Mon 14 Dec, 08:00".
String _runWhen(DateTime d) {
  final l = d.toLocal();
  final now = PaiClock.now();
  final diff = DateTime(l.year, l.month, l.day).difference(DateTime(now.year, now.month, now.day)).inDays;
  final time = '${_two(l.hour)}:${_two(l.minute)}';
  if (diff == 0) return 'Today, $time';
  if (diff == -1) return 'Yesterday, $time';
  if (diff == 1) return 'Tomorrow, $time';
  return '${_hWeekdays[l.weekday - 1]} ${l.day} ${_hMonths[l.month - 1]}, $time';
}

String? _took(Task t) {
  final a = t.startedAt;
  final b = t.completedAt;
  if (a == null || b == null) return null;
  final ms = b.difference(a).inMilliseconds;
  return ms < 1000 ? '$ms ms' : '${(ms / 1000).toStringAsFixed(1)} s';
}

extension _QuietHistory on _ScheduleHistoryScreenState {
  /// Phone "Run now": the screen's own run (it says what happened), then the history is read again.
  Future<void> _runNowHere() async {
    _set(() => _runningNow = true);
    await widget.onRunNow!(_quietSchedule);
    if (!mounted) return;
    _set(() => _runningNow = false);
    await _load();
  }

  /// Runs one of the Automations screen's actions, then reads this schedule again.
  Future<void> _act(Future<void> Function(Schedule)? action) async {
    if (action == null) return;
    await action(_quietSchedule);
    try {
      final all = await widget.scheduleService.list();
      final fresh = all.where((x) => x.id == _quietSchedule.id).firstOrNull;
      if (!mounted) return;
      if (fresh == null) {
        // Deleted elsewhere (or by the editor): nothing left to show here.
        Navigator.of(context).maybePop();
        return;
      }
      _set(() => _quietSchedule = fresh);
    } catch (e) {
      debugPrint('[ScheduleHistory] reload after an action failed: ${e.runtimeType}: $e');
    }
  }

  (String, Color) _statusOf(BuildContext context, Task t, {required bool phone}) {
    final p = context.pai;
    return switch (t.status) {
      TaskStatus.completed => (phone ? 'Completed' : 'Done', p.green),
      TaskStatus.failed => ('Failed', p.red),
      TaskStatus.cancelled => ('Skipped', p.muted),
      TaskStatus.paused => ('Paused', p.amber),
      TaskStatus.running || TaskStatus.queued || TaskStatus.retrying => ('Running', context.design.accentText),
      _ => (t.status.name[0].toUpperCase() + t.status.name.substring(1), p.muted),
    };
  }

  void _openTask(Task t) => Navigator.of(context).push(
    MaterialPageRoute<void>(
      builder: (_) => TaskDetailScreen(
        initialTask: t,
        service: widget.taskService,
        deviceName: (_) => widget.deviceLabel,
        backLabel: 'History',
      ),
    ),
  );

  Widget _quietBuild(BuildContext context) {
    final d = context.design;
    final phone = paiIsPhone(context);
    return Scaffold(
      backgroundColor: phone ? d.grouped : d.base,
      body: SafeArea(bottom: false, child: phone ? _quietPhone(context) : _quietDesktop(context)),
    );
  }

  Widget _back(BuildContext context, {required bool phone}) {
    final d = context.design;
    return Semantics(
      button: true,
      label: 'Back to Automations',
      excludeSemantics: true,
      child: InkWell(
        key: const Key('history-back'),
        borderRadius: BorderRadius.circular(8),
        onTap: () => Navigator.of(context).maybePop(),
        child: SizedBox(
          height: phone ? 44 : 30,
          child: Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              PaiIcon(PaiGlyphs.chevronLeft, size: phone ? 22 : 15, color: d.accentText, strokeWidth: phone ? 2.2 : 2),
              const SizedBox(width: 2),
              Text(
                'Automations',
                style: TextStyle(fontSize: phone ? 16 : 13, fontWeight: FontWeight.w500, color: d.accentText),
              ),
            ],
          ),
        ),
      ),
    );
  }

  String get _where => widget.deviceLabel ?? _quietSchedule.targetDeviceId ?? 'any online device';

  /// Loading / error / empty, or null when there are runs to show.
  Widget? _stateBody(BuildContext context) {
    final p = context.pai;
    if (_loading) {
      return const Padding(
        padding: EdgeInsets.only(top: 24),
        child: Center(child: CircularProgressIndicator(strokeWidth: 2)),
      );
    }
    if (_error != null) {
      return Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            'Could not load the runs. $_error',
            key: const Key('history-error'),
            style: TextStyle(fontSize: 13.5, color: p.red),
          ),
          const SizedBox(height: 10),
          PaiPillButton(label: 'Try again', radius: 8, filled: false, outlined: true, onPressed: _load),
        ],
      );
    }
    if (_runs.isEmpty) {
      return Text(
        'No runs yet. Each time this fires, its task will appear here.',
        key: const Key('history-empty'),
        style: TextStyle(fontSize: 13.5, color: p.muted),
      );
    }
    return null;
  }

  // ------------------------------------------------------------------ desktop

  Widget _quietDesktop(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final s = _quietSchedule;
    final tasks = [for (final r in _runs) r.task];
    final done = tasks.where((t) => t.status == TaskStatus.completed).length;
    final failed = tasks.where((t) => t.status == TaskStatus.failed).length;
    Widget stat(String label, String value, Color color) => Expanded(
      child: Container(
        padding: const EdgeInsets.fromLTRB(14, 12, 14, 12),
        decoration: BoxDecoration(
          color: d.grouped,
          borderRadius: BorderRadius.circular(12),
          border: Border.all(color: d.hairline),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(label, style: TextStyle(fontSize: 12.5, color: p.muted)),
            const SizedBox(height: 2),
            Text(
              value,
              style: TextStyle(fontSize: 20, fontWeight: FontWeight.w700, color: color),
            ),
          ],
        ),
      ),
    );
    final state = _stateBody(context);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        PaiPageHeader(title: 'History · ${s.title}', leading: _back(context, phone: false)),
        Expanded(
          child: RefreshIndicator(
            onRefresh: _load,
            child: ListView(
              key: const Key('history-list'),
              padding: const EdgeInsets.fromLTRB(32, 26, 32, 28),
              children: [
                Row(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.stretch,
                        children: [
                          Text(
                            s.title,
                            style: TextStyle(
                              fontSize: 24,
                              fontWeight: FontWeight.w700,
                              letterSpacing: -0.5,
                              color: p.strong,
                            ),
                          ),
                          const SizedBox(height: 4),
                          Text('${_repeatLine(s)} · on $_where', style: TextStyle(fontSize: 13, color: p.muted)),
                          const SizedBox(height: 16),
                          if (state != null)
                            state
                          else ...[
                            Row(
                              children: [
                                stat('Runs shown', '${_runs.length}', p.strong),
                                const SizedBox(width: 10),
                                stat('Done', '$done', p.green),
                                const SizedBox(width: 10),
                                stat('Failed', '$failed', failed > 0 ? p.red : p.strong),
                              ],
                            ),
                            const SizedBox(height: 14),
                            Container(
                              decoration: BoxDecoration(
                                color: d.grouped,
                                borderRadius: BorderRadius.circular(12),
                                border: Border.all(color: d.hairline),
                              ),
                              child: Column(
                                children: [
                                  for (var i = 0; i < _runs.length; i++) ...[
                                    if (i > 0) Divider(height: 1, thickness: 1, indent: 14, color: d.hairline),
                                    _desktopRun(context, _runs[i]),
                                  ],
                                ],
                              ),
                            ),
                            const SizedBox(height: 12),
                            Padding(
                              padding: const EdgeInsets.only(left: 4),
                              child: Text(
                                'Each time this fires, its task will appear here.',
                                style: TextStyle(fontSize: 12.5, color: p.muted),
                              ),
                            ),
                          ],
                        ],
                      ),
                    ),
                    const SizedBox(width: 24),
                    SizedBox(width: 340, child: _sidePane(context)),
                  ],
                ),
              ],
            ),
          ),
        ),
      ],
    );
  }

  String _repeatLine(Schedule s) {
    final r = s.repeatLabel;
    final c = s.cron;
    if (s.kind != 'cron' || c == null) return r;
    final parts = c.trim().split(RegExp(r'\s+'));
    if (parts.length != 5 || parts[2] != '*' || parts[3] != '*') return r;
    final m = int.tryParse(parts[0]);
    final h = int.tryParse(parts[1]);
    if (m == null || h == null) return r;
    final time = '${_two(h)}:${_two(m)}';
    return switch (parts[4]) {
      '*' => 'Every day at $time',
      '1-5' => 'Every weekday at $time',
      _ => r,
    };
  }

  Widget _desktopRun(BuildContext context, ScheduleRun run) {
    final t = run.task;
    final d = context.design;
    final p = context.pai;
    final (label, color) = _statusOf(context, t, phone: false);
    final open = _openRun == t.id;
    final when = t.createdAt.toLocal();
    final stamp = '${when.year}-${_two(when.month)}-${_two(when.day)} ${_two(when.hour)}:${_two(when.minute)}';
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        InkWell(
          key: Key('history-run-${t.id}'),
          onTap: () => _set(() => _openRun = open ? null : t.id),
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
            child: Row(
              children: [
                Container(
                  width: 7,
                  height: 7,
                  decoration: BoxDecoration(color: color, shape: BoxShape.circle),
                ),
                const SizedBox(width: 12),
                Expanded(
                  child: Text(stamp, style: PaiText.mono(size: 13, color: p.strong)),
                ),
                Text(_took(t) ?? '', style: TextStyle(fontSize: 12.5, color: p.muted)),
                const SizedBox(width: 28),
                SizedBox(
                  width: 70,
                  child: Text(
                    label,
                    textAlign: TextAlign.right,
                    style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: color),
                  ),
                ),
                const SizedBox(width: 10),
                PaiIcon(open ? PaiGlyphs.chevronDown : PaiGlyphs.chevronRight, size: 13, color: p.faint),
              ],
            ),
          ),
        ),
        if (open)
          Container(
            key: Key('history-detail-${t.id}'),
            margin: const EdgeInsets.fromLTRB(20, 0, 14, 12),
            padding: const EdgeInsets.all(14),
            decoration: BoxDecoration(
              color: d.raised,
              borderRadius: BorderRadius.circular(10),
              border: Border.all(color: d.hairline),
            ),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  t.status == TaskStatus.failed
                      ? taskFailureText(t)
                      : (t.status == TaskStatus.completed
                            ? 'It ran on $_where${_took(t) == null ? '' : ' in ${_took(t)}'}.'
                            : 'This run is ${label.toLowerCase()}.'),
                  style: TextStyle(fontSize: 13.5, height: 1.4, color: p.strong),
                ),
                if (t.status == TaskStatus.failed && (t.error ?? '').trim().isNotEmpty) ...[
                  const SizedBox(height: 6),
                  Text(t.error!, style: PaiText.mono(size: 12.5, color: p.red)),
                ],
                const SizedBox(height: 8),
                if (run.steps.length > 1)
                  _runSteps(context, run, _openTask)
                else
                  PaiLink('Open task', key: Key('history-open-${t.id}'), onTap: () => _openTask(t)),
              ],
            ),
          ),
      ],
    );
  }

  Widget _sidePane(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final s = _quietSchedule;
    final consent = s.consentStatus(PaiClock.now());
    final exp = s.consent.expiresAt;
    final (pill, pillColor) = switch (consent) {
      ConsentStatus.approved || ConsentStatus.expiringSoon => (
        exp == null ? 'Approved' : 'Approved until ${_hMonths[exp.month - 1]} ${exp.day}, ${exp.year}',
        consent == ConsentStatus.expiringSoon ? p.amber : p.green,
      ),
      ConsentStatus.expired => ('Approval ended', p.red),
      ConsentStatus.needsApproval => ('Needs approval', p.amber),
      ConsentStatus.notRequired => ('No approval needed', p.muted),
    };
    final (risk, riskColor) = switch (s.risk) {
      ScheduleRisk.low => ('Low risk', p.green),
      ScheduleRisk.medium => ('Medium risk', p.amber),
      ScheduleRisk.high => ('High risk', p.red),
      ScheduleRisk.critical => ('Critical', p.red),
    };
    final script = _script(s);
    final params = script != null ? '' : s.parameters.entries.map((e) => '${e.key}: ${e.value}').join('\n');
    Widget fact(String k, Widget v) => Padding(
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
      child: Row(
        children: [
          Expanded(
            child: Text(k, style: TextStyle(fontSize: 13, color: p.muted)),
          ),
          v,
        ],
      ),
    );
    TextStyle strongStyle = TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: p.strong);
    final enabled = s.enabled;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Container(
          key: const Key('history-approval'),
          padding: const EdgeInsets.all(16),
          decoration: BoxDecoration(
            color: d.grouped,
            borderRadius: BorderRadius.circular(14),
            border: Border.all(color: d.hairline),
          ),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Row(
                children: [
                  Expanded(
                    child: Text(
                      'Runs on its own',
                      style: TextStyle(fontSize: 14, fontWeight: FontWeight.w600, color: p.strong),
                    ),
                  ),
                  Container(
                    padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 3),
                    decoration: BoxDecoration(
                      color: pillColor.withValues(alpha: 0.13),
                      borderRadius: BorderRadius.circular(20),
                    ),
                    child: Text(
                      pill,
                      style: TextStyle(fontSize: 12, fontWeight: FontWeight.w700, color: pillColor),
                    ),
                  ),
                ],
              ),
              const SizedBox(height: 12),
              Container(
                decoration: BoxDecoration(
                  color: d.raised,
                  borderRadius: BorderRadius.circular(10),
                  border: Border.all(color: d.hairline),
                ),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    fact('Action', Text(s.actionLabel, style: PaiText.mono(size: 13, color: p.strong))),
                    Divider(height: 1, thickness: 1, color: d.hairline),
                    fact('Device', Text(_where, style: strongStyle)),
                    if (!s.isReminder) ...[
                      Divider(height: 1, thickness: 1, color: d.hairline),
                      fact(
                        'Risk',
                        Text(
                          risk,
                          style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: riskColor),
                        ),
                      ),
                    ],
                    if (params.isNotEmpty) ...[
                      Divider(height: 1, thickness: 1, color: d.hairline),
                      Padding(
                        padding: const EdgeInsets.fromLTRB(12, 10, 12, 10),
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text('Parameters', style: TextStyle(fontSize: 13, color: p.muted)),
                            const SizedBox(height: 2),
                            Text(
                              params,
                              key: const Key('history-parameters'),
                              style: PaiText.mono(size: 12.5, color: p.strong).copyWith(height: 1.45),
                            ),
                          ],
                        ),
                      ),
                    ],
                  ],
                ),
              ),
              const SizedBox(height: 12),
              Text(
                consent == ConsentStatus.notRequired
                    ? 'It runs on the schedule without asking you.'
                    : consent.blocksRunning
                    ? 'Nobody is there to approve a scheduled run, so it waits until you approve it.'
                    : 'It runs on the schedule without asking you each time, until the approval ends. You can '
                          'revoke it at any time.',
                style: TextStyle(fontSize: 13, height: 1.45, color: p.muted),
              ),
              if (consent != ConsentStatus.notRequired) ...[
                const SizedBox(height: 12),
                if (consent.blocksRunning && widget.onApprove != null)
                  PaiPillButton(
                    key: const Key('history-approve'),
                    label: 'Approve',
                    radius: 8,
                    height: 34,
                    expand: true,
                    onPressed: () => _act(widget.onApprove),
                  )
                else if (!consent.blocksRunning && widget.onRevoke != null)
                  OutlinedButton(
                    key: const Key('history-revoke'),
                    style: OutlinedButton.styleFrom(
                      minimumSize: const Size(0, 34),
                      backgroundColor: d.raised,
                      side: BorderSide(color: d.hairlineStrong),
                      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
                    ),
                    onPressed: () => _act(widget.onRevoke),
                    child: Text(
                      'Revoke approval',
                      style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: p.red),
                    ),
                  ),
              ],
            ],
          ),
        ),
        if (script != null) ...[
          const SizedBox(height: 14),
          Container(
            padding: const EdgeInsets.all(16),
            decoration: BoxDecoration(
              color: d.grouped,
              borderRadius: BorderRadius.circular(14),
              border: Border.all(color: d.hairline),
            ),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Text(
                  'What it does',
                  style: TextStyle(fontSize: 14, fontWeight: FontWeight.w600, color: p.strong),
                ),
                const SizedBox(height: 10),
                script,
              ],
            ),
          ),
        ],
        if (widget.onEdit != null || widget.onToggle != null) ...[
          const SizedBox(height: 14),
          Row(
            children: [
              if (widget.onEdit != null)
                Expanded(
                  child: PaiPillButton(
                    key: const Key('history-edit'),
                    label: 'Edit',
                    filled: false,
                    outlined: true,
                    radius: 8,
                    height: 34,
                    expand: true,
                    onPressed: () => _act(widget.onEdit),
                  ),
                ),
              if (widget.onEdit != null && widget.onToggle != null) const SizedBox(width: 10),
              if (widget.onToggle != null)
                Expanded(
                  child: PaiPillButton(
                    key: const Key('history-toggle'),
                    label: enabled ? 'Disable' : 'Enable',
                    filled: false,
                    outlined: true,
                    radius: 8,
                    height: 34,
                    expand: true,
                    onPressed: () => _act(widget.onToggle),
                  ),
                ),
            ],
          ),
        ],
      ],
    );
  }

  // ------------------------------------------------------------------ phone

  Widget _quietPhone(BuildContext context) {
    final p = context.pai;
    final s = _quietSchedule;
    final since = PaiClock.now().subtract(const Duration(days: 30));
    final month = [
      for (final r in _runs)
        if (r.task.createdAt.isAfter(since)) r.task,
    ];
    final script = _script(s);
    final monthFailed = month.where((t) => t.status == TaskStatus.failed).length;
    final next = s.enabled && s.nextFireAt != null ? _runWhen(s.nextFireAt!) : (s.enabled ? 'Not planned' : 'Off');
    final state = _stateBody(context);
    TextStyle value = TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: p.strong);
    return RefreshIndicator(
      onRefresh: _load,
      child: ListView(
        key: const Key('history-list'),
        padding: const EdgeInsets.fromLTRB(20, 0, 20, 28),
        children: [
          Align(alignment: Alignment.centerLeft, child: _back(context, phone: true)),
          const SizedBox(height: 8),
          PaiLargeTitle(s.title, subtitle: '${_repeatLine(s)} · $_where'),
          const SizedBox(height: 16),
          PaiGroup(
            dividerIndent: 16,
            children: [
              PaiRow(
                title: 'Next run',
                trailing: Text(next, key: const Key('history-next'), style: value),
              ),
              PaiRow(
                title: 'Last 30 days',
                trailing: Text(
                  monthFailed == 0 ? '${month.length} ran' : '${month.length} ran, $monthFailed failed',
                  style: value,
                ),
              ),
            ],
          ),
          if (widget.onApprove != null && s.consentStatus(PaiClock.now()).blocksRunning) ...[
            const SizedBox(height: 12),
            PaiPillButton(
              key: const Key('history-approve'),
              label: 'Approve to run on its own',
              radius: 12,
              height: 44,
              expand: true,
              onPressed: () => _act(widget.onApprove),
            ),
          ],
          if (script != null) ...[
            Padding(
              padding: const EdgeInsets.fromLTRB(16, 22, 16, 8),
              child: Text('What it does', style: TextStyle(fontSize: 13, color: p.muted)),
            ),
            Container(
              padding: const EdgeInsets.all(16),
              decoration: BoxDecoration(color: context.design.raised, borderRadius: BorderRadius.circular(12)),
              child: script,
            ),
          ],
          Padding(
            padding: const EdgeInsets.fromLTRB(16, 22, 16, 8),
            child: Text('History', style: TextStyle(fontSize: 13, color: p.muted)),
          ),
          if (state != null)
            state
          else ...[
            PaiGroup(dividerIndent: 38, children: [for (final r in _runs) ..._phoneRun(context, r)]),
            Padding(
              padding: const EdgeInsets.fromLTRB(16, 10, 16, 0),
              child: Text(
                'Each time this fires, its task appears here. Tap one to see what it did.',
                style: TextStyle(fontSize: 13, height: 1.4, color: p.muted),
              ),
            ),
          ],
          if (widget.onEdit != null || widget.onToggle != null || widget.onRunNow != null) ...[
            const SizedBox(height: 18),
            PaiGroup(
              dividerIndent: 16,
              children: [
                if (widget.onRunNow != null)
                  PaiRow(
                    key: const Key('history-run-now'),
                    title: _runningNow ? 'Starting…' : 'Run now',
                    leading: PaiIcon(PaiGlyphs.play, size: 16, color: context.design.accentText),
                    chevron: false,
                    onTap: _runningNow ? null : _runNowHere,
                  ),
                if (widget.onEdit != null)
                  PaiRow(key: const Key('history-edit'), title: 'Edit', onTap: () => _act(widget.onEdit)),
                if (widget.onToggle != null)
                  PaiRow(
                    key: const Key('history-toggle'),
                    title: s.enabled ? 'Turn off' : 'Turn on',
                    onTap: () => _act(widget.onToggle),
                  ),
                if (widget.onRevoke != null &&
                    !s.consentStatus(PaiClock.now()).blocksRunning &&
                    s.consentStatus(PaiClock.now()) != ConsentStatus.notRequired)
                  PaiRow(
                    key: const Key('history-revoke'),
                    title: 'Revoke approval',
                    chevron: false,
                    onTap: () => _act(widget.onRevoke),
                  ),
              ],
            ),
          ],
        ],
      ),
    );
  }

  List<Widget> _phoneRun(BuildContext context, ScheduleRun run) {
    final t = run.task;
    final several = run.steps.length > 1;
    final open = several && _openRun == t.id;
    final (label, color) = _statusOf(context, t, phone: true);
    final String sub;
    if (t.status == TaskStatus.failed) {
      sub = taskFailureText(t);
    } else if (t.status == TaskStatus.cancelled) {
      sub = 'Missed run, too late to run';
    } else {
      sub = several ? '${run.steps.length} steps · $_where' : 'Sent to $_where';
    }
    final row = PaiRow(
      key: Key('history-run-${t.id}'),
      leading: Container(
        width: 8,
        height: 8,
        decoration: BoxDecoration(color: color, shape: BoxShape.circle),
      ),
      title: _runWhen(t.createdAt),
      subtitle: sub,
      onTap: several ? () => _set(() => _openRun = open ? null : t.id) : () => _openTask(t),
      trailing: Text(
        label,
        style: TextStyle(fontSize: 14, fontWeight: FontWeight.w600, color: color),
      ),
    );
    return [
      row,
      if (open) Padding(padding: const EdgeInsets.fromLTRB(38, 4, 16, 8), child: _runSteps(context, run, _openTask)),
    ];
  }
}
