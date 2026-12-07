import 'dart:async';
import 'dart:io';

import 'package:file_picker/file_picker.dart';
import 'package:flutter/material.dart';

import '../../core/api/api_client.dart';
import '../../models/device.dart';
import '../../transfer/transfer_tracker.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';

/// Files moving between the user's devices: live progress, speed, time left, and a Cancel for the running ones.
/// Start one here (browse for a file, pick a device, Send) or by asking PAI ("send model.bin from my server to my phone").
class TransfersScreen extends StatefulWidget {
  const TransfersScreen({
    super.key,
    required this.tracker,
    this.fallbackPoll = const Duration(seconds: 6),
    this.devices,
    this.thisDeviceId,
    this.pickFile = browseForFile,
  });
  final TransferTracker tracker;

  /// The user's devices (null hides the "Send a file" section).
  final List<DeviceInfo> Function()? devices;
  final String? thisDeviceId;

  /// Opens the system file browser (a fake in tests).
  final Future<PickedFile?> Function() pickFile;

  /// Progress arrives by push; this only re-reads the list now and then in case a frame was missed.
  final Duration fallbackPoll;

  @override
  State<TransfersScreen> createState() => _TransfersScreenState();
}

class _TransfersScreenState extends State<TransfersScreen> {
  Timer? _timer;

  @override
  void initState() {
    super.initState();
    widget.tracker.addListener(_changed);
    unawaited(widget.tracker.refresh());
    _timer = Timer.periodic(widget.fallbackPoll, (_) {
      if (widget.tracker.anyActive) widget.tracker.refresh();
    });
  }

  @override
  void dispose() {
    _timer?.cancel();
    widget.tracker.removeListener(_changed);
    super.dispose();
  }

  void _changed() {
    if (mounted) setState(() {});
  }

  Future<void> _cancel(String id) async {
    try {
      await widget.tracker.cancel(id);
    } catch (_) {
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text('Could not cancel that.')));
    }
  }

  @override
  Widget build(BuildContext context) {
    final items = widget.tracker.transfers;
    return HudScaffold(
      appBar: HudAppBar(title: 'Transfers', actions: [
        HudIconButton(tooltip: 'Refresh', icon: Icons.refresh, onPressed: widget.tracker.refresh),
      ]),
      body: ListView(
        padding: const EdgeInsets.all(PaiSpacing.md),
        children: [
          if (widget.devices != null)
            SendFileCard(
              api: widget.tracker.api,
              devices: widget.devices!,
              thisDeviceId: widget.thisDeviceId,
              pickFile: widget.pickFile,
              onStarted: widget.tracker.refresh,
            ),
          if (items.isEmpty)
            Padding(
              padding: const EdgeInsets.all(PaiSpacing.lg),
              child: Column(mainAxisSize: MainAxisSize.min, children: [
                Icon(Icons.swap_horiz, size: 48, color: context.pai.muted),
                const SizedBox(height: PaiSpacing.md),
                Text('No transfers yet', style: Theme.of(context).textTheme.titleMedium),
                const SizedBox(height: PaiSpacing.xs),
                Text('Send a file above, or ask PAI, e.g. “send model.bin from my server to my phone”.',
                    textAlign: TextAlign.center, style: TextStyle(color: context.pai.muted)),
              ]),
            ),
          for (final t in items) TransferCard(transfer: t, onCancel: () => _cancel(t['id'].toString())),
        ],
      ),
    );
  }
}

/// A file the user picked on this device.
class PickedFile {
  const PickedFile(this.path, this.name, this.size);
  final String path;
  final String name;
  final int size;
}

/// Opens the system file browser. Returns null when the user cancels.
Future<PickedFile?> browseForFile() async {
  final r = await FilePicker.pickFiles();
  final f = r.isEmpty ? null : r.first;
  final path = f?.path;
  if (f == null || path == null) return null;
  return PickedFile(path, f.name, await File(path).length());
}

