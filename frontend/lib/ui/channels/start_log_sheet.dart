import 'package:flutter/material.dart';

import '../../channels/channel_api.dart';
import '../../channels/channel_session.dart';
import '../../models/device.dart';
import '../theme/theme.dart';
import 'log_tail_screen.dart';
import 'open_log.dart';

/// The only way to start a live log (design 4.3): the user picks the device and the file and presses Start. Not
/// reachable from chat, a schedule or an agent.
Future<void> openLiveLog(
  BuildContext context, {
  required ChannelApi api,
  required List<DeviceInfo> Function() devices,
  String? thisDeviceId,
  ChannelSocketFactory connect = connectWebSocket,
  String? initialDeviceId,
  String? initialPath,
}) {
  return showDialog<void>(
    context: context,
    builder: (_) => StartLogDialog(
      api: api,
      devices: devices,
      thisDeviceId: thisDeviceId,
      connect: connect,
      initialDeviceId: initialDeviceId,
      initialPath: initialPath,
    ),
  );
}

/// Parses the "extra patterns" box: one regular expression per line, blanks ignored, at most 10.
List<String> parsePatterns(String text) =>
    text.split('\n').map((l) => l.trim()).where((l) => l.isNotEmpty).take(10).toList();

class StartLogDialog extends StatefulWidget {
  const StartLogDialog({
    super.key,
    required this.api,
    required this.devices,
    this.thisDeviceId,
    this.connect = connectWebSocket,
    this.initialDeviceId,
    this.initialPath,
  });
  final ChannelApi api;
  final List<DeviceInfo> Function() devices;
  final String? thisDeviceId;
  final ChannelSocketFactory connect;
  final String? initialDeviceId;
  final String? initialPath;

  @override
  State<StartLogDialog> createState() => _StartLogDialogState();
}

class _StartLogDialogState extends State<StartLogDialog> {
  late final TextEditingController _path = TextEditingController(text: widget.initialPath ?? '');
  final _lines = TextEditingController(text: '200');
  final _extra = TextEditingController();
  String? _deviceId;
  bool _follow = true;
  bool _busy = false;
  String? _error;
  bool _offerSwitch = false;

  @override
  void initState() {
    super.initState();
    final ds = widget.devices();
    _deviceId =
        widget.initialDeviceId ??
        (ds.any((d) => d.id == widget.thisDeviceId) ? widget.thisDeviceId : (ds.isEmpty ? null : ds.first.id));
  }

  @override
  void dispose() {
    _path.dispose();
    _lines.dispose();
    _extra.dispose();
    super.dispose();
  }

  Map<String, dynamic>? _params() {
    final path = _path.text.trim();
    if (!(path.startsWith('/') || path.startsWith('~'))) {
      _error = 'Type the full path of the file, starting with / or ~.';
      return null;
    }
    if (path.contains('..')) {
      _error = 'The path cannot contain "..".';
      return null;
    }
    final n = int.tryParse(_lines.text.trim());
    if (n == null || n < 0 || n > 1000) {
      _error = 'Lines must be a number from 0 to 1000.';
      return null;
    }
    return {
      'path': path,
      'follow': _follow,
      'backlog_lines': n,
      if (_extra.text.trim().isNotEmpty) 'redact_extra': parsePatterns(_extra.text),
    };
  }

