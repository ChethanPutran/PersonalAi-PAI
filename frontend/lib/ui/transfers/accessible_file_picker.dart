import 'dart:async';
import 'dart:io';

import 'package:flutter/material.dart';

import '../../transfer/transfer_policy.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';
import '../widgets/pai/pai.dart';
import 'transfers_screen.dart' show PickedFile;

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

/// The "Send a file" dialog's own parts (boards SendFile / PhoneSendFile): where the chosen file goes and the send.
/// Only this device's files can be browsed, so From is always this device; getting a file from another device stays
/// in the Transfers screen's form ([onGet]).
class SendChoice {
  const SendChoice({required this.fromName, required this.targets, required this.onSend, this.onGet});

  /// This device's name ("Desk Linux").
  final String fromName;

  /// The user's other online devices as (id, name), in the order to offer them.
  final List<(String, String)> targets;

  /// Starts the transfer; returns null when it started, else the reason in plain words (shown in the dialog).
  final Future<String?> Function(PickedFile file, String toDevice) onSend;

  /// Opens the Transfers form's "Get" side instead (closes this dialog first). Null hides the link.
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

  @override
  void initState() {
    super.initState();
    final targets = widget.send?.targets ?? const [];
    _to = targets.isEmpty ? null : targets.first.$1;
    _open(null);
  }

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

  /// The breadcrumbs: "Folders", the place the user went into, then each folder below it.
  List<(String, String?)> _crumbs() {
    final out = <(String, String?)>[('Folders', null)];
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

  /// Boards SendFile / PhoneSendFile: From (this device) and To, the file list, what happens next, then Send.
  Widget _quietSend(BuildContext context, SendChoice send) {
    final pai = context.pai;
    final d = context.design;
    final phone = paiIsPhone(context);
    final chosen = _selected;
    final toName = [
      for (final t in send.targets)
        if (t.$1 == _to) t.$2,
    ].firstOrNull;
    final ready = chosen != null && _to != null && !_sending;
    final primary = PaiDialogAction(
      _sending ? 'Sending…' : (chosen == null ? 'Choose a file' : 'Send ${chosen.name}'),
      ready ? () => unawaited(_sendChosen()) : null,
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
    final noTargets = send.targets.isEmpty;
    final targetsMenu = noTargets
        ? Text('No other device is online', style: TextStyle(fontSize: 14, color: pai.muted))
        : DropdownButtonHideUnderline(
            child: DropdownButton<String>(
              key: const Key('picker-to'),
              value: _to,
              isExpanded: true,
              isDense: true,
              // The menu's style replaces the inherited one, so start from the theme's (its font family included).
              style: Theme.of(context).textTheme.bodyMedium!.copyWith(fontSize: 14, color: pai.strong),
              items: [for (final t in send.targets) DropdownMenuItem(value: t.$1, child: Text(t.$2))],
              onChanged: _chooseTarget,
            ),
          );
    final note = Text(
      phone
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
    final get = send.onGet == null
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
    if (phone) {
      return PaiDialogBody(
        primary: primary,
        children: [
          _phoneHeader(context),
          const SizedBox(height: 10),
          _quietList(context),
          const SizedBox(height: 14),
          PaiGroup(
            children: [
              PopupMenuButton<String>(
                key: const Key('picker-to'),
                enabled: !noTargets,
                onSelected: _chooseTarget,
                itemBuilder: (_) => [for (final t in send.targets) PopupMenuItem(value: t.$1, child: Text(t.$2))],
                child: PaiRow(
                  title: 'Send to',
                  trailing: Text(toName ?? 'No device online', style: TextStyle(fontSize: 16, color: pai.muted)),
                ),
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
                  box(
                    Align(
                      alignment: Alignment.centerLeft,
                      child: Text(
                        '${send.fromName} (this device)',
                        key: const Key('picker-from'),
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(fontSize: 14, color: pai.strong),
                      ),
                    ),
                  ),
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
        label('File'),
        _crumbRow(context),
        const SizedBox(height: 10),
        _quietList(context),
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
