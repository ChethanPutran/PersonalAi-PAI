part of 'transfers_screen.dart';

// The quiet look's Transfers (boards Transfers and PhoneTransfers, PAI-FE-011). Desktop: what is moving (progress,
// speed, time left, Cancel) and what moved earlier, with the "Send a file" form beside them. Phone: the same groups as
// rows with a status pill, Cancel all, and the form as a page in the tab. Sending posts the same /transfers request
// as the HUD card (it asks for approval first on the server); cancelling goes through TransferTracker.cancel.

String _quietRoute(Map<String, dynamic> t) => '${t['from_name'] ?? 'a device'} → ${t['to_name'] ?? 'a device'}';

/// The status word for a transfer and its colour.
(String, Color) _quietTransferState(BuildContext context, Map<String, dynamic> t) {
  final p = context.pai;
  final percent = (t['percent'] as num?)?.toDouble();
  return switch (t['status']?.toString() ?? '') {
    'requested' => ('Starting', p.muted),
    'uploading' ||
    'downloading' => (percent == null ? 'Moving' : '${percent.toStringAsFixed(0)}%', context.design.accentText),
    'ready' => ('Waiting for ${t['to_name'] ?? 'the device'}', p.amber),
    'paused' => ('Paused', p.amber),
    'done' => ('Done', p.green),
    'failed' => ('Failed', p.red),
    'cancelled' => ('Cancelled', p.muted),
    'expired' => ('Expired', p.muted),
    final s => (s, p.muted),
  };
}

extension _QuietTransfers on _TransfersScreenState {
  SendFileCard _quietSendCard(BuildContext context, {VoidCallback? onSent}) => SendFileCard(
    api: widget.tracker.api,
    devices: widget.devices!,
    thisDeviceId: widget.thisDeviceId,
    pickFile:
        widget.pickFile ??
        (widget.policy != null ? () => showAccessibleFilePicker(context, policy: widget.policy!) : browseForFile),
    policy: widget.policy,
    onStarted: () async {
      await widget.tracker.refresh();
      onSent?.call();
    },
  );

  Future<void> _quietCancelAll(List<Map<String, dynamic>> active) async {
    final sure = await showQuietConfirm(
      context,
      eyebrow: 'Transfers · Cancel all',
      title: 'Cancel every transfer?',
      message:
          '${active.length} file${active.length == 1 ? '' : 's'} will stop moving. Parts already sent are thrown away.',
      confirmLabel: 'Cancel all',
      cancelLabel: 'Keep them',
      confirmKey: const Key('cancel-all-confirm'),
    );
    if (sure != true) return;
    for (final t in active) {
      await _cancel(t['id'].toString());
    }
  }

  /// Phone: "Pause all" while anything is moving, "Resume all" once everything is paused.
  Widget _quietPauseAll(BuildContext context, List<Map<String, dynamic>> active) {
    final d = context.design;
    final p = context.pai;
    final running = [
      for (final t in active)
        if (t['status'] != 'paused') t,
    ];
    final resume = running.isEmpty;
    return SizedBox(
      height: 44,
      child: OutlinedButton(
        key: Key(resume ? 'resume-all' : 'pause-all'),
        style: OutlinedButton.styleFrom(
          backgroundColor: d.raised,
          side: BorderSide(color: d.hairline),
          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
        ),
        onPressed: () async {
          for (final t in resume ? active : running) {
            await _pauseOrResume(t['id'].toString(), resume: resume);
          }
        },
        child: Text(
          resume ? 'Resume all' : 'Pause all',
          style: TextStyle(fontSize: 16, fontWeight: FontWeight.w600, color: p.strong),
        ),
      ),
    );
  }

