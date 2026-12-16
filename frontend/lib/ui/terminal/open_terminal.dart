import 'package:flutter/material.dart';

import '../../channels/channel_api.dart' show ChannelRefusal;
import '../../models/device.dart';
import '../../terminal/terminal_api.dart';
import '../../terminal/terminal_session.dart';
import '../theme/theme.dart';
import '../widgets/pai/pai.dart';
import 'terminal_screen.dart';

/// The only way to open a terminal: the user picks one of their connected devices and types their password.
/// Not reachable from chat, a schedule or an agent.
Future<void> openTerminal(
  BuildContext context, {
  required TerminalApi api,
  required List<DeviceInfo> Function() devices,
  String? thisDeviceId,
  TerminalSocketFactory connect = connectTerminalSocket,
}) {
  Widget dialog(BuildContext _) =>
      OpenTerminalDialog(api: api, devices: devices, thisDeviceId: thisDeviceId, connect: connect);
  if (!context.design.brackets) return showPaiDialog<void>(context, maxWidth: 460, builder: dialog);
  return showDialog<void>(context: context, builder: dialog);
}

class OpenTerminalDialog extends StatefulWidget {
  const OpenTerminalDialog({
    super.key,
    required this.api,
    required this.devices,
    this.thisDeviceId,
    this.connect = connectTerminalSocket,
  });
  final TerminalApi api;
  final List<DeviceInfo> Function() devices;
  final String? thisDeviceId;
  final TerminalSocketFactory connect;

  @override
  State<OpenTerminalDialog> createState() => _OpenTerminalDialogState();
}

class _OpenTerminalDialogState extends State<OpenTerminalDialog> {
  final _password = TextEditingController();
  String? _deviceId;
  bool _busy = false;
  bool _offerSwitch = false;
  String? _error;

  List<DeviceInfo> get _connected => widget.devices().where((d) => d.connected).toList();

  @override
  void initState() {
    super.initState();
    final ds = _connected;
    _deviceId = ds.any((d) => d.id != widget.thisDeviceId)
        ? ds.firstWhere((d) => d.id != widget.thisDeviceId).id
        : (ds.isEmpty ? null : ds.first.id);
  }

  @override
  void dispose() {
    _password.dispose();
    super.dispose();
  }

