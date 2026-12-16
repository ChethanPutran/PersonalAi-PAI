part of 'capability_config_screen.dart';

// The quiet look's capability configuration (boards CapabilityConfig and PhoneCapabilityConfig, PAI-FE-011):
// every capability of the plugin as a row with its switch; a row opens to its parameters (name, type and default
// beside the value the planner gets when a request leaves it out). Saved with the same snapshot as the HUD screen.

extension _QuietCapabilityConfig on _CapabilityConfigScreenState {
  String get _where => widget.deviceName ?? 'this device';

  Widget _quietBuild(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final phone = paiIsPhone(context);
    final canPop = Navigator.of(context).canPop();
    final ready = !_loading && _error == null;

    final Widget body;
    if (_loading) {
      body = const Center(child: CircularProgressIndicator(strokeWidth: 2));
    } else if (_error != null) {
      body = Center(
        child: Padding(
          padding: const EdgeInsets.all(24),
          child: Text(
            _error!,
            key: const Key('config-error'),
            textAlign: TextAlign.center,
            style: TextStyle(fontSize: 13.5, color: p.red),
          ),
        ),
      );
    } else {
      body = ListView(
        key: const Key('config-list'),
        padding: EdgeInsets.fromLTRB(20, phone ? 4 : 32, 20, 28),
        children: [
          Center(
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 760),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  if (phone)
                    PaiLargeTitle(widget.plugin.name, subtitle: '$_where · version ${_version()}')
                  else
                    const PaiLargeTitle(
                      'Capabilities',
                      subtitle:
                          'Switch single capabilities off, or change the values PAI uses when a request '
                          'leaves a parameter out.',
                    ),
                  SizedBox(height: phone ? 18 : 22),
                  if (_capabilities.isEmpty)
                    Text('No capabilities to configure.', style: TextStyle(fontSize: 13.5, color: p.muted))
                  else
                    PaiGroup(dividerIndent: 0, children: [for (final c in _capabilities) _quietCapability(context, c)]),
                  Padding(
                    padding: const EdgeInsets.fromLTRB(4, 12, 4, 0),
                    child: Text(
                      'Settings are saved for $_where. A switched-off capability is never offered to the planner '
                      'there.',
                      style: TextStyle(fontSize: 12.5, color: p.muted),
                    ),
                  ),
                  if (phone && ready) ...[
                    const SizedBox(height: 20),
                    PaiPillButton(
                      key: const Key('config-save'),
                      label: _saving ? 'Saving…' : 'Save',
                      expand: true,
                      radius: 12,
                      height: 48,
                      onPressed: _saving ? null : _save,
                    ),
                  ],
                ],
              ),
            ),
          ),
        ],
      );
    }

    final header = phone
        ? Padding(
            padding: const EdgeInsets.only(left: 14),
            child: Align(
              alignment: Alignment.centerLeft,
              child: canPop ? _quietBack(context) : const SizedBox(height: 44),
            ),
          )
        : Container(
            height: 52,
            padding: const EdgeInsets.only(left: 20, right: 20),
            decoration: BoxDecoration(
              border: Border(bottom: BorderSide(color: d.hairline)),
            ),
            child: Row(
              children: [
                if (canPop) ...[_quietBack(context), const SizedBox(width: 14)],
                Expanded(
                  child: Text(
                    'Configure: ${widget.plugin.name}',
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: p.strong),
                  ),
                ),
                if (ready)
                  PaiPillButton(
                    key: const Key('config-save'),
                    label: _saving ? 'Saving…' : 'Save',
                    radius: 8,
                    height: 30,
                    onPressed: _saving ? null : _save,
                  ),
              ],
            ),
          );

    return Scaffold(
      backgroundColor: phone ? d.grouped : d.base,
      body: SafeArea(
        bottom: false,
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            header,
            Expanded(child: body),
          ],
        ),
      ),
    );
  }

  String _version() => widget.manager.installedVersion(widget.plugin.id) ?? widget.plugin.version;

  Widget _quietBack(BuildContext context) {
    final d = context.design;
    final phone = paiIsPhone(context);
    return Semantics(
      button: true,
      label: 'Back to Capabilities',
      excludeSemantics: true,
      child: InkWell(
        key: const Key('config-back'),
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
                'Capabilities',
                style: TextStyle(fontSize: phone ? 16 : 13, fontWeight: FontWeight.w500, color: d.accentText),
              ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _quietCapability(BuildContext context, PluginCapability c) {
    final d = context.design;
    final p = context.pai;
    final config = _caps[c.id];
    if (config == null) return const SizedBox.shrink();
    final enabled = config['enabled'] == true;
    final params = config['params'] as Map<String, dynamic>;
    final open = _open.contains(c.id);
    final props = [
      for (final e in c.properties.entries)
        if (e.value is Map) (e.key, Map<String, dynamic>.from(e.value as Map)),
    ];
    return Column(
      key: Key('config-cap-${c.id}'),
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        InkWell(
          key: Key('config-open-${c.id}'),
          onTap: () => _set(() => open ? _open.remove(c.id) : _open.add(c.id)),
          child: Padding(
            padding: const EdgeInsets.fromLTRB(14, 11, 14, 11),
            child: Row(
              children: [
                AnimatedRotation(
                  turns: open ? 0.25 : 0,
                  duration: PaiMotion.durationOf(context, PaiMotion.quick),
                  child: PaiIcon(PaiGlyphs.chevronRight, size: 13, color: p.muted),
                ),
                const SizedBox(width: 12),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        c.id,
                        style: PaiText.mono(
                          size: 13.5,
                          color: enabled ? p.strong : p.muted,
                        ).copyWith(fontWeight: FontWeight.w700),
                      ),
                      if (c.description.isNotEmpty)
                        Padding(
                          padding: const EdgeInsets.only(top: 2),
                          child: Text(c.description, style: TextStyle(fontSize: 12.5, color: p.muted)),
                        ),
                    ],
                  ),
                ),
                const SizedBox(width: 12),
                PaiSwitch(
                  key: Key('config-switch-${c.id}'),
                  value: enabled,
                  label: 'Offer ${c.id}',
                  onChanged: _saving ? null : (v) => _set(() => config['enabled'] = v),
                ),
              ],
            ),
          ),
        ),
        if (open)
          Padding(
            padding: const EdgeInsets.fromLTRB(14, 0, 14, 14),
            child: props.isEmpty
                ? Padding(
                    padding: const EdgeInsets.only(left: 26),
                    child: Text('No parameters.', style: TextStyle(fontSize: 12.5, color: p.muted)),
                  )
                : Container(
                    margin: EdgeInsets.only(left: paiIsPhone(context) ? 0 : 26),
                    decoration: BoxDecoration(
                      color: d.raised,
                      borderRadius: BorderRadius.circular(10),
                      border: Border.all(color: d.hairline),
                    ),
                    child: Column(
                      children: [
                        for (var i = 0; i < props.length; i++) ...[
                          if (i > 0) Divider(height: 1, thickness: 1, color: d.hairline),
                          _quietParam(context, c.id, props[i].$1, props[i].$2, params, enabled && !_saving),
                        ],
                      ],
                    ),
                  ),
          ),
      ],
    );
  }

  Widget _quietParam(
    BuildContext context,
    String capId,
    String name,
    Map<String, dynamic> schema,
    Map<String, dynamic> params,
    bool enabled,
  ) {
    final p = context.pai;
    final phone = paiIsPhone(context);
    final type = schema['type']?.toString() ?? 'string';
    final description = schema['description']?.toString() ?? '';
    final def = schema['default'];
    final label = Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text.rich(
          TextSpan(
            children: [
              TextSpan(
                text: name,
                style: PaiText.mono(size: 13, color: p.strong).copyWith(fontWeight: FontWeight.w700),
              ),
              TextSpan(
                text: '  $type',
                style: TextStyle(fontSize: 11.5, color: p.muted),
              ),
            ],
          ),
        ),
        const SizedBox(height: 2),
        Text(def == null ? 'No default' : 'Default: $def', style: TextStyle(fontSize: 11.5, color: p.muted)),
      ],
    );
    final value = Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        _quietField(context, capId, name, type, schema, params, enabled),
        if (description.isNotEmpty)
          Padding(
            padding: const EdgeInsets.only(top: 6),
            child: Text(description, style: TextStyle(fontSize: 12, color: p.muted)),
          ),
      ],
    );
    return Padding(
      key: Key('config-param-$capId-$name'),
      padding: const EdgeInsets.fromLTRB(14, 12, 14, 12),
      child: phone
          ? Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [label, const SizedBox(height: 8), value])
          : Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                SizedBox(width: 216, child: label),
                Expanded(child: value),
              ],
            ),
    );
  }

  InputDecoration _quietDeco(BuildContext context, {String? hint}) {
    final d = context.design;
    final p = context.pai;
    OutlineInputBorder b(Color c, [double w = 1]) => OutlineInputBorder(
      borderRadius: BorderRadius.circular(8),
      borderSide: BorderSide(color: c, width: w),
    );
    return InputDecoration(
      isDense: true,
      hintText: hint,
      hintStyle: TextStyle(fontSize: 13.5, color: p.faint),
      filled: true,
      fillColor: d.raised,
      contentPadding: const EdgeInsets.symmetric(horizontal: 11, vertical: 10),
      border: b(d.hairlineStrong),
      enabledBorder: b(d.hairlineStrong),
      disabledBorder: b(d.hairline),
      focusedBorder: b(d.accent, 1.5),
    );
  }

  Widget _quietField(
    BuildContext context,
    String capId,
    String name,
    String type,
    Map<String, dynamic> schema,
    Map<String, dynamic> params,
    bool enabled,
  ) {
    final p = context.pai;
    final style = TextStyle(fontSize: 13.5, color: p.strong);
    void change(dynamic v) => _set(() => params[name] = v);
    final enumValues = schema['enum'] as List<dynamic>?;
    if (enumValues != null && enumValues.isNotEmpty) {
      final selected = enumValues.contains(params[name]) ? params[name] : enumValues.first;
      return DropdownButtonFormField<dynamic>(
        key: ValueKey('config-$capId-$name-$selected'),
        initialValue: selected,
        isExpanded: true,
        isDense: true,
        style: (Theme.of(context).textTheme.bodyMedium ?? const TextStyle()).copyWith(fontSize: 13.5, color: p.strong),
        icon: PaiIcon(PaiGlyphs.chevronDown, size: 14, color: p.muted),
        decoration: _quietDeco(context),
        items: [for (final v in enumValues) DropdownMenuItem<dynamic>(value: v, child: Text(v.toString()))],
        onChanged: enabled ? change : null,
      );
    }
    if (type == 'boolean') {
      final on = params[name] == true;
      return Row(
        children: [
          PaiSwitch(key: Key('config-$capId-$name'), value: on, label: name, onChanged: enabled ? change : null),
          const SizedBox(width: 8),
          Text(on ? 'On' : 'Off', style: TextStyle(fontSize: 13, color: p.strong)),
        ],
      );
    }
    final controller = _controllers[_controllerKey(capId, name)];
    final multiline = type == 'object' || type == 'array';
    return TextField(
      key: Key('config-$capId-$name'),
      controller: controller,
      enabled: enabled,
      style: multiline ? PaiText.mono(size: 13, color: p.strong) : style,
      minLines: multiline ? 2 : 1,
      maxLines: multiline ? 5 : 1,
      keyboardType: switch (type) {
        'integer' => const TextInputType.numberWithOptions(signed: true),
        'number' => const TextInputType.numberWithOptions(signed: true, decimal: true),
        _ => null,
      },
      inputFormatters: switch (type) {
        'integer' => [FilteringTextInputFormatter.allow(RegExp(r'^-?\d*'))],
        'number' => [FilteringTextInputFormatter.allow(RegExp(r'^-?\d*\.?\d*'))],
        _ => null,
      },
      decoration: _quietDeco(
        context,
        hint: switch (type) {
          'object' => '{"key": "value"}',
          'array' => '["item"]',
          _ => null,
        },
      ),
      onChanged: (text) {
        switch (type) {
          case 'integer':
            change(text.isEmpty ? null : int.tryParse(text));
          case 'number':
            change(text.isEmpty ? null : double.tryParse(text));
          case 'object' || 'array':
            try {
              final parsed = jsonDecode(text);
              if (type == 'object' && parsed is Map) change(Map<String, dynamic>.from(parsed));
              if (type == 'array' && parsed is List) change(parsed);
            } catch (_) {
              // Keep the last valid JSON value until the input is valid (same as the HUD screen).
            }
          default:
            change(text);
        }
      },
    );
  }
}