  /// Boards SendFile / PhoneSendFile: the file, the device it goes to and Send in one dialog (a sheet on a phone).
  /// Same request as the form (`POST /transfers`); the user's own choices are the approval, as there.
  Future<void> _quietSendDialog() async {
    final policy = widget.policy;
    if (policy == null) return;
    final me = widget.thisDeviceId;
    final devices = widget.devices?.call() ?? const <DeviceInfo>[];
    final fromName = [
      for (final d in devices)
        if (d.id == me) d.name,
    ].firstOrNull;
    final phone = paiIsPhone(context);
    await showAccessibleFilePicker(
      context,
      policy: policy,
      lister: widget.lister,
      send: SendChoice(
        fromName: fromName ?? 'This device',
        targets: [
          for (final d in devices)
            if (d.id != me && d.connected) (d.id, d.name),
        ],
        onSend: (file, to) async {
          try {
            await widget.tracker.api.post('/transfers', {'to_device': to, 'path': file.path});
            await widget.tracker.refresh();
            return null;
          } on ApiException catch (e) {
            final detail = e.body is Map ? (e.body as Map)['detail'] : null;
            return detail?.toString() ?? 'Could not start the transfer (${e.statusCode}).';
          } catch (e) {
            return 'Could not start the transfer: $e';
          }
        },
        onGet: phone ? _quietOpenSendPage : null,
        thisDeviceId: me,
        // Another device may be the source too: the user types the file's path there (the Transfers form's Get).
        sources: [
          for (final d in devices)
            if (d.id != me && d.connected) (d.id, d.name),
        ],
        loadFolders: (id) async {
          final device = [
            for (final d in devices)
              if (d.id == id) d,
          ].firstOrNull;
          return device == null ? FolderAccess.unknown : fetchFolderAccess(widget.tracker.api, device);
        },
        onSendFrom: (from, path, to) async {
          try {
            await widget.tracker.api.post('/transfers', {'from_device': from, 'to_device': to, 'path': path});
            await widget.tracker.refresh();
            return null;
          } on ApiException catch (e) {
            final detail = e.body is Map ? (e.body as Map)['detail'] : null;
            return detail?.toString() ?? 'Could not start the transfer (${e.statusCode}).';
          } catch (e) {
            return 'Could not start the transfer: $e';
          }
        },
      ),
    );
  }

  void _quietOpenSendPage() => Navigator.of(context).push(
    MaterialPageRoute<void>(
      builder: (pageContext) => Scaffold(
        backgroundColor: pageContext.design.grouped,
        body: SafeArea(
          bottom: false,
          child: ListView(
            padding: const EdgeInsets.fromLTRB(20, 0, 20, 40),
            children: [
              Align(
                alignment: Alignment.centerLeft,
                child: _QuietTransfersBack(
                  label: 'Transfers',
                  keyName: 'send-back',
                  onTap: () => Navigator.of(pageContext).maybePop(),
                ),
              ),
              const SizedBox(height: 8),
              _quietSendCard(pageContext, onSent: () => Navigator.of(pageContext).maybePop()),
            ],
          ),
        ),
      ),
    ),
  );

  List<Map<String, dynamic>> _quietHistory(List<Map<String, dynamic>> past) => [
    for (final t in past)
      if (switch (_filter) {
        HistoryFilter.all => true,
        HistoryFilter.sent => transferDirection(t, widget.thisDeviceId) == 'Sent',
        HistoryFilter.received => transferDirection(t, widget.thisDeviceId) == 'Received',
        HistoryFilter.failed => _failedLike(t['status']?.toString() ?? ''),
      })
        t,
  ];

  Widget _quietBuild(BuildContext context) {
    final all = widget.tracker.transfers;
    final active = [
      for (final t in all)
        if (kActiveTransferStatuses.contains(t['status'])) t,
    ];
    final past = [
      for (final t in all)
        if (!kActiveTransferStatuses.contains(t['status'])) t,
    ];
    return paiIsPhone(context) ? _quietPhone(context, all, active, past) : _quietDesktop(context, all, active, past);
  }

