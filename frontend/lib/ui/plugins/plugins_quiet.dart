part of 'plugins_screen.dart';

// The quiet look's Capabilities (boards Capabilities and PhoneCapabilities, PAI-FE-011).
//
// Desktop: a header with Installed / Available and a search field; grouped rows: "Built into PAI" with their
// switches, then one group per device ("On Desk Linux"); the selected plugin beside them with what it can do (each
// capability with how it asks and its risk), its permissions and Settings / Configure / Permissions / Test /
// Uninstall. Phone: a large title, the same groups, a plugin opens as its own page with the same pane.
//
// Every action goes through the same methods as the HUD screen (install, update, enable, uninstall, settings).

/// The tile for a plugin: a glyph and a colour by what it does.
(PaiGlyph, Color) pluginTile(String id) {
  final s = id.toLowerCase();
  bool has(String x) => s.contains(x);
  if (has('files')) return (PaiGlyphs.folder, PaiTileColors.blue);
  if (has('shell') || has('git')) return (PaiGlyphs.terminal, const Color(0xFF3F3F46));
  if (has('computer') || has('screen') || has('input')) return (PaiGlyphs.laptop, const Color(0xFF52525B));
  if (has('camera')) return (PaiGlyphs.camera, PaiTileColors.orange);
  if (has('notification')) return (PaiGlyphs.bell, PaiTileColors.amber);
  if (has('location') || has('maps')) return (PaiGlyphs.pin, PaiTileColors.pink);
  if (has('web') || has('search')) return (PaiGlyphs.search, PaiTileColors.blue);
  if (has('notes')) return (PaiGlyphs.note, PaiTileColors.orange);
  if (has('document')) return (PaiGlyphs.file, PaiTileColors.teal);
  if (has('agent')) return (PaiGlyphs.agents, PaiTileColors.purple);
  if (has('transfer')) return (PaiGlyphs.transfers, PaiTileColors.teal);
  if (has('clipboard')) return (PaiGlyphs.copy, PaiTileColors.indigo);
  if (has('system') || has('docker') || has('server')) return (PaiGlyphs.server, PaiTileColors.cyan);
  if (has('mail')) return (PaiGlyphs.mail, PaiTileColors.blue);
  if (has('audio') || has('voice') || has('mic')) return (PaiGlyphs.mic, PaiTileColors.red);
  return (PaiGlyphs.capabilities, PaiTileColors.grey);
}

/// How a capability asks, in words, and its risk pill (label, colour); null risk = not declared.
(String, (String, Color)?) capabilityAsk(BuildContext context, PluginCapability c) {
  final p = context.pai;
  final risk = c.risk?.toLowerCase();
  final pill = switch (risk) {
    'low' => ('Low', p.green),
    'medium' => ('Medium', p.amber),
    'high' => ('High', p.red),
    'critical' => ('Critical', p.red),
    _ => null,
  };
  final ask = risk == 'high' || risk == 'critical'
      ? 'Asks every time'
      : (c.requireConfirmation || risk == 'medium' ? 'Asks first' : 'Runs without asking');
  return (ask, pill);
}

/// A short word for a remote install's stage (the row has little room; the pane has the full sentence).
String _stageWord(String? stage) => switch (stage) {
  'queued' => 'Queued',
  'requested' || 'delivered' => 'Waiting',
  'downloading' => 'Downloading',
  'verifying' => 'Verifying',
  'awaiting_permission' => 'Needs permission',
  _ => 'Installing',
};

double _stageFraction(String? stage) => switch (stage) {
  'queued' => 0.05,
  'requested' => 0.1,
  'delivered' => 0.2,
  'downloading' => 0.45,
  'verifying' => 0.75,
  'installing' => 0.9,
  'awaiting_permission' => 0.95,
  _ => 0.3,
};

/// The first sentence of a description (rows have one line).
String _firstSentence(String s) {
  final t = s.trim();
  final i = t.indexOf(RegExp(r'[.!?](\s|$)'));
  return i < 0 ? t : t.substring(0, i);
}

