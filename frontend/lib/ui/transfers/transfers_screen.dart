import 'dart:async';
import 'dart:io';

import 'package:file_picker/file_picker.dart';
import 'package:flutter/material.dart';

import '../../core/api/api_client.dart';
import '../../models/device.dart';
import '../../transfer/transfer_policy.dart';
import '../../transfer/transfer_tracker.dart';
import 'accessible_file_picker.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';
import '../widgets/pai/pai.dart';

part 'transfers_quiet.dart';

/// Files moving between the user's devices: live progress, speed, time left, and a Cancel for the running ones.
/// Start one here (browse for a file, pick a device, Send) or by asking PAI ("send model.bin from my server to my phone").
class TransfersScreen extends StatefulWidget {
  const TransfersScreen({
    super.key,
    required this.tracker,
    this.fallbackPoll = const Duration(seconds: 6),
    this.devices,
    this.thisDeviceId,
    this.pickFile,
    this.policy,
    this.lister = listDirectory,
  });
  final TransferTracker tracker;

  /// The user's devices (null hides the "Send a file" section).
  final List<DeviceInfo> Function()? devices;
  final String? thisDeviceId;

  /// Opens a file browser (a fake in tests). Null: the in-app browser limited to what [policy] allows, or the
  /// system file browser when there is no policy.
  final Future<PickedFile?> Function()? pickFile;

  /// This device's folder rules (Files plugin). Drives the file browser and the "Save in" choices on this device.
  final TransferPolicy? policy;

  /// Lists a folder for the quiet "Send a file" dialog (a fake in tests).
  final DirLister lister;

  /// Progress arrives by push; this only re-reads the list now and then in case a frame was missed.
  final Duration fallbackPoll;

  @override
  State<TransfersScreen> createState() => _TransfersScreenState();
}

/// Which finished transfers the History section lists.
enum HistoryFilter { all, sent, received, failed }

/// "Sent" / "Received" from the point of view of [thisDeviceId]; null when this device was neither end
/// (a transfer between two of the user's other devices).
String? transferDirection(Map<String, dynamic> t, String? thisDeviceId) {
  if (thisDeviceId == null) return null;
  if (t['from_device']?.toString() == thisDeviceId) return 'Sent';
  if (t['to_device']?.toString() == thisDeviceId) return 'Received';
  return null;
}

bool _failedLike(String status) => status == 'failed' || status == 'cancelled' || status == 'expired';

class _TransfersScreenState extends State<TransfersScreen> {
  Timer? _timer;
  HistoryFilter _filter = HistoryFilter.all;

  // Quiet look: whether the "Send a file" pane is open beside the list (desktop).
  bool _quietSendOpen = true;

  void _set(VoidCallback change) => setState(change);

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

