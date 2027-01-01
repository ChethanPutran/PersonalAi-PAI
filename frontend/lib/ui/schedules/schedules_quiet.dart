part of 'schedules_screen.dart';

// The quiet look's Automations (boards Automations and PhoneAutomations, PAI-FE-011): the automations as rows with
// their next run and an on/off switch; on desktop the selected one beside the list (how it repeats, when, where, what
// happens to a missed run, its recent runs), on a phone "Next up" above the list and the latest runs under it. Every
// action is the HUD screen's: the editor dialog, approve (consent dialog), revoke, on/off and delete.

const _weekdays = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
const _weekdaysLong = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
const _months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

String _hhmm(DateTime d) => '${d.hour.toString().padLeft(2, '0')}:${d.minute.toString().padLeft(2, '0')}';

/// The cron fields of a simple "minute hour * * days" expression, or null for anything else.
({int minute, int hour, String days})? _simpleCron(Schedule s) {
  if (s.kind != 'cron') return null;
  final parts = (s.cron ?? '').trim().split(RegExp(r'\s+'));
  if (parts.length != 5 || parts[2] != '*' || parts[3] != '*') return null;
  final m = int.tryParse(parts[0]);
  final h = int.tryParse(parts[1]);
  if (m == null || h == null) return null;
  return (minute: m, hour: h, days: parts[4]);
}

/// Cron day numbers (0 or 7 = Sunday) as Monday-first indexes, or null when the field is not a plain list/range.
List<int>? _cronDays(String field) {
  if (field == '*') return null;
  final out = <int>{};
  for (final part in field.split(',')) {
    final range = part.split('-');
    final a = int.tryParse(range.first);
    final b = range.length == 2 ? int.tryParse(range[1]) : a;
    if (a == null || b == null || range.length > 2) return null;
    for (var d = a; d <= b; d++) {
      out.add((d + 6) % 7);
    }
  }
  return out.toList()..sort();
}

/// How an automation repeats, in words: "Every weekday at 08:00", "Mon and Thu at 18:30", "Every 2 h".
String _repeatWords(Schedule s, {bool short = false}) {
  String at(int h, int m) => '${h.toString().padLeft(2, '0')}:${m.toString().padLeft(2, '0')}';
  switch (s.kind) {
    case 'one_shot':
      final f = s.fireAt;
      return f == null ? 'Once' : 'Once, ${_dayWords(f)} ${_hhmm(f)}';
    case 'interval':
      final sec = s.intervalSeconds ?? 0;
      if (sec > 0 && sec % 86400 == 0) return sec == 86400 ? 'Every day' : 'Every ${sec ~/ 86400} days';
      if (sec > 0 && sec % 3600 == 0) return sec == 3600 ? 'Every hour' : 'Every ${sec ~/ 3600} h';
      if (sec > 0 && sec % 60 == 0) return 'Every ${sec ~/ 60} min';
      return 'Every $sec s';
  }
  final c = _simpleCron(s);
  if (c == null) return 'Custom: ${s.cron ?? s.kind}';
  final time = at(c.hour, c.minute);
  final days = _cronDays(c.days);
  final sep = short ? ' ' : ' at ';
  if (days == null) return short ? 'Every day $time' : 'Every day at $time';
  if (days.length == 5 && days.every((d) => d < 5)) return short ? 'Weekdays $time' : 'Every weekday at $time';
  if (days.length == 2 && days.every((d) => d >= 5)) return 'Weekends$sep$time';
  if (days.length == 1)
    return short ? '${_weekdaysLong[days.first]}s $time' : 'Every ${_weekdaysLong[days.first]}$sep$time';
  return '${days.map((d) => _weekdays[d]).join(days.length == 2 ? ' and ' : ', ')}$sep$time';
}

/// "Today", "Tomorrow", "Yesterday", "Thu" within the week ahead, else "Dec 20".
String _dayWords(DateTime d) {
  final now = PaiClock.now();
  final today = DateTime(now.year, now.month, now.day);
  final day = DateTime(d.year, d.month, d.day);
  final diff = day.difference(today).inDays;
  if (diff == 0) return 'Today';
  if (diff == 1) return 'Tomorrow';
  if (diff == -1) return 'Yesterday';
  if (diff > 1 && diff < 7) return _weekdays[d.weekday - 1];
  return '${_months[d.month - 1]} ${d.day}';
}

