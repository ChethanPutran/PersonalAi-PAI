part of 'plugin_test_screen.dart';

// The quiet look's capability tester (boards PluginTest and PhonePluginTest, PAI-FE-011): one page, not a list
// plus a sheet. Device, plugin and capability are picked at the top, the capability's parameters below, Run, and
// the result (status, time, where it ran, the output) beside them on desktop or under them on a phone. Running uses
// the same path as the HUD sheet: the server's permission check first, approval when asked, nothing around it.

InputDecoration _testerDeco(BuildContext context, {String? hint, bool mono = false}) {
  final d = context.design;
  final p = context.pai;
  OutlineInputBorder b(Color c, [double w = 1]) => OutlineInputBorder(
    borderRadius: BorderRadius.circular(8),
    borderSide: BorderSide(color: c, width: w),
  );
  return InputDecoration(
    isDense: true,
    hintText: hint,
    hintStyle: mono ? PaiText.mono(size: 13, color: p.faint) : TextStyle(fontSize: 14, color: p.faint),
    filled: true,
    fillColor: d.raised,
    contentPadding: const EdgeInsets.symmetric(horizontal: 11, vertical: 10),
    border: b(d.hairlineStrong),
    enabledBorder: b(d.hairlineStrong),
    disabledBorder: b(d.hairline),
    focusedBorder: b(d.accent, 1.5),
  );
}

extension _QuietTesterScreen on _PluginTestScreenState {
  List<PluginInfo> get _testable => _isFocused
      ? [widget.plugin!]
      : widget.manager.thisDevicePlugins.where((p) => widget.manager.isInstalled(p.id)).toList();

  String _versionOf(PluginInfo p) =>
      (_isRemote
          ? widget.manager.updateFor(p.id, deviceId: widget.device.id)?.installedVersion
          : widget.manager.installedVersion(p.id)) ??
      p.version;

