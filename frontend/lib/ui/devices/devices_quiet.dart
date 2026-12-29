/// The quiet look's Devices (boards Devices and PhoneDevices, PAI-FE-011).
///
/// Desktop: "This device" and "Your other devices" as grouped rows, an "Add a device" row, and the selected device
/// beside them: its tile, kind and state, Overview (system, running, capabilities, last seen), the three switches
/// that decide what the user's OTHER devices may do on it, and Terminal / Live log / Capabilities. Phone: a large
/// title with search, the same groups, a Cloud group; a device opens as its own page with the same pane.
library;

import 'dart:async';

import 'package:flutter/material.dart';

import '../../core/pai_links.dart';
import '../../device/device_switches.dart';
import '../../home/home_overview.dart';
import '../../models/device.dart';
import '../../models/device_state.dart';
import '../shell/tab_navigator.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud_states.dart';
import '../widgets/pai/pai.dart';

/// "Android phone", "Linux desktop", "Server": the device's kind in words.
String deviceKind(DeviceInfo d) {
  final type = d.deviceType.toLowerCase();
  final platform = switch (d.platform.toLowerCase()) {
    'android' => 'Android',
    'ios' => 'iPhone',
    'linux' => 'Linux',
    'macos' => 'Mac',
    'windows' => 'Windows',
    '' || 'unknown' => '',
    final p => p[0].toUpperCase() + p.substring(1),
  };
  if (type == 'server') return 'Server';
  if (type == 'phone' || type == 'mobile') return platform == 'iPhone' ? 'iPhone' : '$platform phone'.trim();
  if (type == 'tablet') return '$platform tablet'.trim();
  if (type == 'desktop' || type == 'laptop') return platform.isEmpty ? 'Computer' : '$platform desktop';
  return platform.isEmpty ? 'Device' : platform;
}

/// The device's tile: phone green, server grey, anything else a blue computer.
(PaiGlyph, Color) deviceTile(DeviceInfo d) {
  final type = d.deviceType.toLowerCase();
  if (type == 'phone' || type == 'mobile' || type == 'tablet') return (PaiGlyphs.phone, PaiTileColors.green);
  if (type == 'server') return (PaiGlyphs.server, PaiTileColors.grey);
  return (PaiGlyphs.laptop, PaiTileColors.blue);
}

/// What a device row says under its name: "Linux desktop · 1 running", "Server · seen 2 h ago".
String deviceLine(DeviceInfo d, int running) {
  final kind = deviceKind(d);
  if (d.state == DeviceState.online || d.isCurrent) {
    return running > 0 ? '$kind · $running running' : kind;
  }
  final seen = d.lastSeen;
  if (seen == null) return '$kind · never seen';
  final ago = PaiClock.now().difference(seen.toLocal());
  final when = ago.inMinutes < 1
      ? 'just now'
      : ago.inMinutes < 60
      ? '${ago.inMinutes} min ago'
      : ago.inHours < 24
      ? '${ago.inHours} h ago'
      : '${ago.inDays} d ago';
  return '$kind · seen $when';
}

/// The quiet Devices tab.
class QuietDevices extends StatefulWidget {
  const QuietDevices({
    super.key,
    required this.devices,
    required this.overview,
    this.loading = false,
    this.switches,
    this.onAddDevice,
    this.onOpenTerminal,
    this.terminalPage,
    this.onOpenLiveLog,
    this.openLiveLogIn,
    this.onOpenCapabilities,
    this.onStartCloudServer,
    this.links,
  });

  final List<DeviceInfo> devices;

  /// "Open this device" from search or a notification; null = none.
  final PaiLinks? links;
  final HomeOverview overview;
  final bool loading;

  /// Reads and changes a device's switches; null hides them.
  final DeviceSwitchesApi? switches;
  final VoidCallback? onAddDevice;
  final void Function(DeviceInfo device)? onOpenTerminal;

  /// The quiet Terminal page for a device; when given, Terminal opens it inside this tab (board Terminal).
  final Widget Function(DeviceInfo device, VoidCallback onBack)? terminalPage;
  final void Function(DeviceInfo device)? onOpenLiveLog;