String _whenWords(DateTime d) => '${_dayWords(d)} ${_hhmm(d)}';

/// The tile for an automation: a bell for a reminder, a prompt for a script, else the plugin's own tile.
(PaiGlyph, Color) _scheduleTile(Schedule s) => s.isReminder
    ? (PaiGlyphs.bell, PaiTileColors.teal)
    : s.script != null
    ? (PaiGlyphs.terminal, PaiTileColors.indigo)
    : pluginTile(s.capability.split('.').first);

extension _QuietSchedules on _SchedulesScreenState {
  Schedule? get _quietSelectedSchedule =>
      _schedules.where((s) => s.id == _quietSelected).firstOrNull ?? _schedules.firstOrNull;

  Future<List<ScheduleRun>> _historyOf(Schedule s) => _quietHistory[s.id] ??= widget.service.getRuns(s.id);

  Widget _quietBuild(BuildContext context) {
    final d = context.design;
    final phone = paiIsPhone(context);
    return Scaffold(
      backgroundColor: phone ? d.grouped : d.base,
      body: SafeArea(bottom: false, child: phone ? _quietPhone(context) : _quietDesktop(context)),
    );
  }

  // ------------------------------------------------------------------ desktop

  Widget _quietDesktop(BuildContext context) {
    final d = context.design;
    final selected = _quietSelectedSchedule;
    final wide = MediaQuery.sizeOf(context).width >= 1000;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        PaiPageHeader(
          title: 'Automations',
          actions: [
            PaiPillButton(
              key: const Key('automations-new'),
              label: 'New automation',
              glyph: PaiGlyphs.plus,
              radius: 8,
              height: 30,
              onPressed: _openEditor,
            ),
          ],
        ),
        Expanded(
          child: Row(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Expanded(
                child: RefreshIndicator(
                  onRefresh: _load,
                  child: ListView(
                    key: const Key('automations-list'),
                    padding: const EdgeInsets.fromLTRB(28, 28, 28, 28),
                    children: [
                      const PaiLargeTitle(
                        'Automations',
                        subtitle: 'Requests PAI runs for you on a schedule, on the device you choose.',
                      ),
                      const SizedBox(height: 16),
                      ..._quietListBody(context, phone: false, selected: wide ? selected : null),
                      if (_schedules.isNotEmpty) ...[const SizedBox(height: 18), _quietRiskNote(context)],
                    ],
                  ),
                ),
              ),
              if (wide && selected != null)
                Container(
                  width: 380,
                  decoration: BoxDecoration(
                    color: d.grouped,
                    border: Border(left: BorderSide(color: d.hairline)),
                  ),
                  child: _QuietSchedulePane(
                    key: ValueKey('automation-pane-${selected.id}'),
                    state: this,
                    schedule: selected,
                  ),
                ),
            ],
          ),
        ),
      ],
    );
  }

  /// Loading, error and empty states, else the automations as one grouped card.
  List<Widget> _quietListBody(BuildContext context, {required bool phone, Schedule? selected}) {
    final p = context.pai;
    if (_loading) {
      return const [
        Padding(
          padding: EdgeInsets.only(top: 24),
          child: Center(child: CircularProgressIndicator(strokeWidth: 2)),
        ),
      ];
    }
    if (_error != null) {
      return [
        Text(
          'Could not load your automations. $_error',
          key: const Key('automations-error'),
          style: TextStyle(fontSize: 13.5, color: p.red),
        ),
        const SizedBox(height: 10),
        Align(
          alignment: Alignment.centerLeft,
          child: PaiPillButton(label: 'Try again', radius: 8, filled: false, outlined: true, onPressed: _load),
        ),
      ];
    }
    if (_schedules.isEmpty) {
      return [
        Text(
          'No automations yet. Use “New automation” to schedule a reminder or a plugin action.',
          key: const Key('automations-empty'),
          style: TextStyle(fontSize: 13.5, color: p.muted),
        ),
      ];
    }
    return [
      PaiGroup(
        dividerIndent: phone ? 62 : 54,
        children: [for (final s in _schedules) _quietRow(context, s, phone: phone, selected: selected?.id == s.id)],
      ),
    ];
  }

  Widget _quietRow(BuildContext context, Schedule s, {required bool phone, required bool selected}) {
    final p = context.pai;
    final (glyph, color) = _scheduleTile(s);
    final consent = s.consentStatus(PaiClock.now());
    final needsYou = s.enabled && consent.blocksRunning;
    final where = _deviceLabel(s);
    final String subtitle;
    if (needsYou) {
      subtitle = consent == ConsentStatus.expired ? 'Approval ended · tap to approve again' : 'Needs your approval';
    } else if (phone && !s.enabled) {
      subtitle = '${_repeatWords(s, short: true)} · paused';
    } else {
      subtitle = '${_repeatWords(s, short: phone)} · $where';
    }
    final next = !s.enabled ? 'Off' : (s.nextFireAt == null ? '' : _whenWords(s.nextFireAt!));
    return PaiRow(
      key: Key('automation-${s.id}'),
      leading: PaiTile(glyph, color: color, size: phone ? 32 : 28),
      title: s.title,
      subtitle: subtitle,
      subtitleColor: needsYou ? p.amber : null,
      selected: selected,
      chevron: false,
      onTap: () => phone ? _openHistory(s) : _set(() => _quietSelected = s.id),
      trailing: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          if (!phone && next.isNotEmpty) ...[
            Text(next, style: TextStyle(fontSize: 12.5, color: p.muted)),
            const SizedBox(width: 12),
          ],
          PaiSwitch(
            key: Key('automation-switch-${s.id}'),
            value: s.enabled,
            label: s.enabled ? 'Turn ${s.title} off' : 'Turn ${s.title} on',
            onChanged: (_) => _toggle(s),
          ),
        ],
      ),
    );
  }

  Widget _quietRiskNote(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    return Container(
      padding: const EdgeInsets.fromLTRB(14, 12, 14, 12),
      decoration: BoxDecoration(color: d.field, borderRadius: BorderRadius.circular(12)),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          PaiIcon(PaiGlyphs.shield, size: 16, color: p.muted),
          const SizedBox(width: 10),
          Expanded(
            child: Text(
              'Nobody is there to approve a scheduled run, so risky actions such as shell commands, keyboard control '
              'or deleting files cannot be automated. PAI tells you when you try.',
              style: TextStyle(fontSize: 13, height: 1.45, color: p.muted),
            ),
          ),
        ],
      ),
    );
  }

  // ------------------------------------------------------------------ phone

  Widget _quietPhone(BuildContext context) {
    final p = context.pai;
    final canPop = Navigator.of(context).canPop();
    final upcoming = [
      for (final s in _schedules)
        if (s.enabled && s.nextFireAt != null) s,
    ]..sort((a, b) => a.nextFireAt!.compareTo(b.nextFireAt!));
    final ran = [
      for (final s in _schedules)
        if (s.lastRunAt != null && s.lastRunStatus != null) s,
    ]..sort((a, b) => b.lastRunAt!.compareTo(a.lastRunAt!));
    return RefreshIndicator(
      onRefresh: _load,
      child: ListView(
        key: const Key('automations-list'),
        padding: const EdgeInsets.fromLTRB(20, 0, 20, 28),
        children: [
          Row(
            children: [
              if (canPop) _quietBack(context, 'More') else const SizedBox(height: 44),
              const Spacer(),
              PaiIconButton(
                key: const Key('automations-new'),
                glyph: PaiGlyphs.plus,
                tooltip: 'New automation',
                onPressed: _openEditor,
              ),
            ],
          ),
          const SizedBox(height: 8),
          const PaiLargeTitle('Automations'),
          const SizedBox(height: 16),
          if (upcoming.isNotEmpty) ...[_quietNextUp(context, upcoming.first), const SizedBox(height: 18)],
          ..._quietListBody(context, phone: true),
          if (_schedules.isNotEmpty) ...[
            Padding(
              padding: const EdgeInsets.fromLTRB(16, 10, 16, 0),
              child: Text(
                'Risky actions, such as shell commands, can’t be scheduled: nobody would be there to approve them.',
                style: TextStyle(fontSize: 13, height: 1.4, color: p.muted),
              ),
            ),
          ],
          if (ran.isNotEmpty) ...[
            Padding(
              padding: const EdgeInsets.fromLTRB(16, 22, 16, 8),
              child: Text('Recent runs', style: TextStyle(fontSize: 13, color: p.muted)),
            ),
            PaiGroup(dividerIndent: 62, children: [for (final s in ran.take(5)) _quietRunRow(context, s)]),
          ],
        ],
      ),
    );
  }

  Widget _quietNextUp(BuildContext context, Schedule s) {
    final d = context.design;
    final p = context.pai;
    final (glyph, color) = _scheduleTile(s);
    return Container(
      key: const Key('automations-next-up'),
      padding: const EdgeInsets.fromLTRB(14, 12, 14, 14),
      decoration: BoxDecoration(
        color: d.raised,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: d.hairline),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text('Next up', style: TextStyle(fontSize: 13, color: p.muted)),
          const SizedBox(height: 10),
          Row(
            children: [
              PaiTile(glyph, color: color, size: 40),
              const SizedBox(width: 12),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      s.title,
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: TextStyle(fontSize: 16, fontWeight: FontWeight.w600, color: p.strong),
                    ),
                    Text(
                      '${_whenWords(s.nextFireAt!)} · ${_deviceLabel(s)}',
                      style: TextStyle(fontSize: 13, color: p.muted),
                    ),
                  ],
                ),
              ),
            ],
          ),
        ],
      ),
    );
  }

  Widget _quietRunRow(BuildContext context, Schedule s) {
    final p = context.pai;
    final (glyph, color) = _scheduleTile(s);
    final status = s.lastRunStatus!;
    final (label, tone) = switch (status) {
      LastRunStatus.ok => ('Done', p.green),
      LastRunStatus.deviceOffline => ('Missed', p.red),
      LastRunStatus.skippedNoConsent => ('Skipped', p.amber),
      LastRunStatus.denied => ('Denied', p.red),
      LastRunStatus.failed => ('Failed', p.red),
      LastRunStatus.unknown => ('Unknown', p.muted),
    };
    final ok = status == LastRunStatus.ok;
    return PaiRow(
      key: Key('automation-run-${s.id}'),
      leading: PaiTile(glyph, color: ok ? color : p.red, size: 32),
      title: s.title,
      subtitle: '${_whenWords(s.lastRunAt!)} · ${ok ? _deviceLabel(s) : (s.lastRunError ?? status.label)}',
      chevron: false,
      onTap: () => _openHistory(s),
      trailing: Container(
        padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 3),
        decoration: BoxDecoration(color: tone.withValues(alpha: 0.13), borderRadius: BorderRadius.circular(20)),
        child: Text(
          label,
          style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w700, color: tone),
        ),
      ),
    );
  }

  Widget _quietBack(BuildContext context, String label) {
    final d = context.design;
    return Semantics(
      button: true,
      label: 'Back to $label',
      excludeSemantics: true,
      child: InkWell(
        key: const Key('automations-back'),
        borderRadius: BorderRadius.circular(8),
        onTap: () => Navigator.of(context).maybePop(),
        child: SizedBox(
          height: 44,
          child: Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              PaiIcon(PaiGlyphs.chevronLeft, size: 22, color: d.accentText, strokeWidth: 2.2),
              const SizedBox(width: 2),
              Text(
                label,
                style: TextStyle(fontSize: 16, fontWeight: FontWeight.w500, color: d.accentText),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

/// The selected automation beside the list: how it repeats, when, where, what a missed run does, its recent runs,
/// its approval, and Edit / Delete. Changing it goes through the editor dialog (the same form as the HUD look).
class _QuietSchedulePane extends StatelessWidget {
  const _QuietSchedulePane({super.key, required this.state, required this.schedule});
  final _SchedulesScreenState state;
  final Schedule schedule;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final s = schedule;
    final cron = _simpleCron(s);
    final days = cron == null ? null : _cronDays(cron.days);
    final repeat = switch (s.kind) {
      'one_shot' => 'once',
      'cron' when cron != null && days == null => 'daily',
      'cron' when cron != null && days != null && days.length < 7 => 'weekly',
      _ => 'custom',
    };
    final String time;
    if (cron != null) {
      time = '${cron.hour.toString().padLeft(2, '0')}:${cron.minute.toString().padLeft(2, '0')}';
    } else if (s.kind == 'one_shot' && s.fireAt != null) {
      time = _whenWords(s.fireAt!);
    } else {
      time = _repeatWords(s);
    }
    final skip = s.catchUp == 'none';
    final grace = s.misfireGraceSeconds;
    final graceWords = grace == null
        ? 'Still run when the device is back'
        : 'Still run if no later than ${grace >= 3600 ? '${grace ~/ 3600} h' : '${(grace / 60).ceil()} min'}';

    Widget label(String text, {Widget? trailing}) => Padding(
      padding: const EdgeInsets.only(bottom: 6),
      child: Row(
        children: [
          Expanded(
            child: Text(
              text,
              style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: p.muted),
            ),
          ),
          ?trailing,
        ],
      ),
    );
    Widget box(String text, {Key? key, Widget? leading}) => Container(
      key: key,
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 9),
      decoration: BoxDecoration(
        color: d.raised,
        borderRadius: BorderRadius.circular(8),
        border: Border.all(color: d.hairlineStrong),
      ),
      child: Row(
        children: [
          if (leading != null) ...[leading, const SizedBox(width: 8)],
          Expanded(
            child: Text(
              text,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(fontSize: 14, color: p.strong),
            ),
          ),
        ],
      ),
    );
    Widget option(bool on, String title, String subtitle) => Padding(
      padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
      child: Row(
        children: [
          Container(
            width: 16,
            height: 16,
            decoration: BoxDecoration(
              shape: BoxShape.circle,
              border: Border.all(color: on ? d.accent : d.hairlineStrong, width: on ? 5 : 1.5),
            ),
          ),
          const SizedBox(width: 12),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  title,
                  style: TextStyle(fontSize: 14, fontWeight: FontWeight.w500, color: p.strong),
                ),
                Text(subtitle, style: TextStyle(fontSize: 12.5, color: p.muted)),
              ],
            ),
          ),
        ],
      ),
    );

    final consent = s.consentStatus(PaiClock.now());
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Expanded(
          child: ListView(
            padding: const EdgeInsets.fromLTRB(22, 24, 22, 16),
            children: [
              label('Title'),
              box(s.title, key: const Key('automation-pane-title')),
              const SizedBox(height: 18),
              label('Repeat'),
              IgnorePointer(
                child: PaiSegments<String>(
                  expand: true,
                  items: const [
                    ('once', 'Once', null),
                    ('daily', 'Daily', null),
                    ('weekly', 'Weekly', null),
                    ('custom', 'Custom', null),
                  ],
                  value: repeat,
                  onChanged: (_) {},
                ),
              ),
              if (repeat == 'weekly' || repeat == 'custom') ...[
                const SizedBox(height: 6),
                Text(_repeatWords(s), style: TextStyle(fontSize: 12.5, color: p.muted)),
              ],
              const SizedBox(height: 18),
              Row(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Expanded(
                    child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [label('Time'), box(time)]),
                  ),
                  const SizedBox(width: 10),
                  SizedBox(
                    width: 130,
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.stretch,
                      children: [
                        label('Run on'),
                        box(
                          state._deviceLabel(s),
                          key: const Key('automation-pane-device'),
                          leading: Container(
                            width: 12,
                            height: 12,
                            decoration: BoxDecoration(color: p.green, borderRadius: BorderRadius.circular(3)),
                          ),
                        ),
                      ],
                    ),
                  ),
                ],
              ),
              const SizedBox(height: 18),
              label('If a run is missed'),
              PaiGroup(
                dividerIndent: 42,
                children: [
                  option(skip, 'Skip it', 'Older missed runs are skipped'),
                  option(!skip, graceWords, 'Useful when a device was asleep'),
                ],
              ),
              if (consent != ConsentStatus.notRequired) ...[
                const SizedBox(height: 18),
                label('Runs on its own'),
                _approval(context, consent),
              ],
              if (s.script case final script?) ...[
                const SizedBox(height: 18),
                label('What it does'),
                ScheduledScriptView(script: script, deviceName: state._deviceName, said: s.lastRunSaid),
              ],
              const SizedBox(height: 18),
              label(
                'Recent runs',
                trailing: PaiLink('History', key: const Key('automation-history'), onTap: () => state._openHistory(s)),
              ),
              FutureBuilder<List<ScheduleRun>>(
                future: state._historyOf(s),
                builder: (context, snap) => _recentRuns(context, snap),
              ),
            ],
          ),
        ),
        Padding(
          padding: const EdgeInsets.fromLTRB(22, 10, 22, 20),
          child: Row(
            children: [
              Expanded(
                child: PaiPillButton(
                  key: const Key('automation-run-now'),
                  label: state._runningNow.contains(s.id) ? 'Starting…' : 'Run now',
                  filled: false,
                  outlined: true,
                  radius: 8,
                  height: 34,
                  expand: true,
                  onPressed: state._runningNow.contains(s.id) ? null : () => state._runNow(s),
                ),
              ),
              const SizedBox(width: 10),
              Expanded(
                child: PaiPillButton(
                  key: const Key('automation-edit'),
                  label: 'Edit',
                  filled: false,
                  outlined: true,
                  radius: 8,
                  height: 34,
                  expand: true,
                  onPressed: () => state._openEditor(existing: s),
                ),
              ),
              const SizedBox(width: 10),
              Expanded(
                child: OutlinedButton(
                  key: const Key('automation-delete'),
                  style: OutlinedButton.styleFrom(
                    minimumSize: const Size(0, 34),
                    backgroundColor: d.raised,
                    side: BorderSide(color: d.hairlineStrong),
                    shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
                  ),
                  onPressed: () => state._delete(s),
                  child: Text(
                    'Delete',
                    style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: p.red),
                  ),
                ),
              ),
            ],
          ),
        ),
      ],
    );
  }

  Widget _approval(BuildContext context, ConsentStatus consent) {
    final p = context.pai;
    final s = schedule;
    final exp = s.consent.expiresAt;
    final blocked = consent.blocksRunning;
    final words = switch (consent) {
      ConsentStatus.approved || ConsentStatus.expiringSoon =>
        exp == null ? 'Approved' : 'Approved until ${_months[exp.month - 1]} ${exp.day}, ${exp.year}',
      ConsentStatus.expired => 'The approval ended. It will not run until you approve it again.',
      _ => 'Needs your approval before it can run on its own.',
    };
    return PaiGroup(
      children: [
        PaiRow(
          title: s.actionLabel,
          subtitle: words,
          subtitleColor: blocked ? p.amber : (consent == ConsentStatus.expiringSoon ? p.amber : p.green),
          chevron: false,
          trailing: blocked
              ? PaiPillButton(
                  key: const Key('automation-approve'),
                  label: 'Approve',
                  radius: 8,
                  height: 28,
                  onPressed: () => state._approve(s),
                )
              : PaiLink('Revoke', key: const Key('automation-revoke'), onTap: () => state._revoke(s)),
        ),
      ],
    );
  }

  Widget _recentRuns(BuildContext context, AsyncSnapshot<List<ScheduleRun>> snap) {
    final p = context.pai;
    final d = context.design;
    if (snap.hasError) {
      return Text('Could not load the runs.', style: TextStyle(fontSize: 12.5, color: p.muted));
    }
    final tasks = snap.data?.map((r) => r.task).toList();
    if (tasks == null) return const SizedBox(height: 22);
    if (tasks.isEmpty) {
      return Text(
        'Not run yet.',
        key: const Key('automation-runs'),
        style: TextStyle(fontSize: 12.5, color: p.muted),
      );
    }
    final last = (List<Task>.of(tasks)..sort((a, b) => a.createdAt.compareTo(b.createdAt)));
    final shown = last.length > 14 ? last.sublist(last.length - 14) : last;
    final failed = [
      for (final t in shown)
        if (t.status == TaskStatus.failed) t,
    ];
    final ok = shown.where((t) => t.status == TaskStatus.completed).length;
    final why = failed.length == 1
        ? ' One failed: ${taskFailureText(failed.first)}'
        : (failed.length > 1 ? ' ${failed.length} failed.' : '');
    return Column(
      key: const Key('automation-runs'),
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Row(
          children: [
            for (final t in shown) ...[
              Expanded(
                child: Container(
                  height: 22,
                  decoration: BoxDecoration(
                    color: switch (t.status) {
                      TaskStatus.completed => p.green,
                      TaskStatus.failed => p.red,
                      _ => d.hairlineStrong,
                    },
                    borderRadius: BorderRadius.circular(3),
                  ),
                ),
              ),
              if (t != shown.last) const SizedBox(width: 3),
            ],
            for (var i = shown.length; i < 14; i++) ...[const SizedBox(width: 3), const Expanded(child: SizedBox())],
          ],
        ),
        const SizedBox(height: 8),
        Text(
          '$ok of the last ${shown.length} ran.$why',
          maxLines: 2,
          overflow: TextOverflow.ellipsis,
          style: TextStyle(fontSize: 12.5, color: p.muted),
        ),
      ],
    );
  }
}