  Widget _quietBuild(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final phone = paiIsPhone(context);
    final canPop = Navigator.of(context).canPop();
    final plugins = _testable;
    final plugin = plugins.where((x) => x.id == _quietPluginId).firstOrNull ?? plugins.firstOrNull;
    final caps = plugin == null ? const <PluginCapability>[] : _capabilitiesFor(plugin);
    final cap = caps.where((c) => c.id == _quietCapabilityId).firstOrNull ?? caps.firstOrNull;
    final enabled =
        plugin != null &&
        (_isRemote
            ? widget.manager.isEnabledOnDevice(plugin.id, widget.device.id)
            : widget.manager.isEnabled(plugin.id));

    final leading = Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        PaiLargeTitle(
          phone ? 'Test a capability' : 'Run one capability',
          subtitle: 'Runs on your own devices. Approvals still ask.',
        ),
        SizedBox(height: phone ? 16 : 20),
        if (phone)
          _phonePickers(context, plugins, plugin, caps, cap)
        else
          _desktopPickers(context, plugins, plugin, caps, cap),
        if (_isRemote && !widget.device.connected)
          Padding(
            padding: const EdgeInsets.only(top: 12),
            child: Text(
              '${widget.device.name} is offline. A run fails until it reconnects.',
              key: const Key('tester-offline'),
              style: TextStyle(fontSize: 13, color: p.amber),
            ),
          ),
        if (plugin != null && !enabled)
          Padding(
            padding: const EdgeInsets.only(top: 12),
            child: Text(
              '${plugin.name} is turned off on ${widget.device.name}. Turn it on in Capabilities first.',
              key: const Key('tester-disabled'),
              style: TextStyle(fontSize: 13, color: p.amber),
            ),
          ),
      ],
    );

    final Widget body;
    if (plugin == null || cap == null) {
      body = ListView(
        padding: EdgeInsets.fromLTRB(20, phone ? 4 : 32, 20, 28),
        children: [
          leading,
          const SizedBox(height: 24),
          Text(
            plugin == null
                ? 'No installed plugins. Install one from Capabilities first.'
                : 'No capability definitions for ${plugin.name} on ${widget.device.name}.',
            key: const Key('tester-empty'),
            style: TextStyle(fontSize: 13.5, color: p.muted),
          ),
        ],
      );
    } else {
      body = CapabilityTestSheet(
        key: ValueKey('tester-${plugin.id}/${cap.id}'),
        manager: widget.manager,
        dispatcher: widget.dispatcher,
        plugin: plugin,
        capability: cap,
        device: widget.device,
        thisDeviceId: widget.thisDeviceId,
        permissions: _permissions,
        leading: leading,
      );
    }

    return Scaffold(
      backgroundColor: phone ? d.grouped : d.base,
      body: SafeArea(
        bottom: false,
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            if (phone)
              Padding(
                padding: const EdgeInsets.only(left: 14),
                child: Align(
                  alignment: Alignment.centerLeft,
                  child: canPop ? _testerBack(context, 'Back') : const SizedBox(height: 44),
                ),
              )
            else
              Container(
                height: 52,
                padding: const EdgeInsets.symmetric(horizontal: 20),
                decoration: BoxDecoration(
                  border: Border(bottom: BorderSide(color: d.hairline)),
                ),
                child: Row(
                  children: [
                    if (canPop) ...[_testerBack(context, 'Back'), const SizedBox(width: 14)],
                    Expanded(
                      child: Text(
                        'Test a capability',
                        style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: p.strong),
                      ),
                    ),
                    Container(
                      padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 4),
                      decoration: BoxDecoration(color: d.field, borderRadius: BorderRadius.circular(12)),
                      child: Text(
                        'Developer',
                        style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: p.muted),
                      ),
                    ),
                  ],
                ),
              ),
            Expanded(child: body),
          ],
        ),
      ),
    );
  }

  Widget _testerBack(BuildContext context, String label) {
    final d = context.design;
    final phone = paiIsPhone(context);
    return Semantics(
      button: true,
      label: 'Back',
      excludeSemantics: true,
      child: InkWell(
        key: const Key('tester-back'),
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
                label,
                style: TextStyle(fontSize: phone ? 16 : 13, fontWeight: FontWeight.w500, color: d.accentText),
              ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _desktopPickers(
    BuildContext context,
    List<PluginInfo> plugins,
    PluginInfo? plugin,
    List<PluginCapability> caps,
    PluginCapability? cap,
  ) {
    final p = context.pai;
    final style = (Theme.of(context).textTheme.bodyMedium ?? const TextStyle()).copyWith(fontSize: 14, color: p.strong);
    Widget column(String label, Widget field) => Expanded(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            label,
            style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: p.strong),
          ),
          const SizedBox(height: 6),
          field,
        ],
      ),
    );
    Widget dropdown<T>(Key key, T? value, List<(T, String)> items, ValueChanged<T?>? onChanged) =>
        DropdownButtonFormField<T>(
          key: key,
          initialValue: value,
          isDense: true,
          isExpanded: true,
          style: style,
          icon: PaiIcon(PaiGlyphs.chevronDown, size: 14, color: p.muted),
          decoration: _testerDeco(context),
          items: [for (final (v, l) in items) DropdownMenuItem<T>(value: v, child: Text(l))],
          onChanged: onChanged,
        );
    return Row(
      children: [
        column(
          'Device',
          dropdown<String>(const Key('tester-device'), widget.device.id, [
            (widget.device.id, widget.device.name),
          ], (_) {}),
        ),
        const SizedBox(width: 14),
        column(
          'Plugin',
          dropdown<String>(
            ValueKey('tester-plugin-${plugin?.id}'),
            plugin?.id,
            [for (final x in plugins) (x.id, '${x.name} ${_versionOf(x)}')],
            (v) => _set(() {
              _quietPluginId = v;
              _quietCapabilityId = null;
            }),
          ),
        ),
        const SizedBox(width: 14),
        column(
          'Capability',
          dropdown<String>(ValueKey('tester-capability-${plugin?.id}-${cap?.id}'), cap?.id, [
            for (final c in caps) (c.id, c.id),
          ], (v) => _set(() => _quietCapabilityId = v)),
        ),
      ],
    );
  }

  Widget _phonePickers(
    BuildContext context,
    List<PluginInfo> plugins,
    PluginInfo? plugin,
    List<PluginCapability> caps,
    PluginCapability? cap,
  ) {
    final p = context.pai;
    Widget value(String text) => Row(
      mainAxisSize: MainAxisSize.min,
      children: [
        Text(text, style: TextStyle(fontSize: 16, color: p.muted)),
        const SizedBox(width: 4),
        PaiIcon(PaiGlyphs.chevronUpDown, size: 12, color: p.muted),
      ],
    );
    Widget menu<T>(Key key, String shown, List<(T, String)> items, ValueChanged<T> onPick) => PopupMenuButton<T>(
      key: key,
      onSelected: onPick,
      itemBuilder: (_) => [for (final (v, l) in items) PopupMenuItem<T>(value: v, child: Text(l))],
      child: value(shown),
    );
    return PaiGroup(
      children: [
        PaiRow(title: 'Device', trailing: value(widget.device.name)),
        PaiRow(
          title: 'Plugin',
          trailing: menu<String>(
            const Key('tester-plugin'),
            plugin == null ? 'None' : '${plugin.name} ${_versionOf(plugin)}',
            [for (final x in plugins) (x.id, '${x.name} ${_versionOf(x)}')],
            (v) => _set(() {
              _quietPluginId = v;
              _quietCapabilityId = null;
            }),
          ),
        ),
        PaiRow(
          title: 'Capability',
          trailing: menu<String>(const Key('tester-capability'), cap?.id ?? 'None', [
            for (final c in caps) (c.id, c.id),
          ], (v) => _set(() => _quietCapabilityId = v)),
        ),
      ],
    );
  }
}