  /// Opens the live-log form with [context] inside this tab, so the viewer stays beside the sidebar (board LiveLogs).
  final void Function(BuildContext context, DeviceInfo device)? openLiveLogIn;
  final void Function(DeviceInfo device)? onOpenCapabilities;

  /// The phone's Cloud group ("Start a cloud server"); null hides it.
  final VoidCallback? onStartCloudServer;

  @override
  State<QuietDevices> createState() => _QuietDevicesState();
}

class _QuietDevicesState extends State<QuietDevices> {
  bool _onlineOnly = false;
  String _query = '';
  String? _selectedId;

  @override
  void initState() {
    super.initState();
    widget.links?.addListener(_onLink);
    WidgetsBinding.instance.addPostFrameCallback((_) => _onLink());
  }

  @override
  void didUpdateWidget(QuietDevices old) {
    super.didUpdateWidget(old);
    if (old.links != widget.links) {
      old.links?.removeListener(_onLink);
      widget.links?.addListener(_onLink);
    }
    if (widget.links?.pending != null) WidgetsBinding.instance.addPostFrameCallback((_) => _onLink());
  }

  @override
  void dispose() {
    widget.links?.removeListener(_onLink);
    super.dispose();
  }

  /// Selects (desktop) or opens (phone) the device a search result or a notification asked for, once it is listed.
  void _onLink() {
    if (!mounted) return;
    final link = widget.links?.take(const {
      PaiLinkKind.device,
    }, canOpen: (l) => widget.devices.any((d) => d.id == l.id));
    if (link == null) return;
    _open(context, widget.devices.firstWhere((d) => d.id == link.id));
  }

  List<DeviceInfo> get _visible {
    final q = _query.trim().toLowerCase();
    return [
      for (final d in widget.devices)
        if ((!_onlineOnly || d.state == DeviceState.online || d.isCurrent) &&
            (q.isEmpty || d.name.toLowerCase().contains(q) || deviceKind(d).toLowerCase().contains(q)))
          d,
    ];
  }

  DeviceInfo? get _selected {
    final all = widget.devices;
    return all.where((d) => d.id == _selectedId).firstOrNull ??
        all.where((d) => !d.isCurrent && d.state == DeviceState.online).firstOrNull ??
        all.firstOrNull;
  }

  void Function(DeviceInfo device)? get _onTerminal {
    final page = widget.terminalPage;
    if (page == null) return widget.onOpenTerminal;
    return (d) {
      final nav = Navigator.of(context);
      // Kept while another tab is used: closing the page would end the shell.
      nav.push(PaiKeptPageRoute<void>(builder: (_) => page(d, () => nav.maybePop())));
    };
  }

  void Function(DeviceInfo device)? get _onLiveLog {
    final open = widget.openLiveLogIn;
    if (open == null) return widget.onOpenLiveLog;
    return (d) => open(context, d);
  }