  Future<void> _open() async {
    final id = _deviceId;
    if (id == null || _password.text.isEmpty) {
      setState(() => _error = id == null ? 'Pick a device.' : 'Enter your password.');
      return;
    }
    setState(() {
      _busy = true;
      _error = null;
      _offerSwitch = false;
    });
    try {
      final opened = await widget.api.open(id, _password.text);
      _password.clear();
      if (!mounted) return;
      final name = widget.devices().where((d) => d.id == id).map((d) => d.name).firstOrNull ?? 'device';
      final nav = Navigator.of(context);
      final session = TerminalSession(api: widget.api, opened: opened, connect: widget.connect);
      nav.pop();
      await nav.push(
        MaterialPageRoute<void>(
          builder: (_) => TerminalScreen(session: session, deviceName: name),
        ),
      );
    } on ChannelRefusal catch (r) {
      if (mounted) {
        setState(() {
          _error = r.message;
          _offerSwitch = isSwitchOff(r);
        });
      }
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _turnOn() async {
    final id = _deviceId;
    if (id == null) return;
    setState(() => _busy = true);
    try {
      await widget.api.setAccess(id, true);
      if (mounted) {
        setState(() {
          _offerSwitch = false;
          _error = null;
        });
      }
    } on ChannelRefusal catch (r) {
      if (mounted) setState(() => _error = r.message);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    if (!context.design.brackets) return paiIsPhone(context) ? _quietSheet(context) : _quietCard(context);
    final ds = _connected;
    return AlertDialog(
      title: const Text('Open a terminal'),
      content: SingleChildScrollView(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Text(
              'This opens a shell on the device you pick, as the user its PAI agent runs as. '
              'Everything you type goes to that device.',
            ),
            const SizedBox(height: 12),
            if (ds.isEmpty)
              const Text('None of your devices is connected right now.', key: ValueKey('terminal-no-devices'))
            else
              DropdownButtonFormField<String>(
                key: const ValueKey('terminal-device'),
                initialValue: _deviceId,
                decoration: const InputDecoration(labelText: 'Device'),
                items: [for (final d in ds) DropdownMenuItem(value: d.id, child: Text(d.name))],
                onChanged: _busy ? null : (v) => setState(() => _deviceId = v),
              ),
            const SizedBox(height: 8),
            TextField(
              key: const ValueKey('terminal-password'),
              controller: _password,
              obscureText: true,
              enabled: !_busy,
              decoration: const InputDecoration(labelText: 'Your password'),
              onSubmitted: (_) => _open(),
            ),
            if (_error != null)
              Padding(
                padding: const EdgeInsets.only(top: 8),
                child: Text(
                  _error!,
                  key: const ValueKey('terminal-error'),
                  style: TextStyle(color: Theme.of(context).colorScheme.error),
                ),
              ),
            if (_offerSwitch)
              TextButton(
                key: const ValueKey('terminal-turn-on'),
                onPressed: _busy ? null : _turnOn,
                child: const Text('Turn terminal on for this device'),
              ),
          ],
        ),
      ),
      actions: [
        TextButton(onPressed: _busy ? null : () => Navigator.of(context).pop(), child: const Text('Cancel')),
        FilledButton(
          key: const ValueKey('terminal-open'),
          onPressed: _busy || ds.isEmpty ? null : _open,
          child: const Text('Open'),
        ),
      ],
    );
  }

  static const _lead =
      'This opens a shell on the device you pick, as the user its PAI agent runs as. '
      'Everything you type goes to that device.';
  static const _hint = 'Asked for every session. 5 wrong tries lock it for 5 minutes.';

  String get _deviceName =>
      widget.devices().where((d) => d.id == _deviceId).map((d) => d.name).firstOrNull ?? 'this device';

  /// Board TerminalPrompt: the terminal tile, what it does, Device and Your password, the switch notice, Cancel /
  /// Open.
  Widget _quietCard(BuildContext context) {
    final pai = context.pai;
    final ds = _connected;
    return PaiDialogBody(
      primary: PaiDialogAction('Open', _busy || ds.isEmpty ? null : _open, key: const ValueKey('terminal-open')),
      secondary: PaiDialogAction('Cancel', _busy ? null : () => Navigator.of(context).pop()),
      children: [
        const PaiTile(PaiGlyphs.terminal, color: Color(0xFF3F3F46), size: 36),
        const SizedBox(height: 14),
        Text(
          'Open a terminal',
          style: TextStyle(fontSize: 20, fontWeight: FontWeight.w700, color: pai.strong),
        ),
        const SizedBox(height: 10),
        Text(_lead, style: TextStyle(fontSize: 14, height: 1.5, color: pai.muted)),
        const SizedBox(height: 16),
        if (ds.isEmpty)
          Text(
            'None of your devices is connected right now.',
            key: const ValueKey('terminal-no-devices'),
            style: TextStyle(fontSize: 14, color: pai.muted),
          )
        else ...[
          _label(context, 'Device'),
          _box(
            context,
            DropdownButtonHideUnderline(
              child: DropdownButton<String>(
                key: const ValueKey('terminal-device'),
                value: _deviceId,
                isExpanded: true,
                isDense: true,
                borderRadius: BorderRadius.circular(10),
                dropdownColor: context.design.raised,
                style: Theme.of(context).textTheme.bodyMedium?.copyWith(fontSize: 14.5, color: pai.strong),
                items: [for (final d in ds) DropdownMenuItem(value: d.id, child: Text(d.name))],
                onChanged: _busy ? null : (v) => setState(() => _deviceId = v),
              ),
            ),
          ),
        ],
        const SizedBox(height: 14),
        _label(context, 'Your password'),
        _box(context, _passwordField(context)),
        const SizedBox(height: 8),
        Text(_hint, style: TextStyle(fontSize: 12.5, color: pai.muted)),
        ..._notices(context),
      ],
    );
  }

  /// Board PhoneTerminalPrompt: a sheet with Cancel, the title and Open across the top, then Device and Password
  /// in one grouped box.
  Widget _quietSheet(BuildContext context) {
    final pai = context.pai;
    final d = context.design;
    final ds = _connected;
    final openable = !_busy && ds.isNotEmpty;
    Widget nav(String label, VoidCallback? onTap, {Key? key, bool bold = false}) => InkWell(
      key: key,
      onTap: onTap,
      child: Padding(
        padding: const EdgeInsets.symmetric(vertical: 6),
        child: Text(
          label,
          style: TextStyle(
            fontSize: 16,
            fontWeight: bold ? FontWeight.w600 : FontWeight.w400,
            color: onTap == null ? pai.faint : d.accentText,
          ),
        ),
      ),
    );
    return PaiDialogBody(
      children: [
        Row(
          children: [
            nav('Cancel', _busy ? null : () => Navigator.of(context).pop()),
            Expanded(
              child: Text(
                'Open a terminal',
                textAlign: TextAlign.center,
                style: TextStyle(fontSize: 16, fontWeight: FontWeight.w600, color: pai.strong),
              ),
            ),
            nav('Open', openable ? _open : null, key: const ValueKey('terminal-open'), bold: true),
          ],
        ),
        const SizedBox(height: 14),
        Text(_lead, style: TextStyle(fontSize: 14.5, height: 1.45, color: pai.muted)),
        const SizedBox(height: 16),
        if (ds.isEmpty)
          Padding(
            padding: const EdgeInsets.only(bottom: 12),
            child: Text(
              'None of your devices is connected right now.',
              key: const ValueKey('terminal-no-devices'),
              style: TextStyle(fontSize: 14, color: pai.muted),
            ),
          ),
        PaiGroup(
          dividerIndent: 16,
          children: [
            if (ds.isNotEmpty)
              PopupMenuButton<String>(
                key: const ValueKey('terminal-device'),
                enabled: !_busy,
                color: d.raised,
                onSelected: (v) => setState(() => _deviceId = v),
                itemBuilder: (_) => [for (final x in ds) PopupMenuItem(value: x.id, child: Text(x.name))],
                child: _sheetRow(
                  context,
                  'Device',
                  Row(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      Text(_deviceName, style: TextStyle(fontSize: 16, color: pai.muted)),
                      const SizedBox(width: 6),
                      PaiIcon(PaiGlyphs.chevronRight, size: 14, color: pai.faint),
                    ],
                  ),
                ),
              ),
            _sheetRow(context, 'Password', Expanded(child: _passwordField(context, bare: true))),
          ],
        ),
        Padding(
          padding: const EdgeInsets.fromLTRB(4, 10, 4, 0),
          child: Text(_hint, style: TextStyle(fontSize: 13, color: pai.muted)),
        ),
        ..._notices(context),
      ],
    );
  }

