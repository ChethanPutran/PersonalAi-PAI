import 'dart:async';
import 'dart:io';

import 'package:flutter/material.dart';

import '../../transfer/transfer_policy.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';
import '../widgets/pai/pai.dart';
import 'transfers_screen.dart' show PickedFile, destinationProblem;

/// One row of the browser.
class FsEntry {
  const FsEntry(this.path, {required this.isDir, this.size = 0, this.modified});
  final String path;
  final bool isDir;
  final int size;

  /// When the file last changed (shown as "2.4 MB · 12 Nov" in the quiet look); null = unknown.
  final DateTime? modified;
  String get name => path == '/' ? '/' : path.split('/').where((e) => e.isNotEmpty).lastOrNull ?? path;
}

typedef DirLister = Future<List<FsEntry>> Function(String dir);
typedef WriteCheck = Future<String?> Function(String path, {required bool write});

Future<List<FsEntry>> listDirectory(String dir) async {
  final out = <FsEntry>[];
  await for (final e in Directory(dir).list(followLinks: false)) {
    if (e is Directory) {
      out.add(FsEntry(e.path, isDir: true));
    } else if (e is File) {
      final st = await e.stat();
      out.add(FsEntry(e.path, isDir: false, size: st.size, modified: st.modified));
    }
  }
  out.sort((a, b) => a.isDir != b.isDir ? (a.isDir ? -1 : 1) : a.name.toLowerCase().compareTo(b.name.toLowerCase()));
  return out;
}

/// Opens the in-app browser and returns the file the user chose, or null. In the quiet look it is a card over the
/// screen (a sheet on a phone): board SendFile's file list.
Future<PickedFile?> showAccessibleFilePicker(
  BuildContext context, {
  required TransferPolicy policy,
  DirLister lister = listDirectory,
  SendChoice? send,
}) {
  if (!context.design.brackets) {
    return showPaiDialog<PickedFile>(
      context,
      maxWidth: 520,
      builder: (_) => AccessibleFilePicker(policy: policy, lister: lister, send: send),
    );
  }
  return Navigator.of(context).push<PickedFile>(
    MaterialPageRoute(
      builder: (_) => AccessibleFilePicker(policy: policy, lister: lister),
    ),
  );
}

/// The "Send a file" dialog's own parts (boards SendFile / PhoneSendFile): where the file comes from, where it goes
/// and the send. This device's files are browsed; for another device (From) the user types the file's path, starting
/// from the folders that device allows, as in the Transfers screen's form.
class SendChoice {
  const SendChoice({
    required this.fromName,
    required this.targets,
    required this.onSend,
    this.onGet,
    this.thisDeviceId,
    this.sources = const [],
    this.loadFolders,
    this.onSendFrom,
  });

  /// This device's name ("Desk Linux").
  final String fromName;

  /// This device's id; needed for "To: this device" when the file comes from another device.
  final String? thisDeviceId;

  /// The user's other online devices that may send a file, as (id, name). Empty (or no [onSendFrom]) keeps From on
  /// this device.
  final List<(String, String)> sources;

  /// The folders another device allows (its Files plugin), offered as starting points for the path.
  final Future<FolderAccess> Function(String deviceId)? loadFolders;

  /// Starts a transfer of [path] on [fromDevice] to [toDevice]; null when it started, else the reason in plain words.
  final Future<String?> Function(String fromDevice, String path, String toDevice)? onSendFrom;

  /// Whether From can be another device.
  bool get canChooseFrom => sources.isNotEmpty && onSendFrom != null && thisDeviceId != null;

  /// The user's other online devices as (id, name), in the order to offer them.
  final List<(String, String)> targets;

  /// Starts the transfer; returns null when it started, else the reason in plain words (shown in the dialog).
  final Future<String?> Function(PickedFile file, String toDevice) onSend;

  /// Opens the Transfers form's "Get" side instead (closes this dialog first). Null hides the link; it is also hidden
  /// when From can be chosen here.
  final VoidCallback? onGet;
}

