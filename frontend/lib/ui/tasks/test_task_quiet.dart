part of 'test_task_screen.dart';

// The quiet look's Test task page (boards TestTask and PhoneTestTask, PAI-FE-011): the form (capability, parameters
// as JSON, "Create & Run Task") in a pane at the left on desktop, above the list on a phone, and the test tasks with
// their state, run time and result. Running, pausing, cancelling and clearing go through the same LocalTaskRunner.

extension _QuietTestTask on _TestTaskScreenState {
  Widget _quietBuild(BuildContext context) {
    final d = context.design;
    final phone = paiIsPhone(context);
    return Scaffold(
      backgroundColor: phone ? d.grouped : d.base,
      body: SafeArea(
        bottom: false,
        child: AnimatedBuilder(
          animation: Listenable.merge([widget.pluginManager, widget.runner]),
          builder: (context, _) => phone ? _quietPhone(context) : _quietDesktop(context),
        ),
      ),
    );
  }

  InputDecoration _deco(BuildContext context, {String? error}) {
    final d = context.design;
    OutlineInputBorder b(Color c, [double w = 1]) => OutlineInputBorder(
      borderRadius: BorderRadius.circular(8),
      borderSide: BorderSide(color: c, width: w),
    );
    return InputDecoration(
      isDense: true,
      filled: true,
      fillColor: d.raised,
      errorText: error,
      contentPadding: const EdgeInsets.symmetric(horizontal: 12, vertical: 11),
      border: b(d.hairlineStrong),
      enabledBorder: b(d.hairlineStrong),
      focusedBorder: b(d.accent, 1.5),
    );
  }

