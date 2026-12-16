part of 'watches_screen.dart';

// The quiet look's Watches (boards Watches and PhoneWatches, PAI-FE-011): the watched jobs as cards beside the
// selected one's facts, its log, the "keep the last lines" switch and Stop watching; on a phone the selected job as a
// large card above the other watches. Every action is the HUD screen's (show log, failure context, stop, remove).

/// A watch's state in words and its colour.
(String, Color) quietWatchState(BuildContext context, WatchView w) {
  final p = context.pai;
  final d = context.design;
  return switch (w.status) {
    'active' => switch (w.condition) {
      'stalled' => ('Stuck', p.amber),
      'device_offline' => ('Device offline', p.muted),
      _ => ('Running', d.accentText),
    },
    'finished' => ('Finished', p.green),
    'error' => ('Failed', p.red),
    'stopped' => ('Stopped', p.muted),
    'expired' => ('Expired', p.muted),
    _ => (w.status, p.muted),
  };
}

(PaiGlyph, Color) _watchTile(WatchView w) => switch (w.status) {
  'active' => switch (w.condition) {
    'stalled' => (PaiGlyphs.sync, PaiTileColors.orange),
    'device_offline' => (PaiGlyphs.wifiOff, PaiTileColors.grey),
    _ => (PaiGlyphs.chart, PaiTileColors.blue),
  },
  'finished' => (PaiGlyphs.check, PaiTileColors.green),
  'error' => (PaiGlyphs.error, PaiTileColors.red),
  _ => (PaiGlyphs.clock, PaiTileColors.grey),
};

Widget _watchPill(BuildContext context, String label, Color color, {bool dot = true, Key? key}) => Container(
  key: key,
  padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 4),
  decoration: BoxDecoration(color: color.withValues(alpha: 0.13), borderRadius: BorderRadius.circular(20)),
  child: Row(
    mainAxisSize: MainAxisSize.min,
    children: [
      if (dot) ...[
        Container(
          width: 6,
          height: 6,
          decoration: BoxDecoration(color: color, shape: BoxShape.circle),
        ),
        const SizedBox(width: 6),
      ],
      Text(
        label,
        style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: color),
      ),
    ],
  ),
);

/// "2 h 14 min", "18 min", "40 s".
String watchDuration(Duration d) {
  if (d.inHours >= 1) return '${d.inHours} h ${d.inMinutes % 60} min';
  if (d.inMinutes >= 1) return '${d.inMinutes} min';
  return '${d.inSeconds < 0 ? 0 : d.inSeconds} s';
}

extension _QuietWatches on _WatchesScreenState {
  WatchView? get _quietSelected {
    if (_watches.isEmpty) return null;
    return _watches.where((w) => w.id == _quietSelectedId).firstOrNull ??
        _watches.where((w) => w.isRunning).firstOrNull ??
        _watches.first;
  }

  /// "Desk Linux · python train.py" / "Desk Linux · train.log".
  String _where(WatchView w) {
    final what = w.processName ?? (w.hasLog ? w.logPath!.split('/').last : null);
    return [_deviceName(w.deviceId), ?what].join(' · ');
  }

  String? _running(WatchView w) {
    final c = w.createdAt;
    if (c == null || !w.isRunning) return null;
    return watchDuration(PaiClock.now().difference(c.toLocal()));
  }

  Future<void> _quietRemove(WatchView w) async {
    if (!await confirmDestructive(
      context,
      title: 'Remove this watch?',
      message: 'Its history and any saved log lines are deleted.',
      confirmLabel: 'Remove',
    )) {
      return;
    }
    await _act(() => widget.api.remove(w.id), 'Could not remove that watch.');
  }

  Widget _quietBuild(BuildContext context) {
    final d = context.design;
    final phone = paiIsPhone(context);
    return Scaffold(
      backgroundColor: phone ? d.grouped : d.base,
      body: SafeArea(bottom: false, child: phone ? _quietPhone(context) : _quietWide(context)),
    );
  }