/// One plugin on one device, as the quiet screen lists it.
class _QuietEntry {
  _QuietEntry({required this.plugin, required this.device, required this.isThisDevice});
  final PluginInfo plugin;
  final DeviceInfo? device;
  final bool isThisDevice;
  String get deviceId => device?.id ?? '';
  String get key => '$deviceId/${plugin.id}';
}

extension _QuietPlugins on _PluginsScreenState {
  DeviceInfo? get _me => widget.thisDevice;

  bool _installedOn(_QuietEntry e) => e.isThisDevice
      ? widget.manager.isInstalled(e.plugin.id)
      : widget.manager.isInstalledOnDevice(e.plugin.id, e.deviceId);

  bool _enabledOn(_QuietEntry e) => e.isThisDevice
      ? widget.manager.isEnabled(e.plugin.id)
      : widget.manager.isEnabledOnDevice(e.plugin.id, e.deviceId);

  // Operations are tracked by target device, this one included (an install started from another device).
  RemoteOp _opFor(_QuietEntry e) => widget.manager.remoteStateFor(e.deviceId, e.plugin.id);

  bool _busyOn(_QuietEntry e) =>
      (e.isThisDevice && _installing.contains(e.plugin.id)) || _opFor(e).phase == RemotePhase.installing;

  /// Shown under Installed: installed, being installed, or a failed install (so its reason and Retry stay visible).
  bool _listedAsInstalled(_QuietEntry e) => _installedOn(e) || _busyOn(e) || _opFor(e).phase == RemotePhase.failed;

  String? _versionOn(_QuietEntry e) => e.isThisDevice
      ? widget.manager.installedVersion(e.plugin.id)
      : widget.manager.updateFor(e.plugin.id, deviceId: e.deviceId)?.installedVersion ?? e.plugin.version;

  PluginUpdate? _updateOn(_QuietEntry e) =>
      !_installedOn(e) ? null : widget.manager.updateFor(e.plugin.id, deviceId: e.isThisDevice ? null : e.deviceId);

  bool _matches(PluginInfo p) {
    final q = _quietQuery.trim().toLowerCase();
    if (q.isEmpty) return true;
    return p.name.toLowerCase().contains(q) ||
        p.id.toLowerCase().contains(q) ||
        p.description.toLowerCase().contains(q);
  }

  /// (title, entries) per device: this device first, then the others the account still has.
  List<(String, List<_QuietEntry>)> _quietGroups() {
    final out = <(String, List<_QuietEntry>)>[];
    bool keep(_QuietEntry e) => _matches(e.plugin) && (_quietAvailable ? !_installedOn(e) : _listedAsInstalled(e));
    final mine = [
      for (final p in widget.manager.thisDevicePlugins) _QuietEntry(plugin: p, device: _me, isThisDevice: true),
    ].where(keep).toList();
    if (mine.isNotEmpty) out.add(('On ${_me?.name ?? 'this device'}', mine));
    for (final g in widget.manager.otherDeviceGroups) {
      final device = widget.deviceRepository.getDevice(g.deviceId);
      if (device == null) continue;
      final list = [
        for (final p in g.plugins) _QuietEntry(plugin: p, device: device, isThisDevice: false),
      ].where(keep).toList();
      if (list.isNotEmpty) out.add(('On ${device.name}', list));
    }
    return out;
  }

  _QuietEntry? _quietSelected(List<(String, List<_QuietEntry>)> groups) {
    final all = [for (final (_, list) in groups) ...list];
    return all.where((e) => e.key == _quietSelectedKey).firstOrNull ?? all.firstOrNull;
  }

  Future<void> _toggle(_QuietEntry e, bool value) async {
    try {
      if (e.isThisDevice) {
        value ? await widget.manager.enable(e.plugin.id) : await widget.manager.disable(e.plugin.id);
      } else {
        value
            ? await widget.manager.enableOnDevice(e.plugin.id, e.deviceId)
            : await widget.manager.disableOnDevice(e.plugin.id, e.deviceId);
      }
    } catch (err) {
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Could not change it: $err')));
    }
  }

  Future<List<PluginCapability>> _capsFor(_QuietEntry e) =>
      _quietCaps[e.key] ??= widget.manager.remoteCapabilities(e.deviceId, e.plugin.id);