  Widget _sheetRow(BuildContext context, String label, Widget trailing) => SizedBox(
    height: 46,
    child: Padding(
      padding: const EdgeInsets.symmetric(horizontal: 16),
      child: Row(
        children: [
          Text(label, style: TextStyle(fontSize: 16, color: context.pai.strong)),
          const SizedBox(width: 16),
          if (trailing is Expanded) trailing else ...[const Spacer(), trailing],
        ],
      ),
    ),
  );

  Widget _passwordField(BuildContext context, {bool bare = false}) => TextField(
    key: const ValueKey('terminal-password'),
    controller: _password,
    obscureText: true,
    enabled: !_busy,
    style: TextStyle(fontSize: bare ? 16 : 14.5, color: context.pai.strong),
    decoration: const InputDecoration(
      isDense: true,
      border: InputBorder.none,
      enabledBorder: InputBorder.none,
      focusedBorder: InputBorder.none,
      disabledBorder: InputBorder.none,
      filled: false,
      contentPadding: EdgeInsets.zero,
    ),
    onSubmitted: (_) => _open(),
  );

  Widget _label(BuildContext context, String text) => Padding(
    padding: const EdgeInsets.only(bottom: 6),
    child: Text(
      text,
      style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: context.pai.strong),
    ),
  );

  Widget _box(BuildContext context, Widget child) => Container(
    height: 36,
    alignment: Alignment.centerLeft,
    padding: const EdgeInsets.symmetric(horizontal: 12),
    decoration: BoxDecoration(
      color: context.design.raised,
      borderRadius: BorderRadius.circular(8),
      border: Border.all(color: context.design.hairlineStrong),
    ),
    child: child,
  );

  /// The refusal: the terminal switch is off (amber, with the owner's "turn it on" link) or another reason (red).
  List<Widget> _notices(BuildContext context) => [
    if (_offerSwitch)
      Padding(
        padding: const EdgeInsets.only(top: 14),
        child: PaiCallout(
          key: const ValueKey('terminal-error'),
          glyph: PaiGlyphs.lock,
          child: Text.rich(
            TextSpan(
              children: [
                TextSpan(
                  text: 'Terminal is off on $_deviceName. ',
                  style: const TextStyle(fontWeight: FontWeight.w600),
                ),
                if (!paiIsPhone(context))
                  TextSpan(
                    text: 'Only you can turn it on, for this device. ',
                    style: TextStyle(color: context.pai.muted),
                  ),
                WidgetSpan(
                  alignment: PlaceholderAlignment.baseline,
                  baseline: TextBaseline.alphabetic,
                  child: GestureDetector(
                    key: const ValueKey('terminal-turn-on'),
                    onTap: _busy ? null : _turnOn,
                    child: Text(
                      paiIsPhone(context) ? 'Turn it on for this device' : 'Turn terminal on for this device',
                      style: TextStyle(fontSize: 13.5, fontWeight: FontWeight.w600, color: context.design.accentText),
                    ),
                  ),
                ),
              ],
            ),
          ),
        ),
      )
    else if (_error != null)
      Padding(
        padding: const EdgeInsets.only(top: 12),
        child: Text(
          _error!,
          key: const ValueKey('terminal-error'),
          style: TextStyle(fontSize: 13, color: context.pai.red),
        ),
      ),
  ];
}