/// "Send a file": browse for a file on THIS device, choose which other device gets it, Send. The user's own
/// choices are the approval; the backend and both devices still apply their own rules (and say why in plain words).
class SendFileCard extends StatefulWidget {
  const SendFileCard({
    super.key,
    required this.api,
    required this.devices,
    required this.thisDeviceId,
    required this.pickFile,
    this.onStarted,
    this.loadFolders,
  });
  final ApiClient api;
  final List<DeviceInfo> Function() devices;
  final String? thisDeviceId;
  final Future<PickedFile?> Function() pickFile;
  final Future<void> Function()? onStarted;

  /// The folders the destination device allows (its Files plugin settings). Defaults to asking the backend.
  final Future<List<String>> Function(DeviceInfo device)? loadFolders;

  @override
  State<SendFileCard> createState() => _SendFileCardState();
}

/// What the user chose for "Save in" on the destination.
const String _kDefaultFolder = '';
const String _kOtherFolder = '\u0000other';

/// null when [path] is a usable destination (an absolute folder or file path, or `~/...`), else why not.
/// The destination device still applies its own folder rules and refuses what it may not use.
String? destinationProblem(String path) {
  final p = path.trim();
  if (p.isEmpty) return 'Type a folder on the other device.';
  if (!p.startsWith('/') && p != '~' && !p.startsWith('~/')) return 'Use a full path, like /home/me/Documents or ~/Documents.';
  if (p.split('/').contains('..')) return "The path must not contain '..'.";
  return null;
}

/// The id of the Files plugin that [device] would have: `files_android` on a phone, `files_server` on a server,
/// `files` on a desktop.
String filesPluginIdFor(DeviceInfo device) {
  if (device.platform == 'android') return 'files_android';
  if (device.deviceType == 'server') return 'files_server';
  return 'files';
}

/// The folders [device] allows, from its Files plugin. Empty when unknown.
Future<List<String>> fetchAllowedFolders(ApiClient api, DeviceInfo device) async {
  final id = filesPluginIdFor(device);
  try {
    final r = await api.get('/plugins/device/${device.id}/$id/config');
    final eff = r is Map ? r['effective'] : null;
    final allowed = eff is Map ? eff['allowedPaths'] : null;
    if (eff is Map && eff['readOnly'] == true) return const [];
    return allowed is List ? [for (final e in allowed) e.toString()] : const [];
  } catch (_) {
    return const [];
  }
}

class _SendFileCardState extends State<SendFileCard> {
  PickedFile? _file;
  String? _target;
  bool _sending = false;
  String? _error;
  String _folder = _kDefaultFolder;
  List<String> _folders = const [];
  final _otherCtl = TextEditingController();

  @override
  void dispose() {
    _otherCtl.dispose();
    super.dispose();
  }

  /// Picks the destination device and loads the folders it allows (the "Save in" choices).
  Future<void> _chooseTarget(String id) async {
    final device = [for (final d in widget.devices()) if (d.id == id) d].firstOrNull;
    setState(() {
      _target = id;
      _folder = _kDefaultFolder;
      _folders = const [];
      _otherCtl.clear();
    });
    if (device == null) return;
    final folders = await (widget.loadFolders ?? (d) => fetchAllowedFolders(widget.api, d))(device);
    if (mounted && _target == id) setState(() => _folders = folders);
  }

  /// The `dest_path` to send, or null for the destination's default folder.
  String? get _destPath => switch (_folder) {
        _kDefaultFolder => null,
        _kOtherFolder => _otherCtl.text.trim(),
        final f => f,
      };

  String? get _destProblem => _folder == _kOtherFolder ? destinationProblem(_otherCtl.text) : null;

  Future<void> _browse() async {
    try {
      final f = await widget.pickFile();
      if (f != null && mounted) {
        setState(() {
          _file = f;
          _error = null;
        });
      }
    } catch (e) {
      if (mounted) setState(() => _error = 'Could not open the file browser: $e');
    }
  }

