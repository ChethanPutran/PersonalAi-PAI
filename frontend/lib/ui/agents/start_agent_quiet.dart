part of 'start_agent_sheet.dart';

// The quiet look's "New agent" (boards StartAgent and PhoneStartAgent, PAI-FE-011): a 520 px dialog on wide screens
// (the page behind blurred), a sheet with Cancel and the title on phones. The goal, "Choose for me" or "I'll pick",
// a preview of the tools the server would choose, and Start; the same service calls as the HUD sheet.

Future<AgentRunInfo?> _showQuietStartAgent(BuildContext context, {required AgentService service, String? deviceId}) {
  final d = context.design;
  if (paiIsPhone(context)) {
    return showModalBottomSheet<AgentRunInfo>(
      useRootNavigator: true,
      context: context,
      isScrollControlled: true,
      showDragHandle: true,
      backgroundColor: d.raised,
      shape: const RoundedRectangleBorder(borderRadius: BorderRadius.vertical(top: Radius.circular(16))),
      builder: (_) => StartAgentSheet(service: service, deviceId: deviceId),
    );
  }
  return showDialog<AgentRunInfo>(
    context: context,
    barrierColor: Colors.black.withValues(alpha: 0.32),
    builder: (c) => BackdropFilter(
      filter: ImageFilter.blur(sigmaX: 6, sigmaY: 6),
      child: Dialog(
        backgroundColor: d.raised,
        surfaceTintColor: Colors.transparent,
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
        child: ConstrainedBox(
          constraints: const BoxConstraints(maxWidth: 540),
          child: StartAgentSheet(service: service, deviceId: deviceId),
        ),
      ),
    ),
  );
}

extension _QuietStartAgent on _StartAgentSheetState {
  Widget _quietBuild(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final phone = paiIsPhone(context);
    OutlineInputBorder b(Color c, [double w = 1]) => OutlineInputBorder(
      borderRadius: BorderRadius.circular(10),
      borderSide: BorderSide(color: c, width: w),
    );
    Widget label(String text) => Padding(
      padding: const EdgeInsets.only(bottom: 7),
      child: Text(
        text,
        style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: p.muted),
      ),
    );
    final families = <String, List<AgentToolInfo>>{};
    for (final t in _tools ?? const <AgentToolInfo>[]) {
      families.putIfAbsent(t.family, () => []).add(t);
    }

    final head = phone
        ? SizedBox(
            height: 36,
            child: Stack(
              alignment: Alignment.center,
              children: [
                Align(
                  alignment: Alignment.centerLeft,
                  child: InkWell(
                    key: const Key('start-cancel'),
                    onTap: () => Navigator.of(context).pop(),
                    child: Padding(
                      padding: const EdgeInsets.symmetric(vertical: 6),
                      child: Text('Cancel', style: TextStyle(fontSize: 16, color: d.accentText)),
                    ),
                  ),
                ),
                Text(
                  'New agent',
                  style: TextStyle(fontSize: 17, fontWeight: FontWeight.w600, color: p.strong),
                ),
              ],
            ),
          )
        : Row(
            children: [
              const PaiTile(PaiGlyphs.agents, color: PaiTileColors.purple, size: 28),
              const SizedBox(width: 10),
              Expanded(
                child: Text(
                  'New agent',
                  style: TextStyle(fontSize: 19, fontWeight: FontWeight.w700, color: p.strong),
                ),
              ),
              DecoratedBox(
                decoration: BoxDecoration(color: d.field, shape: BoxShape.circle),
                child: PaiIconButton(
                  key: const Key('start-cancel'),
                  glyph: PaiGlyphs.close,
                  tooltip: 'Close',
                  onPressed: () => Navigator.of(context).pop(),
                ),
              ),
            ],
          );