  void _open(BuildContext context, DeviceInfo d) {
    if (!paiIsPhone(context)) {
      setState(() => _selectedId = d.id);
      return;
    }
    Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => Scaffold(
          body: ListenableBuilder(
            listenable: widget.overview,
            builder: (context, _) => ColoredBox(
              color: context.design.grouped,
              child: SafeArea(
                bottom: false,
                child: ListView(
                  padding: const EdgeInsets.fromLTRB(20, 0, 20, 28),
                  children: [
                    Align(
                      alignment: Alignment.centerLeft,
                      child: _BackLink(label: 'Devices', onTap: () => Navigator.of(context).maybePop()),
                    ),
                    DevicePane(
                      key: ValueKey('device-page-${d.id}'),
                      device: widget.devices.where((x) => x.id == d.id).firstOrNull ?? d,
                      running: widget.overview.activeTasksOn(d.id).length,
                      switches: widget.switches,
                      onOpenTerminal: _onTerminal,
                      onOpenLiveLog: _onLiveLog,
                      onOpenCapabilities: widget.onOpenCapabilities,
                    ),
                  ],
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    if (paiIsPhone(context)) {
      return ColoredBox(
        color: d.grouped,
        child: SafeArea(bottom: false, child: _phone(context)),
      );
    }
    final wide = MediaQuery.sizeOf(context).width >= PaiBreakpoints.desktop;
    final selected = _selected;
    return ColoredBox(
      color: d.base,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          PaiPageHeader(title: 'Devices', actions: [_segments(context), if (widget.onAddDevice != null) _addButton()]),
          Expanded(
            child: Row(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Expanded(child: _desktopList(context, selectable: wide)),
                if (wide && selected != null)
                  Container(
                    width: 340,
                    decoration: BoxDecoration(
                      color: d.grouped,
                      border: Border(left: BorderSide(color: d.hairline)),
                    ),
                    child: ListView(
                      padding: const EdgeInsets.fromLTRB(22, 28, 22, 22),
                      children: [
                        DevicePane(
                          key: ValueKey('device-pane-${selected.id}'),
                          device: selected,
                          running: widget.overview.activeTasksOn(selected.id).length,
                          switches: widget.switches,
                          onOpenTerminal: _onTerminal,
                          onOpenLiveLog: _onLiveLog,
                          onOpenCapabilities: widget.onOpenCapabilities,
                        ),
                      ],
                    ),
                  ),
              ],
            ),
          ),
        ],
      ),
    );
  }

  Widget _addButton() => PaiPillButton(
    key: const Key('devices-add'),
    label: 'Add device',
    glyph: PaiGlyphs.plus,
    radius: 8,
    onPressed: widget.onAddDevice,
  );

  Widget _segments(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    Widget part(String label, bool online) {
      final on = _onlineOnly == online;
      return Semantics(
        button: true,
        selected: on,
        child: InkWell(
          key: Key('devices-filter-${online ? 'online' : 'all'}'),
          borderRadius: BorderRadius.circular(6),
          onTap: () => setState(() => _onlineOnly = online),
          child: Container(
            padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 5),
            decoration: BoxDecoration(
              color: on ? d.raised : Colors.transparent,
              borderRadius: BorderRadius.circular(6),
              boxShadow: on
                  ? [BoxShadow(color: Colors.black.withValues(alpha: d.isDark ? 0.3 : 0.08), blurRadius: 2)]
                  : null,
            ),
            child: Text(
              label,
              style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: on ? p.strong : p.muted),
            ),
          ),
        ),
      );
    }

    return Container(
      padding: const EdgeInsets.all(2),
      decoration: BoxDecoration(color: d.field, borderRadius: BorderRadius.circular(8)),
      child: Row(mainAxisSize: MainAxisSize.min, children: [part('All', false), part('Online', true)]),
    );
  }