  /// Pause or resume one transfer (quiet look). What arrived is kept; Resume continues from there.
  Future<void> _pauseOrResume(String id, {required bool resume}) async {
    try {
      await (resume ? widget.tracker.resume(id) : widget.tracker.pause(id));
    } on ApiException catch (e) {
      final detail = e.body is Map ? (e.body as Map)['detail'] : null;
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(content: Text(detail?.toString() ?? (resume ? 'Could not resume that.' : 'Could not pause that.'))),
        );
      }
    } catch (_) {
      if (mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(SnackBar(content: Text(resume ? 'Could not resume that.' : 'Could not pause that.')));
      }
    }
  }

  Widget _heading(BuildContext context, String title) => Padding(
    padding: const EdgeInsets.fromLTRB(0, PaiSpacing.sm, 0, PaiSpacing.xs),
    child: Text(title, style: Theme.of(context).textTheme.titleSmall),
  );

  @override
  Widget build(BuildContext context) {
    if (!context.design.brackets) return _quietBuild(context);
    final all = widget.tracker.transfers;
    final active = [
      for (final t in all)
        if (kActiveTransferStatuses.contains(t['status'])) t,
    ];
    final past = [
      for (final t in all)
        if (!kActiveTransferStatuses.contains(t['status'])) t,
    ];
    final shown = [
      for (final t in past)
        if (switch (_filter) {
          HistoryFilter.all => true,
          HistoryFilter.sent => transferDirection(t, widget.thisDeviceId) == 'Sent',
          HistoryFilter.received => transferDirection(t, widget.thisDeviceId) == 'Received',
          HistoryFilter.failed => _failedLike(t['status']?.toString() ?? ''),
        })
          t,
    ];
    return HudScaffold(
      appBar: HudAppBar(
        title: 'Transfers',
        actions: [HudIconButton(tooltip: 'Refresh', icon: Icons.refresh, onPressed: widget.tracker.refresh)],
      ),
      // Lazy: the history can be long, so its cards are built only as they scroll into view.
      body: CustomScrollView(
        slivers: [
          SliverPadding(
            padding: const EdgeInsets.fromLTRB(PaiSpacing.md, PaiSpacing.md, PaiSpacing.md, 0),
            sliver: SliverList(
              delegate: SliverChildListDelegate([
                if (widget.devices != null)
                  SendFileCard(
                    api: widget.tracker.api,
                    devices: widget.devices!,
                    thisDeviceId: widget.thisDeviceId,
                    pickFile:
                        widget.pickFile ??
                        (widget.policy != null
                            ? () => showAccessibleFilePicker(context, policy: widget.policy!)
                            : browseForFile),
                    policy: widget.policy,
                    onStarted: widget.tracker.refresh,
                  ),
                if (all.isEmpty)
                  Padding(
                    padding: const EdgeInsets.all(PaiSpacing.lg),
                    child: Column(
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        Icon(Icons.swap_horiz, size: 48, color: context.pai.muted),
                        const SizedBox(height: PaiSpacing.md),
                        Text('No transfers yet', style: Theme.of(context).textTheme.titleMedium),
                        const SizedBox(height: PaiSpacing.xs),
                        Text(
                          'Send a file above, or ask PAI, e.g. “send model.bin from my server to my phone”.',
                          textAlign: TextAlign.center,
                          style: TextStyle(color: context.pai.muted),
                        ),
                      ],
                    ),
                  ),
                if (active.isNotEmpty) ...[
                  _heading(context, 'In progress (${active.length})'),
                  for (final t in active)
                    TransferCard(
                      transfer: t,
                      direction: transferDirection(t, widget.thisDeviceId),
                      onCancel: () => _cancel(t['id'].toString()),
                    ),
                ],
                if (past.isNotEmpty) ...[
                  _heading(context, 'History (${past.length})'),
                  Wrap(
                    spacing: PaiSpacing.xs,
                    children: [
                      for (final f in HistoryFilter.values)
                        ChoiceChip(
                          key: Key('history-filter-${f.name}'),
                          label: Text(switch (f) {
                            HistoryFilter.all => 'All',
                            HistoryFilter.sent => 'Sent',
                            HistoryFilter.received => 'Received',
                            HistoryFilter.failed => 'Failed',
                          }),
                          selected: _filter == f,
                          onSelected: (_) => setState(() => _filter = f),
                        ),
                    ],
                  ),
                  const SizedBox(height: PaiSpacing.sm),
                  if (shown.isEmpty)
                    Padding(
                      padding: const EdgeInsets.all(PaiSpacing.md),
                      child: Text(
                        'Nothing matches this filter.',
                        key: const Key('history-empty'),
                        style: TextStyle(color: context.pai.muted),
                      ),
                    ),
                ],
              ]),
            ),
          ),
          SliverPadding(
            padding: const EdgeInsets.fromLTRB(PaiSpacing.md, 0, PaiSpacing.md, PaiSpacing.md),
            sliver: SliverList.builder(
              itemCount: shown.length,
              itemBuilder: (_, i) => TransferCard(
                transfer: shown[i],
                direction: transferDirection(shown[i], widget.thisDeviceId),
                onCancel: () {},
              ),
            ),
          ),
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
    this.loadAccess,
    this.policy,
  });
  final ApiClient api;
  final List<DeviceInfo> Function() devices;
  final String? thisDeviceId;
  final Future<PickedFile?> Function() pickFile;
  final Future<void> Function()? onStarted;

  /// The folders the destination device allows (its Files plugin settings). Defaults to asking the backend.
  final Future<List<String>> Function(DeviceInfo device)? loadFolders;

  /// Like [loadFolders] but with the denied folders and read-only flag too, so the locked ones can be shown.
  final Future<FolderAccess> Function(DeviceInfo device)? loadAccess;

  /// This device's own rules: used for "Save in" when GETTING a file, and to refuse a typed path early.
  final TransferPolicy? policy;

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
  if (!p.startsWith('/') && p != '~' && !p.startsWith('~/')) {
    return 'Use a full path, like /home/me/Documents or ~/Documents.';
  }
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

/// The folders [device] allows and denies, from its Files plugin (unknown = nothing allowed).
Future<FolderAccess> fetchFolderAccess(ApiClient api, DeviceInfo device) async {
  final id = filesPluginIdFor(device);
  try {
    final r = await api.get('/plugins/device/${device.id}/$id/config');
    final eff = r is Map ? r['effective'] : null;
    if (eff is! Map) return FolderAccess.unknown;
    List<String> list(Object? v) => v is List ? [for (final e in v) e.toString()] : const [];
    return FolderAccess(
      allowed: list(eff['allowedPaths']),
      denied: list(eff['deniedPaths']),
      readOnly: eff['readOnly'] == true,
    );
  } catch (_) {
    return FolderAccess.unknown;
  }
}

class _SendFileCardState extends State<SendFileCard> {
  PickedFile? _file;
  String? _target;
  bool _sending = false;
  String? _error;
  String _folder = _kDefaultFolder;
  FolderAccess _access = FolderAccess.unknown;
  final _otherCtl = TextEditingController();

  /// false: send a file from this device. true: get a file from another device onto this one.
  bool _pull = false;
  final _remoteCtl = TextEditingController();

  void _set(VoidCallback change) => setState(change);

  DeviceInfo? get _thisDevice => [
    for (final d in widget.devices())
      if (d.id == widget.thisDeviceId) d,
  ].firstOrNull;

  Future<void> _setPull(bool pull) async {
    setState(() {
      _pull = pull;
      _target = null;
      _folder = _kDefaultFolder;
      _access = FolderAccess.unknown;
      _otherCtl.clear();
      _error = null;
    });
    // Getting a file: "Save in" is a folder on THIS device.
    final me = _thisDevice;
    if (pull && me != null) {
      final access = widget.policy != null ? await widget.policy!.access() : await _loadAccess(me);
      if (mounted && _pull) setState(() => _access = access);
    }
  }

  String? get _remoteProblem {
    final p = destinationProblem(_remoteCtl.text);
    return p == 'Type a folder on the other device.' ? 'Type the path of the file on the other device.' : p;
  }

  @override
  void dispose() {
    _remoteCtl.dispose();
    _otherCtl.dispose();
    super.dispose();
  }

  Future<FolderAccess> _loadAccess(DeviceInfo d) async {
    if (widget.loadAccess != null) return widget.loadAccess!(d);
    if (widget.loadFolders != null) return FolderAccess(allowed: await widget.loadFolders!(d));
    return fetchFolderAccess(widget.api, d);
  }

  /// Picks the destination device and loads the folders it allows (the "Save in" choices).
  Future<void> _chooseTarget(String id) async {
    if (_pull) {
      setState(() => _target = id);
      return;
    }
    final device = [
      for (final d in widget.devices())
        if (d.id == id) d,
    ].firstOrNull;
    setState(() {
      _target = id;
      _folder = _kDefaultFolder;
      _access = FolderAccess.unknown;
      _otherCtl.clear();
    });
    if (device == null) return;
    final access = await _loadAccess(device);
    if (mounted && _target == id) setState(() => _access = access);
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
    if (_pull) return _get();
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
        _access = FolderAccess.unknown;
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

  /// Ask `target` to send the file at the typed path to THIS device.
  Future<void> _get() async {
    final source = _target, me = widget.thisDeviceId;
    if (source == null || me == null || _sending || _remoteProblem != null || _destProblem != null) return;
    setState(() {
      _sending = true;
      _error = null;
    });
    try {
      final dest = _destPath;
      final policy = widget.policy;
      if (dest != null && policy != null) {
        final why = await policy.refusal(
          dest.startsWith('~') ? '${policy.home}${dest.substring(1)}' : dest,
          write: true,
        );
        if (why != null) {
          if (mounted) setState(() => _error = 'This device cannot save there: $why.');
          return;
        }
      }
      await widget.api.post('/transfers', {
        'from_device': source,
        'to_device': me,
        'path': _remoteCtl.text.trim(),
        'dest_path': ?dest,
      });
      if (!mounted) return;
      setState(() {
        _remoteCtl.clear();
        _target = null;
        _folder = _kDefaultFolder;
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

  /// "Save in" choices: the folders the device allows are selectable; denied ones (and everything, when the Files
  /// plugin there is read-only) are listed locked, with the reason, so it is clear why they cannot be chosen.
  List<DropdownMenuItem<String>> _folderItems() {
    Widget locked(String text, String why) => Row(
      children: [
        Icon(Icons.lock_outline, size: 16, color: context.pai.muted),
        const SizedBox(width: 8),
        Expanded(
          child: Text(
            '$text ($why)',
            overflow: TextOverflow.ellipsis,
            style: TextStyle(color: context.pai.muted),
          ),
        ),
      ],
    );
    final a = _access;
    return [
      const DropdownMenuItem(value: _kDefaultFolder, child: Text('Default folder (PAI Transfers)')),
      for (final f in a.allowed)
        a.readOnly
            ? DropdownMenuItem(value: '\u0000ro:$f', enabled: false, child: locked(f, 'read-only'))
            : DropdownMenuItem(value: f, child: Text(f)),
      for (final f in a.denied) DropdownMenuItem(value: '\u0000denied:$f', enabled: false, child: locked(f, 'denied')),
      if (a.allowed.isEmpty && !a.readOnly)
        DropdownMenuItem(
          value: '\u0000none',
          enabled: false,
          child: locked('No folder allowed yet', 'Files plugin settings'),
        ),
      if (!a.readOnly) const DropdownMenuItem(value: _kOtherFolder, child: Text('Another location...')),
    ];
  }

  IconData _icon(DeviceInfo d) => switch (d.platform) {
    'android' || 'ios' => Icons.smartphone,
    'linux' || 'windows' || 'macos' => Icons.computer,
    _ => Icons.devices_other,
  };

  @override
  Widget build(BuildContext context) {
    if (!context.design.brackets) return _quietForm(context);
    final text = Theme.of(context).textTheme;
    final muted = TextStyle(color: context.pai.muted);
    final others = [
      for (final d in widget.devices())
        if (d.id != widget.thisDeviceId) d,
    ];
    final ready = _pull
        ? _target != null &&
              _remoteCtl.text.trim().isNotEmpty &&
              _remoteProblem == null &&
              !_sending &&
              _destProblem == null
        : _file != null && _target != null && !_sending && _destProblem == null;
    return Card(
      margin: const EdgeInsets.only(bottom: PaiSpacing.md),
      child: Padding(
        padding: const EdgeInsets.all(PaiSpacing.md),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(_pull ? 'Get a file' : 'Send a file', style: text.titleSmall),
            const SizedBox(height: PaiSpacing.xs),
            SegmentedButton<bool>(
              key: const Key('transfer-direction'),
              segments: const [
                ButtonSegment(value: false, label: Text('Send'), icon: Icon(Icons.upload_file)),
                ButtonSegment(value: true, label: Text('Get'), icon: Icon(Icons.download)),
              ],
              selected: {_pull},
              onSelectionChanged: _sending ? null : (v) => _setPull(v.first),
            ),
            const SizedBox(height: PaiSpacing.xs),
            if (_pull)
              TextField(
                key: const Key('get-remote-path'),
                controller: _remoteCtl,
                enabled: !_sending,
                onChanged: (_) => setState(() {}),
                decoration: InputDecoration(
                  labelText: 'File on the other device',
                  hintText: '/home/me/model.bin or ~/model.bin',
                  helperText: 'The full path of one file. That device refuses places it may not read.',
                  helperMaxLines: 2,
                  errorText: _remoteCtl.text.isEmpty ? null : _remoteProblem,
                ),
              )
            else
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
            Text(_pull ? 'Get it from' : 'Send to', style: text.bodySmall?.copyWith(color: context.pai.muted)),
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
                child: Column(
                  children: [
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
                  ],
                ),
              ),
            if (_target != null) ...[
              const Divider(height: 1),
              const SizedBox(height: PaiSpacing.xs),
              Text(
                _pull ? 'Save in (on this device)' : 'Save in',
                style: text.bodySmall?.copyWith(color: context.pai.muted),
              ),
              DropdownButton<String>(
                key: const Key('send-folder'),
                isExpanded: true,
                value: _folder,
                onChanged: _sending ? null : (v) => setState(() => _folder = v ?? _kDefaultFolder),
                items: _folderItems(),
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
                child: Text(
                  _error!,
                  key: const Key('send-error'),
                  style: TextStyle(color: Theme.of(context).colorScheme.error),
                ),
              ),
            const SizedBox(height: PaiSpacing.sm),
            Align(
              alignment: Alignment.centerRight,
              child: FilledButton.icon(
                key: const Key('send-go'),
                onPressed: ready ? _send : null,
                icon: _sending
                    ? const SizedBox(width: 16, height: 16, child: CircularProgressIndicator(strokeWidth: 2))
                    : Icon(_pull ? Icons.download : Icons.send),
                label: Text(_sending ? 'Starting...' : (_pull ? 'Get' : 'Send')),
              ),
            ),
          ],
        ),
      ),
    );
  }
}

class TransferCard extends StatelessWidget {
  const TransferCard({super.key, required this.transfer, required this.onCancel, this.direction});
  final Map<String, dynamic> transfer;

  /// 'Sent' / 'Received' from this device's side, or null.
  final String? direction;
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
      'paused' => 'Paused',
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
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Expanded(
                  child: Text(
                    t['filename']?.toString() ?? 'file',
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: text.titleSmall,
                  ),
                ),
                if (size != null) Text(formatBytes(size), style: text.bodySmall?.copyWith(color: context.pai.muted)),
              ],
            ),
            const SizedBox(height: 2),
            Text(
              '${direction == null ? '' : '$direction · '}${t['from_name']} → ${t['to_name']}',
              style: text.bodySmall?.copyWith(color: context.pai.muted),
            ),
            const SizedBox(height: PaiSpacing.sm),
            if (active)
              LinearProgressIndicator(
                key: const Key('transfer-progress'),
                value: percent == null ? null : percent / 100,
                minHeight: 6,
              ),
            const SizedBox(height: PaiSpacing.xs),
            Row(
              children: [
                Icon(Icons.circle, size: 10, color: color),
                const SizedBox(width: 6),
                Text(label, style: text.bodySmall?.copyWith(color: color)),
                const Spacer(),
                if (active) TextButton(onPressed: onCancel, child: const Text('Cancel')),
              ],
            ),
            if (details.isNotEmpty)
              Text(details.join(' · '), key: const Key('transfer-details'), style: text.bodySmall),
            if (status == 'done' && t['saved_as'] != null)
              Text('Saved as ${t['saved_as']}', style: text.bodySmall?.copyWith(color: context.pai.muted)),
            if (status == 'failed' && t['error'] != null)
              Text(t['error'].toString(), style: text.bodySmall?.copyWith(color: scheme.error)),
          ],
        ),
      ),
    );
  }
}
