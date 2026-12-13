import 'package:flutter/material.dart';

import '../../channels/channel_api.dart' show ChannelRefusal;
import '../../models/device.dart';
import '../../terminal/terminal_api.dart';
import '../../terminal/terminal_session.dart';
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
  return showDialog<void>(
    context: context,
    builder: (_) => OpenTerminalDialog(api: api, devices: devices, thisDeviceId: thisDeviceId, connect: connect),
  );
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
}