  Widget _quietHeading(BuildContext context, String title, {Widget? trailing, double left = 4}) => Padding(
    padding: EdgeInsets.fromLTRB(left, 18, 4, 8),
    child: Row(
      children: [
        Expanded(
          child: Text(
            title,
            style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: context.pai.muted),
          ),
        ),
        ?trailing,
      ],
    ),
  );

  Widget _quietFilters(BuildContext context) => PaiSegments<HistoryFilter>(
    items: [
      for (final f in HistoryFilter.values)
        (
          f,
          switch (f) {
            HistoryFilter.all => 'All',
            HistoryFilter.sent => 'Sent',
            HistoryFilter.received => 'Received',
            HistoryFilter.failed => 'Failed',
          },
          Key('history-filter-${f.name}'),
        ),
    ],
    value: _filter,
    onChanged: (f) => _set(() => _filter = f),
  );

  Widget _quietEmpty(BuildContext context) => Text(
    'No transfers yet. Send a file, or ask PAI: “send model.bin from my server to my phone”.',
    key: const Key('transfers-empty'),
    style: TextStyle(fontSize: 13.5, height: 1.45, color: context.pai.muted),
  );

  Widget _quietDesktop(
    BuildContext context,
    List<Map<String, dynamic>> all,
    List<Map<String, dynamic>> active,
    List<Map<String, dynamic>> past,
  ) {
    final d = context.design;
    final p = context.pai;
    final shown = _quietHistory(past);
    final canSend = widget.devices != null;
    return Scaffold(
      backgroundColor: d.base,
      body: SafeArea(
        bottom: false,
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Container(
              height: 52,
              padding: const EdgeInsets.symmetric(horizontal: 20),
              decoration: BoxDecoration(
                border: Border(bottom: BorderSide(color: d.hairline)),
              ),
              child: Row(
                children: [
                  Expanded(
                    child: Text(
                      'Transfers',
                      style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: p.strong),
                    ),
                  ),
                  if (canSend)
                    PaiPillButton(
                      key: const Key('transfers-send-toggle'),
                      label: 'Send a file',
                      glyph: PaiGlyphs.plus,
                      radius: 8,
                      height: 30,
                      // The board's dialog when this device's folder rules are known; else the form beside.
                      onPressed: widget.policy != null
                          ? () => unawaited(_quietSendDialog())
                          : () => _set(() => _quietSendOpen = !_quietSendOpen),
                    ),
                ],
              ),
            ),
            Expanded(
              child: Row(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  Expanded(
                    child: ListView(
                      key: const Key('transfers-list'),
                      padding: const EdgeInsets.fromLTRB(32, 32, 32, 32),
                      children: [
                        const PaiLargeTitle(
                          'Transfers',
                          subtitle:
                              'Files moving between your devices, in checked pieces that resume after a dropped '
                              'connection.',
                        ),
                        if (all.isEmpty) ...[const SizedBox(height: 16), _quietEmpty(context)],
                        if (active.isNotEmpty) ...[
                          _quietHeading(context, 'In progress'),
                          _quietGroup(context, [for (final t in active) _quietActive(context, t)]),
                        ],
                        if (past.isNotEmpty) ...[
                          _quietHeading(context, 'Earlier', trailing: _quietFilters(context)),
                          if (shown.isEmpty)
                            Padding(
                              padding: const EdgeInsets.all(4),
                              child: Text(
                                'Nothing matches this filter.',
                                key: const Key('history-empty'),
                                style: TextStyle(fontSize: 13, color: p.muted),
                              ),
                            )
                          else
                            _quietGroup(context, [for (final t in shown) _quietPast(context, t)]),
                        ],
                      ],
                    ),
                  ),
                  if (canSend && _quietSendOpen)
                    Container(
                      width: 340,
                      decoration: BoxDecoration(
                        border: Border(left: BorderSide(color: d.hairline)),
                      ),
                      child: ListView(
                        padding: const EdgeInsets.fromLTRB(22, 26, 22, 22),
                        children: [_quietSendCard(context)],
                      ),
                    ),
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _quietGroup(BuildContext context, List<Widget> rows) {
    final d = context.design;
    return Container(
      decoration: BoxDecoration(
        color: paiIsPhone(context) ? d.raised : d.grouped,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: d.hairline),
      ),
      child: Column(
        children: [
          for (var i = 0; i < rows.length; i++) ...[
            if (i > 0) Divider(height: 1, thickness: 1, indent: 54, color: d.hairline),
            rows[i],
          ],
        ],
      ),
    );
  }

  Widget _quietActive(BuildContext context, Map<String, dynamic> t) {
    final d = context.design;
    final p = context.pai;
    final phone = paiIsPhone(context);
    final id = t['id'].toString();
    final percent = (t['percent'] as num?)?.toDouble();
    final speed = t['speed_bps'] as num?;
    final eta = t['eta_seconds'] as num?;
    final elapsed = t['elapsed_seconds'] as num?;
    final size = t['size'] as num?;
    final (state, color) = _quietTransferState(context, t);
    final moving = t['status'] == 'uploading' || t['status'] == 'downloading';
    final paused = t['status'] == 'paused';
    final details = paused
        ? <String>[
            if (phone && size != null && percent != null) bytesOf(size * percent / 100, size),
            phone ? 'paused by you' : 'Paused, resumes where it stopped',
          ]
        : <String>[
            if (phone && size != null && percent != null) bytesOf(size * percent / 100, size),
            if (speed != null && !phone) '${formatBytes(speed)}/s',
            if (eta != null) phone ? '${formatDuration(eta)} left' : 'about ${formatDuration(eta)} left',
            if (elapsed != null && !phone) '${formatDuration(elapsed)} so far',
            if (!moving) state,
          ];
    final bar = ClipRRect(
      borderRadius: BorderRadius.circular(3),
      child: LinearProgressIndicator(
        key: const Key('transfer-progress'),
        value: percent == null ? null : percent / 100,
        minHeight: phone ? 4 : 5,
        color: paused ? (phone ? p.amber : p.faint) : d.accent,
        backgroundColor: d.field,
      ),
    );
    final head = [_quietRoute(t), if (!phone && size != null) formatBytes(size)].join(' · ');
    return Padding(
      key: Key('transfer-$id'),
      padding: const EdgeInsets.fromLTRB(14, 12, 14, 12),
      child: Row(
        crossAxisAlignment: phone ? CrossAxisAlignment.center : CrossAxisAlignment.start,
        children: [
          const PaiTile(PaiGlyphs.transfers, color: PaiTileColors.blue),
          const SizedBox(width: 12),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Row(
                  children: [
                    Expanded(
                      child: Text(
                        t['filename']?.toString() ?? 'file',
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(fontSize: phone ? 16 : 14, fontWeight: FontWeight.w600, color: p.strong),
                      ),
                    ),
                    if (!phone && percent != null)
                      Text(
                        '${percent.toStringAsFixed(0)}%',
                        style: TextStyle(fontSize: 13, fontWeight: FontWeight.w700, color: p.strong),
                      ),
                  ],
                ),
                const SizedBox(height: 2),
                Text(head, style: TextStyle(fontSize: 12.5, color: p.muted)),
                const SizedBox(height: 7),
                bar,
                const SizedBox(height: 7),
                Row(
                  children: [
                    Expanded(
                      child: Text(
                        details.join(' · '),
                        key: const Key('transfer-details'),
                        // The phone row is narrow beside its state pill: let it take a second line, never cut it.
                        maxLines: phone ? 2 : 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(fontSize: 12.5, color: p.muted),
                      ),
                    ),
                    if (!phone) ...[
                      OutlinedButton(
                        key: Key(paused ? 'resume-$id' : 'pause-$id'),
                        style: OutlinedButton.styleFrom(
                          minimumSize: const Size(0, 28),
                          tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                          padding: const EdgeInsets.symmetric(horizontal: 12),
                          backgroundColor: d.raised,
                          side: BorderSide(color: d.hairlineStrong),
                          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(7)),
                        ),
                        onPressed: () => unawaited(_pauseOrResume(id, resume: paused)),
                        child: Text(
                          paused ? 'Resume' : 'Pause',
                          style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: p.strong),
                        ),
                      ),
                      const SizedBox(width: 8),
                      OutlinedButton(
                        key: Key('cancel-$id'),
                        style: OutlinedButton.styleFrom(
                          minimumSize: const Size(0, 28),
                          tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                          padding: const EdgeInsets.symmetric(horizontal: 12),
                          backgroundColor: d.raised,
                          side: BorderSide(color: d.hairlineStrong),
                          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(7)),
                        ),
                        onPressed: () => _cancel(id),
                        child: Text(
                          'Cancel',
                          style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: p.red),
                        ),
                      ),
                    ],
                  ],
                ),
              ],
            ),
          ),
          if (phone) ...[
            const SizedBox(width: 10),
            _QuietPill(label: moving || paused ? state : (t['status'] == 'ready' ? 'Waiting' : state), color: color),
          ],
        ],
      ),
    );
  }

  Widget _quietPast(BuildContext context, Map<String, dynamic> t) {
    final p = context.pai;
    final phone = paiIsPhone(context);
    final status = t['status']?.toString() ?? '';
    final (state, color) = _quietTransferState(context, t);
    final size = t['size'] as num?;
    final detail = <String>[
      _quietRoute(t),
      if (status == 'failed' && t['error'] != null)
        t['error'].toString()
      else if (size != null)
        [
          formatBytes(size),
          if (!phone && status == 'done' && t['saved_as'] != null) 'saved as ${t['saved_as']}',
        ].join(', '),
    ].join(' · ');
    final (glyph, tile) = switch (status) {
      'done' => (PaiGlyphs.check, PaiTileColors.green),
      'failed' => (PaiGlyphs.warning, PaiTileColors.red),
      _ => (PaiGlyphs.close, PaiTileColors.grey),
    };
    return Padding(
      key: Key('transfer-${t['id']}'),
      padding: const EdgeInsets.fromLTRB(14, 10, 14, 10),
      child: Row(
        children: [
          PaiTile(glyph, color: tile),
          const SizedBox(width: 12),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  t['filename']?.toString() ?? 'file',
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(fontSize: phone ? 16 : 14, fontWeight: FontWeight.w600, color: p.strong),
                ),
                Text(
                  detail,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(fontSize: 12.5, color: p.muted),
                ),
              ],
            ),
          ),
          const SizedBox(width: 10),
          if (phone)
            _QuietPill(label: state, color: color)
          else
            Text(
              state,
              style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: color),
            ),
        ],
      ),
    );
  }

  Widget _quietPhone(
    BuildContext context,
    List<Map<String, dynamic>> all,
    List<Map<String, dynamic>> active,
    List<Map<String, dynamic>> past,
  ) {
    final d = context.design;
    final p = context.pai;
    final canPop = Navigator.of(context).canPop();
    final shown = _quietHistory(past);
    return Scaffold(
      backgroundColor: d.grouped,
      body: SafeArea(
        bottom: false,
        child: ListView(
          key: const Key('transfers-list'),
          padding: const EdgeInsets.fromLTRB(20, 0, 20, 110),
          children: [
            Row(
              children: [
                if (canPop)
                  _QuietTransfersBack(
                    label: 'More',
                    keyName: 'transfers-back',
                    onTap: () => Navigator.of(context).maybePop(),
                  )
                else
                  const SizedBox(height: 44),
                const Spacer(),
                if (widget.devices != null)
                  Tooltip(
                    message: 'Send a file',
                    child: InkResponse(
                      key: const Key('transfers-send-toggle'),
                      radius: 22,
                      // The board's sheet when this device's folder rules are known; else the form as a page.
                      onTap: widget.policy != null ? () => unawaited(_quietSendDialog()) : _quietOpenSendPage,
                      child: SizedBox(
                        width: 44,
                        height: 44,
                        child: Center(child: PaiIcon(PaiGlyphs.send, size: 21, color: d.accentText)),
                      ),
                    ),
                  ),
              ],
            ),
            const SizedBox(height: 14),
            const PaiLargeTitle('Transfers'),
            if (all.isEmpty) ...[const SizedBox(height: 16), _quietEmpty(context)],
            if (active.isNotEmpty) ...[
              _quietHeading(context, 'In progress', left: 16),
              _quietGroup(context, [for (final t in active) _quietActive(context, t)]),
              const SizedBox(height: 12),
              Row(
                children: [
                  Expanded(child: _quietPauseAll(context, active)),
                  const SizedBox(width: 8),
                  Expanded(
                    child: SizedBox(
                      height: 44,
                      child: OutlinedButton(
                        key: const Key('cancel-all'),
                        style: OutlinedButton.styleFrom(
                          backgroundColor: d.raised,
                          side: BorderSide(color: d.hairline),
                          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
                        ),
                        onPressed: () => unawaited(_quietCancelAll(active)),
                        child: Text(
                          'Cancel all',
                          style: TextStyle(fontSize: 16, fontWeight: FontWeight.w600, color: p.red),
                        ),
                      ),
                    ),
                  ),
                ],
              ),
            ],
            if (past.isNotEmpty) ...[
              _quietHeading(context, 'Earlier', left: 16),
              Padding(padding: const EdgeInsets.only(bottom: 10), child: _quietFilters(context)),
              if (shown.isEmpty)
                Padding(
                  padding: const EdgeInsets.all(4),
                  child: Text(
                    'Nothing matches this filter.',
                    key: const Key('history-empty'),
                    style: TextStyle(fontSize: 13, color: p.muted),
                  ),
                )
              else
                _quietGroup(context, [for (final t in shown) _quietPast(context, t)]),
            ],
            if (all.isNotEmpty)
              Padding(
                padding: const EdgeInsets.fromLTRB(16, 12, 16, 0),
                child: Text(
                  'Files arrive in each device’s allowed folders, never overwrite anything, and you approve every '
                  'send first.',
                  style: TextStyle(fontSize: 13, height: 1.45, color: p.muted),
                ),
              ),
          ],
        ),
      ),
    );
  }
}