  Future<void> _start() async {
    setState(() {
      _error = null;
      _offerSwitch = false;
    });
    final id = _deviceId;
    if (id == null) {
      setState(() => _error = 'Pick a device first.');
      return;
    }
    final params = _params();
    if (params == null) {
      setState(() {});
      return;
    }
    setState(() => _busy = true);
    try {
      final session = await createLogSession(widget.api, id, params, connect: widget.connect);
      if (!mounted) return;
      final navigator = Navigator.of(context);
      final name = (params['path'] as String).split('/').last;
      navigator.pop();
      await navigator.push(
        MaterialPageRoute<void>(
          builder: (_) => LogTailScreen(
            api: widget.api,
            session: session,
            title: name.isEmpty ? 'Log' : name,
            restart: () => createLogSession(widget.api, id, params, connect: widget.connect),
            connect: widget.connect,
          ),
        ),
      );
    } catch (e) {
      final r = refusalFrom(e);
      if (mounted) {
        setState(() {
          _error = r.message;
          _offerSwitch = r.message.contains('log streaming is turned off');
        });
      }
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _turnOn() async {
    final id = _deviceId;
    if (id == null) return;
    try {
      await widget.api.setLogStreaming(id, true);
      if (mounted) setState(() => _offerSwitch = false);
      await _start();
    } catch (e) {
      if (mounted) setState(() => _error = refusalFrom(e).message);
    }
  }

  @override
  Widget build(BuildContext context) {
    final devices = widget.devices();
    return AlertDialog(
      title: const Text('Live log'),
      content: SingleChildScrollView(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            DropdownButtonFormField<String>(
              key: const Key('log-device'),
              initialValue: devices.any((d) => d.id == _deviceId) ? _deviceId : null,
              decoration: const InputDecoration(labelText: 'Device'),
              items: [for (final d in devices) DropdownMenuItem(value: d.id, child: Text(d.name))],
              onChanged: (v) => setState(() => _deviceId = v),
            ),
            const SizedBox(height: PaiSpacing.sm),
            TextField(
              key: const Key('log-path'),
              controller: _path,
              decoration: const InputDecoration(labelText: 'File', hintText: '/home/you/train.log'),
            ),
            const SizedBox(height: PaiSpacing.sm),
            SegmentedButton<bool>(
              key: const Key('log-mode'),
              segments: const [
                ButtonSegment(value: true, label: Text('Follow'), icon: Icon(Icons.stream)),
                ButtonSegment(value: false, label: Text('Last lines'), icon: Icon(Icons.history)),
              ],
              selected: {_follow},
              onSelectionChanged: (s) => setState(() => _follow = s.first),
            ),
            const SizedBox(height: PaiSpacing.sm),
            TextField(
              key: const Key('log-lines'),
              controller: _lines,
              keyboardType: TextInputType.number,
              decoration: InputDecoration(
                labelText: _follow ? 'Lines to show first' : 'How many lines (the end of the file)',
              ),
            ),
            const SizedBox(height: PaiSpacing.sm),
            TextField(
              key: const Key('log-extra'),
              controller: _extra,
              minLines: 1,
              maxLines: 3,
              decoration: const InputDecoration(
                labelText: 'Also hide (optional)',
                hintText: 'one pattern per line, e.g. customer=\\w+',
                helperText: 'Added to the masking the device already does.',
              ),
            ),
            const SizedBox(height: PaiSpacing.sm),
            Text(
              'Only files in a folder you allowed in the Files plugin on that device can be read. Common secrets '
              '(tokens, passwords, keys) are masked before lines leave the device. Masking reduces accidents; it is not a guarantee.',
              style: TextStyle(fontSize: 12, color: context.pai.muted),
            ),
            if (_error != null)
              Padding(
                padding: const EdgeInsets.only(top: PaiSpacing.sm),
                child: Text(
                  _error!,
                  key: const Key('log-error'),
                  style: TextStyle(color: Theme.of(context).colorScheme.error),
                ),
              ),
            if (_offerSwitch)
              Align(
                alignment: Alignment.centerLeft,
                child: TextButton(
                  key: const Key('log-turn-on'),
                  onPressed: _turnOn,
                  child: const Text('Turn on log streaming for this device'),
                ),
              ),
          ],
        ),
      ),
      actions: [
        TextButton(onPressed: _busy ? null : () => Navigator.pop(context), child: const Text('Cancel')),
        FilledButton(
          key: const Key('log-start'),
          onPressed: _busy ? null : _start,
          child: Text(_busy ? 'Starting…' : 'Start'),
        ),
      ],
    );
  }
}
