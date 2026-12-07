import 'dart:async';

import 'package:flutter/material.dart';

import '../../channels/channel_api.dart';
import '../../channels/channel_session.dart';
import '../../models/device.dart';
import '../../watch/watch_api.dart';
import '../channels/open_log.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';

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
      await openLogViewer(context, api: widget.channels, deviceId: w.deviceId, params: req.params, title: req.title, connect: widget.connect);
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
                    if (mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(refusalFrom(e2).message)));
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
    return HudScaffold(
      appBar: HudAppBar(title: 'Watches', actions: [HudIconButton(tooltip: 'Refresh', icon: Icons.refresh, onPressed: _load)]),
      body: ListView(
        padding: const EdgeInsets.all(PaiSpacing.md),
        children: [
          if (_error != null)
            Padding(
              padding: const EdgeInsets.only(bottom: PaiSpacing.sm),
              child: Text(_error!, key: const Key('watches-error'), style: TextStyle(color: Theme.of(context).colorScheme.error)),
            ),
          if (_loaded && _watches.isEmpty && _error == null)
            Padding(
              padding: const EdgeInsets.all(PaiSpacing.lg),
              child: Column(children: [
                Icon(Icons.visibility_outlined, size: 48, color: context.pai.muted),
                const SizedBox(height: PaiSpacing.md),
                Text('Nothing is being watched', style: Theme.of(context).textTheme.titleMedium),
                const SizedBox(height: PaiSpacing.xs),
                Text('Ask PAI, e.g. “tell me when the training on my GPU server finishes or crashes”.',
                    textAlign: TextAlign.center, style: TextStyle(color: context.pai.muted)),
              ]),
            ),
          for (final w in _watches)
            WatchCard(
              watch: w,
              deviceName: _deviceName(w.deviceId),
              onShowLog: w.hasLog ? () => _showLog(w) : null,
              onStop: w.isRunning ? () => _act(() => widget.api.stop(w.id), 'Could not stop that watch.') : null,
              onRemove: w.isRunning ? null : () => _act(() => widget.api.remove(w.id), 'Could not remove that watch.'),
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
      'active' => w.condition == 'stalled'
          ? 'Stalled'
          : (w.condition == 'device_offline' ? 'Device offline' : 'Running'),
      'finished' => 'Finished',
      'error' => 'Failed',
      'stopped' => 'Stopped',
      'expired' => 'Expired',
      _ => w.status,
    };

class WatchCard extends StatelessWidget {
  const WatchCard({super.key, required this.watch, required this.deviceName, this.onShowLog, this.onStop, this.onRemove});
  final WatchView watch;
  final String deviceName;
  final VoidCallback? onShowLog;
  final VoidCallback? onStop;
  final VoidCallback? onRemove;

  @override
  Widget build(BuildContext context) {
    final failed = watch.status == 'error';
    final label = watchStatusLabel(watch);
    return Padding(
      padding: const EdgeInsets.only(bottom: PaiSpacing.sm),
      child: HudPanel(
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [
            Expanded(child: Text(watch.name, style: Theme.of(context).textTheme.titleSmall)),
            Text(label,
                key: Key('watch-status-${watch.id}'),
                style: TextStyle(
                    fontWeight: FontWeight.w600,
                    color: failed ? Theme.of(context).colorScheme.error : (watch.isRunning ? Colors.green : context.pai.muted))),
          ]),
          Text(deviceName, style: TextStyle(fontSize: 12, color: context.pai.muted)),
          if (watch.summary.isNotEmpty) Padding(padding: const EdgeInsets.only(top: PaiSpacing.xs), child: Text(watch.summary)),
          const SizedBox(height: PaiSpacing.xs),
          Wrap(spacing: PaiSpacing.xs, children: [
            if (onShowLog != null)
              OutlinedButton.icon(
                key: Key('show-log-${watch.id}'),
                onPressed: onShowLog,
                icon: Icon(watch.isRunning ? Icons.stream : Icons.history, size: 18),
                label: Text(watch.isRunning ? 'Show log (live)' : 'Show log'),
              ),
            if (onStop != null) TextButton(key: Key('stop-${watch.id}'), onPressed: onStop, child: const Text('Stop watching')),
            if (onRemove != null) TextButton(key: Key('remove-${watch.id}'), onPressed: onRemove, child: const Text('Remove')),
          ]),
        ]),
      ),
    );
  }
}