/// A tinted status pill (the phone board's "64%", "Done", "Failed").
class _QuietPill extends StatelessWidget {
  const _QuietPill({required this.label, required this.color});
  final String label;
  final Color color;

  @override
  Widget build(BuildContext context) => Container(
    padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 4),
    decoration: BoxDecoration(color: color.withValues(alpha: 0.14), borderRadius: BorderRadius.circular(20)),
    child: Text(
      label,
      style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w700, color: color),
    ),
  );
}

class _QuietTransfersBack extends StatelessWidget {
  const _QuietTransfersBack({required this.label, required this.keyName, required this.onTap});
  final String label;
  final String keyName;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    return Semantics(
      button: true,
      label: 'Back to $label',
      excludeSemantics: true,
      child: InkWell(
        key: Key(keyName),
        borderRadius: BorderRadius.circular(8),
        onTap: onTap,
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

/// The quiet "Send a file" form: From (this device sends; another device means "get it from there"), File, To and
/// Save in as grouped rows, the approval note and Send. State and requests are the HUD card's.
extension _QuietSendForm on _SendFileCardState {
  Widget _quietDropdown<T>({
    required Key key,
    required T? value,
    required List<DropdownMenuItem<T>> items,
    required ValueChanged<T?>? onChanged,
    String? hint,
  }) {
    final p = context.pai;
    return DropdownButtonHideUnderline(
      child: DropdownButton<T>(
        key: key,
        value: value,
        isDense: true,
        isExpanded: true,
        hint: hint == null ? null : Text(hint, style: TextStyle(fontSize: 13.5, color: p.faint)),
        icon: PaiIcon(PaiGlyphs.chevronDown, size: 14, color: p.strong),
        style: (Theme.of(context).textTheme.bodyMedium ?? const TextStyle()).copyWith(
          fontSize: 13.5,
          fontWeight: FontWeight.w600,
          color: p.strong,
        ),
        items: items,
        onChanged: onChanged,
      ),
    );
  }

  Widget _quietFormRow(String label, Widget value, {bool last = false}) {
    final d = context.design;
    final p = context.pai;
    return Container(
      constraints: const BoxConstraints(minHeight: 44),
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 6),
      decoration: BoxDecoration(
        border: last ? null : Border(bottom: BorderSide(color: d.hairline)),
      ),
      child: Row(
        children: [
          SizedBox(
            width: 72,
            child: Text(label, style: TextStyle(fontSize: 13.5, color: p.muted)),
          ),
          Expanded(child: value),
        ],
      ),
    );
  }

  Widget _quietForm(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final phone = paiIsPhone(context);
    final me = _thisDevice;
    final devices = widget.devices();
    final others = [
      for (final x in devices)
        if (x.id != widget.thisDeviceId) x,
    ];
    final ready = _pull
        ? _target != null &&
              _remoteCtl.text.trim().isNotEmpty &&
              _remoteProblem == null &&
              !_sending &&
              _destProblem == null
        : _file != null && _target != null && !_sending && _destProblem == null;
    final from = _pull ? _target : widget.thisDeviceId;
    String label(DeviceInfo x) => x.connected ? x.name : '${x.name} (offline)';
    final plain = InputDecoration(
      isDense: true,
      contentPadding: EdgeInsets.zero,
      filled: false,
      border: InputBorder.none,
      enabledBorder: InputBorder.none,
      focusedBorder: InputBorder.none,
      hintStyle: PaiText.mono(size: 13, color: p.faint),
    );

    final rows = <Widget>[
      _quietFormRow(
        'From',
        _quietDropdown<String>(
          key: const Key('send-from'),
          value: from,
          hint: 'Choose a device',
          items: [
            if (me != null) DropdownMenuItem(value: me.id, child: Text('${me.name} (this device)')),
            for (final x in others) DropdownMenuItem(value: x.id, enabled: x.connected, child: Text(label(x))),
          ],
          onChanged: _sending
              ? null
              : (v) {
                  if (v == null) return;
                  if (v == widget.thisDeviceId) {
                    unawaited(_setPull(false));
                  } else {
                    unawaited(_setPull(true));
                    unawaited(_chooseTarget(v));
                  }
                },
        ),
      ),
      _quietFormRow(
        'File',
        _pull
            ? TextField(
                key: const Key('get-remote-path'),
                controller: _remoteCtl,
                enabled: !_sending,
                onChanged: (_) => _set(() {}),
                style: PaiText.mono(size: 13, color: p.strong),
                decoration: plain.copyWith(hintText: '~/Documents/report.pdf'),
              )
            : InkWell(
                key: const Key('send-browse'),
                onTap: _sending ? null : _browse,
                child: Padding(
                  padding: const EdgeInsets.symmetric(vertical: 4),
                  child: Text(
                    _file == null ? 'Choose a file…' : '${_file!.name} · ${formatBytes(_file!.size)}',
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: _file == null
                        ? TextStyle(fontSize: 13.5, color: d.accentText)
                        : PaiText.mono(size: 13, color: p.strong),
                  ),
                ),
              ),
      ),
      _quietFormRow(
        'To',
        _pull
            ? Text(
                me == null ? 'This device' : me.name,
                style: TextStyle(fontSize: 13.5, fontWeight: FontWeight.w600, color: p.strong),
              )
            : _quietDropdown<String>(
                key: const Key('send-to'),
                value: _target,
                hint: others.isEmpty ? 'No other devices yet' : 'Choose a device',
                items: [
                  for (final x in others) DropdownMenuItem(value: x.id, enabled: x.connected, child: Text(label(x))),
                ],
                onChanged: _sending || others.isEmpty
                    ? null
                    : (v) {
                        if (v != null) unawaited(_chooseTarget(v));
                      },
              ),
        last: _target == null,
      ),
      if (_target != null)
        _quietFormRow(
          'Save in',
          _quietDropdown<String>(
            key: const Key('send-folder'),
            value: _folder,
            items: _folderItems(),
            onChanged: _sending ? null : (v) => _set(() => _folder = v ?? _kDefaultFolder),
          ),
          last: _folder != _kOtherFolder,
        ),
      if (_target != null && _folder == _kOtherFolder)
        _quietFormRow(
          'Folder',
          TextField(
            key: const Key('send-folder-other'),
            controller: _otherCtl,
            enabled: !_sending,
            onChanged: (_) => _set(() {}),
            style: PaiText.mono(size: 13, color: p.strong),
            decoration: plain.copyWith(hintText: '~/Documents'),
          ),
          last: true,
        ),
    ];
    final problem = _pull && _remoteCtl.text.isNotEmpty
        ? _remoteProblem
        : (_folder == _kOtherFolder && _otherCtl.text.isNotEmpty ? _destProblem : null);

    return Column(
      key: const Key('send-form'),
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Text(
          'Send a file',
          style: TextStyle(fontSize: phone ? 28 : 18, fontWeight: FontWeight.w700, color: p.strong),
        ),
        const SizedBox(height: 4),
        Text(
          'Copy one file from one of your devices to another.',
          style: TextStyle(fontSize: phone ? 15 : 13, color: p.muted),
        ),
        const SizedBox(height: 14),
        Container(
          decoration: BoxDecoration(
            color: d.raised,
            borderRadius: BorderRadius.circular(10),
            border: Border.all(color: d.hairline),
          ),
          child: Column(children: rows),
        ),
        if (problem != null || _error != null) ...[
          const SizedBox(height: 8),
          Text(
            _error ?? problem!,
            key: Key(_error != null ? 'send-error' : 'send-problem'),
            style: TextStyle(fontSize: 12.5, height: 1.4, color: p.red),
          ),
        ],
        const SizedBox(height: 14),
        Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            PaiIcon(PaiGlyphs.shield, size: 15, color: d.accentText),
            const SizedBox(width: 10),
            Expanded(
              child: Text(
                'You’ll be asked to approve first. A received file never replaces one that is already there, and is '
                'never made runnable.',
                style: TextStyle(fontSize: 12.5, height: 1.5, color: p.muted),
              ),
            ),
          ],
        ),
        const SizedBox(height: 16),
        PaiPillButton(
          key: const Key('send-go'),
          label: _sending ? 'Starting…' : (_pull ? 'Get' : 'Send'),
          radius: phone ? 12 : 8,
          height: phone ? 46 : 34,
          expand: true,
          onPressed: ready ? () => unawaited(_send()) : null,
        ),
      ],
    );
  }
}
