import 'package:flutter/material.dart';

import '../../channels/channel_api.dart';
import '../../channels/channel_session.dart';
import '../../models/device.dart';
import '../theme/theme.dart';
import '../widgets/pai/pai.dart';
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
  String backLabel = 'Back',
}) {
  // The viewer opens on the navigator of [context] (in the quiet look: inside the tab), not over the whole app.
  final pushOn = Navigator.of(context);
  final quiet = !context.design.brackets;
  return showDialog<void>(
    context: context,
    builder: (_) {
      final form = StartLogDialog(
        api: api,
        devices: devices,
        thisDeviceId: thisDeviceId,
        connect: connect,
        initialDeviceId: initialDeviceId,
        initialPath: initialPath,
        pushOn: pushOn,
        backLabel: backLabel,
      );
      if (!quiet) return form;
      return Dialog(
        insetPadding: const EdgeInsets.all(20),
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(14)),
        child: ConstrainedBox(
          constraints: const BoxConstraints(maxWidth: 380),
          child: SingleChildScrollView(padding: const EdgeInsets.all(20), child: form),
        ),
      );
    },
  );
}

/// What a started log was asked for: the viewer keeps it to show the path and to "Start again".
class StartedLog {
  const StartedLog({required this.deviceId, required this.params, required this.title, required this.restart});
  final String deviceId;
  final Map<String, dynamic> params;
  final String title;
  final Future<ChannelSession> Function() restart;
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
    this.pushOn,
    this.onStarted,
    this.onCancel,
    this.backLabel = 'Back',
  });
  final ChannelApi api;
  final List<DeviceInfo> Function() devices;
  final String? thisDeviceId;
  final ChannelSocketFactory connect;
  final String? initialDeviceId;
  final String? initialPath;

  /// Where the viewer is pushed (default: the dialog's own navigator).
  final NavigatorState? pushOn;

  /// Embedded form (the quiet viewer's side pane): the new session goes here instead of a new page.
  final void Function(ChannelSession session, StartedLog log)? onStarted;

  /// Embedded form: Cancel. Null in a dialog (Cancel closes it).
  final VoidCallback? onCancel;

  /// The viewer's back link in the quiet look.
  final String backLabel;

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
      final name = (params['path'] as String).split('/').last;
      final log = StartedLog(
        deviceId: id,
        params: params,
        title: name.isEmpty ? 'Log' : name,
        restart: () => createLogSession(widget.api, id, params, connect: widget.connect),
      );
      final started = widget.onStarted;
      if (started != null) {
        started(session, log);
        return;
      }
      final navigator = Navigator.of(context);
      navigator.pop();
      await (widget.pushOn ?? navigator).push(
        MaterialPageRoute<void>(
          builder: (_) => LogTailScreen(
            api: widget.api,
            session: session,
            title: log.title,
            restart: log.restart,
            connect: widget.connect,
            devices: widget.devices,
            thisDeviceId: widget.thisDeviceId,
            deviceId: id,
            params: params,
            backLabel: widget.backLabel,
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
    if (!context.design.brackets) return _quiet(context);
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

  // ------------------------------------------------------------ quiet look (boards LiveLogs, PhoneLiveLogs)

  Widget _quiet(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final devices = widget.devices();
    final phone = paiIsPhone(context);
    final fieldHeight = phone ? 44.0 : 36.0;
    Widget label(String text) => Padding(
      padding: const EdgeInsets.only(top: 14, bottom: 6),
      child: Text(
        text,
        style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: p.strong),
      ),
    );
    Widget help(String text, {Key? key}) => Padding(
      padding: const EdgeInsets.only(top: 6),
      child: Text(
        text,
        key: key,
        style: TextStyle(fontSize: 12, color: p.muted),
      ),
    );
    InputDecoration deco(String hint) => InputDecoration(
      isDense: true,
      hintText: hint,
      hintStyle: PaiText.mono(size: 13, color: p.faint),
      filled: true,
      fillColor: d.raised,
      contentPadding: const EdgeInsets.symmetric(horizontal: 11, vertical: 10),
      border: OutlineInputBorder(
        borderRadius: BorderRadius.circular(8),
        borderSide: BorderSide(color: d.hairlineStrong),
      ),
      enabledBorder: OutlineInputBorder(
        borderRadius: BorderRadius.circular(8),
        borderSide: BorderSide(color: d.hairlineStrong),
      ),
      focusedBorder: OutlineInputBorder(
        borderRadius: BorderRadius.circular(8),
        borderSide: BorderSide(color: d.accent, width: 1.5),
      ),
    );
    final mono = PaiText.mono(size: 13, color: p.strong);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      mainAxisSize: MainAxisSize.min,
      children: [
        Text(
          'Live log',
          style: TextStyle(fontSize: 16, fontWeight: FontWeight.w700, color: p.strong),
        ),
        const SizedBox(height: 3),
        Text(
          widget.onStarted != null
              ? 'Open another log on one of your devices.'
              : 'Follow a file on one of your devices.',
          style: TextStyle(fontSize: 13, color: p.muted),
        ),
        label('Device'),
        DropdownButtonFormField<String>(
          key: const Key('log-device'),
          initialValue: devices.any((x) => x.id == _deviceId) ? _deviceId : null,
          isDense: true,
          isExpanded: true,
          decoration: deco('Pick a device'),
          style: (Theme.of(context).textTheme.bodyMedium ?? const TextStyle()).copyWith(fontSize: 14, color: p.strong),
          icon: PaiIcon(PaiGlyphs.chevronDown, size: 14, color: p.muted),
          items: [for (final x in devices) DropdownMenuItem(value: x.id, child: Text(x.name))],
          onChanged: (v) => setState(() => _deviceId = v),
        ),
        label('File'),
        SizedBox(
          height: fieldHeight,
          child: TextField(
            key: const Key('log-path'),
            controller: _path,
            style: mono,
            decoration: deco('/home/you/train.log'),
          ),
        ),
        help('Type the full path of the file, starting with / or ~.'),
        const SizedBox(height: 12),
        PaiSegments<bool>(
          key: const Key('log-mode'),
          expand: true,
          value: _follow,
          onChanged: (v) => setState(() => _follow = v),
          items: const [(true, 'Follow', Key('log-mode-follow')), (false, 'Last lines', Key('log-mode-last'))],
        ),
        label(_follow ? 'Lines to show first' : 'How many lines (the end of the file)'),
        SizedBox(
          height: fieldHeight,
          child: TextField(
            key: const Key('log-lines'),
            controller: _lines,
            keyboardType: TextInputType.number,
            style: TextStyle(fontSize: 14, color: p.strong),
            decoration: deco(''),
          ),
        ),
        label('Also hide (optional)'),
        TextField(
          key: const Key('log-extra'),
          controller: _extra,
          minLines: 3,
          maxLines: 4,
          style: mono,
          decoration: deco('one pattern per line, e.g.\ncustomer=\\w+'),
        ),
        help('Added to the masking the device already does.'),
        if (_error != null)
          Padding(
            padding: const EdgeInsets.only(top: 10),
            child: Text(
              _error!,
              key: const Key('log-error'),
              style: TextStyle(fontSize: 12.5, color: p.red),
            ),
          ),
        if (_offerSwitch)
          Align(
            alignment: Alignment.centerLeft,
            child: TextButton(
              key: const Key('log-turn-on'),
              onPressed: _turnOn,
              style: TextButton.styleFrom(padding: EdgeInsets.zero, foregroundColor: d.accentText),
              child: const Text('Turn on log streaming for this device'),
            ),
          ),
        const SizedBox(height: 18),
        Row(
          children: [
            Expanded(
              child: PaiPillButton(
                key: const Key('log-cancel'),
                label: 'Cancel',
                filled: false,
                outlined: true,
                expand: true,
                radius: 8,
                height: phone ? 44 : 32,
                onPressed: _busy ? null : (widget.onCancel ?? () => Navigator.pop(context)),
              ),
            ),
            const SizedBox(width: 8),
            Expanded(
              child: PaiPillButton(
                key: const Key('log-start'),
                label: _busy ? 'Starting…' : 'Start',
                expand: true,
                radius: 8,
                height: phone ? 44 : 32,
                onPressed: _busy ? null : _start,
              ),
            ),
          ],
        ),
      ],
    );
  }
}