extension _QuietTesterSheet on _CapabilityTestSheetState {
  List<String> get _required {
    final r = widget.capability.parameters['required'];
    return r is List ? [for (final x in r) x.toString()] : const [];
  }

  Widget _quietPage(BuildContext context) {
    final p = context.pai;
    final d = context.design;
    final phone = paiIsPhone(context);
    final keys = _paramValues.keys.toList();
    final run = PaiPillButton(
      key: const Key('tester-run'),
      label: _busy ? 'Running…' : 'Run',
      glyph: _busy ? null : PaiGlyphs.play,
      radius: phone ? 12 : 8,
      height: phone ? 46 : 34,
      expand: phone,
      onPressed: _busy ? null : _invoke,
    );
    final params = keys.isEmpty
        ? Text('No parameters.', style: TextStyle(fontSize: 13, color: p.muted))
        : Container(
            padding: const EdgeInsets.fromLTRB(16, 14, 16, 4),
            decoration: BoxDecoration(
              color: phone ? d.raised : d.grouped,
              borderRadius: BorderRadius.circular(12),
              border: Border.all(color: d.hairline),
            ),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [for (final k in keys) _quietParam(context, k)],
            ),
          );
    final left = <Widget>[
      widget.leading!,
      const SizedBox(height: 22),
      Padding(
        padding: const EdgeInsets.only(left: 4, bottom: 8),
        child: Text(
          'Parameters',
          style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: p.muted),
        ),
      ),
      params,
      const SizedBox(height: 18),
      Row(
        children: [
          phone ? Expanded(child: run) : run,
          if (!phone) ...[
            const SizedBox(width: 10),
            PaiPillButton(
              key: const Key('open-permissions'),
              label: 'Permissions',
              filled: false,
              outlined: true,
              radius: 8,
              height: 34,
              onPressed: _busy ? null : _openPermissions,
            ),
          ],
        ],
      ),
      if (_status != null) _statusRow(_status!),
    ];
    if (phone) {
      return ListView(
        key: const Key('tester-page'),
        padding: const EdgeInsets.fromLTRB(20, 4, 20, 28),
        children: [
          ...left,
          const SizedBox(height: 22),
          Padding(
            padding: const EdgeInsets.only(left: 4, bottom: 8),
            child: Text(
              'Result',
              style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: p.muted),
            ),
          ),
          _quietResult(context),
        ],
      );
    }
    return Row(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Expanded(
          child: ListView(
            key: const Key('tester-page'),
            padding: const EdgeInsets.fromLTRB(32, 32, 32, 32),
            children: left,
          ),
        ),
        Container(
          width: 420,
          decoration: BoxDecoration(
            color: d.grouped,
            border: Border(left: BorderSide(color: d.hairline)),
          ),
          child: ListView(
            padding: const EdgeInsets.fromLTRB(22, 26, 22, 22),
            children: [
              Text(
                'Result',
                style: TextStyle(fontSize: 15, fontWeight: FontWeight.w700, color: p.strong),
              ),
              const SizedBox(height: 12),
              _quietResult(context),
            ],
          ),
        ),
      ],
    );
  }

  String _tookText() {
    final t = _took;
    if (t == null) return '';
    return t.inMilliseconds < 1000 ? '${t.inMilliseconds} ms' : '${(t.inMilliseconds / 1000).toStringAsFixed(1)} s';
  }

  Widget _quietResult(BuildContext context) {
    final p = context.pai;
    final d = context.design;
    final phone = paiIsPhone(context);
    final result = _result;
    final error = _error;
    if (result == null && error == null) {
      return Text(
        _busy ? 'Running…' : 'Run the capability to see its result here.',
        key: const Key('tester-no-result'),
        style: TextStyle(fontSize: 13, color: p.muted),
      );
    }
    final ok = error == null;
    final statusColor = ok ? p.green : p.red;
    final where = [widget.device?.name ?? 'This device', ?_ranHow].join(' · ');
    final output = result == null
        ? null
        : (_showCodepoints ? _jsonEscaped(result) : const JsonEncoder.withIndent('  ').convert(result));
    // Desktop shows a dot and the word (the board's Status row); the phone card keeps the tinted pill.
    final dot = Row(
      mainAxisSize: MainAxisSize.min,
      children: [
        Container(
          width: 7,
          height: 7,
          decoration: BoxDecoration(color: statusColor, shape: BoxShape.circle),
        ),
        const SizedBox(width: 6),
        Text(
          ok ? 'Completed' : 'Failed',
          key: const Key('tester-status-pill'),
          style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: statusColor),
        ),
      ],
    );
    final pill = Container(
      padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 4),
      decoration: BoxDecoration(color: statusColor.withValues(alpha: 0.13), borderRadius: BorderRadius.circular(20)),
      child: Text(
        ok ? 'Completed' : 'Failed',
        key: const Key('tester-status-pill'),
        style: TextStyle(fontSize: 12, fontWeight: FontWeight.w700, color: statusColor),
      ),
    );
    final outBox = output == null
        ? null
        : Container(
            key: const Key('tester-output'),
            width: double.infinity,
            padding: const EdgeInsets.all(14),
            decoration: BoxDecoration(
              color: phone ? const Color(0xFF111114) : d.raised,
              borderRadius: BorderRadius.circular(phone ? 10 : 12),
              border: phone ? null : Border.all(color: d.hairline),
            ),
            child: SelectableText(
              output,
              style: PaiText.mono(size: 12.5, color: phone ? const Color(0xFFE8E8EA) : p.strong).copyWith(height: 1.5),
            ),
          );
    final errorText = error == null
        ? null
        : Text(
            error,
            key: const Key('tester-error'),
            style: TextStyle(fontSize: 13, height: 1.45, color: p.red),
          );

    if (phone) {
      return Container(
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
                pill,
                const SizedBox(width: 8),
                Expanded(
                  child: Text(
                    [_tookText(), ?_ranHow].where((x) => x.isNotEmpty).join(' · '),
                    style: TextStyle(fontSize: 13, color: p.muted),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 10),
            ?errorText,
            ?outBox,
          ],
        ),
      );
    }
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        PaiGroup(
          children: [
            PaiRow(title: 'Status', trailing: dot),
            PaiRow(
              title: 'Took',
              trailing: Text(
                _tookText(),
                key: const Key('tester-took'),
                style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: p.strong),
              ),
            ),
            PaiRow(
              title: 'Ran on',
              trailing: Text(
                where,
                style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: p.strong),
              ),
            ),
          ],
        ),
        if (errorText != null) ...[const SizedBox(height: 12), errorText],
        if (outBox != null) ...[
          const SizedBox(height: 16),
          Row(
            children: [
              Padding(
                padding: const EdgeInsets.only(left: 4),
                child: Text(
                  'Output',
                  style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: p.muted),
                ),
              ),
              const Spacer(),
              InkWell(
                key: const Key('tester-copy'),
                borderRadius: BorderRadius.circular(6),
                onTap: () => Clipboard.setData(ClipboardData(text: output!)),
                child: Padding(
                  padding: const EdgeInsets.symmetric(horizontal: 4, vertical: 2),
                  child: Text(
                    'Copy',
                    style: TextStyle(fontSize: 13, fontWeight: FontWeight.w500, color: d.accentText),
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 8),
          outBox,
        ],
      ],
    );
  }

  Widget _quietParam(BuildContext context, String key) {
    final p = context.pai;
    final raw = widget.capability.properties[key];
    if (raw is! Map) return const SizedBox.shrink();
    final schema = Map<String, dynamic>.from(raw);
    final type = schema['type']?.toString() ?? 'string';
    final description = schema['description']?.toString() ?? '';
    final enums = schema['enum'] as List?;
    final required = _required.contains(key);
    void change(dynamic v) => _set(() => _paramValues[key] = v);

    if (type == 'boolean' && (enums == null || enums.isEmpty)) {
      return Padding(
        padding: const EdgeInsets.only(bottom: 12),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            SizedBox(
              width: 24,
              height: 24,
              child: Checkbox(
                key: Key('tester-param-$key'),
                value: _paramValues[key] == true,
                onChanged: _busy ? null : (v) => change(v == true),
              ),
            ),
            const SizedBox(width: 10),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    key,
                    style: TextStyle(fontSize: 13.5, fontWeight: FontWeight.w600, color: p.strong),
                  ),
                  if (description.isNotEmpty) Text(description, style: TextStyle(fontSize: 12.5, color: p.muted)),
                ],
              ),
            ),
          ],
        ),
      );
    }

    final Widget field;
    if (enums != null && enums.isNotEmpty) {
      final current = enums.contains(_paramValues[key]) ? _paramValues[key] : enums.first;
      field = DropdownButtonFormField<dynamic>(
        key: ValueKey('tester-param-$key-$current'),
        initialValue: current,
        isDense: true,
        isExpanded: true,
        style: (Theme.of(context).textTheme.bodyMedium ?? const TextStyle()).copyWith(fontSize: 14, color: p.strong),
        icon: PaiIcon(PaiGlyphs.chevronDown, size: 14, color: p.muted),
        decoration: _testerDeco(context),
        items: [for (final v in enums) DropdownMenuItem<dynamic>(value: v, child: Text(v.toString()))],
        onChanged: _busy ? null : change,
      );
    } else if (type == 'object' || type == 'array') {
      // Structured values keep the editors the HUD sheet uses (key/value rows, JSON list).
      field = ParamField(name: key, schema: schema, value: _paramValues[key], onChanged: change);
    } else {
      final c = _quietText.putIfAbsent(key, () => TextEditingController(text: _paramValues[key]?.toString() ?? ''));
      final isNum = type == 'integer' || type == 'number';
      field = TextField(
        key: Key('tester-param-$key'),
        controller: c,
        enabled: !_busy,
        style: PaiText.mono(size: 13.5, color: p.strong),
        keyboardType: isNum ? TextInputType.numberWithOptions(decimal: type == 'number') : TextInputType.text,
        decoration: _testerDeco(context, mono: true),
        onChanged: (s) => change(switch (type) {
          'integer' => int.tryParse(s),
          'number' => double.tryParse(s),
          _ => s,
        }),
      );
    }
    final structured = type == 'object' || type == 'array';
    return Padding(
      padding: const EdgeInsets.only(bottom: 14),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          if (!structured) ...[
            Text.rich(
              TextSpan(
                children: [
                  TextSpan(
                    text: key,
                    style: TextStyle(fontSize: 13.5, fontWeight: FontWeight.w700, color: p.strong),
                  ),
                  if (required)
                    TextSpan(
                      text: ' required',
                      style: TextStyle(fontSize: 13.5, fontWeight: FontWeight.w500, color: p.red),
                    ),
                ],
              ),
            ),
            const SizedBox(height: 6),
          ],
          field,
          if (description.isNotEmpty && !structured)
            Padding(
              padding: const EdgeInsets.only(top: 6),
              child: Text(description, style: TextStyle(fontSize: 12.5, color: p.muted)),
            ),
        ],
      ),
    );
  }
}