  void _openPermissions() => Navigator.of(context).push(
    MaterialPageRoute<void>(
      builder: (_) => PermissionsScreen(
        backLabel: 'Capabilities',
        service: PermissionsService.of(widget.manager.api),
        deviceNames: {
          if (_me != null) _me!.id: _me!.name,
          for (final g in widget.manager.otherDeviceGroups)
            if (widget.deviceRepository.getDevice(g.deviceId) case final d?) d.id: d.name,
        },
      ),
    ),
  );

  void _openTest(_QuietEntry e) {
    if (!e.isThisDevice) {
      _openRemoteTest(e.plugin, e.device!);
      return;
    }
    Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => PluginTestScreen(
          manager: widget.manager,
          dispatcher: widget.manager.dispatcher,
          plugin: e.plugin,
          device: _me!,
          thisDeviceId: _me!.id,
        ),
      ),
    );
  }

  void _openConfigure(_QuietEntry e) => Navigator.of(context).push<bool>(
    MaterialPageRoute(
      builder: (_) => CapabilityConfigScreen(manager: widget.manager, plugin: e.plugin, deviceName: _me?.name),
    ),
  );

  // ---------------------------------------------------------------- build

  Widget _quietBuild(BuildContext context) {
    return ListenableBuilder(
      listenable: Listenable.merge([
        widget.manager,
        widget.deviceRepository,
        if (widget.builtinPlugins != null) widget.builtinPlugins!,
      ]),
      builder: (context, _) {
        final d = context.design;
        final groups = _quietGroups();
        if (paiIsPhone(context)) {
          return Material(
            color: d.grouped,
            child: SafeArea(bottom: false, child: _quietPhone(context, groups)),
          );
        }
        final wide = MediaQuery.sizeOf(context).width >= PaiBreakpoints.desktop;
        final selected = _quietSelected(groups);
        return Material(
          color: d.base,
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              PaiPageHeader(
                title: 'Capabilities',
                actions: [
                  if (widget.integrations != null) ...[
                    PaiPillButton(
                      key: const Key('open-integrations'),
                      label: 'Integrations',
                      glyph: PaiGlyphs.cloud,
                      outlined: true,
                      onPressed: _openIntegrations,
                    ),
                    const SizedBox(width: 10),
                  ],
                  _quietTabs(),
                  const SizedBox(width: 10),
                  SizedBox(width: 200, child: _quietSearchField(context)),
                ],
              ),
              Expanded(
                child: Row(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    Expanded(
                      child: RefreshIndicator(
                        onRefresh: _refresh,
                        child: ListView(
                          key: const Key('caps-list'),
                          padding: const EdgeInsets.fromLTRB(32, 24, 32, 32),
                          children: _quietSections(context, groups, selected: wide ? selected : null),
                        ),
                      ),
                    ),
                    if (wide && selected != null)
                      Container(
                        width: 340,
                        decoration: BoxDecoration(
                          color: d.grouped,
                          border: Border(left: BorderSide(color: d.hairline)),
                        ),
                        child: _QuietPluginPane(
                          key: ValueKey('plugin-pane-${selected.key}'),
                          state: this,
                          entry: selected,
                        ),
                      ),
                  ],
                ),
              ),
            ],
          ),
        );
      },
    );
  }

  Widget _quietTabs({bool expand = false}) => PaiSegments<bool>(
    expand: expand,
    value: _quietAvailable,
    onChanged: (v) => _set(() => _quietAvailable = v),
    items: const [(false, 'Installed', Key('caps-installed')), (true, 'Available', Key('caps-available'))],
  );

  Widget _quietSearchField(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    return Container(
      height: 30,
      padding: const EdgeInsets.symmetric(horizontal: 10),
      decoration: BoxDecoration(color: d.field, borderRadius: BorderRadius.circular(8)),
      child: Row(
        children: [
          PaiIcon(PaiGlyphs.search, size: 14, color: p.muted),
          const SizedBox(width: 8),
          Expanded(
            child: TextField(
              key: const Key('caps-search'),
              style: TextStyle(fontSize: 13, color: p.strong),
              onChanged: (v) => _set(() => _quietQuery = v),
              decoration: InputDecoration(
                isDense: true,
                filled: false,
                border: InputBorder.none,
                enabledBorder: InputBorder.none,
                focusedBorder: InputBorder.none,
                hintText: 'Search',
                hintStyle: TextStyle(fontSize: 13, color: p.faint),
                contentPadding: const EdgeInsets.symmetric(vertical: 7),
              ),
            ),
          ),
        ],
      ),
    );
  }

  Widget _quietLabel(BuildContext context, String text, {String? trailing, Key? key}) {
    final p = context.pai;
    return Padding(
      key: key,
      padding: const EdgeInsets.fromLTRB(4, 0, 4, 8),
      child: Row(
        children: [
          Expanded(
            child: Text(
              text,
              style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: p.muted),
            ),
          ),
          if (trailing != null) Text(trailing, style: TextStyle(fontSize: 12.5, color: p.muted)),
        ],
      ),
    );
  }

  List<Widget> _quietSections(BuildContext context, List<(String, List<_QuietEntry>)> groups, {_QuietEntry? selected}) {
    final phone = paiIsPhone(context);
    final builtins = widget.builtinPlugins;
    final showBuiltins =
        !_quietAvailable &&
        builtins != null &&
        builtins.loaded &&
        builtins.plugins.any((b) => _quietQuery.isEmpty || b.name.toLowerCase().contains(_quietQuery.toLowerCase()));
    final out = <Widget>[];
    if (showBuiltins) {
      out
        ..add(_quietLabel(context, 'Built into PAI', trailing: phone ? null : 'On for all your devices'))
        ..add(
          PaiGroup(
            key: const Key('builtin-capabilities'),
            dividerIndent: phone ? 58 : 54,
            children: [
              for (final b in builtins.plugins)
                if (_quietQuery.isEmpty || b.name.toLowerCase().contains(_quietQuery.toLowerCase()))
                  _builtinRow(context, b, builtins),
            ],
          ),
        );
      if (builtins.error != null) {
        out.add(
          Padding(
            padding: const EdgeInsets.fromLTRB(4, 8, 4, 0),
            child: Text(
              builtins.error!,
              key: const Key('builtin-error'),
              style: TextStyle(fontSize: 12.5, color: context.pai.red),
            ),
          ),
        );
      }
      out.add(const SizedBox(height: 22));
    }
    if (groups.isEmpty) {
      out.add(
        Padding(
          padding: const EdgeInsets.symmetric(vertical: 24),
          child: Center(
            child: Text(
              _quietQuery.isNotEmpty
                  ? 'Nothing matches "$_quietQuery".'
                  : (_quietAvailable
                        ? 'Everything that runs on your devices is installed.'
                        : 'No plugins installed on your devices yet. See Available.'),
              key: const Key('caps-empty'),
              style: TextStyle(fontSize: 13.5, color: context.pai.muted),
            ),
          ),
        ),
      );
    }
    for (final (title, entries) in groups) {
      out
        ..add(_quietLabel(context, title))
        ..add(
          PaiGroup(
            dividerIndent: phone ? 58 : 54,
            children: [for (final e in entries) _pluginRow(context, e, selected: selected?.key == e.key)],
          ),
        )
        ..add(const SizedBox(height: 22));
    }
    return out;
  }

  Widget _builtinRow(BuildContext context, BuiltinPlugin b, BuiltinPluginsController c) {
    final phone = paiIsPhone(context);
    final (glyph, color) = pluginTile(b.id);
    return PaiRow(
      key: Key('builtin-${b.id}'),
      leading: PaiTile(glyph, color: color, size: phone ? 30 : 28),
      title: b.name,
      subtitle: b.id == 'agent' ? 'Long-running helpers' : _firstSentence(b.description),
      trailing: PaiSwitch(
        key: Key('builtin-switch-${b.id}'),
        value: b.enabled,
        label: b.name,
        onChanged: c.busy.contains(b.id) ? null : (v) => c.setEnabled(b.id, v),
      ),
    );
  }

  Widget _pluginRow(BuildContext context, _QuietEntry e, {bool selected = false}) {
    final p = context.pai;
    final phone = paiIsPhone(context);
    final (glyph, color) = pluginTile(e.plugin.id);
    final installed = _installedOn(e);
    final op = _opFor(e);
    final online = e.isThisDevice || (e.device?.connected ?? false);
    final update = _updateOn(e);
    final enabled = _enabledOn(e);
    final version = _versionOn(e) ?? e.plugin.version;

    String subtitle;
    Widget? trailing;
    Color? subtitleColor;
    if (_quietAvailable) {
      subtitle = 'Version ${e.plugin.version}';
      trailing = _availableButton(context, e);
    } else if (_busyOn(e)) {
      subtitle = op.kind == 'uninstall' ? 'Removing' : 'Installing';
      trailing = Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          SizedBox(
            width: 60,
            child: ClipRRect(
              borderRadius: BorderRadius.circular(2),
              child: LinearProgressIndicator(
                value: op.phase == RemotePhase.installing ? _stageFraction(op.stage) : null,
                minHeight: 4,
                color: context.design.accent,
                backgroundColor: context.design.hairlineStrong,
              ),
            ),
          ),
          const SizedBox(width: 8),
          Text(
            op.phase == RemotePhase.installing ? _stageWord(op.stage) : 'Installing',
            key: const ValueKey('remote-stage'),
            style: TextStyle(fontSize: 13, color: p.muted),
          ),
        ],
      );
    } else if (op.phase == RemotePhase.failed) {
      subtitle = op.error ?? "The installation didn't finish.";
      subtitleColor = p.red;
      trailing = Text(
        'Failed',
        style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: p.red),
      );
    } else {
      subtitle = phone ? version : 'Version $version · ${enabled ? 'on' : 'off'}';
      trailing = Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          if (update?.updateAvailable ?? false) ...[
            InkWell(
              key: Key('update-${e.plugin.id}'),
              borderRadius: BorderRadius.circular(10),
              onTap: () =>
                  _showUpdate(e.plugin, deviceId: e.isThisDevice ? null : e.deviceId, deviceName: e.device?.name),
              child: Container(
                padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                decoration: BoxDecoration(color: context.design.selection, borderRadius: BorderRadius.circular(10)),
                child: Text(
                  phone ? 'Update' : 'Update to ${update!.latestVersion}',
                  style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: context.design.accentText),
                ),
              ),
            ),
            const SizedBox(width: 10),
          ],
          if (!phone)
            Text(
              !online ? 'Offline' : (enabled ? 'On' : 'Off'),
              style: TextStyle(fontSize: 13, fontWeight: FontWeight.w500, color: online && enabled ? p.green : p.muted),
            ),
        ],
      );
    }
    final row = PaiRow(
      key: Key('plugin-${e.deviceId}-${e.plugin.id}'),
      leading: PaiTile(glyph, color: color, size: phone ? 30 : 28),
      title: e.plugin.name,
      subtitle: subtitle,
      subtitleColor: subtitleColor,
      trailing: trailing,
      chevron: !_quietAvailable,
      selected: selected,
      // Available plugins open too: their details (what they can do, Install) sit beside the list as for installed ones.
      onTap: () => _quietOpen(context, e),
    );
    if (!installed || online) return row;
    return Opacity(opacity: 0.6, child: row);
  }

  Widget _availableButton(BuildContext context, _QuietEntry e) {
    final why = e.isThisDevice
        ? (!e.plugin.compatible ? e.plugin.incompatibleReason : appIncompatibility(e.plugin.runtimeSpec.minAppVersion))
        : null;
    final online = e.isThisDevice || (e.device?.connected ?? false);
    final label = why != null ? 'Unavailable' : (online ? 'Install' : 'Offline');
    final button = PaiPillButton(
      key: Key('install-${e.deviceId}-${e.plugin.id}'),
      label: label,
      filled: why == null && online,
      onPressed: why != null || !online
          ? null
          : () =>
                e.isThisDevice ? _handleInstall(e.plugin.id, e.plugin.version) : _installOnRemote(e.plugin, e.device!),
    );
    return why == null ? button : Tooltip(message: why, triggerMode: TooltipTriggerMode.tap, child: button);
  }

  void _quietOpen(BuildContext context, _QuietEntry e) {
    if (!paiIsPhone(context)) {
      _set(() => _quietSelectedKey = e.key);
      return;
    }
    Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => ListenableBuilder(
          listenable: widget.manager,
          builder: (context, _) => Scaffold(
            backgroundColor: context.design.grouped,
            body: SafeArea(
              bottom: false,
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  Padding(
                    padding: const EdgeInsets.only(left: 20),
                    child: Align(
                      alignment: Alignment.centerLeft,
                      child: _quietBackLink(
                        context,
                        'Capabilities',
                        () => Navigator.of(context).maybePop(),
                        key: const Key('plugin-back'),
                      ),
                    ),
                  ),
                  Expanded(
                    child: _QuietPluginPane(key: ValueKey('plugin-page-${e.key}'), state: this, entry: e),
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }

  Widget _quietBackLink(BuildContext context, String label, VoidCallback onTap, {Key key = const Key('caps-back')}) {
    final d = context.design;
    return Semantics(
      button: true,
      label: 'Back to $label',
      excludeSemantics: true,
      child: InkWell(
        key: key,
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

  Widget _quietPhone(BuildContext context, List<(String, List<_QuietEntry>)> groups) {
    final canPop = Navigator.of(context).canPop();
    return RefreshIndicator(
      onRefresh: _refresh,
      child: ListView(
        key: const Key('caps-list'),
        padding: const EdgeInsets.fromLTRB(20, 0, 20, 28),
        children: [
          if (canPop)
            Align(
              alignment: Alignment.centerLeft,
              child: _quietBackLink(context, 'More', () => Navigator.of(context).maybePop()),
            )
          else
            const SizedBox(height: 16),
          const PaiLargeTitle('Capabilities', subtitle: 'What PAI can do, and where.'),
          const SizedBox(height: 16),
          _quietTabs(expand: true),
          const SizedBox(height: 18),
          ..._quietSections(context, groups),
          PaiGroup(
            dividerIndent: 58,
            children: [
              if (widget.integrations != null)
                PaiRow(
                  key: const Key('open-integrations'),
                  leading: const PaiTile(PaiGlyphs.cloud, color: PaiTileColors.indigo, size: 30),
                  title: 'Integrations',
                  subtitle: 'GitHub and other services PAI can use',
                  chevron: true,
                  onTap: _openIntegrations,
                ),
              PaiRow(
                key: const Key('open-permissions'),
                leading: const PaiTile(PaiGlyphs.shield, color: PaiTileColors.amber, size: 30),
                title: 'Permissions',
                subtitle: 'What you allowed, per plugin',
                chevron: true,
                onTap: _openPermissions,
              ),
            ],
          ),
        ],
      ),
    );
  }
}

/// The selected plugin: what it is, what it can do and how each capability asks, its permissions, and actions.
class _QuietPluginPane extends StatelessWidget {
  const _QuietPluginPane({super.key, required this.state, required this.entry});
  final _PluginsScreenState state;
  final _QuietEntry entry;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final s = state;
    final e = entry;
    final phone = paiIsPhone(context);
    final (glyph, color) = pluginTile(e.plugin.id);
    final installed = s._installedOn(e);
    final op = s._opFor(e);
    final online = e.isThisDevice || (e.device?.connected ?? false);
    final version = s._versionOn(e) ?? e.plugin.version;
    final hasSettings = s.widget.manager.hasSettingsKnown(e.deviceId, e.plugin.id) != false;

    Widget button(String label, Key key, VoidCallback? onTap, {bool red = false}) => Expanded(
      child: Material(
        color: d.raised,
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(8),
          side: BorderSide(color: d.hairlineStrong),
        ),
        child: InkWell(
          key: key,
          borderRadius: BorderRadius.circular(8),
          onTap: onTap,
          child: Container(
            height: phone ? 44 : 32,
            alignment: Alignment.center,
            child: Text(
              label,
              style: TextStyle(
                fontSize: 13,
                fontWeight: FontWeight.w600,
                color: onTap == null ? p.faint : (red ? p.red : p.strong),
              ),
            ),
          ),
        ),
      ),
    );

    final actions = <Widget>[
      Row(
        children: [
          if (hasSettings) ...[
            button(
              'Settings',
              Key('plugin-settings-${e.plugin.id}'),
              installed
                  ? () => s._openSettings(
                      e.plugin,
                      targetId: e.deviceId,
                      targetName: e.device?.name ?? 'this device',
                      isThisDevice: e.isThisDevice,
                    )
                  : null,
            ),
            const SizedBox(width: 8),
          ],
          if (e.isThisDevice) ...[
            button('Configure', const Key('plugin-configure'), installed ? () => s._openConfigure(e) : null),
            const SizedBox(width: 8),
          ],
          button('Permissions', const Key('plugin-permissions'), s._openPermissions),
        ],
      ),
      const SizedBox(height: 8),
      Row(
        children: [
          button('Test', const Key('plugin-test'), installed && online ? () => s._openTest(e) : null),
          const SizedBox(width: 8),
          button(
            'Uninstall',
            const Key('plugin-uninstall'),
            installed && online
                ? () => e.isThisDevice ? s._uninstall(e.plugin.id) : s._uninstallOnRemote(e.plugin, e.device!)
                : null,
            red: true,
          ),
        ],
      ),
    ];

    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Expanded(
          child: ListView(
            padding: EdgeInsets.fromLTRB(phone ? 20 : 22, phone ? 8 : 26, phone ? 20 : 22, 16),
            children: [
              Row(
                children: [
                  PaiTile(glyph, color: color, size: 48),
                  const SizedBox(width: 12),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          e.plugin.name,
                          key: const Key('plugin-name'),
                          style: TextStyle(fontSize: 17, fontWeight: FontWeight.w700, color: p.strong),
                        ),
                        const SizedBox(height: 2),
                        Text(
                          '${e.device?.name ?? 'This device'} · version $version',
                          style: TextStyle(fontSize: 12.5, color: p.muted),
                        ),
                      ],
                    ),
                  ),
                  if (installed && online && op.phase != RemotePhase.installing)
                    PaiSwitch(
                      key: const Key('plugin-switch'),
                      value: s._enabledOn(e),
                      label: 'Turn ${e.plugin.name} on',
                      onChanged: (v) => s._toggle(e, v),
                    ),
                ],
              ),
              if (e.plugin.description.isNotEmpty) ...[
                const SizedBox(height: 14),
                Text(e.plugin.description, style: TextStyle(fontSize: 13, height: 1.5, color: p.muted)),
              ],
              if (op.phase == RemotePhase.installing) ...[
                const SizedBox(height: 14),
                Text('${op.stageLabel} · ${e.device?.name ?? ''}', style: TextStyle(fontSize: 13, color: p.muted)),
              ],
              if (op.phase == RemotePhase.failed) ...[
                const SizedBox(height: 14),
                Text(
                  op.error ?? "The installation didn't finish.",
                  key: const ValueKey('remote-error'),
                  style: TextStyle(fontSize: 13, color: p.red),
                ),
                if (op.hint != null && op.hint!.isNotEmpty)
                  Padding(
                    padding: const EdgeInsets.only(top: 4),
                    child: Text(
                      op.hint!,
                      key: const ValueKey('remote-hint'),
                      style: TextStyle(fontSize: 12.5, color: p.muted),
                    ),
                  ),
                const SizedBox(height: 10),
                Align(
                  alignment: Alignment.centerLeft,
                  child: PaiPillButton(
                    key: const Key('plugin-retry'),
                    label: 'Retry',
                    onPressed: online
                        ? () => op.kind == 'uninstall'
                              ? s._uninstallOnRemote(e.plugin, e.device!)
                              : s._retryInstallOnRemote(e.plugin, e.deviceId)
                        : null,
                  ),
                ),
              ],
              if (!online) ...[
                const SizedBox(height: 14),
                Text(
                  '${e.device?.name} is offline: this is what was last known.',
                  style: TextStyle(fontSize: 13, color: p.muted),
                ),
              ],
              if (e.isThisDevice && e.plugin.id == 'computer_control_android' && installed)
                const Padding(padding: EdgeInsets.only(top: 12), child: AccessibilitySetupNotice()),
              // Board DocumentSearch: the Android Files plugin shows All files access and Document search in its pane.
              if (e.isThisDevice && e.plugin.id == _PluginsScreenState._filesAndroidId && installed)
                Padding(padding: const EdgeInsets.only(top: 14), child: s._filesFooter()),
              const SizedBox(height: 18),
              _label(context, 'What it can do'),
              _Capabilities(entry: e, load: () => s._capsFor(e)),
              if (e.plugin.permissions.isNotEmpty) ...[
                const SizedBox(height: 18),
                _label(context, 'Permissions'),
                Wrap(
                  spacing: 6,
                  runSpacing: 6,
                  children: [
                    for (final perm in e.plugin.permissions)
                      Container(
                        padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
                        decoration: BoxDecoration(
                          color: d.raised,
                          borderRadius: BorderRadius.circular(14),
                          border: Border.all(color: d.hairlineStrong),
                        ),
                        child: Text(
                          _permissionWords(perm),
                          style: TextStyle(fontSize: 12, fontWeight: FontWeight.w500, color: p.strong),
                        ),
                      ),
                  ],
                ),
              ],
            ],
          ),
        ),
        Padding(
          padding: EdgeInsets.fromLTRB(
            phone ? 20 : 22,
            0,
            phone ? 20 : 22,
            (phone ? 16 : 22) + MediaQuery.paddingOf(context).bottom,
          ),
          child: Column(mainAxisSize: MainAxisSize.min, children: actions),
        ),
      ],
    );
  }

  static String _permissionWords(String id) {
    final s = id.replaceAll(RegExp(r'[._]'), ' ').trim();
    return s.isEmpty ? id : s[0].toUpperCase() + s.substring(1);
  }

  Widget _label(BuildContext context, String text) => Padding(
    padding: const EdgeInsets.only(left: 4, bottom: 8),
    child: Text(
      text,
      style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: context.pai.muted),
    ),
  );
}