/// A file browser that only lets the user open what the Files plugin allows on this device. Everything it refuses
/// (not allowed, denied, system or secret folders, or the plugin is missing) is still listed so the user sees WHY a
/// place is unavailable: greyed out with a lock and the reason, never hidden and never tappable.
class AccessibleFilePicker extends StatefulWidget {
  const AccessibleFilePicker({super.key, required this.policy, this.lister = listDirectory, this.topLevel, this.send});
  final TransferPolicy policy;
  final DirLister lister;

  /// Quiet look: the dialog also picks the destination and sends (the SendFile boards) instead of returning a file.
  final SendChoice? send;

  /// Override of the top-level locations (tests).
  final Future<List<String>> Function()? topLevel;

  @override
  State<AccessibleFilePicker> createState() => _AccessibleFilePickerState();
}

class _Row {
  const _Row(this.entry, this.refusal);
  final FsEntry entry;
  final String? refusal;
  bool get locked => refusal != null;
}

class _AccessibleFilePickerState extends State<AccessibleFilePicker> {
  String? _dir; // null = the top level
  String? _root; // the top-level place the user went into (quiet breadcrumbs)
  FsEntry? _selected; // quiet: the file chosen, confirmed with the button
  List<_Row> _rows = const [];
  bool _loading = true;
  String? _error;
  FolderAccess _access = FolderAccess.unknown;
  String? _to; // send mode: the destination device id
  bool _sending = false;
  String? _sendError;
  String? _from; // send mode: another device the file comes from; null = this device
  FolderAccess _fromAccess = FolderAccess.unknown;
  final _remoteCtl = TextEditingController();

  @override
  void initState() {
    super.initState();
    final targets = widget.send?.targets ?? const [];
    _to = targets.isEmpty ? null : targets.first.$1;
    _open(null);
  }

  @override
  void dispose() {
    _remoteCtl.dispose();
    super.dispose();
  }

  /// Every device a file may go to from the current From: this device and the other targets, minus From itself.
  List<(String, String)> get _toChoices {
    final send = widget.send;
    if (send == null) return const [];
    final from = _from;
    if (from == null) return send.targets;
    final me = send.thisDeviceId;
    return [
      if (me != null) (me, '${send.fromName} (this device)'),
      for (final t in send.targets)
        if (t.$1 != from) t,
    ];
  }

  /// Picks where the file comes from: null = this device (browse), else another device (type its path).
  Future<void> _chooseFrom(String? id) async {
    final send = widget.send;
    if (send == null) return;
    final from = id == send.thisDeviceId ? null : id;
    setState(() {
      _from = from;
      _fromAccess = FolderAccess.unknown;
      _remoteCtl.clear();
      _sendError = null;
      // A file from another device most often comes here, so To starts at this device (the form's "Get").
      final choices = _toChoices;
      if (from != null || !choices.any((c) => c.$1 == _to)) _to = choices.isEmpty ? null : choices.first.$1;
    });
    final load = send.loadFolders;
    if (from == null || load == null) return;
    final access = await load(from);
    if (mounted && _from == from) setState(() => _fromAccess = access);
  }

  /// Why the typed path on the other device cannot be sent, or null.
  String? get _remoteProblem {
    final p = destinationProblem(_remoteCtl.text);
    return p == 'Type a folder on the other device.' ? 'Type the path of the file on that device.' : p;
  }

  Future<void> _sendFrom() async {
    final send = widget.send, from = _from, to = _to, onSendFrom = widget.send?.onSendFrom;
    if (send == null || from == null || to == null || onSendFrom == null || _sending || _remoteProblem != null) return;
    final path = _remoteCtl.text.trim();
    setState(() {
      _sending = true;
      _sendError = null;
    });
    final problem = await onSendFrom(from, path, to);
    if (!mounted) return;
    if (problem == null) {
      Navigator.of(context).pop(PickedFile(path, _leafOf(path), 0));
    } else {
      setState(() {
        _sending = false;
        _sendError = problem;
      });
    }
  }

  /// A tap on one of the other device's folders starts the path there.
  void _fillRemote(String folder) => setState(() {
    _remoteCtl.text = folder.endsWith('/') ? folder : '$folder/';
    _remoteCtl.selection = TextSelection.collapsed(offset: _remoteCtl.text.length);
    _sendError = null;
  });

  void _remoteEdited() => setState(() => _sendError = null);