  Future<void> _send() async {
    final file = _file, target = _target;
    if (file == null || target == null || _sending || _destProblem != null) return;
    setState(() {
      _sending = true;
      _error = null;
    });
    try {
      final dest = _destPath;
      await widget.api.post('/transfers', {'to_device': target, 'path': file.path, 'dest_path': ?dest});
      if (!mounted) return;
      setState(() {
        _file = null;
        _target = null;
        _folder = _kDefaultFolder;
        _folders = const [];
        _otherCtl.clear();
      });
      await widget.onStarted?.call();
    } on ApiException catch (e) {
      final b = e.body;
      final detail = b is Map ? b['detail'] : null;
      if (mounted) setState(() => _error = detail?.toString() ?? 'Could not start the transfer (${e.statusCode}).');
    } catch (e) {
      if (mounted) setState(() => _error = 'Could not start the transfer: $e');
    } finally {
      if (mounted) setState(() => _sending = false);
    }
  }

  IconData _icon(DeviceInfo d) => switch (d.platform) {
        'android' || 'ios' => Icons.smartphone,
        'linux' || 'windows' || 'macos' => Icons.computer,
        _ => Icons.devices_other,
      };

  @override
  Widget build(BuildContext context) {
    final text = Theme.of(context).textTheme;
    final muted = TextStyle(color: context.pai.muted);
    final others = [for (final d in widget.devices()) if (d.id != widget.thisDeviceId) d];
    final ready = _file != null && _target != null && !_sending && _destProblem == null;
    return Card(
      margin: const EdgeInsets.only(bottom: PaiSpacing.md),
      child: Padding(
        padding: const EdgeInsets.all(PaiSpacing.md),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text('Send a file', style: text.titleSmall),
          const SizedBox(height: PaiSpacing.xs),
          ListTile(
            key: const Key('send-browse'),
            contentPadding: EdgeInsets.zero,
            leading: const Icon(Icons.folder_open),
            title: Text(_file?.name ?? 'Browse for a file'),
            subtitle: Text(_file == null ? 'From this device' : formatBytes(_file!.size), style: muted),
            onTap: _sending ? null : _browse,
          ),
          const Divider(height: 1),
          const SizedBox(height: PaiSpacing.xs),
          Text('Send to', style: text.bodySmall?.copyWith(color: context.pai.muted)),
          if (others.isEmpty)
            Padding(
              padding: const EdgeInsets.symmetric(vertical: PaiSpacing.sm),
              child: Text('No other devices yet. Sign in to PAI on another device first.', style: muted),
            )
          else
            RadioGroup<String>(
              groupValue: _target,
              onChanged: (v) {
                if (v != null) _chooseTarget(v);
              },
              child: Column(children: [
                for (final d in others)
                  RadioListTile<String>(
                    key: Key('send-to-${d.id}'),
                    contentPadding: EdgeInsets.zero,
                    value: d.id,
                    enabled: d.connected && !_sending,
                    title: Text(d.name),
                    subtitle: Text(d.connected ? 'Online' : 'Offline: both devices must be online', style: muted),
                    secondary: Icon(_icon(d)),
                  ),
              ]),
            ),
          if (_target != null) ...[
            const Divider(height: 1),
            const SizedBox(height: PaiSpacing.xs),
            Text('Save in', style: text.bodySmall?.copyWith(color: context.pai.muted)),
            DropdownButton<String>(
              key: const Key('send-folder'),
              isExpanded: true,
              value: _folder,
              onChanged: _sending ? null : (v) => setState(() => _folder = v ?? _kDefaultFolder),
              items: [
                const DropdownMenuItem(value: _kDefaultFolder, child: Text('Default folder (PAI Transfers)')),
                for (final f in _folders) DropdownMenuItem(value: f, child: Text(f)),
                const DropdownMenuItem(value: _kOtherFolder, child: Text('Another location...')),
              ],
            ),
            if (_folder == _kOtherFolder)
              TextField(
                key: const Key('send-folder-other'),
                controller: _otherCtl,
                enabled: !_sending,
                onChanged: (_) => setState(() {}),
                decoration: InputDecoration(
                  hintText: '/home/me/Documents or ~/Documents',
                  helperText: 'A folder, or a full file path, on the other device. It refuses places it may not use.',
                  helperMaxLines: 2,
                  errorText: _otherCtl.text.isEmpty ? null : _destProblem,
                ),
              ),
          ],
          if (_error != null)
            Padding(
              padding: const EdgeInsets.only(top: PaiSpacing.xs),
              child: Text(_error!, key: const Key('send-error'), style: TextStyle(color: Theme.of(context).colorScheme.error)),
            ),
          const SizedBox(height: PaiSpacing.sm),
          Align(
            alignment: Alignment.centerRight,
            child: FilledButton.icon(
              key: const Key('send-go'),
              onPressed: ready ? _send : null,
              icon: _sending
                  ? const SizedBox(width: 16, height: 16, child: CircularProgressIndicator(strokeWidth: 2))
                  : const Icon(Icons.send),
              label: Text(_sending ? 'Starting...' : 'Send'),
            ),
          ),
        ]),
      ),
    );
  }
}

