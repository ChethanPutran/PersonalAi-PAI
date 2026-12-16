part of 'plugin_settings_form.dart';

// The quiet look's settings form (boards PluginSettings and PhonePluginSettings, PAI-FE-011): a bold label with
// its description and a Reset link, then the value: folder and pattern lists as grouped rows with an add field,
// a switch as a grouped row, text / numbers / choices as quiet fields. Same values, rules and errors as the HUD
// form; only the drawing differs.

extension _QuietSettingsForm on _PluginSettingsFormState {
  InputDecoration _quietDeco(BuildContext context, {String? hint, bool mono = false}) {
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

  void _reset(SettingField f) {
    final d = _PluginSettingsFormState._copyValue(f.defaultValue);
    _text.remove(f.key)?.dispose();
    _set(f.key, d);
  }

  Widget _quietField(BuildContext context, SettingField f) {
    final p = context.pai;
    final d = context.design;
    final error = widget.errors[f.key] ?? _localErrors[f.key];
    final isDefault = sameSettingValue(_values[f.key], f.defaultValue);
    final canReset = f.defaultValue != null && !isDefault && widget.enabled;
    final reset = canReset
        ? InkWell(
            key: Key('setting-reset-${f.key}'),
            borderRadius: BorderRadius.circular(6),
            onTap: () => _reset(f),
            child: Padding(
              padding: const EdgeInsets.symmetric(horizontal: 4, vertical: 2),
              child: Text(
                'Reset',
                style: TextStyle(fontSize: 13, fontWeight: FontWeight.w500, color: d.accentText),
              ),
            ),
          )
        : null;

    final errorLine = error == null
        ? null
        : Padding(
            key: Key('setting-error-${f.key}'),
            padding: const EdgeInsets.only(top: 6, left: 4),
            child: Text(error, style: TextStyle(fontSize: 12.5, color: p.red)),
          );

    if (f.kind == SettingKind.boolean) {
      return Column(
        key: Key('setting-${f.key}'),
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          PaiGroup(
            children: [
              PaiRow(
                title: f.title,
                subtitle: f.description.isEmpty ? null : f.description,
                strong: true,
                trailing: PaiSwitch(
                  key: Key('setting-switch-${f.key}'),
                  value: _values[f.key] == true,
                  label: f.title,
                  onChanged: widget.enabled ? (v) => _set(f.key, v) : null,
                ),
              ),
            ],
          ),
          ?errorLine,
        ],
      );
    }

    final body = switch (f.kind) {
      SettingKind.stringList => _quietList(context, f, paths: f.isPaths),
      SettingKind.string when f.options.isNotEmpty => _quietChoice(context, f),
      SettingKind.string || SettingKind.integer || SettingKind.number => _quietText(context, f),
      _ => Text('This setting cannot be edited in the app.', style: TextStyle(fontSize: 13, color: p.muted)),
    };
    return Column(
      key: Key('setting-${f.key}'),
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Padding(
          padding: const EdgeInsets.symmetric(horizontal: 4),
          child: Row(
            children: [
              Expanded(
                child: Text(
                  f.title,
                  style: TextStyle(fontSize: 13.5, fontWeight: FontWeight.w700, color: p.strong),
                ),
              ),
              ?reset,
            ],
          ),
        ),
        if (f.description.isNotEmpty)
          Padding(
            padding: const EdgeInsets.fromLTRB(4, 4, 4, 0),
            child: Text(f.description, style: TextStyle(fontSize: 12.5, height: 1.45, color: p.muted)),
          ),
        const SizedBox(height: 10),
        body,
        ?errorLine,
        if (f.defaultValue != null && f.kind != SettingKind.stringList)
          Padding(
            padding: const EdgeInsets.fromLTRB(4, 6, 4, 0),
            child: Text(
              'Default: ${_describeDefault(f)}',
              key: Key('setting-default-${f.key}'),
              style: TextStyle(fontSize: 12, color: p.faint),
            ),
          ),
      ],
    );
  }

  /// A list of folders or of text values: one grouped row per item with a remove button, then an add field.
  Widget _quietList(BuildContext context, SettingField f, {required bool paths}) {
    final d = context.design;
    final p = context.pai;
    final items = _list(f.key);
    final atMax = f.maxItems != null && items.length >= f.maxItems!;
    final add = _ctrl('add:${f.key}');
    final prefix = paths ? 'paths' : 'list';
    void submit() {
      final raw = add.text.trim();
      if (paths) {
        final problem = folderProblem(raw);
        if (problem != null) {
          _mark(() => _localErrors[f.key] = problem);
          return;
        }
      } else if (raw.isEmpty) {
        return;
      }
      var v = raw;
      while (paths && v.length > 1 && v.endsWith('/')) {
        v = v.substring(0, v.length - 1);
      }
      if (items.contains(v)) {
        _mark(
          () => _localErrors[f.key] = paths ? 'That folder is already in the list.' : 'That is already in the list.',
        );
        return;
      }
      add.clear();
      _set(f.key, [...items, v]);
    }

    final addRow = Row(
      children: [
        Expanded(
          child: TextField(
            key: Key('$prefix-add-${f.key}'),
            controller: add,
            enabled: widget.enabled && !atMax,
            autocorrect: false,
            enableSuggestions: false,
            keyboardType: paths ? TextInputType.url : TextInputType.text,
            style: PaiText.mono(size: 13, color: p.strong),
            decoration: _quietDeco(
              context,
              mono: true,
              hint: atMax
                  ? 'Limit of ${f.maxItems} reached'
                  : (paths ? (f.suggestions.firstOrNull?.path ?? '/data/pai/reports') : 'Add one'),
            ),
            onSubmitted: (_) => submit(),
          ),
        ),
        const SizedBox(width: 8),
        PaiPillButton(
          key: Key('$prefix-add-btn-${f.key}'),
          label: 'Add',
          filled: false,
          radius: 8,
          height: 36,
          onPressed: widget.enabled && !atMax ? submit : null,
        ),
      ],
    );

    // Folders that are always off limits read as a set of tags (board PluginSettings), not as a list to manage.
    if (paths && RegExp('denied|blocked|never|exclude', caseSensitive: false).hasMatch(f.key)) {
      return Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Wrap(
            spacing: 6,
            runSpacing: 6,
            children: [
              for (var i = 0; i < items.length; i++)
                Container(
                  key: Key('$prefix-row-${f.key}-$i'),
                  padding: const EdgeInsets.only(left: 10),
                  decoration: BoxDecoration(color: d.field, borderRadius: BorderRadius.circular(14)),
                  child: Row(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      Text(items[i], style: PaiText.mono(size: 12.5, color: p.strong)),
                      InkWell(
                        key: Key('$prefix-remove-${f.key}-$i'),
                        customBorder: const CircleBorder(),
                        onTap: widget.enabled ? () => _set(f.key, [...items]..removeAt(i)) : null,
                        child: Padding(
                          padding: const EdgeInsets.fromLTRB(6, 6, 8, 6),
                          child: PaiIcon(PaiGlyphs.close, size: 10, color: p.muted),
                        ),
                      ),
                    ],
                  ),
                ),
              if (items.isEmpty)
                Text(
                  'None.',
                  key: Key('$prefix-empty-${f.key}'),
                  style: TextStyle(fontSize: 13, color: p.muted),
                ),
            ],
          ),
          const SizedBox(height: 10),
          addRow,
        ],
      );
    }

    final rows = <Widget>[
      for (var i = 0; i < items.length; i++)
        Padding(
          key: Key('$prefix-row-${f.key}-$i'),
          padding: const EdgeInsets.fromLTRB(14, 4, 4, 4),
          child: Row(
            children: [
              if (paths) ...[PaiIcon(PaiGlyphs.folder, size: 15, color: d.accentText), const SizedBox(width: 10)],
              Expanded(
                child: Text(items[i], style: PaiText.mono(size: 13, color: p.strong)),
              ),
              IconButton(
                key: Key('$prefix-remove-${f.key}-$i'),
                tooltip: 'Remove ${items[i]}',
                visualDensity: VisualDensity.compact,
                icon: PaiIcon(PaiGlyphs.close, size: 14, color: p.muted),
                onPressed: widget.enabled ? () => _set(f.key, [...items]..removeAt(i)) : null,
              ),
            ],
          ),
        ),
      if (items.isEmpty)
        Padding(
          padding: const EdgeInsets.fromLTRB(14, 12, 14, 12),
          child: Text(
            paths ? 'No folders.' : 'None.',
            key: Key('$prefix-empty-${f.key}'),
            style: TextStyle(fontSize: 13, color: p.muted),
          ),
        ),
      Padding(padding: const EdgeInsets.all(10), child: addRow),
    ];
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        PaiGroup(dividerIndent: 0, children: rows),
        if (paths && f.suggestions.isNotEmpty) ...[
          const SizedBox(height: 10),
          Wrap(
            spacing: 6,
            runSpacing: 6,
            children: [
              for (final s in f.suggestions)
                Tooltip(
                  message: s.path,
                  child: InkWell(
                    key: Key('paths-suggest-${f.key}-${s.path}'),
                    borderRadius: BorderRadius.circular(14),
                    onTap: widget.enabled && !items.contains(s.path) && !atMax
                        ? () => _set(f.key, [...items, s.path])
                        : null,
                    child: Container(
                      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
                      decoration: BoxDecoration(color: d.field, borderRadius: BorderRadius.circular(14)),
                      child: Row(
                        mainAxisSize: MainAxisSize.min,
                        children: [
                          PaiIcon(items.contains(s.path) ? PaiGlyphs.check : PaiGlyphs.plus, size: 12, color: p.muted),
                          const SizedBox(width: 5),
                          Text(s.label, style: TextStyle(fontSize: 12.5, color: p.strong)),
                        ],
                      ),
                    ),
                  ),
                ),
            ],
          ),
        ],
      ],
    );
  }

  Widget _quietText(BuildContext context, SettingField f) {
    final p = context.pai;
    final isNum = f.kind == SettingKind.integer || f.kind == SettingKind.number;
    final c = _ctrl(f.key, _values[f.key]?.toString() ?? '');
    return TextField(
      key: Key('setting-input-${f.key}'),
      controller: c,
      enabled: widget.enabled,
      style: TextStyle(fontSize: 14, color: p.strong),
      keyboardType: isNum ? const TextInputType.numberWithOptions(decimal: true, signed: true) : TextInputType.text,
      decoration: _quietDeco(context),
      onChanged: (t) {
        if (!isNum) return _set(f.key, t);
        final n = f.kind == SettingKind.integer ? int.tryParse(t.trim()) : num.tryParse(t.trim());
        if (n == null) {
          _mark(() => _localErrors[f.key] = 'Enter a number.');
          return;
        }
        _set(f.key, n);
      },
    );
  }

  Widget _quietChoice(BuildContext context, SettingField f) {
    final p = context.pai;
    return DropdownButtonFormField<String>(
      key: Key('setting-choice-${f.key}'),
      initialValue: f.options.contains(_values[f.key]) ? _values[f.key] as String : null,
      isDense: true,
      isExpanded: true,
      style: (Theme.of(context).textTheme.bodyMedium ?? const TextStyle()).copyWith(fontSize: 14, color: p.strong),
      icon: PaiIcon(PaiGlyphs.chevronDown, size: 14, color: p.muted),
      decoration: _quietDeco(context),
      items: [for (final o in f.options) DropdownMenuItem(value: o, child: Text(o))],
      onChanged: widget.enabled ? (v) => v == null ? null : _set(f.key, v) : null,
    );
  }
}
