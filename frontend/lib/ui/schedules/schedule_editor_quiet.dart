part of 'schedule_editor_sheet.dart';

// The quiet look of the automation editor (boards AutomationEditor and PhoneAutomationEditor, PAI-FE-011). Desktop:
// a dialog with labelled fields, two to a row where they belong together, the plain-words summary in a mono box,
// the approval note, Cancel and Create. Phone: a sheet with Cancel / title / Create at the top and the fields as
// grouped rows. The state, the checks, saving and approval are the HUD sheet's; after a save that still needs
// approval the HUD "Saved" view is shown.

const _kQuietRepeat = <RepeatChoice, String>{
  RepeatChoice.once: 'Once',
  RepeatChoice.hourly: 'Every hour',
  RepeatChoice.daily: 'Daily',
  RepeatChoice.weekly: 'Weekly',
  RepeatChoice.monthly: 'Monthly',
  RepeatChoice.yearly: 'Yearly',
  RepeatChoice.customCron: 'Custom cron…',
};

const _kQuietCatchUp = <String, String>{
  'once': 'Run once when back',
  'all': 'Run every missed time',
  'none': 'Skip it',
};

String _two(int n) => n.toString().padLeft(2, '0');

extension _QuietScheduleEditor on _ScheduleEditorSheetState {
  bool get _qNeedsTime =>
      _timing.repeat == RepeatChoice.once ||
      (_timing.repeat != RepeatChoice.customCron &&
          _timing.repeat != RepeatChoice.hourly &&
          _timing.repeat != RepeatChoice.keepInterval);

  String get _qTimeLabel {
    final t = _timing.fireAt.toLocal();
    final hm = '${_two(t.hour)}:${_two(t.minute)}';
    if (_timing.repeat != RepeatChoice.once) return hm;
    const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
    return '${t.day} ${months[t.month - 1]} ${t.year}, $hm';
  }

  Map<RepeatChoice, String> get _qRepeatItems => {
    ..._kQuietRepeat,
    if (_timing.repeat == RepeatChoice.keepInterval)
      RepeatChoice.keepInterval: 'Every ${_timing.intervalSeconds}s (unchanged)',
  };

  Map<int?, String> get _qGraceItems {
    final items = {..._ScheduleEditorSheetState._graceChoices};
    if (!items.containsKey(_graceSeconds)) items[_graceSeconds] = '${_graceSeconds}s';
    return items;
  }

  void _qSetRepeat(RepeatChoice v) => _set(() {
    _timing = _timing.copyWith(repeat: v);
    _dirty = true;
  });

  void _qSetKind(ActionKind k) {
    if (_editing) return;
    _set(() {
      _kind = k;
      _fieldErrors = const {};
      _banner = const [];
    });
    if (_kind == ActionKind.plugin && _caps.isEmpty && !_capsLoading) _loadCapabilities();
  }

  Future<void> _qPickAction() async {
    final cap = _capability;
    final picked = await showCapabilityPicker(
      context,
      capabilities: cap != null && !_caps.any((c) => c.id == cap.id) ? [..._caps, cap] : _caps,
      selectedId: cap?.id,
    );
    if (picked != null) _selectCapability(picked);
  }

  /// The device choices for the current action: the devices that offer it (plugin), or any online one (reminder).
  Map<String?, String> get _qDeviceItems {
    if (_kind == ActionKind.plugin) {
      final cap = _capability;
      return {for (final id in cap?.deviceIds ?? const <String>[]) id: _deviceName(id)};
    }
    return {null: 'Any online device', for (final d in _devices) d.id: _deviceName(d.id)};
  }

  String? get _qDevice => _kind == ActionKind.plugin ? _pluginDeviceId : _reminderDeviceId;

  void _qSetDevice(String? id) => _set(() {
    if (_kind == ActionKind.plugin) {
      _pluginDeviceId = id;
    } else {
      _reminderDeviceId = id;
    }
    _dirty = true;
  });