    final children = <Widget>[
      head,
      SizedBox(height: phone ? 16 : 14),
      label('What should it do?'),
      TextField(
        key: const Key('agent-goal'),
        controller: _goal,
        minLines: phone ? 3 : 4,
        maxLines: 6,
        maxLength: 4000,
        textInputAction: TextInputAction.newline,
        style: TextStyle(fontSize: 15, height: 1.45, color: p.strong),
        decoration: InputDecoration(
          hintText: 'e.g. Go through my Downloads folder and tell me what is older than a year',
          hintStyle: TextStyle(fontSize: 15, color: p.faint),
          filled: true,
          fillColor: phone ? d.raised : d.base,
          contentPadding: const EdgeInsets.all(12),
          border: b(d.hairlineStrong),
          enabledBorder: b(d.hairlineStrong),
          focusedBorder: b(d.accent, 1.5),
        ),
        buildCounter: (_, {required currentLength, required isFocused, maxLength}) =>
            Text('$currentLength / ${maxLength ?? 4000}', style: TextStyle(fontSize: 11.5, color: p.muted)),
        onChanged: (_) => _set(() => _preview = null),
      ),
      const SizedBox(height: 6),
      label('Tools it may use'),
      PaiSegments<bool>(
        key: const Key('tools-mode'),
        expand: true,
        items: [
          (true, 'Choose for me', const Key('tools-auto')),
          (false, phone ? 'Pick tools' : "I'll pick", const Key('tools-pick')),
        ],
        value: _auto,
        onChanged: (v) {
          _set(() => _auto = v);
          if (!_auto && _tools == null) _loadTools();
        },
      ),
      const SizedBox(height: 10),
      if (_auto) ...[
        if (!phone)
          Text(
            'The server picks the tools that fit your goal. It can only use what you already have, and never other '
            'agents.',
            style: TextStyle(fontSize: 13, height: 1.45, color: p.muted),
          ),
        Align(
          alignment: Alignment.centerLeft,
          child: TextButton.icon(
            key: const Key('preview-tools'),
            style: TextButton.styleFrom(
              padding: const EdgeInsets.symmetric(horizontal: 4),
              overlayColor: Colors.transparent,
            ),
            onPressed: _goal.text.trim().isEmpty ? null : _previewAuto,
            icon: phone ? const SizedBox.shrink() : PaiIcon(PaiGlyphs.eye, size: 16, color: d.accentText),
            label: Text(
              'Preview the tools',
              style: TextStyle(fontSize: 14, fontWeight: FontWeight.w600, color: d.accentText),
            ),
          ),
        ),
        if (_preview != null)
          Wrap(
            spacing: 6,
            runSpacing: 6,
            children: [
              for (final t in _preview!)
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 4),
                  decoration: BoxDecoration(
                    color: phone ? d.accent.withValues(alpha: 0.12) : d.field,
                    borderRadius: BorderRadius.circular(phone ? 14 : 8),
                  ),
                  child: Text(t, style: PaiText.mono(size: 12, color: phone ? d.accentText : p.strong)),
                ),
            ],
          ),
      ] else if (_tools == null)
        const Padding(
          padding: EdgeInsets.all(16),
          child: Center(child: CircularProgressIndicator(strokeWidth: 2)),
        )
      else
        for (final e in families.entries) ...[
          Padding(
            padding: const EdgeInsets.fromLTRB(4, 8, 4, 6),
            child: Text(
              '${e.key}  ${e.value.where((t) => _picked.contains(t.id)).length} of ${e.value.length}',
              key: Key('family-${e.key}'),
              style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: p.muted),
            ),
          ),
          PaiGroup(
            dividerIndent: 44,
            children: [
              for (final t in e.value)
                PaiRow(
                  key: Key('tool-${t.id}'),
                  title: t.id,
                  subtitle: t.description.isEmpty ? null : t.description,
                  leading: SizedBox(
                    width: 20,
                    height: 20,
                    child: Checkbox(
                      value: _picked.contains(t.id),
                      onChanged: (v) => _set(() => v == true ? _picked.add(t.id) : _picked.remove(t.id)),
                    ),
                  ),
                  chevron: false,
                  onTap: () => _set(() => _picked.contains(t.id) ? _picked.remove(t.id) : _picked.add(t.id)),
                ),
            ],
          ),
        ],
      if (phone)
        Padding(
          padding: const EdgeInsets.only(top: 10),
          child: Text(
            'The agent uses your own capabilities. Anything risky still asks you first.',
            style: TextStyle(fontSize: 13, height: 1.45, color: p.muted),
          ),
        ),
      if (_error != null)
        Padding(
          padding: const EdgeInsets.only(top: 10),
          child: Text(
            _error!,
            key: const Key('start-error'),
            style: TextStyle(fontSize: 13, color: p.red),
          ),
        ),
      SizedBox(height: phone ? 28 : 18),
      PaiPillButton(
        key: const Key('start-agent'),
        label: _busy ? 'Starting…' : 'Start agent',
        glyph: phone || _busy ? null : PaiGlyphs.play,
        expand: true,
        height: phone ? 50 : 40,
        radius: phone ? 12 : 10,
        onPressed: _canStart ? _start : null,
      ),
      if (!phone)
        Padding(
          padding: const EdgeInsets.only(top: 12),
          child: Text(
            'Every tool runs as you, through the same approvals as a normal request.',
            style: TextStyle(fontSize: 12.5, color: p.muted),
          ),
        ),
    ];

    return Padding(
      padding: EdgeInsets.only(bottom: MediaQuery.of(context).viewInsets.bottom),
      child: SingleChildScrollView(
        padding: phone ? const EdgeInsets.fromLTRB(20, 0, 20, 24) : const EdgeInsets.fromLTRB(24, 22, 24, 22),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          mainAxisSize: MainAxisSize.min,
          children: children,
        ),
      ),
    );
  }
}
