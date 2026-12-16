import '../widgets/confirm_dialog.dart';
import 'dart:async';

import 'package:flutter/material.dart';

import '../../channels/channel_api.dart';
import '../../channels/channel_session.dart';
import '../../models/device.dart';
import '../../watch/watch_api.dart';
import '../channels/open_log.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';
import '../widgets/pai/pai.dart';

part 'watches_quiet.dart';

/// The jobs PAI is watching for you ("tell me when my training finishes"), with a **Show log** on each one that
/// looks at a log file: a live view while it runs, the end of the file once it is over. Start a watch by asking PAI.
class WatchesScreen extends StatefulWidget {
  const WatchesScreen({
    super.key,
    required this.api,
    required this.channels,
    required this.devices,
    this.connect = connectWebSocket,
    this.fallbackPoll = const Duration(seconds: 15),
  });
  final WatchApi api;
  final ChannelApi channels;
  final List<DeviceInfo> Function() devices;
  final ChannelSocketFactory connect;
  final Duration fallbackPoll;

  @override
  State<WatchesScreen> createState() => _WatchesScreenState();
}

class _WatchesScreenState extends State<WatchesScreen> {
  List<WatchView> _watches = const [];
  bool _loaded = false;
  String? _error;
  Timer? _timer;

  // Quiet look: the watch shown in the pane (desktop) or the large card (phone); null = the first running one.
  String? _quietSelectedId;

  void _set(VoidCallback change) => setState(change);

  @override
  void initState() {
    super.initState();
    unawaited(_load());
    _timer = Timer.periodic(widget.fallbackPoll, (_) {
      if (_watches.any((w) => w.isRunning)) unawaited(_load());
    });
  }

  @override
  void dispose() {
    _timer?.cancel();
    super.dispose();
  }

  Future<void> _load() async {
    try {
      final rows = await widget.api.list();
      if (!mounted) return;
      setState(() {
        _watches = rows;
        _loaded = true;
        _error = null;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _loaded = true;
        _error = "Couldn't load your watches. Check your connection and try again.";
      });
    }
  }

  String _deviceName(String id) {
    for (final d in widget.devices()) {
      if (d.id == id) return d.name;
    }
    return 'a device';
  }