class TransferCard extends StatelessWidget {
  const TransferCard({super.key, required this.transfer, required this.onCancel});
  final Map<String, dynamic> transfer;
  final VoidCallback onCancel;

  @override
  Widget build(BuildContext context) {
    final t = transfer;
    final status = t['status']?.toString() ?? '';
    final active = kActiveTransferStatuses.contains(status);
    final text = Theme.of(context).textTheme;
    final scheme = Theme.of(context).colorScheme;
    final percent = (t['percent'] as num?)?.toDouble();
    final speed = t['speed_bps'] as num?;
    final eta = t['eta_seconds'] as num?;
    final elapsed = t['elapsed_seconds'] as num?;
    final size = t['size'] as num?;
    final color = switch (status) {
      'done' => Colors.green,
      'failed' => scheme.error,
      'cancelled' || 'expired' => scheme.outline,
      _ => scheme.primary,
    };
    final label = switch (status) {
      'requested' => 'Starting',
      'uploading' => 'Sending',
      'ready' => 'Waiting for ${t['to_name']}',
      'downloading' => 'Receiving',
      'done' => 'Arrived',
      'failed' => 'Failed',
      'cancelled' => 'Cancelled',
      'expired' => 'Expired',
      _ => status,
    };
    final details = <String>[
      if (percent != null && active) '${percent.toStringAsFixed(0)}%',
      if (speed != null) '${formatBytes(speed)}/s',
      if (eta != null) 'about ${formatDuration(eta)} left',
      if (elapsed != null) active ? '${formatDuration(elapsed)} so far' : 'took ${formatDuration(elapsed)}',
    ];
    return Card(
      margin: const EdgeInsets.only(bottom: PaiSpacing.sm),
      child: Padding(
        padding: const EdgeInsets.all(PaiSpacing.md),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [
            Expanded(
              child: Text(t['filename']?.toString() ?? 'file',
                  maxLines: 1, overflow: TextOverflow.ellipsis, style: text.titleSmall),
            ),
            if (size != null) Text(formatBytes(size), style: text.bodySmall?.copyWith(color: context.pai.muted)),
          ]),
          const SizedBox(height: 2),
          Text('${t['from_name']} → ${t['to_name']}', style: text.bodySmall?.copyWith(color: context.pai.muted)),
          const SizedBox(height: PaiSpacing.sm),
          if (active)
            LinearProgressIndicator(
              key: const Key('transfer-progress'),
              value: percent == null ? null : percent / 100,
              minHeight: 6,
            ),
          const SizedBox(height: PaiSpacing.xs),
          Row(children: [
            Icon(Icons.circle, size: 10, color: color),
            const SizedBox(width: 6),
            Text(label, style: text.bodySmall?.copyWith(color: color)),
            const Spacer(),
            if (active) TextButton(onPressed: onCancel, child: const Text('Cancel')),
          ]),
          if (details.isNotEmpty) Text(details.join(' · '), key: const Key('transfer-details'), style: text.bodySmall),
          if (status == 'done' && t['saved_as'] != null)
            Text('Saved as ${t['saved_as']}', style: text.bodySmall?.copyWith(color: context.pai.muted)),
          if (status == 'failed' && t['error'] != null)
            Text(t['error'].toString(), style: text.bodySmall?.copyWith(color: scheme.error)),
        ]),
      ),
    );
  }
}