  Widget? _quietMessage(BuildContext context) {
    final p = context.pai;
    if (!_loaded) {
      return const Padding(
        padding: EdgeInsets.only(top: 24),
        child: Center(child: CircularProgressIndicator(strokeWidth: 2)),
      );
    }
    if (_error != null) {
      return Padding(
        padding: const EdgeInsets.only(bottom: 12),
        child: Text(
          _error!,
          key: const Key('watches-error'),
          style: TextStyle(fontSize: 13.5, color: p.red),
        ),
      );
    }
    if (_watches.isEmpty) {
      return Text(
        'Nothing is being watched. Ask PAI, e.g. “tell me when the training on my GPU server finishes or crashes”.',
        key: const Key('watches-empty'),
        style: TextStyle(fontSize: 13.5, height: 1.45, color: p.muted),
      );
    }
    return null;
  }

  // ------------------------------------------------------------------ desktop

  Widget _quietWide(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final selected = _quietSelected;
    final message = _quietMessage(context);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        PaiPageHeader(
          title: 'Watches',
          actions: [PaiIconButton(glyph: PaiGlyphs.refresh, tooltip: 'Refresh', onPressed: _load)],
        ),
        Expanded(
          child: Row(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Expanded(
                child: RefreshIndicator(
                  onRefresh: _load,
                  child: ListView(
                    key: const Key('watches-list'),
                    padding: const EdgeInsets.fromLTRB(28, 28, 28, 28),
                    children: [
                      const PaiLargeTitle(
                        'Tell me when a long job finishes',
                        subtitle:
                            'The device checks the process and its log by itself. PAI only speaks up when it '
                            'finishes, fails or gets stuck.',
                      ),
                      const SizedBox(height: 18),
                      ?message,
                      for (final w in _watches) _quietCard(context, w, w.id == selected?.id),
                      if (_watches.any((w) => w.hasLog))
                        Padding(
                          padding: const EdgeInsets.fromLTRB(4, 6, 4, 0),
                          child: Text(
                            'Show log reads the log file on the device. It cannot show output that is only printed to '
                            'a terminal, or lines from a log that was rotated away.',
                            key: const Key('watches-not-covered'),
                            style: TextStyle(fontSize: 12.5, height: 1.45, color: p.muted),
                          ),
                        ),
                    ],
                  ),
                ),
              ),
              if (selected != null)
                Container(
                  width: 380,
                  decoration: BoxDecoration(
                    color: d.grouped,
                    border: Border(left: BorderSide(color: d.hairline)),
                  ),
                  child: ListView(
                    key: ValueKey('watch-pane-${selected.id}'),
                    padding: const EdgeInsets.fromLTRB(22, 24, 22, 24),
                    children: _quietPane(context, selected),
                  ),
                ),
            ],
          ),
        ),
      ],
    );
  }

  Widget _quietCard(BuildContext context, WatchView w, bool selected) {
    final d = context.design;
    final p = context.pai;
    final (label, color) = quietWatchState(context, w);
    final (glyph, tile) = _watchTile(w);
    return Padding(
      padding: const EdgeInsets.only(bottom: 14),
      child: Material(
        color: d.raised,
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(12),
          side: BorderSide(color: selected ? d.accent : d.hairline),
        ),
        clipBehavior: Clip.antiAlias,
        child: InkWell(
          key: Key('watch-${w.id}'),
          hoverColor: d.field,
          onTap: () => _set(() => _quietSelectedId = w.id),
          child: Padding(
            padding: const EdgeInsets.fromLTRB(16, 14, 16, 14),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Row(
                  children: [
                    PaiTile(glyph, color: tile),
                    const SizedBox(width: 12),
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(
                            w.name,
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis,
                            style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: p.strong),
                          ),
                          Text(
                            _where(w),
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis,
                            style: TextStyle(fontSize: 13, color: p.muted),
                          ),
                        ],
                      ),
                    ),
                    const SizedBox(width: 10),
                    _watchPill(context, label, color, key: Key('watch-status-${w.id}')),
                  ],
                ),
                if (w.summary.isNotEmpty) ...[
                  const SizedBox(height: 10),
                  Text(
                    w.summary,
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(fontSize: 13, height: 1.4, color: p.muted),
                  ),
                ],
              ],
            ),
          ),
        ),
      ),
    );
  }

  /// The selected watch: facts, its log, the failure-context switch and the actions (also the phone's card body).
  List<Widget> _quietPane(BuildContext context, WatchView w) {
    final d = context.design;
    final p = context.pai;
    final (label, color) = quietWatchState(context, w);
    Widget fact(String name, String value, {Color? valueColor}) => Expanded(
      child: Container(
        padding: const EdgeInsets.fromLTRB(12, 10, 12, 10),
        decoration: BoxDecoration(
          color: d.raised,
          borderRadius: BorderRadius.circular(10),
          border: Border.all(color: d.hairline),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(name, style: TextStyle(fontSize: 12.5, color: p.muted)),
            const SizedBox(height: 2),
            Text(
              value,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(fontSize: 16, fontWeight: FontWeight.w700, color: valueColor ?? p.strong),
            ),
          ],
        ),
      ),
    );
    final running = _running(w);
    final started = w.createdAt == null ? '—' : _when(w.createdAt!).substring(11);
    return [
      Text(
        w.name,
        style: TextStyle(fontSize: 18, fontWeight: FontWeight.w700, color: p.strong),
      ),
      const SizedBox(height: 2),
      Text(_where(w), style: TextStyle(fontSize: 13, color: p.muted)),
      const SizedBox(height: 14),
      Row(
        children: [
          fact('State', label, valueColor: color),
          const SizedBox(width: 8),
          fact(running != null ? 'Running for' : 'Started', running ?? started),
        ],
      ),
      const SizedBox(height: 8),
      Row(
        children: [
          fact('Device', _deviceName(w.deviceId)),
          const SizedBox(width: 8),
          fact('Watching', w.processName ?? (w.hasLog ? w.logPath!.split('/').last : '—')),
        ],
      ),
      if (w.summary.isNotEmpty) ...[
        const SizedBox(height: 16),
        Text(
          'What the device last said',
          style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: p.muted),
        ),
        const SizedBox(height: 6),
        Container(
          key: Key('watch-summary-${w.id}'),
          width: double.infinity,
          padding: const EdgeInsets.all(12),
          decoration: BoxDecoration(color: const Color(0xFF111114), borderRadius: BorderRadius.circular(10)),
          child: Text(w.summary, style: PaiText.mono(size: 12.5, color: const Color(0xFFE8E8EA)).copyWith(height: 1.5)),
        ),
      ],
      if (w.hasLog) ...[
        const SizedBox(height: 10),
        PaiPillButton(
          key: Key('show-log-${w.id}'),
          label: w.isRunning ? 'Show log (live)' : 'Show log',
          glyph: PaiGlyphs.terminal,
          filled: false,
          outlined: true,
          expand: true,
          radius: 8,
          height: 34,
          onPressed: () => _showLog(w),
        ),
      ],
      if (w.isRunning && w.hasLog) ...[const SizedBox(height: 16), _contextSwitch(context, w)],
      if (!w.isRunning && w.hasSavedContext) ...[
        const SizedBox(height: 10),
        PaiPillButton(
          key: Key('saved-lines-${w.id}'),
          label: 'Last lines before it failed',
          filled: false,
          outlined: true,
          expand: true,
          radius: 8,
          height: 34,
          onPressed: () => _showSaved(w),
        ),
      ],
      const SizedBox(height: 16),
      OutlinedButton(
        key: Key(w.isRunning ? 'stop-${w.id}' : 'remove-${w.id}'),
        style: OutlinedButton.styleFrom(
          minimumSize: const Size.fromHeight(34),
          backgroundColor: d.raised,
          side: BorderSide(color: d.hairlineStrong),
          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
        ),
        onPressed: w.isRunning
            ? () => _act(() => widget.api.stop(w.id), 'Could not stop that watch.')
            : () => _quietRemove(w),
        child: Text(
          w.isRunning ? 'Stop watching' : 'Remove',
          style: TextStyle(fontSize: 13.5, fontWeight: FontWeight.w600, color: p.red),
        ),
      ),
    ];
  }

  Widget _contextSwitch(BuildContext context, WatchView w) {
    final d = context.design;
    final p = context.pai;
    return Container(
      padding: const EdgeInsets.fromLTRB(14, 12, 10, 12),
      decoration: BoxDecoration(
        color: d.raised,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: d.hairline),
      ),
      child: Row(
        children: [
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  'Keep the last log lines if it fails',
                  style: TextStyle(fontSize: 14, fontWeight: FontWeight.w600, color: p.strong),
                ),
                const SizedBox(height: 2),
                Text(
                  'The last ${w.contextLines} lines are copied to the server with secrets blanked, shown only to you '
                  'and deleted after a while. Off by default.',
                  key: Key('context-consent-${w.id}'),
                  style: TextStyle(fontSize: 12.5, height: 1.4, color: p.muted),
                ),
              ],
            ),
          ),
          const SizedBox(width: 10),
          PaiSwitch(
            key: Key('context-switch-${w.id}'),
            value: w.contextEnabled,
            onChanged: (on) => _toggleContext(w, on),
            label: 'Keep the last log lines if it fails',
          ),
        ],
      ),
    );
  }

  // ------------------------------------------------------------------ phone

  Widget _quietPhone(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final canPop = Navigator.of(context).canPop();
    final selected = _quietSelected;
    final others = _watches.where((w) => w.id != selected?.id).toList();
    final message = _quietMessage(context);
    return RefreshIndicator(
      onRefresh: _load,
      child: ListView(
        key: const Key('watches-list'),
        padding: const EdgeInsets.fromLTRB(20, 0, 20, 28),
        children: [
          Row(
            children: [
              if (canPop)
                Semantics(
                  button: true,
                  label: 'Back to More',
                  excludeSemantics: true,
                  child: InkWell(
                    key: const Key('watches-back'),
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
                            'More',
                            style: TextStyle(fontSize: 16, fontWeight: FontWeight.w500, color: d.accentText),
                          ),
                        ],
                      ),
                    ),
                  ),
                )
              else
                const SizedBox(height: 44),
              const Spacer(),
              PaiIconButton(glyph: PaiGlyphs.refresh, tooltip: 'Refresh', onPressed: _load),
            ],
          ),
          const PaiLargeTitle('Watches'),
          const SizedBox(height: 14),
          ?message,
          if (selected != null) _phoneCard(context, selected),
          if (others.isNotEmpty) ...[
            Padding(
              padding: const EdgeInsets.fromLTRB(16, 20, 16, 7),
              child: Text(
                'Other watches',
                style: TextStyle(fontSize: 13, fontWeight: FontWeight.w500, color: p.muted),
              ),
            ),
            PaiGroup(
              children: [
                for (final w in others)
                  () {
                    final (label, color) = quietWatchState(context, w);
                    final (glyph, tile) = _watchTile(w);
                    return PaiRow(
                      key: Key('watch-${w.id}'),
                      title: w.name,
                      strong: true,
                      subtitle: w.summary.isNotEmpty ? '${_deviceName(w.deviceId)} · ${w.summary}' : _where(w),
                      leading: PaiTile(glyph, color: tile, size: 32),
                      trailing: _watchPill(context, label, color, dot: false, key: Key('watch-status-${w.id}')),
                      onTap: () => _set(() => _quietSelectedId = w.id),
                    );
                  }(),
              ],
            ),
          ],
          if (_watches.isNotEmpty)
            Padding(
              padding: const EdgeInsets.fromLTRB(16, 14, 16, 0),
              child: Text(
                'The device checks the job itself, so nothing runs on the server while the job is quiet. You get a '
                'notification when it finishes, fails or gets stuck.',
                style: TextStyle(fontSize: 13, height: 1.45, color: p.muted),
              ),
            ),
        ],
      ),
    );
  }

  Widget _phoneCard(BuildContext context, WatchView w) {
    final d = context.design;
    final p = context.pai;
    final (label, color) = quietWatchState(context, w);
    final (glyph, tile) = _watchTile(w);
    final running = _running(w);
    return Container(
      key: ValueKey('watch-pane-${w.id}'),
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: d.raised,
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: d.hairline),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            children: [
              PaiTile(glyph, color: tile, size: 40),
              const SizedBox(width: 12),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      w.name,
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: TextStyle(fontSize: 17, fontWeight: FontWeight.w600, color: p.strong),
                    ),
                    Text(
                      [_deviceName(w.deviceId), ?running].join(' · '),
                      style: TextStyle(fontSize: 13, color: p.muted),
                    ),
                  ],
                ),
              ),
              _watchPill(context, label, color, dot: false, key: Key('watch-status-${w.id}')),
            ],
          ),
          if (w.summary.isNotEmpty) ...[
            const SizedBox(height: 12),
            Container(
              key: Key('watch-summary-${w.id}'),
              padding: const EdgeInsets.all(12),
              decoration: BoxDecoration(color: const Color(0xFF111114), borderRadius: BorderRadius.circular(10)),
              child: Text(
                w.summary,
                style: PaiText.mono(size: 12.5, color: const Color(0xFFE8E8EA)).copyWith(height: 1.55),
              ),
            ),
          ],
          if (w.hasLog || !w.isRunning) ...[
            const SizedBox(height: 10),
            Wrap(
              spacing: 8,
              runSpacing: 8,
              children: [
                if (w.hasLog)
                  PaiPillButton(
                    key: Key('show-log-${w.id}'),
                    label: w.isRunning ? 'Show log (live)' : 'Show log',
                    filled: false,
                    outlined: true,
                    radius: 10,
                    height: 36,
                    onPressed: () => _showLog(w),
                  ),
                if (!w.isRunning && w.hasSavedContext)
                  PaiPillButton(
                    key: Key('saved-lines-${w.id}'),
                    label: 'Saved lines',
                    filled: false,
                    outlined: true,
                    radius: 10,
                    height: 36,
                    onPressed: () => _showSaved(w),
                  ),
              ],
            ),
          ],
          if (w.isRunning && w.hasLog) ...[
            const SizedBox(height: 12),
            Row(
              children: [
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        'Keep the last log lines if it fails',
                        style: TextStyle(fontSize: 16, fontWeight: FontWeight.w500, color: p.strong),
                      ),
                      Text(
                        'Only you can read them, for a while',
                        key: Key('context-consent-${w.id}'),
                        style: TextStyle(fontSize: 13, color: p.muted),
                      ),
                    ],
                  ),
                ),
                PaiSwitch(
                  key: Key('context-switch-${w.id}'),
                  value: w.contextEnabled,
                  onChanged: (on) => _toggleContext(w, on),
                  label: 'Keep the last log lines if it fails',
                ),
              ],
            ),
          ],
          const SizedBox(height: 12),
          Divider(height: 1, color: d.hairline),
          Align(
            alignment: Alignment.center,
            child: TextButton(
              key: Key(w.isRunning ? 'stop-${w.id}' : 'remove-${w.id}'),
              onPressed: w.isRunning
                  ? () => _act(() => widget.api.stop(w.id), 'Could not stop that watch.')
                  : () => _quietRemove(w),
              child: Text(
                w.isRunning ? 'Stop watching' : 'Remove',
                style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: p.red),
              ),
            ),
          ),
        ],
      ),
    );
  }
}
