part of 'cloud_server_section.dart';

// The quiet look of "Cloud server" (boards SettingsCloudServer and PhoneSettingsCloudServer, PAI-FE-011). Without a
// server the create form is the page itself (name, size, auto-stop, the four switches, Create); with one, a card
// with its state and Start/Stop/Output, then auto-stop and this month's server time, the switches and Remove.
// Every action goes through the same CloudServerController as the HUD section and sheet.

class _QuietCloudServer extends StatefulWidget {
  const _QuietCloudServer({required this.controller});
  final CloudServerController controller;

  @override
  State<_QuietCloudServer> createState() => _QuietCloudServerState();
}

class _QuietCloudServerState extends State<_QuietCloudServer> {
  CloudServerController get _c => widget.controller;
  final _name = TextEditingController(text: 'My cloud server');
  final _idle = TextEditingController();
  String? _preset;
  CloudSwitches? _switches;
  bool _creating = false;
  String? _createError;

  @override
  void dispose() {
    _name.dispose();
    _idle.dispose();
    super.dispose();
  }

  /// Fills the form from the server's options the first time they are known (and again after Cancel).
  void _resetForm(CloudServerOptions o) {
    _name.text = 'My cloud server';
    _idle.text = '${o.idleDefault}';
    _preset = o.defaultPreset;
    _switches = o.defaults;
    _createError = null;
  }

  int? _idleMinutes(CloudServerOptions o) {
    final m = int.tryParse(_idle.text.trim());
    if (m == null || m < o.idleMin || m > o.idleMax) return null;
    return m;
  }

  Future<void> _create(CloudServerOptions o) async {
    final idle = _idleMinutes(o);
    if (idle == null || _name.text.trim().isEmpty) return;
    setState(() {
      _creating = true;
      _createError = null;
    });
    final ok = await _c.create(name: _name.text, preset: _preset!, idleTimeoutMinutes: idle, switches: _switches!);
    if (!mounted) return;
    final message = ok ? null : (_c.error ?? 'Could not create the server.');
    if (!ok) _c.clearError(); // shown in the form, not twice
    setState(() {
      _creating = false;
      _createError = message;
    });
  }