  static String _leafOf(String p) => p.split('/').where((e) => e.isNotEmpty).lastOrNull ?? p;

  Future<void> _sendChosen() async {
    final send = widget.send, f = _selected, to = _to;
    if (send == null || f == null || to == null || _sending) return;
    setState(() {
      _sending = true;
      _sendError = null;
    });
    final file = PickedFile(f.path, f.name, f.size);
    final problem = await send.onSend(file, to);
    if (!mounted) return;
    if (problem == null) {
      Navigator.of(context).pop(file);
    } else {
      setState(() {
        _sending = false;
        _sendError = problem;
      });
    }
  }

  Future<List<String>> _locations() async {
    if (widget.topLevel != null) return widget.topLevel!();
    final access = _access;
    final home = widget.policy.home;
    final out = <String>[
      ...access.allowed,
      if (home != null && home.isNotEmpty)
        for (final f in const ['Documents', 'Downloads', 'Desktop', 'Pictures', 'Music', 'Videos']) '$home/$f',
      ...access.denied,
      ...await widget.policy.appFolders(),
    ];
    final seen = <String>{};
    return [
      for (final p in out)
        if (p.startsWith('/') && seen.add(p)) p,
    ];
  }

  Future<void> _open(String? dir) async {
    setState(() {
      _loading = true;
      _error = null;
    });
    try {
      _access = await widget.policy.access();
      final entries = dir == null
          ? [for (final p in await _locations()) FsEntry(p, isDir: true)]
          : await widget.lister(dir);
      final rows = <_Row>[];
      for (final e in entries) {
        rows.add(_Row(e, await widget.policy.refusal(e.path, write: false)));
      }
      // Allowed first, locked last, so the usable choices are on top.
      if (dir == null) rows.sort((a, b) => a.locked == b.locked ? 0 : (a.locked ? 1 : -1));
      if (!mounted) return;
      setState(() {
        if (dir == null) {
          _root = null;
        } else if (_root == null || !dir.startsWith(_root!)) {
          _root = dir;
        }
        _dir = dir;
        _rows = rows;
        _selected = null;
        _loading = false;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _error = dir == null ? 'Could not list your folders.' : 'Could not open that folder.';
        _loading = false;
      });
    }
  }

  String? _parent(String dir) {
    final i = dir.lastIndexOf('/');
    if (i <= 0) return null;
    final up = dir.substring(0, i);
    // Never climb above a folder that is itself off limits: go back to the top level instead.
    return up;
  }

  Future<void> _up() async {
    final d = _dir;
    if (d == null) return;
    final up = _parent(d);
    if (up == null || await widget.policy.refusal(up, write: false) != null) {
      return _open(null);
    }
    return _open(up);
  }

  void _select(FsEntry e) => setState(() => _selected = e);
  void _chooseTarget(String? id) => setState(() => _to = id);

  Future<void> _pick(FsEntry e) async {
    final size = e.size;
    if (mounted) Navigator.of(context).pop(PickedFile(e.path, e.name, size));
  }

  @override
  Widget build(BuildContext context) {
    if (!context.design.brackets) return _quiet(context);
    final muted = TextStyle(color: context.pai.muted);
    return HudScaffold(
      appBar: HudAppBar(
        title: _dir == null ? 'Choose a file' : (_dir!.split('/').where((e) => e.isNotEmpty).lastOrNull ?? '/'),
        actions: [
          if (_dir != null)
            HudIconButton(key: const Key('picker-up'), tooltip: 'Up', icon: Icons.arrow_upward, onPressed: _up),
        ],
      ),
      body: _loading
          ? const Center(child: CircularProgressIndicator())
          : _error != null
          ? Center(child: Text(_error!, style: muted))
          : ListView(
              children: [
                if (_dir == null && !_access.filesInstalled)
                  ListTile(
                    key: const Key('picker-no-plugin'),
                    leading: const Icon(Icons.lock_outline),
                    title: const Text('Install and enable the Files plugin'),
                    subtitle: Text(TransferPolicy.filesPluginMissing, style: muted),
                  )
                else if (_dir == null && _access.allowed.isEmpty)
                  ListTile(
                    key: const Key('picker-no-folders'),
                    leading: const Icon(Icons.lock_outline),
                    title: const Text('No folder is allowed yet'),
                    subtitle: Text(TransferPolicy.noFoldersAllowed, style: muted),
                  ),
                if (_rows.isEmpty && _dir != null)
                  Padding(
                    padding: const EdgeInsets.all(PaiSpacing.lg),
                    child: Text('This folder is empty.', style: muted),
                  ),
                for (final r in _rows) _tile(r, muted),
              ],
            ),
    );
  }