  /// Capability, parameters and the run button; [caps] are the enabled capabilities of this device's plugins.
  List<Widget> _quietForm(BuildContext context, {required bool phone}) {
    final p = context.pai;
    final caps = _capabilities();
    final selected = caps.where((e) => e.cap.id == _selected?.id).map((e) => e.cap).firstOrNull;
    if (selected == null && _selected != null) _selected = null;
    Widget label(String text) => Padding(
      padding: EdgeInsets.only(left: phone ? 4 : 0, bottom: 6),
      child: Text(
        text,
        style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: phone ? p.muted : p.strong),
      ),
    );
    return [
      label('Capability'),
      if (caps.isEmpty)
        Text(
          'No enabled capabilities. Install and enable a plugin first.',
          key: const Key('test-task-none'),
          style: TextStyle(fontSize: 13.5, color: p.amber),
        )
      else
        DropdownButtonFormField<PluginCapability>(
          key: ValueKey('test-task-capability-${selected?.id}'),
          initialValue: selected,
          isExpanded: true,
          isDense: true,
          hint: Text('Choose a capability', style: TextStyle(fontSize: 14, color: p.faint)),
          style: (Theme.of(context).textTheme.bodyMedium ?? const TextStyle()).copyWith(fontSize: 14, color: p.strong),
          icon: PaiIcon(PaiGlyphs.chevronDown, size: 14, color: p.muted),
          decoration: _deco(context),
          items: [
            for (final e in caps)
              DropdownMenuItem(
                value: e.cap,
                child: Text('${e.cap.id} · ${e.pluginName}', overflow: TextOverflow.ellipsis),
              ),
          ],
          onChanged: (v) => _set(() => _selected = v),
        ),
      SizedBox(height: phone ? 14 : 18),
      label('Parameters (JSON)'),
      TextField(
        key: const Key('test-task-params'),
        controller: _paramsController,
        minLines: phone ? 4 : 8,
        maxLines: phone ? 8 : 12,
        style: PaiText.mono(size: 13.5, color: p.strong).copyWith(height: 1.45),
        decoration: _deco(context, error: _paramsError),
      ),
      SizedBox(height: phone ? 18 : 16),
      PaiPillButton(
        key: const Key('test-task-run'),
        label: 'Create & Run Task',
        radius: phone ? 14 : 10,
        height: phone ? 50 : 44,
        expand: true,
        onPressed: selected == null ? null : _run,
      ),
      if (!phone) ...[
        const SizedBox(height: 14),
        Text(
          'Lists only enabled capabilities. None? Install and enable a plugin first.',
          style: TextStyle(fontSize: 12.5, height: 1.4, color: p.muted),
        ),
      ],
    ];
  }

  // ------------------------------------------------------------------ desktop

  Widget _quietDesktop(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final tasks = widget.runner.tasks;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        PaiPageHeader(
          title: 'Test Task',
          actions: [
            PaiPillButton(
              key: const Key('test-task-clear'),
              label: 'Clear finished',
              filled: false,
              outlined: true,
              radius: 8,
              height: 30,
              onPressed: tasks.any((t) => t.isFinished) ? widget.runner.clearFinished : null,
            ),
          ],
        ),
        Expanded(
          child: Row(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Container(
                width: 420,
                decoration: BoxDecoration(
                  color: d.grouped,
                  border: Border(right: BorderSide(color: d.hairline)),
                ),
                child: ListView(
                  padding: const EdgeInsets.fromLTRB(24, 24, 24, 24),
                  children: [
                    Text(
                      'Run one capability',
                      style: TextStyle(fontSize: 21, fontWeight: FontWeight.w700, letterSpacing: -0.4, color: p.strong),
                    ),
                    const SizedBox(height: 4),
                    Text(
                      'Creates a real task on your device, outside chat. Approvals still ask.',
                      style: TextStyle(fontSize: 13, height: 1.4, color: p.muted),
                    ),
                    const SizedBox(height: 18),
                    ..._quietForm(context, phone: false),
                  ],
                ),
              ),
              Expanded(
                child: ListView(
                  key: const Key('test-task-list'),
                  padding: const EdgeInsets.fromLTRB(28, 24, 28, 28),
                  children: [
                    Text(
                      'Your test tasks',
                      style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: p.strong),
                    ),
                    const SizedBox(height: 12),
                    if (tasks.isEmpty)
                      Text(
                        'No test tasks yet. Pick a capability and choose “Create & Run Task”.',
                        key: const Key('test-task-empty'),
                        style: TextStyle(fontSize: 13.5, color: p.muted),
                      ),
                    for (final t in tasks) ...[_desktopTask(context, t), const SizedBox(height: 10)],
                  ],
                ),
              ),
            ],
          ),
        ),
      ],
    );
  }

  (String, Color) _quietStatus(BuildContext context, LocalTaskStatus s) {
    final p = context.pai;
    return switch (s) {
      LocalTaskStatus.pending => ('Waiting', p.amber),
      LocalTaskStatus.running => ('Running', context.design.accentText),
      LocalTaskStatus.paused => ('Paused', p.amber),
      LocalTaskStatus.completed => ('Completed', p.green),
      LocalTaskStatus.failed => ('Failed', p.red),
      LocalTaskStatus.cancelled => ('Cancelled', p.muted),
    };
  }

  /// How long it ran (so far): "412ms" / "3.2s" on desktop, "0.4 s" on a phone; null before it started.
  String? _quietTook(LocalTask t, {required bool phone}) {
    final start = t.startedAt;
    if (start == null) return null;
    final ms = (t.endedAt ?? PaiClock.now()).difference(start).inMilliseconds;
    if (phone) return '${(ms / 1000).toStringAsFixed(1)} s';
    return ms < 1000 ? '${ms}ms' : '${(ms / 1000).toStringAsFixed(1)}s';
  }

  bool _quietIsOpen(LocalTask t) {
    final firstDone = widget.runner.tasks.where((x) => x.isFinished).firstOrNull;
    final byDefault = firstDone?.id == t.id;
    return byDefault != _quietToggled.contains(t.id);
  }

  Widget _controls(BuildContext context, LocalTask t) {
    return Row(
      mainAxisSize: MainAxisSize.min,
      children: [
        if (t.status == LocalTaskStatus.pending)
          PaiIconButton(
            key: Key('test-task-pause-${t.id}'),
            glyph: PaiGlyphs.stop,
            tooltip: 'Pause',
            size: 28,
            onPressed: () => widget.runner.pause(t.id),
          ),
        if (t.status == LocalTaskStatus.paused)
          PaiIconButton(
            key: Key('test-task-resume-${t.id}'),
            glyph: PaiGlyphs.play,
            tooltip: 'Resume',
            size: 28,
            onPressed: () => widget.runner.resume(t.id),
          ),
        if (!t.isFinished)
          PaiIconButton(
            key: Key('test-task-cancel-${t.id}'),
            glyph: PaiGlyphs.close,
            tooltip: 'Cancel',
            size: 28,
            onPressed: () => widget.runner.cancel(t.id),
          ),
      ],
    );
  }

  /// Indented JSON that keeps a short list or object on one line (`"entries": ["a", "b"]`), as the boards show it.
  String _json(dynamic value) => value is String ? value : _pretty(value, '');

  String _pretty(dynamic v, String indent) {
    final flat = jsonEncode(v).replaceAll('","', '", "').replaceAll('":', '": ').replaceAll(',"', ', "');
    if (v is! Map && v is! List) return flat;
    if (indent.isNotEmpty && flat.length + indent.length <= 72) return flat;
    final inner = '$indent  ';
    if (v is List) {
      if (v.isEmpty) return '[]';
      return '[\n${v.map((e) => '$inner${_pretty(e, inner)}').join(',\n')}\n$indent]';
    }
    final m = v as Map;
    if (m.isEmpty) return '{}';
    return '{\n${m.entries.map((e) => '$inner${jsonEncode(e.key.toString())}: ${_pretty(e.value, inner)}').join(',\n')}\n$indent}';
  }

  Widget _desktopTask(BuildContext context, LocalTask t) {
    final d = context.design;
    final p = context.pai;
    final (label, color) = _quietStatus(context, t.status);
    final took = _quietTook(t, phone: false);
    final open = _quietIsOpen(t);
    Widget block(String title, String text, {Color? tone}) => Padding(
      padding: const EdgeInsets.fromLTRB(14, 0, 14, 12),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text(
            title,
            style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: p.muted),
          ),
          const SizedBox(height: 6),
          Container(
            padding: const EdgeInsets.all(12),
            decoration: BoxDecoration(
              color: d.raised,
              borderRadius: BorderRadius.circular(10),
              border: Border.all(color: d.hairline),
            ),
            child: SelectableText(text, style: PaiText.mono(size: 12.5, color: tone ?? p.strong).copyWith(height: 1.5)),
          ),
        ],
      ),
    );
    return Container(
      key: Key('test-task-${t.id}'),
      decoration: BoxDecoration(
        color: d.grouped,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: d.hairline),
      ),
      clipBehavior: Clip.antiAlias,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          InkWell(
            key: Key('test-task-open-${t.id}'),
            onTap: () =>
                _set(() => _quietToggled.contains(t.id) ? _quietToggled.remove(t.id) : _quietToggled.add(t.id)),
            child: Padding(
              padding: const EdgeInsets.fromLTRB(14, 10, 10, 10),
              child: Row(
                children: [
                  Container(
                    width: 7,
                    height: 7,
                    decoration: BoxDecoration(color: color, shape: BoxShape.circle),
                  ),
                  const SizedBox(width: 12),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          t.capability,
                          style: PaiText.mono(size: 13.5, color: p.strong).copyWith(fontWeight: FontWeight.w700),
                        ),
                        Text(took == null ? label : '$label · $took', style: TextStyle(fontSize: 12.5, color: p.muted)),
                      ],
                    ),
                  ),
                  _controls(context, t),
                  const SizedBox(width: 6),
                  PaiIcon(open ? PaiGlyphs.chevronDown : PaiGlyphs.chevronRight, size: 14, color: p.faint),
                ],
              ),
            ),
          ),
          if (t.status == LocalTaskStatus.running)
            Padding(
              padding: const EdgeInsets.fromLTRB(14, 0, 14, 12),
              child: LinearProgressIndicator(minHeight: 3, borderRadius: BorderRadius.circular(2)),
            ),
          if (open) ...[
            if (t.result != null) block('Result', _json(t.result)),
            if (t.error != null) block('Error', t.error!, tone: p.red),
            if (t.result == null && t.error == null && t.parameters.isNotEmpty)
              block('Parameters', _json(t.parameters)),
          ],
        ],
      ),
    );
  }

  // ------------------------------------------------------------------ phone

  Widget _quietPhone(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final canPop = Navigator.of(context).canPop();
    final tasks = widget.runner.tasks;
    return ListView(
      key: const Key('test-task-list'),
      padding: const EdgeInsets.fromLTRB(20, 0, 20, 28),
      children: [
        Align(
          alignment: Alignment.centerLeft,
          child: canPop
              ? Semantics(
                  button: true,
                  label: 'Back to More',
                  excludeSemantics: true,
                  child: InkWell(
                    key: const Key('test-task-back'),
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
              : const SizedBox(height: 44),
        ),
        const SizedBox(height: 8),
        const PaiLargeTitle('Test task', subtitle: 'Run one capability directly on a device'),
        const SizedBox(height: 16),
        ..._quietForm(context, phone: true),
        const SizedBox(height: 22),
        Row(
          children: [
            Padding(
              padding: const EdgeInsets.only(left: 16),
              child: Text('Test tasks', style: TextStyle(fontSize: 13, color: p.muted)),
            ),
            const Spacer(),
            if (tasks.any((t) => t.isFinished))
              PaiLink(
                'Clear finished',
                key: const Key('test-task-clear'),
                onTap: widget.runner.clearFinished,
                size: 15,
              ),
          ],
        ),
        const SizedBox(height: 8),
        if (tasks.isEmpty)
          Padding(
            padding: const EdgeInsets.symmetric(horizontal: 16),
            child: Text(
              'No test tasks yet.',
              key: const Key('test-task-empty'),
              style: TextStyle(fontSize: 13.5, color: p.muted),
            ),
          )
        else
          Container(
            decoration: BoxDecoration(
              color: d.raised,
              borderRadius: BorderRadius.circular(12),
              border: Border.all(color: d.hairline),
            ),
            child: Column(
              children: [
                for (var i = 0; i < tasks.length; i++) ...[
                  if (i > 0) Divider(height: 1, thickness: 1, indent: 16, color: d.hairline),
                  _phoneTask(context, tasks[i]),
                ],
              ],
            ),
          ),
      ],
    );
  }

  Widget _phoneTask(BuildContext context, LocalTask t) {
    final d = context.design;
    final p = context.pai;
    final (label, color) = _quietStatus(context, t.status);
    final took = _quietTook(t, phone: true);
    final shown = t.isFinished && took != null ? '$label · $took' : label;
    final String? text = t.error != null
        ? 'Error: ${t.error}'
        : (t.result == null ? null : (jsonEncode(t.result).length <= 60 ? jsonEncode(t.result) : _json(t.result)));
    return Padding(
      key: Key('test-task-${t.id}'),
      padding: const EdgeInsets.fromLTRB(16, 12, 16, 12),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            children: [
              Expanded(
                child: Text(
                  t.capability,
                  style: PaiText.mono(size: 15, color: p.strong).copyWith(fontWeight: FontWeight.w700),
                ),
              ),
              Text(
                shown,
                style: TextStyle(fontSize: 13.5, fontWeight: FontWeight.w600, color: color),
              ),
              if (!t.isFinished) ...[const SizedBox(width: 4), _controls(context, t)],
            ],
          ),
          if (t.status == LocalTaskStatus.running)
            Padding(
              padding: const EdgeInsets.only(top: 10),
              child: LinearProgressIndicator(minHeight: 4, borderRadius: BorderRadius.circular(2)),
            ),
          if (text != null)
            Container(
              margin: const EdgeInsets.only(top: 8),
              padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 7),
              decoration: BoxDecoration(color: d.field, borderRadius: BorderRadius.circular(8)),
              child: Text(
                text,
                style: PaiText.mono(size: 12.5, color: t.error != null ? p.red : p.strong).copyWith(height: 1.4),
              ),
            ),
        ],
      ),
    );
  }
}