  // ------------------------------------------------------------------ pieces

  /// A select: on desktop a 34 px box with the value and a chevron; on a phone the value at the right of a row.
  Widget _qSelect<T>({
    required Key key,
    required String tooltip,
    required Map<T, String> items,
    required T value,
    required ValueChanged<T> onSelected,
    bool enabled = true,
    String? placeholder,
  }) {
    final d = context.design;
    final p = context.pai;
    final phone = paiIsPhone(context);
    final label = items[value] ?? placeholder ?? 'Choose';
    return PopupMenuButton<T>(
      key: key,
      tooltip: tooltip,
      enabled: enabled,
      initialValue: value,
      onSelected: onSelected,
      itemBuilder: (_) => [for (final e in items.entries) PopupMenuItem<T>(value: e.key, child: Text(e.value))],
      child: phone
          ? Row(
              mainAxisSize: MainAxisSize.min,
              children: [
                Flexible(
                  child: Text(
                    label,
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(fontSize: 16, color: p.muted),
                  ),
                ),
                const SizedBox(width: 6),
                PaiIcon(PaiGlyphs.chevronRight, size: 14, color: p.faint),
              ],
            )
          : Container(
              height: 34,
              padding: const EdgeInsets.symmetric(horizontal: 12),
              decoration: BoxDecoration(
                color: d.raised,
                borderRadius: BorderRadius.circular(8),
                border: Border.all(color: d.hairlineStrong),
              ),
              child: Row(
                children: [
                  Expanded(
                    child: Text(
                      label,
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: TextStyle(fontSize: 14, color: items.containsKey(value) ? p.strong : p.faint),
                    ),
                  ),
                  PaiIcon(PaiGlyphs.chevronDown, size: 13, color: p.muted),
                ],
              ),
            ),
    );
  }