  Widget _tile(_Row r, TextStyle muted) {
    final e = r.entry;
    final locked = r.locked;
    return ListTile(
      key: Key('${locked ? 'locked' : 'open'}-${e.path}'),
      enabled: !locked,
      leading: Icon(locked ? Icons.lock_outline : (e.isDir ? Icons.folder_outlined : Icons.insert_drive_file_outlined)),
      title: Text(e.name),
      subtitle: Text(
        locked ? r.refusal! : (e.isDir ? e.path : formatSize(e.size)),
        style: muted,
        maxLines: 2,
        overflow: TextOverflow.ellipsis,
      ),
      trailing: e.isDir && !locked ? const Icon(Icons.chevron_right) : null,
      onTap: locked ? null : () => e.isDir ? _open(e.path) : _pick(e),
    );
  }
}

extension _QuietPicker on _AccessibleFilePickerState {
  String _leaf(String p) => p.split('/').where((e) => e.isNotEmpty).lastOrNull ?? '/';

  /// The breadcrumbs: "Home" (the places this device allows), the place the user went into, then each folder below
  /// it (boards SendFile / PhoneSendFile).
  List<(String, String?)> _crumbs() {
    final out = <(String, String?)>[('Home', null)];
    final d = _dir;
    final root = _root;
    if (d == null || root == null) return out;
    out.add((_leaf(root), root));
    var at = root;
    for (final part in d.substring(root.length).split('/').where((e) => e.isNotEmpty)) {
      at = '$at/$part';
      out.add((part, at));
    }
    return out;
  }

  void _choose() {
    final f = _selected;
    if (f != null) Navigator.of(context).pop(PickedFile(f.path, f.name, f.size));
  }

  /// Board SendFile's file list: breadcrumbs (a back link on a phone), the folder's entries with their tile, size
  /// and date, the chosen file ticked, what the folder rules mean, then Cancel / Choose.
  Widget _quiet(BuildContext context) {
    if (widget.send != null) return _quietSend(context, widget.send!);
    final pai = context.pai;
    final phone = paiIsPhone(context);
    final chosen = _selected;
    final choose = PaiDialogAction(
      chosen == null ? 'Choose a file' : 'Choose ${chosen.name}',
      chosen == null ? null : _choose,
      key: const Key('picker-choose'),
    );
    return PaiDialogBody(
      primary: choose,
      secondary: phone ? null : PaiDialogAction('Cancel', () => Navigator.of(context).pop()),
      children: [
        if (phone)
          _phoneHeader(context)
        else ...[
          Text(
            'Choose a file',
            style: TextStyle(fontSize: 20, fontWeight: FontWeight.w700, color: pai.strong),
          ),
          const SizedBox(height: 12),
          _crumbRow(context),
        ],
        const SizedBox(height: 10),
        _quietList(context),
        const SizedBox(height: 10),
        Text(
          'Only folders you allowed in the Files plugin can be opened. Received files never replace a file or '
          'become runnable.',
          style: TextStyle(fontSize: 12.5, height: 1.45, color: pai.muted),
        ),
      ],
    );
  }