  Future<void> _showLog(WatchView w) async {
    final req = logRequestFor(w);
    if (req == null) return;
    try {
      await openLogViewer(
        context,
        api: widget.channels,
        deviceId: w.deviceId,
        params: req.params,
        title: req.title,
        connect: widget.connect,
      );
    } catch (e) {
      if (!mounted) return;
      final r = refusalFrom(e);
      final offer = r.message.contains('log streaming is turned off');
      await showDialog<void>(
        context: context,
        builder: (c) => AlertDialog(
          title: const Text("Can't show this log"),
          content: Text(r.message, key: const Key('log-refusal')),
          actions: [
            if (offer)
              TextButton(
                key: const Key('turn-on-streaming'),
                onPressed: () async {
                  Navigator.pop(c);
                  try {
                    await widget.channels.setLogStreaming(w.deviceId, true);
                    if (mounted) await _showLog(w);
                  } catch (e2) {
                    if (mounted) {
                      ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(refusalFrom(e2).message)));
                    }
                  }
                },
                child: const Text('Turn on log streaming'),
              ),
            TextButton(onPressed: () => Navigator.pop(c), child: const Text('OK')),
          ],
        ),
      );
    }
  }

  Future<void> _toggleContext(WatchView w, bool on) => _act(
    () => widget.api.setFailureContext(w.id, on),
    "Couldn't change that setting. Check your connection and try again.",
  );

  Future<void> _showSaved(WatchView w) async {
    FailureContext ctx;
    try {
      ctx = await widget.api.failureContext(w.id);
    } catch (_) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text("Couldn't load the saved lines.")));
      }
      return;
    }
    if (!mounted) return;
    if (!context.design.brackets) {
      await showPaiDialog<void>(
        context,
        maxWidth: 560,
        phoneSheet: false,
        builder: (_) => QuietFailureLines(watch: w, deviceName: _deviceName(w.deviceId), saved: ctx),
      );
      return;
    }
    await showDialog<void>(
      context: context,
      builder: (c) => AlertDialog(
        title: const Text('Last lines before it failed'),
        content: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              if (ctx.lines.isEmpty && ctx.note == null)
                const Text(
                  'Nothing is saved any more. The server deletes these lines after a while.',
                  key: Key('saved-empty'),
                ),
              if (ctx.note != null) Text(ctx.note!, key: const Key('saved-note')),
              if (ctx.lines.isNotEmpty)
                SelectableText(
                  ctx.lines.join('\n'),
                  key: const Key('saved-lines'),
                  style: const TextStyle(fontFamily: 'monospace', fontSize: 12),
                ),
              if (ctx.expiresAt != null)
                Padding(
                  padding: const EdgeInsets.only(top: PaiSpacing.sm),
                  child: Text(
                    'Secrets are hidden on the device first. Kept on the server until ${_when(ctx.expiresAt!)}, then deleted.',
                    key: const Key('saved-expiry'),
                    style: TextStyle(fontSize: 12, color: context.pai.muted),
                  ),
                ),
            ],
          ),
        ),
        actions: [TextButton(onPressed: () => Navigator.pop(c), child: const Text('Close'))],
      ),
    );
  }

  String _when(DateTime t) {
    final l = t.toLocal();
    String two(int n) => n.toString().padLeft(2, '0');
    return '${l.year}-${two(l.month)}-${two(l.day)} ${two(l.hour)}:${two(l.minute)}';
  }

  Future<void> _act(Future<void> Function() call, String failure) async {
    try {
      await call();
    } catch (_) {
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(failure)));
    }
    await _load();
  }

  @override
  Widget build(BuildContext context) {
    if (!context.design.brackets) return _quietBuild(context);
    return HudScaffold(
      appBar: HudAppBar(
        title: 'Watches',
        actions: [HudIconButton(tooltip: 'Refresh', icon: Icons.refresh, onPressed: _load)],
      ),
      body: ListView(
        padding: const EdgeInsets.all(PaiSpacing.md),
        children: [
          if (_error != null)
            Padding(
              padding: const EdgeInsets.only(bottom: PaiSpacing.sm),
              child: Text(
                _error!,
                key: const Key('watches-error'),
                style: TextStyle(color: Theme.of(context).colorScheme.error),
              ),
            ),
          if (_loaded && _watches.isEmpty && _error == null)
            Padding(
              padding: const EdgeInsets.all(PaiSpacing.lg),
              child: Column(
                children: [
                  Icon(Icons.visibility_outlined, size: 48, color: context.pai.muted),
                  const SizedBox(height: PaiSpacing.md),
                  Text('Nothing is being watched', style: Theme.of(context).textTheme.titleMedium),
                  const SizedBox(height: PaiSpacing.xs),
                  Text(
                    'Ask PAI, e.g. “tell me when the training on my GPU server finishes or crashes”.',
                    textAlign: TextAlign.center,
                    style: TextStyle(color: context.pai.muted),
                  ),
                ],
              ),
            ),
          for (final w in _watches)
            WatchCard(
              watch: w,
              deviceName: _deviceName(w.deviceId),
              onShowLog: w.hasLog ? () => _showLog(w) : null,
              onStop: w.isRunning ? () => _act(() => widget.api.stop(w.id), 'Could not stop that watch.') : null,
              onRemove: w.isRunning
                  ? null
                  : () async {
                      if (!await confirmDestructive(
                        context,
                        title: 'Remove this watch?',
                        message: 'Its history and any saved log lines are deleted.',
                        confirmLabel: 'Remove',
                      )) {
                        return;
                      }
                      await _act(() => widget.api.remove(w.id), 'Could not remove that watch.');
                    },
              onToggleContext: w.isRunning && w.hasLog ? (on) => _toggleContext(w, on) : null,
              onShowSaved: !w.isRunning && w.hasSavedContext ? () => _showSaved(w) : null,
            ),
          if (_watches.any((w) => w.hasLog))
            Padding(
              padding: const EdgeInsets.all(PaiSpacing.md),
              child: Text(
                'Show log reads the log file on the device. It cannot show output that is only printed to a terminal, '
                'or lines from a log that was rotated away. A finished job shows the end of its file.',
                key: const Key('watches-not-covered'),
                style: TextStyle(fontSize: 12, color: context.pai.muted),
              ),
            ),
        ],
      ),
    );
  }
}

String watchStatusLabel(WatchView w) => switch (w.status) {
  'active' => w.condition == 'stalled' ? 'Stalled' : (w.condition == 'device_offline' ? 'Device offline' : 'Running'),
  'finished' => 'Finished',
  'error' => 'Failed',
  'stopped' => 'Stopped',
  'expired' => 'Expired',
  _ => w.status,
};

class WatchCard extends StatelessWidget {
  const WatchCard({
    super.key,
    required this.watch,
    required this.deviceName,
    this.onShowLog,
    this.onStop,
    this.onRemove,
    this.onToggleContext,
    this.onShowSaved,
  });
  final WatchView watch;
  final String deviceName;
  final VoidCallback? onShowLog;
  final VoidCallback? onStop;
  final VoidCallback? onRemove;
  final ValueChanged<bool>? onToggleContext; // running watch with a log: keep the last lines if it fails
  final VoidCallback? onShowSaved; // a failed watch whose last lines (or a reason) were saved