  Widget _groupLabel(BuildContext context, String text, {double left = 4}) => Padding(
    padding: EdgeInsets.only(left: left, bottom: 8),
    child: Text(
      text,
      style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: context.pai.muted),
    ),
  );

  Widget _state(BuildContext context, DeviceInfo d) {
    final p = context.pai;
    final online = d.state == DeviceState.online || d.isCurrent;
    return PaiStatus(online ? 'Online' : d.state.label, color: online ? p.green : p.muted, dot: true);
  }

  Widget _row(BuildContext context, DeviceInfo d, {required bool selectable}) {
    final (glyph, color) = deviceTile(d);
    final phone = paiIsPhone(context);
    return PaiRow(
      key: Key('device-${d.id}'),
      leading: PaiTile(glyph, color: color, size: phone ? 40 : 28),
      strong: phone,
      title: d.name,
      subtitle: deviceLine(d, widget.overview.activeTasksOn(d.id).length),
      trailing: _state(context, d),
      chevron: true,
      selected: selectable && d.id == _selected?.id,
      onTap: () => _open(context, d),
    );
  }

  Widget? _empty(BuildContext context) {
    if (widget.devices.isNotEmpty) return null;
    // Loading keeps the layout still with rows shaped like the device rows (StatesLoading board).
    if (widget.loading) return const SizedBox(height: 230, child: HudSkeletonList(count: 3));
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 40),
      child: Text(
        widget.loading ? 'Loading devices…' : 'No devices yet. Sign in on a phone or computer to add one.',
        key: const Key('devices-empty'),
        textAlign: TextAlign.center,
        style: TextStyle(fontSize: 14, color: context.pai.muted),
      ),
    );
  }

  /// Only this device (StatesEmpty board): a dashed card that says what another device is for, with Add device.
  Widget _addAnother(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    return CustomPaint(
      key: const Key('devices-add-another'),
      painter: _Dashed(color: d.hairlineStrong),
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 22, vertical: 28),
        child: Column(
          children: [
            Text(
              'Add another device',
              textAlign: TextAlign.center,
              style: TextStyle(fontSize: 16, fontWeight: FontWeight.w700, color: p.strong),
            ),
            const SizedBox(height: 8),
            Text(
              'Install the PAI agent on your phone, another computer or a server. A request can then start here and '
              'run there.',
              textAlign: TextAlign.center,
              style: TextStyle(fontSize: 13.5, height: 1.5, color: p.muted),
            ),
            const SizedBox(height: 16),
            PaiPillButton(
              key: const Key('devices-add-another-button'),
              label: 'Add device',
              radius: 8,
              height: 32,
              onPressed: widget.onAddDevice,
            ),
          ],
        ),
      ),
    );
  }

  Widget _desktopList(BuildContext context, {required bool selectable}) {
    final p = context.pai;
    final d = context.design;
    final visible = _visible;
    final mine = visible.where((x) => x.isCurrent).toList();
    final others = visible.where((x) => !x.isCurrent).toList();
    return ListView(
      padding: const EdgeInsets.fromLTRB(32, 30, 32, 32),
      children: [
        Text(
          'Devices',
          style: TextStyle(fontSize: 28, fontWeight: FontWeight.w700, letterSpacing: -0.7, color: p.strong),
        ),
        const SizedBox(height: 4),
        Text(
          'Where PAI can act for you. A request can start on one device and run on another.',
          style: TextStyle(fontSize: 14.5, color: p.muted),
        ),
        const SizedBox(height: 22),
        ?_empty(context),
        if (mine.isNotEmpty) ...[
          _groupLabel(context, 'This device'),
          PaiGroup(children: [for (final x in mine) _row(context, x, selectable: selectable)]),
          const SizedBox(height: 18),
        ],
        if (others.isNotEmpty) ...[
          _groupLabel(context, 'Your other devices'),
          PaiGroup(children: [for (final x in others) _row(context, x, selectable: selectable)]),
          const SizedBox(height: 18),
        ],
        if (widget.onAddDevice != null && mine.isNotEmpty && others.isEmpty)
          _addAnother(context)
        else if (widget.onAddDevice != null)
          CustomPaint(
            painter: _Dashed(color: d.hairlineStrong),
            child: InkWell(
              key: const Key('devices-add-row'),
              borderRadius: BorderRadius.circular(12),
              onTap: widget.onAddDevice,
              child: Padding(
                padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
                child: Row(
                  children: [
                    Container(
                      width: 28,
                      height: 28,
                      decoration: BoxDecoration(color: d.field, borderRadius: BorderRadius.circular(7)),
                      alignment: Alignment.center,
                      child: PaiIcon(PaiGlyphs.plus, size: 15, color: d.accentText),
                    ),
                    const SizedBox(width: 12),
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(
                            'Add a device',
                            style: TextStyle(fontSize: 14.5, fontWeight: FontWeight.w600, color: p.strong),
                          ),
                          Text(
                            'Install the PAI agent on a computer or server, or start a cloud server',
                            style: TextStyle(fontSize: 13, color: p.muted),
                          ),
                        ],
                      ),
                    ),
                  ],
                ),
              ),
            ),
          ),
      ],
    );
  }

  Widget _phone(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final visible = _visible;
    final mine = visible.where((x) => x.isCurrent).toList();
    final others = visible.where((x) => !x.isCurrent).toList();
    return ListView(
      padding: const EdgeInsets.fromLTRB(20, 16, 20, 28),
      children: [
        PaiLargeTitle(
          'Devices',
          trailing: widget.onAddDevice == null
              ? null
              : Semantics(
                  button: true,
                  label: 'Add a device',
                  child: Material(
                    color: d.field,
                    shape: const CircleBorder(),
                    child: InkWell(
                      key: const Key('devices-add'),
                      customBorder: const CircleBorder(),
                      onTap: widget.onAddDevice,
                      child: SizedBox.square(
                        dimension: 36,
                        child: Center(child: PaiIcon(PaiGlyphs.plus, size: 22, color: d.accentText, strokeWidth: 2)),
                      ),
                    ),
                  ),
                ),
        ),
        const SizedBox(height: 14),
        Container(
          height: 38,
          padding: const EdgeInsets.symmetric(horizontal: 10),
          decoration: BoxDecoration(color: d.field, borderRadius: BorderRadius.circular(10)),
          child: Row(
            children: [
              PaiIcon(PaiGlyphs.search, size: 17, color: p.muted),
              const SizedBox(width: 8),
              Expanded(
                child: TextField(
                  key: const Key('devices-search'),
                  onChanged: (v) => setState(() => _query = v),
                  style: TextStyle(fontSize: 16, color: p.strong),
                  decoration: InputDecoration(
                    isCollapsed: true,
                    filled: false,
                    border: InputBorder.none,
                    enabledBorder: InputBorder.none,
                    focusedBorder: InputBorder.none,
                    hintText: 'Search',
                    hintStyle: TextStyle(fontSize: 16, color: p.muted),
                  ),
                ),
              ),
            ],
          ),
        ),
        const SizedBox(height: 20),
        ?_empty(context),
        if (mine.isNotEmpty) ...[
          _groupLabel(context, 'This device', left: 16),
          PaiGroup(background: d.raised, children: [for (final x in mine) _row(context, x, selectable: false)]),
          const SizedBox(height: 20),
        ],
        if (widget.onAddDevice != null && mine.isNotEmpty && others.isEmpty) ...[
          const SizedBox(height: 18),
          _addAnother(context),
        ],
        if (others.isNotEmpty) ...[
          _groupLabel(context, 'Your other devices', left: 16),
          PaiGroup(background: d.raised, children: [for (final x in others) _row(context, x, selectable: false)]),
          Padding(
            padding: const EdgeInsets.fromLTRB(16, 8, 16, 0),
            child: Text(
              'Requests can start on one device and run on another. Each device decides what others may do on it.',
              style: TextStyle(fontSize: 13, height: 1.4, color: p.muted),
            ),
          ),
          const SizedBox(height: 20),
        ],
        if (widget.onStartCloudServer != null) ...[
          _groupLabel(context, 'Cloud', left: 16),
          PaiGroup(
            background: d.raised,
            children: [
              PaiRow(
                key: const Key('devices-cloud'),
                leading: PaiTile(PaiGlyphs.cloud, color: PaiTileColors.teal, size: 40),
                strong: true,
                title: 'Start a cloud server',
                subtitle: 'A private server PAI runs for you',
                chevron: true,
                onTap: widget.onStartCloudServer,
              ),
            ],
          ),
        ],
      ],
    );
  }
}