  /// Boards SendFile / PhoneSendFile: From and To, the file list (or, from another device, its path), what happens
  /// next, then Send.
  Widget _quietSend(BuildContext context, SendChoice send) {
    final pai = context.pai;
    final d = context.design;
    final phone = paiIsPhone(context);
    final chosen = _selected;
    final remote = _from != null;
    final toChoices = _toChoices;
    final toName = [
      for (final t in toChoices)
        if (t.$1 == _to) t.$2,
    ].firstOrNull;
    final fromName = remote
        ? [
            for (final s in send.sources)
              if (s.$1 == _from) s.$2,
          ].firstOrNull
        : null;
    final remotePath = _remoteCtl.text.trim();
    final ready = remote
        ? remotePath.isNotEmpty && _remoteProblem == null && _to != null && !_sending
        : chosen != null && _to != null && !_sending;
    final primary = PaiDialogAction(
      _sending
          ? 'Sending…'
          : remote
          ? (remotePath.isEmpty ? 'Type the file' : 'Send ${_AccessibleFilePickerState._leafOf(remotePath)}')
          : (chosen == null ? 'Choose a file' : 'Send ${chosen.name}'),
      ready ? () => unawaited(remote ? _sendFrom() : _sendChosen()) : null,
      key: const Key('picker-send'),
    );
    Widget label(String text) => Padding(
      padding: const EdgeInsets.only(bottom: 6),
      child: Text(
        text,
        style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: pai.muted),
      ),
    );
    Widget box(Widget child) => Container(
      height: 36,
      padding: const EdgeInsets.symmetric(horizontal: 12),
      decoration: BoxDecoration(
        color: d.raised,
        border: Border.all(color: d.hairlineStrong),
        borderRadius: BorderRadius.circular(8),
      ),
      child: child,
    );
    final menuStyle = Theme.of(context).textTheme.bodyMedium!.copyWith(fontSize: 14, color: pai.strong);
    final noTargets = toChoices.isEmpty;
    final targetsMenu = noTargets
        ? Text('No other device is online', style: TextStyle(fontSize: 14, color: pai.muted))
        : DropdownButtonHideUnderline(
            child: DropdownButton<String>(
              key: const Key('picker-to'),
              value: _to,
              isExpanded: true,
              isDense: true,
              // The menu's style replaces the inherited one, so start from the theme's (its font family included).
              style: menuStyle,
              items: [for (final t in toChoices) DropdownMenuItem(value: t.$1, child: Text(t.$2))],
              onChanged: _sending ? null : _chooseTarget,
            ),
          );
    final thisLabel = '${send.fromName} (this device)';
    final fromMenu = send.canChooseFrom
        ? DropdownButtonHideUnderline(
            child: DropdownButton<String>(
              key: const Key('picker-from'),
              value: _from ?? send.thisDeviceId,
              isExpanded: true,
              isDense: true,
              style: menuStyle,
              items: [
                DropdownMenuItem(value: send.thisDeviceId, child: Text(thisLabel)),
                for (final s in send.sources) DropdownMenuItem(value: s.$1, child: Text(s.$2)),
              ],
              onChanged: _sending ? null : (v) => unawaited(_chooseFrom(v)),
            ),
          )
        : Text(
            thisLabel,
            key: const Key('picker-from'),
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
            style: TextStyle(fontSize: 14, color: pai.strong),
          );
    final note = Text(
      remote
          ? 'Only folders ${fromName ?? 'that device'} allows in its Files plugin can be sent from. Received files '
                'never replace a file.'
          : phone
          ? 'Only folders you allowed in the Files plugin are listed. Received files never replace a file.'
          : 'Only folders you allowed in the Files plugin are listed. Received files never replace a file or become '
                'runnable.',
      style: TextStyle(fontSize: 12.5, height: 1.45, color: pai.muted),
    );
    final error = _sendError == null
        ? null
        : Padding(
            padding: const EdgeInsets.only(top: 10),
            child: Text(
              _sendError!,
              key: const Key('picker-send-error'),
              style: TextStyle(fontSize: 13, color: pai.red),
            ),
          );
    final get = send.onGet == null || send.canChooseFrom
        ? null
        : Padding(
            padding: const EdgeInsets.only(top: 10),
            child: InkWell(
              key: const Key('picker-get'),
              onTap: () {
                Navigator.of(context).pop();
                send.onGet!();
              },
              child: Text(
                'Get a file from another device instead',
                style: TextStyle(fontSize: 13.5, color: d.accentText),
              ),
            ),
          );
    final files = remote ? _remoteFile(context, fromName ?? 'that device') : _quietList(context);
    if (phone) {
      Widget pickRow(String title, String value, List<(String?, String)> items, ValueChanged<String?> pick, Key key) =>
          PopupMenuButton<String?>(
            key: key,
            enabled: items.isNotEmpty && !_sending,
            onSelected: pick,
            itemBuilder: (_) => [for (final t in items) PopupMenuItem(value: t.$1, child: Text(t.$2))],
            child: PaiRow(
              title: title,
              trailing: Text(
                value,
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: TextStyle(fontSize: 16, color: pai.muted),
              ),
            ),
          );
      return PaiDialogBody(
        primary: primary,
        children: [
          _phoneHeader(context),
          const SizedBox(height: 10),
          files,
          const SizedBox(height: 14),
          PaiGroup(
            children: [
              if (send.canChooseFrom)
                pickRow(
                  'From',
                  fromName ?? send.fromName,
                  [(send.thisDeviceId, thisLabel), for (final s in send.sources) (s.$1, s.$2)],
                  (v) => unawaited(_chooseFrom(v)),
                  const Key('picker-from'),
                ),
              pickRow(
                'Send to',
                toName ?? 'No device online',
                [for (final t in toChoices) (t.$1, t.$2)],
                _chooseTarget,
                const Key('picker-to'),
              ),
            ],
          ),
          const SizedBox(height: 8),
          Padding(padding: const EdgeInsets.symmetric(horizontal: 4), child: note),
          ?error,
          ?get,
        ],
      );
    }
    return PaiDialogBody(
      primary: primary,
      secondary: PaiDialogAction('Cancel', () => Navigator.of(context).pop()),
      children: [
        Text(
          'Send a file',
          style: TextStyle(fontSize: 20, fontWeight: FontWeight.w700, color: pai.strong),
        ),
        const SizedBox(height: 14),
        Row(
          crossAxisAlignment: CrossAxisAlignment.end,
          children: [
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  label('From'),
                  box(Align(alignment: Alignment.centerLeft, child: fromMenu)),
                ],
              ),
            ),
            Padding(
              padding: const EdgeInsets.fromLTRB(10, 0, 10, 10),
              child: PaiIcon(PaiGlyphs.transfers, size: 16, color: pai.muted),
            ),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  label('To'),
                  box(Align(alignment: Alignment.centerLeft, child: targetsMenu)),
                ],
              ),
            ),
          ],
        ),
        const SizedBox(height: 14),
        label(remote ? 'File on ${fromName ?? 'that device'}' : 'File'),
        if (!remote) ...[_crumbRow(context), const SizedBox(height: 10)],
        files,
        const SizedBox(height: 10),
        note,
        const SizedBox(height: 12),
        Text(
          'The file moves in checked parts you can follow, pause or cancel in Transfers.',
          style: TextStyle(fontSize: 13.5, height: 1.45, color: pai.muted),
        ),
        ?error,
        ?get,
      ],
    );
  }

  /// From another device: its allowed folders as starting points (a tap puts the folder in the path) and the path of
  /// the file there. That device checks its own folder rules again before anything leaves it.
  Widget _remoteFile(BuildContext context, String deviceName) {
    final pai = context.pai;
    final d = context.design;
    final access = _fromAccess;
    final typed = _remoteCtl.text.trim();
    final problem = typed.isEmpty ? null : _remoteProblem;
    Widget folderRow(String path) => InkWell(
      key: Key('picker-remote-folder-$path'),
      onTap: _sending ? null : () => _fillRemote(path),
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
        child: Row(
          children: [
            const PaiTile(PaiGlyphs.folder, color: PaiTileColors.blue, size: 28),
            const SizedBox(width: 12),
            Expanded(
              child: Text(
                path,
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: TextStyle(fontSize: 15, color: pai.strong),
              ),
            ),
            PaiIcon(PaiGlyphs.chevronRight, size: 14, color: pai.faint),
          ],
        ),
      ),
    );
    final rows = <Widget>[
      if (access.allowed.isEmpty)
        Padding(
          key: const Key('picker-remote-no-folders'),
          padding: const EdgeInsets.all(14),
          child: Text(
            'No folder on $deviceName is known to be allowed. Type the full path; $deviceName checks its own folder '
            'rules before sending.',
            style: TextStyle(fontSize: 13, color: pai.muted),
          ),
        ),
      for (final f in access.allowed) folderRow(f),
    ];
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Container(
          decoration: BoxDecoration(
            color: d.grouped,
            borderRadius: BorderRadius.circular(12),
            border: Border.all(color: d.hairline),
          ),
          clipBehavior: Clip.antiAlias,
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              for (var i = 0; i < rows.length; i++) ...[
                if (i > 0) Divider(height: 1, thickness: 1, indent: 54, color: d.hairline),
                rows[i],
              ],
            ],
          ),
        ),
        const SizedBox(height: 10),
        Container(
          padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
          decoration: BoxDecoration(
            color: d.raised,
            border: Border.all(color: d.hairlineStrong),
            borderRadius: BorderRadius.circular(8),
          ),
          child: TextField(
            key: const Key('picker-remote-path'),
            controller: _remoteCtl,
            enabled: !_sending,
            onChanged: (_) => _remoteEdited(),
            style: PaiText.mono(size: 13, color: pai.strong),
            decoration: InputDecoration(
              isDense: true,
              contentPadding: EdgeInsets.zero,
              filled: false,
              border: InputBorder.none,
              enabledBorder: InputBorder.none,
              focusedBorder: InputBorder.none,
              hintText: '~/Documents/report.pdf',
              hintStyle: PaiText.mono(size: 13, color: pai.faint),
            ),
          ),
        ),
        if (problem != null)
          Padding(
            padding: const EdgeInsets.only(top: 6),
            child: Text(
              problem,
              key: const Key('picker-remote-problem'),
              style: TextStyle(fontSize: 12.5, color: pai.red),
            ),
          ),
      ],
    );
  }

  Widget _phoneHeader(BuildContext context) {
    final pai = context.pai;
    final accent = context.design.accentText;
    final crumbs = _crumbs();
    final back = crumbs.length >= 2 ? crumbs[crumbs.length - 2].$1 : null;
    return Row(
      children: [
        Expanded(
          child: Align(
            alignment: Alignment.centerLeft,
            child: back == null
                ? const SizedBox.shrink()
                : InkWell(
                    key: const Key('picker-up'),
                    onTap: _up,
                    child: Row(
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        PaiIcon(PaiGlyphs.chevronLeft, size: 16, color: accent),
                        const SizedBox(width: 4),
                        Flexible(
                          child: Text(
                            back,
                            overflow: TextOverflow.ellipsis,
                            style: TextStyle(fontSize: 16, color: accent),
                          ),
                        ),
                      ],
                    ),
                  ),
          ),
        ),
        Text(
          _dir == null ? (widget.send != null ? 'Send a file' : 'Choose a file') : _leaf(_dir!),
          style: TextStyle(fontSize: 16, fontWeight: FontWeight.w600, color: pai.strong),
        ),
        Expanded(
          child: Align(
            alignment: Alignment.centerRight,
            child: InkWell(
              key: const Key('picker-cancel'),
              onTap: () => Navigator.of(context).pop(),
              child: Text('Cancel', style: TextStyle(fontSize: 16, color: accent)),
            ),
          ),
        ),
      ],
    );
  }

  Widget _crumbRow(BuildContext context) {
    final crumbs = _crumbs();
    final pai = context.pai;
    return Wrap(
      crossAxisAlignment: WrapCrossAlignment.center,
      children: [
        for (var i = 0; i < crumbs.length; i++) ...[
          if (i > 0)
            Padding(
              padding: const EdgeInsets.symmetric(horizontal: 8),
              child: PaiIcon(PaiGlyphs.chevronRight, size: 12, color: pai.faint),
            ),
          if (i == crumbs.length - 1)
            Text(
              crumbs[i].$1,
              style: TextStyle(fontSize: 13.5, fontWeight: FontWeight.w600, color: pai.strong),
            )
          else
            InkWell(
              key: Key('picker-crumb-$i'),
              onTap: () => _open(crumbs[i].$2),
              child: Text(crumbs[i].$1, style: TextStyle(fontSize: 13.5, color: context.design.accentText)),
            ),
        ],
      ],
    );
  }

  Widget _quietList(BuildContext context) {
    final pai = context.pai;
    Widget note(String title, String body, Key key) => Padding(
      key: key,
      padding: const EdgeInsets.all(14),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            title,
            style: TextStyle(fontSize: 14.5, fontWeight: FontWeight.w600, color: pai.strong),
          ),
          const SizedBox(height: 2),
          Text(body, style: TextStyle(fontSize: 13, color: pai.muted)),
        ],
      ),
    );
    final rows = <Widget>[
      if (_dir == null && !_access.filesInstalled)
        note('Install and enable the Files plugin', TransferPolicy.filesPluginMissing, const Key('picker-no-plugin'))
      else if (_dir == null && _access.allowed.isEmpty)
        note('No folder is allowed yet', TransferPolicy.noFoldersAllowed, const Key('picker-no-folders')),
      if (_rows.isEmpty && _dir != null)
        Padding(
          padding: const EdgeInsets.all(14),
          child: Text('This folder is empty.', style: TextStyle(fontSize: 14, color: pai.muted)),
        ),
      for (final r in _rows) _quietRow(context, r),
    ];
    if (_loading) {
      return const SizedBox(height: 120, child: Center(child: CircularProgressIndicator(strokeWidth: 2)));
    }
    if (_error != null) {
      return Padding(
        padding: const EdgeInsets.symmetric(vertical: 24),
        child: Center(
          child: Text(_error!, style: TextStyle(fontSize: 14, color: pai.muted)),
        ),
      );
    }
    return ConstrainedBox(
      constraints: BoxConstraints(maxHeight: MediaQuery.sizeOf(context).height * 0.5),
      child: Container(
        decoration: BoxDecoration(
          color: context.design.grouped,
          borderRadius: BorderRadius.circular(12),
          border: Border.all(color: context.design.hairline),
        ),
        clipBehavior: Clip.antiAlias,
        child: SingleChildScrollView(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              for (var i = 0; i < rows.length; i++) ...[
                if (i > 0) Divider(height: 1, thickness: 1, indent: 54, color: context.design.hairline),
                rows[i],
              ],
            ],
          ),
        ),
      ),
    );
  }

  String _detail(FsEntry e) {
    if (e.isDir) return 'Folder';
    final m = e.modified;
    if (m == null) return formatSize(e.size);
    const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
    return '${formatSize(e.size)} · ${m.day} ${months[m.month - 1]}';
  }

  Widget _quietRow(BuildContext context, _Row r) {
    final pai = context.pai;
    final e = r.entry;
    final locked = r.locked;
    final selected = _selected?.path == e.path;
    final glyph = locked ? PaiGlyphs.lock : (e.isDir ? PaiGlyphs.folder : PaiGlyphs.file);
    final color = locked ? PaiTileColors.grey : (e.isDir ? PaiTileColors.blue : const Color(0xFF64748B));
    return Material(
      color: selected ? context.design.selection : Colors.transparent,
      child: InkWell(
        key: Key('${locked ? 'locked' : 'open'}-${e.path}'),
        onTap: locked
            ? null
            : () {
                if (e.isDir) {
                  _open(e.path);
                } else {
                  _select(e);
                }
              },
        child: Opacity(
          opacity: locked ? 0.55 : 1,
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
            child: Row(
              children: [
                PaiTile(glyph, color: color, size: 28),
                const SizedBox(width: 12),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        e.name,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(fontSize: 15, color: pai.strong),
                      ),
                      Text(
                        locked ? r.refusal! : _detail(e),
                        maxLines: 2,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(fontSize: 12.5, color: pai.muted),
                      ),
                    ],
                  ),
                ),
                if (selected)
                  PaiIcon(PaiGlyphs.check, size: 16, color: context.design.accentText)
                else if (e.isDir && !locked)
                  PaiIcon(PaiGlyphs.chevronRight, size: 14, color: pai.faint),
              ],
            ),
          ),
        ),
      ),
    );
  }
}

String formatSize(int n) {
  if (n < 1024) return '$n B';
  if (n < 1024 * 1024) return '${(n / 1024).toStringAsFixed(1)} KB';
  if (n < 1024 * 1024 * 1024) return '${(n / (1024 * 1024)).toStringAsFixed(1)} MB';
  return '${(n / (1024 * 1024 * 1024)).toStringAsFixed(1)} GB';
}