/// The plugin's capabilities with how each asks and its risk, loaded from the manifest installed on that device;
/// until then (or if it cannot be loaded) the ids alone.
class _Capabilities extends StatelessWidget {
  const _Capabilities({required this.entry, required this.load});
  final _QuietEntry entry;
  final Future<List<PluginCapability>> Function() load;

  @override
  Widget build(BuildContext context) {
    final p = context.pai;
    return FutureBuilder<List<PluginCapability>>(
      future: load(),
      builder: (context, snap) {
        final caps = snap.data;
        final rows = <Widget>[];
        if (caps != null && caps.isNotEmpty) {
          for (final c in caps) {
            final (ask, pill) = capabilityAsk(context, c);
            rows.add(
              Padding(
                key: Key('cap-${c.id}'),
                padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
                child: Row(
                  children: [
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(c.id, style: PaiText.mono(size: 13, color: p.strong)),
                          const SizedBox(height: 1),
                          Text(ask, style: TextStyle(fontSize: 12, color: p.muted)),
                        ],
                      ),
                    ),
                    if (pill != null)
                      Container(
                        padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                        decoration: BoxDecoration(
                          color: pill.$2.withValues(alpha: 0.14),
                          borderRadius: BorderRadius.circular(10),
                        ),
                        child: Text(
                          pill.$1,
                          style: TextStyle(fontSize: 11.5, fontWeight: FontWeight.w700, color: pill.$2),
                        ),
                      ),
                  ],
                ),
              ),
            );
          }
        } else {
          for (final id in entry.plugin.capabilities) {
            rows.add(
              Padding(
                key: Key('cap-$id'),
                padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
                child: Text(id, style: PaiText.mono(size: 13, color: p.strong)),
              ),
            );
          }
        }
        if (rows.isEmpty) {
          return Text('No capabilities listed.', style: TextStyle(fontSize: 13, color: p.muted));
        }
        return PaiGroup(dividerIndent: 12, children: rows);
      },
    );
  }
}