  @override
  Widget build(BuildContext context) {
    final failed = watch.status == 'error';
    final label = watchStatusLabel(watch);
    return Padding(
      padding: const EdgeInsets.only(bottom: PaiSpacing.sm),
      child: HudPanel(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Expanded(child: Text(watch.name, style: Theme.of(context).textTheme.titleSmall)),
                Text(
                  label,
                  key: Key('watch-status-${watch.id}'),
                  style: TextStyle(
                    fontWeight: FontWeight.w600,
                    color: failed
                        ? Theme.of(context).colorScheme.error
                        : (watch.isRunning ? Colors.green : context.pai.muted),
                  ),
                ),
              ],
            ),
            Text(deviceName, style: TextStyle(fontSize: 12, color: context.pai.muted)),
            if (watch.summary.isNotEmpty)
              Padding(
                padding: const EdgeInsets.only(top: PaiSpacing.xs),
                child: Text(watch.summary),
              ),
            if (onToggleContext != null)
              SwitchListTile(
                key: Key('context-switch-${watch.id}'),
                contentPadding: EdgeInsets.zero,
                dense: true,
                title: const Text('Keep the last lines if it fails'),
                subtitle: Text(
                  'If this job fails or exits, the last ${watch.contextLines} lines of its log are copied to the server '
                  '(secrets hidden first) and deleted after a while, so you can read them later. Off by default.',
                  key: Key('context-consent-${watch.id}'),
                  style: TextStyle(fontSize: 12, color: context.pai.muted),
                ),
                value: watch.contextEnabled,
                onChanged: onToggleContext,
              ),
            const SizedBox(height: PaiSpacing.xs),
            Wrap(
              spacing: PaiSpacing.xs,
              children: [
                if (onShowLog != null)
                  OutlinedButton.icon(
                    key: Key('show-log-${watch.id}'),
                    onPressed: onShowLog,
                    icon: Icon(watch.isRunning ? Icons.stream : Icons.history, size: 18),
                    label: Text(watch.isRunning ? 'Show log (live)' : 'Show log'),
                  ),
                if (onShowSaved != null)
                  OutlinedButton.icon(
                    key: Key('saved-lines-${watch.id}'),
                    onPressed: onShowSaved,
                    icon: const Icon(Icons.article_outlined, size: 18),
                    label: const Text('Saved lines'),
                  ),
                if (onStop != null)
                  TextButton(key: Key('stop-${watch.id}'), onPressed: onStop, child: const Text('Stop watching')),
                if (onRemove != null)
                  TextButton(key: Key('remove-${watch.id}'), onPressed: onRemove, child: const Text('Remove')),
              ],
            ),
          ],
        ),
      ),
    );
  }
}

/// Board WatchFailure / PhoneWatchFailure: the saved last lines of a failed job in a dark log box, with how long the
/// server keeps them, and Close (full width on a phone). A card on both sizes: it is read-only.
class QuietFailureLines extends StatelessWidget {
  const QuietFailureLines({super.key, required this.watch, required this.deviceName, required this.saved});
  final WatchView watch;
  final String deviceName;
  final FailureContext saved;

  static const _months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

  static String _two(int n) => n.toString().padLeft(2, '0');
  static String _time(DateTime t) => '${_two(t.toLocal().hour)}:${_two(t.toLocal().minute)}';
  static String _date(DateTime t) {
    final l = t.toLocal();
    return '${l.day} ${_months[l.month - 1]}, ${_time(l)}';
  }

  @override
  Widget build(BuildContext context) {
    final pai = context.pai;
    final phone = paiIsPhone(context);
    final sub = [
      watch.name,
      deviceName,
      if (saved.capturedAt != null) 'failed ${_time(saved.capturedAt!)}',
    ].join(' · ');
    return PaiDialogBody(
      sheetLayout: phone,
      secondary: PaiDialogAction('Close', () => Navigator.of(context).pop(), key: const Key('saved-close')),
      children: [
        Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const PaiTile(PaiGlyphs.sync, color: PaiTileColors.red, size: 32),
            const SizedBox(width: 10),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    'Last lines before it failed',
                    style: TextStyle(fontSize: 18, fontWeight: FontWeight.w700, color: pai.strong),
                  ),
                  Text(sub, style: TextStyle(fontSize: 13, color: pai.muted)),
                ],
              ),
            ),
          ],
        ),
        const SizedBox(height: 14),
        if (saved.lines.isEmpty && saved.note == null)
          Text(
            'Nothing is saved any more. The server deletes these lines after a while.',
            key: const Key('saved-empty'),
            style: TextStyle(fontSize: 14, color: pai.muted),
          ),
        if (saved.note != null)
          Text(
            saved.note!,
            key: const Key('saved-note'),
            style: TextStyle(fontSize: 14, color: pai.muted),
          ),
        if (saved.lines.isNotEmpty)
          Container(
            width: double.infinity,
            constraints: const BoxConstraints(maxHeight: 320),
            padding: const EdgeInsets.all(13),
            decoration: BoxDecoration(color: const Color(0xFF111113), borderRadius: BorderRadius.circular(10)),
            child: SingleChildScrollView(
              child: SelectableText(
                saved.lines.join('\n'),
                key: const Key('saved-lines'),
                style: pai.mono(size: phone ? 12 : 13).copyWith(color: const Color(0xFFF4F4F5), height: 1.5),
              ),
            ),
          ),
        if (saved.expiresAt != null) ...[
          const SizedBox(height: 12),
          Text(
            'Secrets are hidden on the device first. Kept on the server until ${_date(saved.expiresAt!)}, then '
            'deleted. Only you can read them.',
            key: const Key('saved-expiry'),
            style: TextStyle(fontSize: 13, height: 1.45, color: pai.muted),
          ),
        ],
      ],
    );
  }
}