class _BackLink extends StatelessWidget {
  const _BackLink({required this.label, required this.onTap});
  final String label;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    return Semantics(
      button: true,
      label: 'Back to $label',
      excludeSemantics: true,
      child: InkWell(
        key: const Key('device-back'),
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

/// One device: tile, name, kind and state; Overview; the three switches for what the user's other devices may do
/// here; Terminal / Live log / Capabilities. The switches load when the pane opens and show the server's answer.
class DevicePane extends StatefulWidget {
  const DevicePane({
    super.key,
    required this.device,
    required this.running,
    this.switches,
    this.onOpenTerminal,
    this.onOpenLiveLog,
    this.onOpenCapabilities,
  });

  final DeviceInfo device;
  final int running;
  final DeviceSwitchesApi? switches;
  final void Function(DeviceInfo device)? onOpenTerminal;
  final void Function(DeviceInfo device)? onOpenLiveLog;
  final void Function(DeviceInfo device)? onOpenCapabilities;

  @override
  State<DevicePane> createState() => _DevicePaneState();
}

class _DevicePaneState extends State<DevicePane> {
  DeviceSwitches? _switches;
  DeviceSwitch? _saving;
  String? _error;

  @override
  void initState() {
    super.initState();
    unawaited(_load());
  }

  Future<void> _load() async {
    final api = widget.switches;
    if (api == null) return;
    try {
      final s = await api.load(widget.device.id);
      if (mounted) setState(() => _switches = s);
    } on Object catch (e) {
      debugPrint('[Devices] switches of ${widget.device.id} failed: $e');
      if (mounted) setState(() => _error = "Couldn't read this device's settings.");
    }
  }

  Future<void> _set(DeviceSwitch which, bool allow) async {
    final api = widget.switches;
    final current = _switches;
    if (api == null || current == null) return;
    setState(() {
      _saving = which;
      _error = null;
    });
    try {
      final s = await api.set(widget.device.id, which, allow, current);
      if (mounted) setState(() => _switches = s);
    } on Object catch (e) {
      debugPrint('[Devices] switch $which on ${widget.device.id} failed: $e');
      if (mounted) setState(() => _error = "Couldn't save the setting. Check your connection and try again.");
    } finally {
      if (mounted) setState(() => _saving = null);
    }
  }

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final phone = paiIsPhone(context);
    final dev = widget.device;
    final (glyph, color) = deviceTile(dev);
    final online = dev.state == DeviceState.online || dev.isCurrent;
    final system = [
      if (dev.osVersion.isNotEmpty && dev.osVersion != 'unknown') dev.osVersion else deviceKind(dev),
      if (dev.architecture.isNotEmpty && dev.architecture != 'unknown') '(${dev.architecture})',
    ].join(' ');
    final caps = dev.capabilities.length;
    final s = _switches;
    final group = d.raised;
    Widget fact(String label, String value) => Padding(
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
      child: Row(
        children: [
          Text(
            label,
            style: TextStyle(fontSize: phone ? 15 : 13, color: p.muted),
          ),
          const SizedBox(width: 12),
          Expanded(
            child: Text(
              value,
              textAlign: TextAlign.right,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(fontSize: phone ? 15 : 13, fontWeight: FontWeight.w600, color: p.strong),
            ),
          ),
        ],
      ),
    );
    Widget toggle(DeviceSwitch which, String title, String line, bool? value) => Padding(
      key: Key('device-switch-${which.name}'),
      padding: EdgeInsets.fromLTRB(12, phone ? 8 : 6, 12, phone ? 8 : 6),
      child: Row(
        children: [
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  title,
                  style: TextStyle(fontSize: phone ? 15 : 13, fontWeight: FontWeight.w600, color: p.strong),
                ),
                Text(
                  line,
                  style: TextStyle(fontSize: phone ? 13 : 12.5, color: p.muted),
                ),
              ],
            ),
          ),
          const SizedBox(width: 10),
          PaiSwitch(
            label: title,
            value: value ?? false,
            onChanged: value == null || _saving != null ? null : (v) => _set(which, v),
          ),
        ],
      ),
    );
    Widget button(String label, Key key, VoidCallback? onTap, {PaiGlyph? glyph}) => Expanded(
      child: Opacity(
        opacity: onTap == null ? 0.45 : 1,
        child: Material(
          color: d.raised,
          shape: RoundedRectangleBorder(
            borderRadius: BorderRadius.circular(8),
            side: BorderSide(color: d.hairlineStrong),
          ),
          child: InkWell(
            key: key,
            onTap: onTap,
            borderRadius: BorderRadius.circular(8),
            child: SizedBox(
              height: phone ? 44 : 34,
              child: Row(
                mainAxisAlignment: MainAxisAlignment.center,
                children: [
                  if (glyph != null) ...[PaiIcon(glyph, size: 14, color: p.strong), const SizedBox(width: 6)],
                  Flexible(
                    child: Text(
                      label,
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: p.strong),
                    ),
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
    final terminalReady = online && !dev.isCurrent && (s?.terminal ?? false);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Center(child: PaiTile(glyph, color: color, size: 64)),
        const SizedBox(height: 12),
        Text(
          dev.name,
          key: const Key('device-name'),
          textAlign: TextAlign.center,
          style: TextStyle(fontSize: 19, fontWeight: FontWeight.w700, letterSpacing: -0.3, color: p.strong),
        ),
        const SizedBox(height: 2),
        Text(
          deviceKind(dev),
          textAlign: TextAlign.center,
          style: TextStyle(fontSize: 13, color: p.muted),
        ),
        const SizedBox(height: 8),
        Center(
          child: Container(
            padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 3),
            decoration: BoxDecoration(
              color: (online ? p.green : p.muted).withValues(alpha: 0.14),
              borderRadius: BorderRadius.circular(20),
            ),
            child: PaiStatus(online ? 'Online' : dev.state.label, color: online ? p.green : p.muted, dot: true),
          ),
        ),
        const SizedBox(height: 22),
        _label(context, 'Overview'),
        PaiGroup(
          background: group,
          dividerIndent: 12,
          children: [
            fact('System', system),
            fact('Running', widget.running == 1 ? '1 task' : '${widget.running} tasks'),
            fact('Capabilities', '$caps'),
            fact('Last seen', online ? 'Now' : dev.lastSeenLabel),
          ],
        ),
        if (widget.switches != null) ...[
          const SizedBox(height: 18),
          _label(context, 'From other devices'),
          PaiGroup(
            background: group,
            dividerIndent: 12,
            children: [
              toggle(DeviceSwitch.install, 'Install plugins', 'Add, remove and switch plugins', s?.install),
              toggle(DeviceSwitch.invoke, 'Run capabilities', 'Let requests from elsewhere act here', s?.invoke),
              toggle(DeviceSwitch.terminal, 'Terminal', 'Open a shell from the app', s?.terminal),
            ],
          ),
          const SizedBox(height: 8),
          Padding(
            padding: const EdgeInsets.symmetric(horizontal: 4),
            child: Text(
              _error ??
                  'Off by default. Each switch only lets your other devices, the web and automations act here; you '
                      'still approve risky steps.',
              key: const Key('device-switches-note'),
              style: TextStyle(fontSize: 12.5, height: 1.4, color: _error == null ? p.muted : p.red),
            ),
          ),
        ],
        const SizedBox(height: 20),
        Row(
          children: [
            if (widget.onOpenTerminal != null && !dev.isCurrent) ...[
              button(
                'Terminal',
                const Key('device-terminal'),
                terminalReady ? () => widget.onOpenTerminal!(dev) : null,
                glyph: PaiGlyphs.terminal,
              ),
              const SizedBox(width: 8),
            ],
            if (widget.onOpenLiveLog != null) ...[
              button('Live log', const Key('device-live-log'), online ? () => widget.onOpenLiveLog!(dev) : null),
              const SizedBox(width: 8),
            ],
            if (widget.onOpenCapabilities != null)
              button('Capabilities', const Key('device-capabilities'), () => widget.onOpenCapabilities!(dev)),
          ],
        ),
      ],
    );
  }

  Widget _label(BuildContext context, String text) => Padding(
    padding: const EdgeInsets.only(left: 4, bottom: 8),
    child: Text(
      text,
      style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: context.pai.muted),
    ),
  );
}

/// A dashed rounded outline: the "Add a device" row.
class _Dashed extends CustomPainter {
  _Dashed({required this.color});
  final Color color;

  @override
  void paint(Canvas canvas, Size size) {
    final paint = Paint()
      ..color = color
      ..style = PaintingStyle.stroke
      ..strokeWidth = 1;
    final path = Path()..addRRect(RRect.fromRectAndRadius(Offset.zero & size, const Radius.circular(12)).deflate(0.5));
    for (final metric in path.computeMetrics()) {
      for (double at = 0; at < metric.length; at += 7) {
        canvas.drawPath(metric.extractPath(at, at + 4), paint);
      }
    }
  }

  @override
  bool shouldRepaint(_Dashed old) => old.color != color;
}