  Future<void> _confirmRemove(CloudServer server) async {
    final ok = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('Remove cloud server?'),
        content: Text(
          '"${server.name}" will be deleted together with everything saved on it (files and installed '
          'plugins) and its device entry. This cannot be undone.',
        ),
        actions: [
          TextButton(onPressed: () => Navigator.pop(ctx, false), child: const Text('Cancel')),
          FilledButton(
            key: const Key('cloud-server-remove-confirm'),
            style: FilledButton.styleFrom(backgroundColor: context.pai.red),
            onPressed: () => Navigator.pop(ctx, true),
            child: const Text('Remove'),
          ),
        ],
      ),
    );
    if (ok == true) await _c.remove();
  }

  Future<void> _showLogs() async {
    final text = await _c.logs();
    if (text == null || !mounted) return;
    await showDialog<void>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('Server output'),
        content: SizedBox(
          width: double.maxFinite,
          child: SingleChildScrollView(
            child: SelectableText(
              text.trim().isEmpty ? 'Nothing printed yet.' : text,
              key: const Key('cloud-server-logs'),
              style: const TextStyle(fontFamily: PaiFonts.mono, fontSize: 12),
            ),
          ),
        ),
        actions: [TextButton(onPressed: () => Navigator.pop(ctx), child: const Text('Close'))],
      ),
    );
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: _c,
    builder: (context, _) {
      if (!_c.loaded) {
        return const Padding(padding: EdgeInsets.symmetric(vertical: 16), child: LinearProgressIndicator(minHeight: 2));
      }
      if (!_c.enabled) {
        return const PaiNote('This PAI server does not offer cloud servers.', key: Key('cloud-server-off'));
      }
      final server = _c.server;
      if (server != null) return _serverView(context, server);
      final o = _c.options;
      if (o == null) {
        return PaiNote(
          _c.error ?? 'Could not load the choices for a new server.',
          key: const Key('cloud-server-error'),
          tone: PaiNoteTone.bad,
        );
      }
      if (_preset == null) _resetForm(o);
      return _createForm(context, o);
    },
  );

  // ------------------------------------------------------------------ the create form

  PaiRow _switchRow(String key, String title, String subtitle, bool value, ValueChanged<bool>? onChanged) => PaiRow(
    title: title,
    subtitle: subtitle,
    subtitleLines: 2,
    trailing: PaiSwitch(key: Key(key), value: value, onChanged: onChanged, label: title),
  );

  Widget _createForm(BuildContext context, CloudServerOptions o) {
    final p = context.pai;
    final phone = paiIsPhone(context);
    final sw = _switches!;
    final busy = _creating;
    void setSw(CloudSwitches next) => setState(() => _switches = next);
    final idleOk = _idleMinutes(o) != null;
    final presets = o.presets.keys.toList();
    String cap(String s) => s.isEmpty ? s : s[0].toUpperCase() + s.substring(1);

    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        const PaiGroupLabel('New cloud server'),
        PaiGroup(
          dividerIndent: 14,
          children: [
            PaiFieldRow(
              title: 'Name',
              field: PaiTextBox(
                key: const Key('cloud-name-field'),
                controller: _name,
                width: phone ? null : 240,
                alignRight: true,
                bare: phone,
                maxLength: 80,
                semanticLabel: 'Name',
                onChanged: (_) => setState(() {}),
              ),
            ),
            PaiRow(
              title: 'Size',
              subtitle: o.presets[_preset]?.label,
              subtitleLines: 2,
              trailing: PaiSegments<String>(
                key: const Key('cloud-preset'),
                items: [for (final k in presets) (k, cap(k), Key('cloud-preset-$k'))],
                value: _preset!,
                onChanged: (v) {
                  if (!busy) setState(() => _preset = v);
                },
              ),
            ),
            PaiFieldRow(
              title: 'Stop automatically after',
              subtitle: phone
                  ? '${o.idleMin} to ${o.idleMax} minutes idle'
                  : 'Idle time, ${o.idleMin} to ${o.idleMax} minutes. Its files are kept when it stops.',
              subtitleIsError: !idleOk,
              field: Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  PaiTextBox(
                    key: const Key('cloud-idle-field'),
                    controller: _idle,
                    width: phone ? 56 : 64,
                    alignRight: true,
                    bare: phone,
                    error: !idleOk,
                    maxLength: 4,
                    keyboardType: TextInputType.number,
                    semanticLabel: 'Stop automatically after, in minutes',
                    onChanged: (_) => setState(() {}),
                  ),
                  const SizedBox(width: 8),
                  Text(
                    'minutes',
                    style: TextStyle(fontSize: phone ? 16 : 13, color: p.muted),
                  ),
                ],
              ),
            ),
          ],
        ),
        const SizedBox(height: 22),
        const PaiGroupLabel('What PAI may do on it'),
        PaiGroup(
          dividerIndent: 14,
          children: [
            _switchRow(
              'new-switch-install',
              'Install plugins',
              'From your other devices, schedules and agents.',
              sw.remoteInstall,
              busy ? null : (x) => setSw(sw.copyWith(remoteInstall: x)),
            ),
            _switchRow(
              'new-switch-invoke',
              'Run tasks',
              'Without this nothing runs on the server.',
              sw.remoteInvoke,
              busy ? null : (x) => setSw(sw.copyWith(remoteInvoke: x)),
            ),
            _switchRow(
              'new-switch-terminal',
              'Live terminal',
              'A shell you open yourself; asks for your password each time.',
              sw.terminal,
              busy ? null : (x) => setSw(sw.copyWith(terminal: x)),
            ),
            _switchRow(
              'new-switch-logs',
              'Live log streaming',
              'Lets lines of files on the server reach your app.',
              sw.logStreaming,
              busy ? null : (x) => setSw(sw.copyWith(logStreaming: x)),
            ),
          ],
        ),
        const PaiFootnote('You can change these later on the server’s device page. Risky steps still ask you first.'),
        if (_createError != null) ...[
          const SizedBox(height: 18),
          PaiNote(_createError!, key: const Key('cloud-server-error'), tone: PaiNoteTone.bad),
        ],
        const SizedBox(height: 22),
        Row(
          mainAxisAlignment: MainAxisAlignment.end,
          children: [
            if (!phone) ...[
              PaiFormButton(
                'Cancel',
                key: const Key('cloud-create-cancel'),
                onPressed: busy ? null : () => setState(() => _resetForm(o)),
              ),
              const SizedBox(width: 8),
            ],
            Flexible(
              fit: phone ? FlexFit.tight : FlexFit.loose,
              child: PaiFormButton(
                'Create cloud server',
                key: const Key('cloud-create-submit'),
                primary: true,
                expand: phone,
                busy: busy,
                onPressed: idleOk && _name.text.trim().isNotEmpty ? () => _create(o) : null,
              ),
            ),
          ],
        ),
      ],
    );
  }

  // ------------------------------------------------------------------ an existing server

  Widget _serverView(BuildContext context, CloudServer server) {
    final p = context.pai;
    final d = context.design;
    final phone = paiIsPhone(context);
    final busy = _c.working || server.isBusy;
    final idle = {...?_c.options?.idleChoices, server.idleTimeoutMinutes}.toList()..sort();
    final statusColor = switch (_hudStatus(server)) {
      HudStatus.online => p.green,
      HudStatus.failed => p.red,
      HudStatus.queued || HudStatus.retrying => p.amber,
      _ => p.muted,
    };
    final presetName = server.preset.isEmpty ? '' : server.preset[0].toUpperCase() + server.preset.substring(1);
    final sizeLine = [
      if (presetName.isNotEmpty) presetName,
      if (server.resources != null) server.resources!.label,
    ].join(' · ');
    final errors = [
      if (server.error != null && server.status != 'running') server.error!,
      if (_c.error != null) _c.error!,
    ];
    final sw = _c.switches;

    final card = Container(
      key: const Key('cloud-server-card'),
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: d.raised,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: d.hairline),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            children: [
              PaiTile(PaiGlyphs.cloud, color: PaiTileColors.cyan, size: phone ? 40 : 34),
              const SizedBox(width: 12),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      server.name,
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: TextStyle(fontSize: phone ? 16 : 14, fontWeight: FontWeight.w600, color: p.strong),
                    ),
                    if (sizeLine.isNotEmpty)
                      Text(
                        sizeLine,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(fontSize: phone ? 13 : 12, color: p.muted),
                      ),
                  ],
                ),
              ),
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                decoration: BoxDecoration(
                  color: statusColor.withValues(alpha: .14),
                  borderRadius: BorderRadius.circular(20),
                ),
                child: Text(
                  server.statusLabel,
                  key: const Key('cloud-server-status'),
                  style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: statusColor),
                ),
              ),
            ],
          ),
          const SizedBox(height: 12),
          Row(
            children: [
              if (server.canStart)
                Expanded(
                  child: PaiPillButton(
                    key: const Key('cloud-server-start'),
                    label: 'Start',
                    filled: false,
                    expand: true,
                    radius: 10,
                    height: phone ? 40 : 32,
                    onPressed: busy ? null : _c.start,
                  ),
                ),
              if (server.canStop)
                Expanded(
                  child: PaiPillButton(
                    key: const Key('cloud-server-stop'),
                    label: 'Stop',
                    filled: false,
                    expand: true,
                    radius: 10,
                    height: phone ? 40 : 32,
                    onPressed: busy ? null : _c.stop,
                  ),
                ),
              if (server.canStart || server.canStop) const SizedBox(width: 8),
              Expanded(
                child: PaiPillButton(
                  key: const Key('cloud-server-logs-button'),
                  label: 'Output',
                  filled: false,
                  expand: true,
                  radius: 10,
                  height: phone ? 40 : 32,
                  onPressed: _showLogs,
                ),
              ),
            ],
          ),
        ],
      ),
    );

    final limit = server.limitHours;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        card,
        for (final e in errors) ...[
          const SizedBox(height: 12),
          PaiNote(e, key: const Key('cloud-server-error'), tone: PaiNoteTone.bad),
        ],
        const SizedBox(height: 18),
        PaiGroup(
          dividerIndent: 14,
          children: [
            PaiRow(
              title: 'Stop automatically after',
              subtitle: 'When nothing has run on it for that long',
              trailing: PopupMenuButton<int>(
                key: const Key('cloud-server-idle'),
                tooltip: 'Stop automatically after',
                enabled: !busy,
                initialValue: server.idleTimeoutMinutes,
                onSelected: (m) => _c.update(idleTimeoutMinutes: m),
                itemBuilder: (_) => [for (final m in idle) PopupMenuItem(value: m, child: Text(_idleLabel(m)))],
                child: Row(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    Text(
                      _shortIdle(server.idleTimeoutMinutes),
                      style: TextStyle(fontSize: phone ? 16 : 13, color: p.muted),
                    ),
                    const SizedBox(width: 6),
                    PaiIcon(PaiGlyphs.chevronRight, size: 14, color: p.faint),
                  ],
                ),
              ),
            ),
            if (limit != null)
              Padding(
                key: const Key('cloud-server-usage'),
                padding: const EdgeInsets.fromLTRB(14, 12, 14, 12),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    Row(
                      children: [
                        Expanded(
                          child: Text(
                            'Server time',
                            style: TextStyle(
                              fontSize: phone ? 16 : 13.5,
                              fontWeight: phone ? FontWeight.w400 : FontWeight.w500,
                              color: p.strong,
                            ),
                          ),
                        ),
                        Text(
                          '${_num(server.usedHours)} of ${_hours(limit)}',
                          style: TextStyle(fontSize: phone ? 16 : 13, color: p.muted),
                        ),
                      ],
                    ),
                    const SizedBox(height: 8),
                    ClipRRect(
                      borderRadius: BorderRadius.circular(3),
                      child: LinearProgressIndicator(
                        value: limit <= 0 ? 1 : (server.usedHours / limit).clamp(0, 1).toDouble(),
                        minHeight: 5,
                        color: server.quotaExceeded ? p.red : d.accent,
                        backgroundColor: d.field,
                      ),
                    ),
                    const SizedBox(height: 8),
                    Text(
                      server.quotaExceeded
                          ? 'You have used all ${_hours(limit)} of server time this month. It can start again next '
                                'month.'
                          : 'Used ${_hours(server.usedHours)} of ${_hours(limit)} this month.',
                      style: TextStyle(fontSize: 12.5, color: p.muted),
                    ),
                  ],
                ),
              ),
          ],
        ),
        if (sw != null) ...[
          const SizedBox(height: 22),
          const PaiGroupLabel('What PAI may do on it'),
          PaiGroup(
            dividerIndent: 14,
            children: [
              _switchRow(
                'cloud-switch-install',
                'Install plugins',
                'From your other devices, schedules and agents.',
                sw.remoteInstall,
                _c.working ? null : (v) => _c.setSwitch('install', v),
              ),
              _switchRow(
                'cloud-switch-invoke',
                'Run tasks',
                'Without this nothing runs on the server.',
                sw.remoteInvoke,
                _c.working ? null : (v) => _c.setSwitch('invoke', v),
              ),
              _switchRow(
                'cloud-switch-terminal',
                'Live terminal',
                'Asks for your password each time',
                sw.terminal,
                _c.working ? null : (v) => _c.setSwitch('terminal', v),
              ),
              _switchRow(
                'cloud-switch-logs',
                'Live log streaming',
                'Lets lines of files on the server reach your app.',
                sw.logStreaming,
                _c.working ? null : (v) => _c.setSwitch('logs', v),
              ),
            ],
          ),
        ],
        const SizedBox(height: 22),
        Material(
          color: d.raised,
          borderRadius: BorderRadius.circular(12),
          child: InkWell(
            key: const Key('cloud-server-remove'),
            borderRadius: BorderRadius.circular(12),
            onTap: server.canRemove && !_c.working ? () => _confirmRemove(server) : null,
            child: Container(
              height: phone ? 48 : 40,
              alignment: Alignment.center,
              decoration: BoxDecoration(
                borderRadius: BorderRadius.circular(12),
                border: Border.all(color: d.hairline),
              ),
              child: Text(
                'Remove cloud server',
                style: TextStyle(fontSize: phone ? 16 : 13.5, fontWeight: FontWeight.w500, color: p.red),
              ),
            ),
          ),
        ),
        const PaiFootnote(
          'Removing deletes everything saved on it (files and installed plugins) and its device entry. It cannot be '
          'undone.',
        ),
      ],
    );
  }
}

String _shortIdle(int minutes) {
  if (minutes < 60 || minutes % 60 != 0) return '$minutes min';
  return '${minutes ~/ 60} h';
}

String _num(double h) => h == h.roundToDouble() ? '${h.toInt()}' : h.toStringAsFixed(1);
