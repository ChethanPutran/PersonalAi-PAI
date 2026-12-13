import 'dart:io';

import 'package:flutter/material.dart';

import '../../transfer/transfer_policy.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';
import 'transfers_screen.dart' show PickedFile;

/// One row of the browser.
class FsEntry {
  const FsEntry(this.path, {required this.isDir, this.size = 0});
  final String path;
  final bool isDir;
  final int size;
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
      out.add(FsEntry(e.path, isDir: false, size: await e.length()));
    }
  }
  out.sort((a, b) => a.isDir != b.isDir ? (a.isDir ? -1 : 1) : a.name.toLowerCase().compareTo(b.name.toLowerCase()));
  return out;
}

/// Opens the in-app browser and returns the file the user chose, or null.
Future<PickedFile?> showAccessibleFilePicker(
  BuildContext context, {
  required TransferPolicy policy,
  DirLister lister = listDirectory,
}) {
  return Navigator.of(context).push<PickedFile>(
    MaterialPageRoute(
      builder: (_) => AccessibleFilePicker(policy: policy, lister: lister),
    ),
  );
}

/// A file browser that only lets the user open what the Files plugin allows on this device. Everything it refuses
/// (not allowed, denied, system or secret folders, or the plugin is missing) is still listed so the user sees WHY a
/// place is unavailable: greyed out with a lock and the reason, never hidden and never tappable.
class AccessibleFilePicker extends StatefulWidget {
  const AccessibleFilePicker({super.key, required this.policy, this.lister = listDirectory, this.topLevel});
  final TransferPolicy policy;
  final DirLister lister;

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
  List<_Row> _rows = const [];
  bool _loading = true;
  String? _error;
  FolderAccess _access = FolderAccess.unknown;

  @override
  void initState() {
    super.initState();
    _open(null);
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
        _dir = dir;
        _rows = rows;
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

  Future<void> _pick(FsEntry e) async {
    final size = e.size;
    if (mounted) Navigator.of(context).pop(PickedFile(e.path, e.name, size));
  }

  @override
  Widget build(BuildContext context) {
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

String formatSize(int n) {
  if (n < 1024) return '$n B';
  if (n < 1024 * 1024) return '${(n / 1024).toStringAsFixed(1)} KB';
  if (n < 1024 * 1024 * 1024) return '${(n / (1024 * 1024)).toStringAsFixed(1)} MB';
  return '${(n / (1024 * 1024 * 1024)).toStringAsFixed(1)} GB';
}