  Widget _qLabelled(String label, Widget field, {String? error}) {
    final p = context.pai;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Padding(
          padding: const EdgeInsets.only(bottom: 6),
          child: Text(
            label,
            style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: p.muted),
          ),
        ),
        field,
        if (error != null)
          Padding(
            padding: const EdgeInsets.only(top: 4),
            child: Text(error, style: TextStyle(fontSize: 12, color: p.red)),
          ),
      ],
    );
  }

  Widget _qTimeBox() {
    final d = context.design;
    final p = context.pai;
    return Material(
      color: d.raised,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(8),
        side: BorderSide(color: d.hairlineStrong),
      ),
      child: InkWell(
        key: const Key('editor-time'),
        borderRadius: BorderRadius.circular(8),
        onTap: _pickDateTime,
        child: Container(
          height: 34,
          padding: const EdgeInsets.symmetric(horizontal: 12),
          alignment: Alignment.centerLeft,
          child: Text(_qTimeLabel, style: TextStyle(fontSize: 14, color: p.strong)),
        ),
      ),
    );
  }

  Widget _qActionBox() {
    final d = context.design;
    final p = context.pai;
    final cap = _capability;
    final (glyph, color) = pluginTile(cap?.pluginId ?? '');
    final error = _fieldErrors['capability'];
    return Material(
      color: d.raised,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(8),
        side: BorderSide(color: error != null ? p.red : d.hairlineStrong),
      ),
      child: InkWell(
        key: const Key('editor-action'),
        borderRadius: BorderRadius.circular(8),
        onTap: _caps.isEmpty && cap == null ? null : _qPickAction,
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
          child: Row(
            children: [
              if (cap != null) ...[PaiTile(glyph, color: color, size: 24), const SizedBox(width: 10)],
              Expanded(
                child: cap == null
                    ? Text('Choose an action…', style: TextStyle(fontSize: 14, color: p.faint))
                    : Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(
                            cap.label,
                            style: TextStyle(
                              fontFamily: PaiFonts.mono,
                              fontSize: 13,
                              fontWeight: FontWeight.w600,
                              color: p.strong,
                            ),
                          ),
                          if (cap.description.isNotEmpty)
                            Text(
                              cap.description,
                              maxLines: 1,
                              overflow: TextOverflow.ellipsis,
                              style: TextStyle(fontSize: 12.5, color: p.muted),
                            ),
                        ],
                      ),
              ),
              PaiIcon(PaiGlyphs.chevronDown, size: 13, color: p.muted),
            ],
          ),
        ),
      ),
    );
  }

  /// Loading / failed / blocked states of the plugin list, and the device problems, as quiet lines.
  List<Widget> _qPluginNotes() {
    final p = context.pai;
    final cap = _capability;
    final out = <Widget>[];
    if (_capsLoading) {
      out.add(const Padding(padding: EdgeInsets.symmetric(vertical: 8), child: LinearProgressIndicator(minHeight: 2)));
    } else if (_capsError != null) {
      out.add(
        PaiNote(
          _capsError!,
          lead: 'Could not load the available actions.',
          tone: PaiNoteTone.bad,
          action: PaiFormButton('Retry', onPressed: _loadCapabilities),
        ),
      );
    } else if (_caps.isEmpty && cap == null) {
      out.add(Text('No plugin actions can be scheduled yet.', style: TextStyle(fontSize: 13, color: p.muted)));
    }
    if (cap != null && !cap.schedulable) {
      out.add(
        Text(cap.blockedReason ?? 'This action cannot be scheduled.', style: TextStyle(fontSize: 13, color: p.amber)),
      );
    }
    if (cap != null && cap.schedulable && cap.deviceIds.isEmpty) {
      out.add(Text('No device currently provides this action.', style: TextStyle(fontSize: 13, color: p.amber)));
    }
    return [for (final w in out) Padding(padding: const EdgeInsets.only(top: 10), child: w)];
  }

  /// What a script does, to read: it is changed by asking for a new one.
  List<Widget> _qScript() {
    final script = _script;
    if (script == null) return const [];
    return [
      const SizedBox(height: 16),
      _qLabelled('What it does', ScheduledScriptView(script: script, deviceName: _deviceName)),
      const SizedBox(height: 4),
      Text(
        kScriptChangeHint,
        key: const Key('script-change-hint'),
        style: TextStyle(fontSize: 13, height: 1.4, color: context.pai.muted),
      ),
    ];
  }

  /// The approval note: for a new action, what the board says; when editing, the HUD sheet's chip, banner and lines.
  List<Widget> _qConsent() {
    final cap = _capability;
    if (_script != null) return [const SizedBox(height: 16), ..._consentSection(context, null)];
    if (_kind != ActionKind.plugin || cap == null) return const [];
    if (_current == null) {
      if (!cap.requiresConsent) return const [];
      return [
        const SizedBox(height: 16),
        const PaiNote(
          'You can approve it right after saving. Until then it is skipped instead of running. Changing the action, '
          'its parameters or the device resets the approval.',
          key: Key('editor-consent-note'),
          lead: 'This action needs your approval to run on its own.',
          tone: PaiNoteTone.warn,
          glyph: PaiGlyphs.shield,
          leadAbove: true,
        ),
      ];
    }
    final rest = _consentSection(context, cap);
    return rest.isEmpty ? const [] : [const SizedBox(height: 16), ...rest];
  }

  List<Widget> _qErrors() {
    final p = context.pai;
    return [
      for (final m in [..._banner, ?_error])
        Padding(
          padding: const EdgeInsets.only(top: 12),
          child: Text(m, style: TextStyle(fontSize: 13, color: p.red)),
        ),
    ];
  }

  Widget? _qSummary() {
    final words = _summaryWords;
    if (words == null) return null;
    return Text(
      words,
      key: const Key('editor-summary'),
      style: paiIsPhone(context)
          ? TextStyle(fontSize: 13, color: context.pai.muted)
          : TextStyle(fontFamily: PaiFonts.mono, fontSize: 13, color: context.pai.strong),
    );
  }

  String get _qHeading => _script != null
      ? 'Edit script'
      : _editing
      ? (_kind == ActionKind.plugin ? 'Edit plugin action' : 'Edit reminder')
      : (_kind == ActionKind.plugin ? 'New plugin action' : 'New reminder');

  String get _qSubmitLabel =>
      _editing ? 'Save changes' : (_kind == ActionKind.plugin ? 'Create action' : 'Create reminder');

  Widget _qKindSegments() => PaiSegments<ActionKind>(
    key: const Key('editor-kind'),
    expand: true,
    items: const [
      (ActionKind.reminder, 'Reminder', Key('editor-kind-reminder')),
      (ActionKind.plugin, 'Plugin action', Key('editor-kind-plugin')),
    ],
    value: _kind,
    onChanged: _qSetKind,
  );

  // ------------------------------------------------------------------ after saving

  /// Saved, still needs approval: what was saved, why it waits, and the two choices. Approving opens the same
  /// confirmation dialog as everywhere else; "Not now" leaves it saved and unapproved.
  Widget _qSaved(BuildContext context, Schedule saved) {
    final p = context.pai;
    final phone = paiIsPhone(context);
    final status = saved.consentStatus(_now);
    final approve = PaiPillButton(
      key: const Key('saved-approve'),
      label: _approving ? 'Approving…' : 'Approve…',
      glyph: PaiGlyphs.shield,
      radius: phone ? 12 : 9,
      height: phone ? 46 : 34,
      expand: phone,
      onPressed: _approving ? null : _approve,
    );
    final notNow = PaiPillButton(
      key: const Key('saved-not-now'),
      label: 'Not now',
      filled: false,
      outlined: true,
      radius: phone ? 12 : 9,
      height: phone ? 46 : 34,
      expand: phone,
      onPressed: () => Navigator.pop(context, true),
    );
    return Padding(
      padding: EdgeInsets.only(bottom: MediaQuery.of(context).viewInsets.bottom),
      child: SingleChildScrollView(
        padding: phone ? const EdgeInsets.fromLTRB(20, 8, 20, 24) : const EdgeInsets.fromLTRB(24, 22, 24, 22),
        child: Column(
          key: const Key('editor-saved'),
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Row(
              children: [
                PaiTile(PaiGlyphs.check, color: p.green, size: phone ? 36 : 32),
                const SizedBox(width: 12),
                Expanded(
                  child: Text(
                    'Saved',
                    style: TextStyle(fontSize: 20, fontWeight: FontWeight.w700, letterSpacing: -0.3, color: p.strong),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 14),
            Text(
              '"${saved.title}" is saved.',
              style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: p.strong),
            ),
            const SizedBox(height: 4),
            Text(
              'Runs ${_capability?.label ?? saved.actionLabel} · ${saved.repeatLabel}',
              style: TextStyle(fontFamily: PaiFonts.mono, fontSize: 12.5, color: p.muted),
            ),
            if (_resetNote) ...[
              const SizedBox(height: 14),
              const PaiNote(
                'Approve it again to let it run on its own.',
                key: Key('consent-reset-note'),
                lead: kConsentResetMessage,
                tone: PaiNoteTone.warn,
              ),
            ],
            const SizedBox(height: 14),
            PaiNote(
              status == ConsentStatus.expired
                  ? 'The previous approval has expired. Until you approve it again, it is skipped instead of running.'
                  : 'Until you approve it, it is skipped instead of running. You can also approve it later from '
                        'Automations.',
              key: const Key('saved-consent-note'),
              lead: kConsentNeededMessage,
              tone: PaiNoteTone.warn,
              glyph: PaiGlyphs.shield,
              leadAbove: true,
            ),
            ..._qErrors(),
            const SizedBox(height: 18),
            if (phone) ...[
              approve,
              const SizedBox(height: 10),
              notNow,
            ] else
              Row(mainAxisAlignment: MainAxisAlignment.end, children: [notNow, const SizedBox(width: 10), approve]),
          ],
        ),
      ),
    );
  }

  // ------------------------------------------------------------------ build

  Widget _quietBuild(BuildContext context) => paiIsPhone(context) ? _qPhone(context) : _qDesktop(context);

  Widget _qDesktop(BuildContext context) {
    final p = context.pai;
    final plugin = _kind == ActionKind.plugin;
    final cap = _capability;
    final summary = _qSummary();
    final timeField = _timing.repeat == RepeatChoice.customCron
        ? _qLabelled(
            'Cron expression',
            PaiTextBox(
              key: const Key('editor-cron'),
              controller: _cronCtrl,
              large: true,
              mono: true,
              hint: '0 9 * * *',
              error: _fieldErrors['cron'] != null,
              onChanged: (_) => _touch(),
            ),
            error: _fieldErrors['cron'],
          )
        : _qNeedsTime
        ? _qLabelled(_timing.repeat == RepeatChoice.once ? 'Date and time' : 'Time of day', _qTimeBox())
        : const SizedBox.shrink();
    final deviceItems = _qDeviceItems;
    final showDevice = plugin ? (cap != null && cap.deviceIds.isNotEmpty) : widget.profileService != null;

    return Padding(
      padding: EdgeInsets.only(bottom: MediaQuery.of(context).viewInsets.bottom),
      child: SingleChildScrollView(
        padding: const EdgeInsets.fromLTRB(24, 22, 24, 22),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text(
              _qHeading,
              style: TextStyle(fontSize: 20, fontWeight: FontWeight.w700, letterSpacing: -0.3, color: p.strong),
            ),
            const SizedBox(height: 14),
            if (_script == null) ...[_qKindSegments(), const SizedBox(height: 14)],
            _qLabelled(
              'Title',
              PaiTextBox(
                key: const Key('editor-title'),
                controller: _titleCtrl,
                large: true,
                hint: plugin ? 'Morning photo' : 'Water the plants',
                error: _fieldErrors['title'] != null,
                onChanged: (_) => _touch(),
              ),
              error: _fieldErrors['title'],
            ),
            if (!plugin) ...[
              const SizedBox(height: 12),
              _qLabelled(
                'Details (optional)',
                PaiTextBox(
                  key: const Key('editor-body'),
                  controller: _bodyCtrl,
                  large: true,
                  error: _fieldErrors['body'] != null,
                  onChanged: (_) => _touch(),
                ),
                error: _fieldErrors['body'],
              ),
            ],
            const SizedBox(height: 12),
            Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Expanded(
                  child: _qLabelled(
                    'Repeat',
                    _qSelect<RepeatChoice>(
                      key: const Key('editor-repeat'),
                      tooltip: 'Repeat',
                      items: _qRepeatItems,
                      value: _timing.repeat,
                      onSelected: _qSetRepeat,
                    ),
                  ),
                ),
                const SizedBox(width: 12),
                Expanded(child: timeField),
              ],
            ),
            if (_fieldErrors['fire_at'] != null || _fieldErrors['interval_seconds'] != null)
              Padding(
                padding: const EdgeInsets.only(top: 4),
                child: Text(
                  _fieldErrors['fire_at'] ?? _fieldErrors['interval_seconds']!,
                  style: TextStyle(fontSize: 12, color: p.red),
                ),
              ),
            ..._qScript(),
            if (_picksAction) ...[
              const SizedBox(height: 12),
              _qLabelled('Action', _qActionBox(), error: _fieldErrors['capability']),
              ..._qPluginNotes(),
            ],
            if (showDevice) ...[
              const SizedBox(height: 12),
              _qLabelled(
                'Run on',
                _qSelect<String?>(
                  key: const Key('editor-device'),
                  tooltip: 'Run on',
                  items: deviceItems,
                  value: _qDevice,
                  placeholder: 'Choose a device',
                  enabled: !_loadingDevices,
                  onSelected: _qSetDevice,
                ),
                error: _fieldErrors['target_device_id'],
              ),
            ],
            if (plugin && _params != null && !_params!.spec.isEmpty) ...[
              const SizedBox(height: 12),
              _qLabelled('Parameters', ParamForm(controller: _params!)),
            ],
            const SizedBox(height: 12),
            Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Expanded(
                  child: _qLabelled(
                    'If a run is missed',
                    _qSelect<String>(
                      key: const Key('editor-catchup'),
                      tooltip: 'If a run is missed',
                      items: _kQuietCatchUp,
                      value: _catchUp,
                      onSelected: (v) => _set(() {
                        _catchUp = v;
                        _dirty = true;
                      }),
                    ),
                  ),
                ),
                const SizedBox(width: 12),
                Expanded(
                  child: _qLabelled(
                    'Still run if no later than',
                    _qSelect<int?>(
                      key: const Key('editor-grace'),
                      tooltip: 'Still run if no later than',
                      items: _qGraceItems,
                      value: _graceSeconds,
                      onSelected: (v) => _set(() {
                        _graceSeconds = v;
                        _dirty = true;
                      }),
                    ),
                  ),
                ),
              ],
            ),
            if (summary != null) ...[
              const SizedBox(height: 16),
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
                decoration: BoxDecoration(
                  color: context.design.field,
                  borderRadius: BorderRadius.circular(8),
                  border: Border.all(color: context.design.hairline),
                ),
                child: summary,
              ),
            ],
            ..._qConsent(),
            ..._qErrors(),
            const SizedBox(height: 18),
            Row(
              mainAxisAlignment: MainAxisAlignment.end,
              children: [
                PaiFormButton('Cancel', key: const Key('editor-cancel'), onPressed: () => Navigator.pop(context)),
                const SizedBox(width: 8),
                PaiFormButton(
                  _qSubmitLabel,
                  key: const Key('editor-save'),
                  primary: true,
                  busy: _saving,
                  onPressed: _saving ? null : _save,
                ),
              ],
            ),
          ],
        ),
      ),
    );
  }

  Widget _qPhone(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final plugin = _kind == ActionKind.plugin;
    final cap = _capability;
    final summary = _qSummary();
    final showDevice = plugin ? (cap != null && cap.deviceIds.isNotEmpty) : widget.profileService != null;

    final top = Padding(
      padding: const EdgeInsets.fromLTRB(8, 4, 8, 8),
      child: Row(
        children: [
          TextButton(
            key: const Key('editor-cancel'),
            onPressed: () => Navigator.pop(context),
            child: Text('Cancel', style: TextStyle(fontSize: 16, color: d.accentText)),
          ),
          Expanded(
            child: Text(
              _qHeading,
              textAlign: TextAlign.center,
              style: TextStyle(fontSize: 16, fontWeight: FontWeight.w600, color: p.strong),
            ),
          ),
          TextButton(
            key: const Key('editor-save'),
            onPressed: _saving ? null : _save,
            child: Text(
              _saving ? 'Saving…' : (_editing ? 'Save' : 'Create'),
              style: TextStyle(fontSize: 16, fontWeight: FontWeight.w600, color: d.accentText),
            ),
          ),
        ],
      ),
    );

    final first = PaiGroup(
      dividerIndent: 14,
      children: [
        PaiFieldRow(
          title: 'Title',
          subtitle: _fieldErrors['title'],
          subtitleIsError: true,
          field: PaiTextBox(
            key: const Key('editor-title'),
            controller: _titleCtrl,
            bare: true,
            alignRight: true,
            hint: plugin ? 'Morning photo' : 'Water the plants',
            onChanged: (_) => _touch(),
          ),
        ),
        if (!plugin)
          PaiFieldRow(
            title: 'Details',
            field: PaiTextBox(
              key: const Key('editor-body'),
              controller: _bodyCtrl,
              bare: true,
              alignRight: true,
              hint: 'Optional',
              onChanged: (_) => _touch(),
            ),
          ),
        if (_picksAction)
          PaiRow(
            key: const Key('editor-action'),
            title: 'Action',
            subtitle: _fieldErrors['capability'],
            subtitleColor: p.red,
            trailing: Text(
              cap?.label ?? 'Choose',
              style: TextStyle(fontFamily: PaiFonts.mono, fontSize: 14, color: p.muted),
            ),
            onTap: _caps.isEmpty && cap == null ? null : _qPickAction,
            chevron: true,
          ),
        if (showDevice)
          PaiRow(
            title: 'Run on',
            subtitle: _fieldErrors['target_device_id'],
            subtitleColor: p.red,
            trailing: Flexible(
              child: _qSelect<String?>(
                key: const Key('editor-device'),
                tooltip: 'Run on',
                items: _qDeviceItems,
                value: _qDevice,
                placeholder: 'Choose',
                enabled: !_loadingDevices,
                onSelected: _qSetDevice,
              ),
            ),
          ),
      ],
    );

    final timing = PaiGroup(
      dividerIndent: 14,
      children: [
        PaiRow(
          title: 'Repeat',
          trailing: _qSelect<RepeatChoice>(
            key: const Key('editor-repeat'),
            tooltip: 'Repeat',
            items: _qRepeatItems,
            value: _timing.repeat,
            onSelected: _qSetRepeat,
          ),
        ),
        if (_timing.repeat == RepeatChoice.customCron)
          PaiFieldRow(
            title: 'Cron',
            subtitle: _fieldErrors['cron'],
            subtitleIsError: true,
            field: PaiTextBox(
              key: const Key('editor-cron'),
              controller: _cronCtrl,
              bare: true,
              alignRight: true,
              mono: true,
              hint: '0 9 * * *',
              onChanged: (_) => _touch(),
            ),
          )
        else if (_qNeedsTime)
          PaiRow(
            key: const Key('editor-time'),
            title: _timing.repeat == RepeatChoice.once ? 'When' : 'Time of day',
            subtitle: _fieldErrors['fire_at'],
            subtitleColor: p.red,
            trailing: Text(_qTimeLabel, style: TextStyle(fontSize: 16, color: p.muted)),
            chevron: false,
            onTap: _pickDateTime,
          ),
        PaiRow(
          title: 'If a run is missed',
          trailing: _qSelect<String>(
            key: const Key('editor-catchup'),
            tooltip: 'If a run is missed',
            items: const {'once': 'Run once', 'all': 'Run every time', 'none': 'Skip it'},
            value: _catchUp,
            onSelected: (v) => _set(() {
              _catchUp = v;
              _dirty = true;
            }),
          ),
        ),
        PaiRow(
          title: 'No later than',
          trailing: _qSelect<int?>(
            key: const Key('editor-grace'),
            tooltip: 'Still run if no later than',
            items: _qGraceItems,
            value: _graceSeconds,
            onSelected: (v) => _set(() {
              _graceSeconds = v;
              _dirty = true;
            }),
          ),
        ),
      ],
    );

    return Column(
      mainAxisSize: MainAxisSize.min,
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        top,
        Flexible(
          child: SingleChildScrollView(
            padding: EdgeInsets.fromLTRB(20, 0, 20, 24 + MediaQuery.of(context).viewInsets.bottom),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                if (_script == null) ...[_qKindSegments(), const SizedBox(height: 16)],
                first,
                ..._qScript(),
                if (_picksAction) ..._qPluginNotes(),
                if (plugin && _params != null && !_params!.spec.isEmpty) ...[
                  const SizedBox(height: 16),
                  const PaiGroupLabel('Parameters'),
                  ParamForm(controller: _params!),
                ],
                const SizedBox(height: 16),
                timing,
                if (summary != null) Padding(padding: const EdgeInsets.fromLTRB(4, 8, 4, 0), child: summary),
                ..._qConsent(),
                ..._qErrors(),
              ],
            ),
          ),
        ),
      ],
    );
  }
}
