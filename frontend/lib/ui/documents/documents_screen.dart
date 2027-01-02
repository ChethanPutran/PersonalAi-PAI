import '../widgets/back_to_top.dart';

import 'dart:async';
import 'dart:typed_data';

import 'package:desktop_drop/desktop_drop.dart';
import 'package:file_picker/file_picker.dart';
import 'package:flutter/material.dart';

import '../../core/api/api_client.dart';
import '../../core/pai_links.dart';
import '../../documents/document_opener.dart';
import '../../documents/document_view.dart';
import '../../documents/uploads_api.dart';
import '../../transfer/transfer_tracker.dart' show formatBytes;
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';
import '../widgets/pai/pai.dart';
import 'document_viewer.dart';

part 'documents_quiet.dart';

/// A file chosen to upload.
class PickedUpload {
  const PickedUpload(this.name, this.bytes);
  final String name;
  final List<int> bytes;
}

const kUploadExtensions = ['txt', 'md', 'csv', 'log', 'json', 'rst', 'docx', 'xlsx', 'pdf'];

/// Opens the system file browser for a document. Returns null when the user cancels.
Future<PickedUpload?> browseForDocument() async {
  final r = await FilePicker.pickFiles(type: FileType.custom, allowedExtensions: kUploadExtensions);
  if (r.isEmpty) return null;
  final f = r.first;
  // Read through the picked file, not `f.path`: on Android (content URIs) and the web there is no local path.
  return PickedUpload(f.name, await f.readAsBytes());
}

/// Saves [bytes] as [name] where the user chooses, through the system save dialog (Android and iOS included).
/// False when they cancel.
Future<bool> saveWithDialog(String name, Uint8List bytes) async =>
    await FilePicker.saveFile(fileName: name, bytes: bytes, dialogTitle: 'Save $name') != null;

/// The files you uploaded to the backend for document search: upload one, start / stop / cancel indexing,
/// take a file out of the index, or delete it.
class DocumentsScreen extends StatefulWidget {
  const DocumentsScreen({
    super.key,
    required this.api,
    this.pickFile = browseForDocument,
    this.pollEvery = const Duration(seconds: 2),
    this.onAsk,
    this.onDownload,
    this.saveFile = saveWithDialog,
    this.links,
    this.opener,
  });
  final DocumentUploadsApi api;
  final Future<PickedUpload?> Function() pickFile;
  final Duration pollEvery;

  /// Quiet look: "Ask about it" / "Summarize" hand a request about the file to the Assistant. Null hides both.
  final void Function(UploadedDoc doc, String request)? onAsk;

  /// Quiet look: replaces what Download does. Null = fetch the file from the server and save it with [saveFile].
  final Future<void> Function(UploadedDoc doc)? onDownload;

  /// "Open this file" from search or a notification (quiet look); null = none.
  final PaiLinks? links;

  /// Where a downloaded copy goes: the system save dialog by default; returns false when the user cancels.
  final Future<bool> Function(String name, Uint8List bytes) saveFile;

  /// Opens a file in the device's app for its type; null = the real platform ([DocumentOpener]).
  final DocumentOpener? opener;

  @override
  State<DocumentsScreen> createState() => _DocumentsScreenState();
}

class _DocumentsScreenState extends State<DocumentsScreen> {
  List<UploadedDoc> _docs = [];
  bool _loading = true;
  bool _uploading = false;
  bool _indexAfter = true;
  String? _error;
  final _busy = <String>{};
  Timer? _timer;

  // Quiet look: the file open beside the table (null = the first one) and the search text.
  String? _quietSelectedId;
  final _quietSearch = TextEditingController();

  late final DocumentOpener _opener = widget.opener ?? DocumentOpener();

  void _set(VoidCallback change) => setState(change);

  @override
  void initState() {
    super.initState();
    _load();
    _timer = Timer.periodic(widget.pollEvery, (_) {
      if (_docs.any((d) => d.active)) _load(quiet: true);
    });
    widget.links?.addListener(_onLink);
  }

  @override
  void dispose() {
    widget.links?.removeListener(_onLink);
    _timer?.cancel();
    _quietSearch.dispose();
    super.dispose();
  }

  Future<void> _load({bool quiet = false}) async {
    try {
      final docs = await widget.api.list();
      if (!mounted) return;
      setState(() {
        _docs = docs;
        _loading = false;
        if (!quiet) _error = null;
      });
      _onLink();
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _loading = false;
        if (!quiet) _error = _plain(e, 'Could not load your documents');
      });
    }
  }

  /// Selects (desktop) or opens (phone) the file a search result asked for, once the list has it.
  void _onLink() {
    if (!mounted || context.design.brackets) return;
    final link = widget.links?.take(const {PaiLinkKind.document}, canOpen: (l) => _docs.any((d) => d.id == l.id));
    if (link == null) return;
    final doc = _docs.firstWhere((d) => d.id == link.id);
    _quietSearch.clear();
    setState(() => _quietSelectedId = doc.id);
    if (paiIsPhone(context)) _quietOpenPhone(doc);
  }

  String _plain(Object e, String fallback) {
    if (e is ApiException) {
      final b = e.body;
      final d = b is Map ? b['detail'] : null;
      return d?.toString() ?? '$fallback (${e.statusCode}).';
    }
    return '$fallback.';
  }

  Future<void> _upload() async {
    if (_uploading) return;
    final PickedUpload? f;
    try {
      f = await widget.pickFile();
    } catch (e) {
      if (mounted) setState(() => _error = _plain(e, 'Could not upload that file'));
      return;
    }
    if (f == null) return;
    await _uploadPicked(f);
  }

  /// Uploads one chosen or dropped file, then starts indexing it when [_indexAfter] is on.
  Future<void> _uploadPicked(PickedUpload f) async {
    if (_uploading || !mounted) return;
    try {
      setState(() {
        _uploading = true;
        _error = null;
      });
      var doc = await widget.api.upload(f.name, f.bytes);
      if (_indexAfter) doc = await widget.api.start(doc.id);
      await _load();
    } catch (e) {
      if (mounted) setState(() => _error = _plain(e, 'Could not upload that file'));
    } finally {
      if (mounted) setState(() => _uploading = false);
    }
  }

  Future<void> _run(UploadedDoc d, Future<Object?> Function() action, String failure) async {
    if (_busy.contains(d.id)) return;
    setState(() {
      _busy.add(d.id);
      _error = null;
    });
    try {
      await action();
      await _load();
    } catch (e) {
      if (mounted) setState(() => _error = _plain(e, failure));
    } finally {
      if (mounted) setState(() => _busy.remove(d.id));
    }
  }

  /// Download: a copy of the file saved on this device. Failures show in the screen's error line.
  Future<void> _download(UploadedDoc d) async {
    if (_busy.contains(d.id)) return;
    setState(() {
      _busy.add(d.id);
      _error = null;
    });
    try {
      final custom = widget.onDownload;
      if (custom != null) {
        await custom(d);
        return;
      }
      final bytes = await widget.api.download(d.id);
      final saved = await widget.saveFile(d.filename, Uint8List.fromList(bytes));
      if (saved && mounted) {
        ScaffoldMessenger.maybeOf(context)?.showSnackBar(SnackBar(content: Text('Saved ${d.filename}')));
      }
    } catch (e) {
      if (mounted) setState(() => _error = _plain(e, 'Could not download ${d.filename}'));
    } finally {
      if (mounted) setState(() => _busy.remove(d.id));
    }
  }

  /// Open (PAI-FE-015): text, Markdown, CSV/TSV and pictures in the app's viewer; any other type in the device's
  /// app for it. A type that could run code when opened (HTML, SVG, programs) is never handed to another app.
  Future<void> _openDoc(UploadedDoc d) async {
    if (_busy.contains(d.id)) return;
    final outside = mayOpenOutside(d.filename);
    if (previewKindFor(d.filename) == null && !outside) {
      setState(() => _error = _refusedText(d));
      return;
    }
    if (d.size > kConfirmOpenAboveBytes && !await _confirmLarge(d)) return;
    if (!mounted) return;
    setState(() {
      _busy.add(d.id);
      _error = null;
    });
    try {
      final bytes = await widget.api.download(d.id);
      if (!mounted) return;
      final preview = buildPreview(d.filename, bytes);
      if (preview != null) {
        unawaited(
          Navigator.of(context).push(
            MaterialPageRoute<void>(
              builder: (viewer) => DocumentViewer(
                filename: d.filename,
                preview: preview,
                onOpenOutside: outside
                    ? () async {
                        final problem = await _openOutside(d, bytes);
                        if (problem != null && viewer.mounted) {
                          ScaffoldMessenger.maybeOf(viewer)?.showSnackBar(SnackBar(content: Text(problem)));
                        }
                      }
                    : null,
                onDownload: () => unawaited(_download(d)),
              ),
            ),
          ),
        );
      } else if (outside) {
        final problem = await _openOutside(d, bytes);
        if (problem != null && mounted) setState(() => _error = problem);
      } else {
        setState(() => _error = '${d.filename} is not text, so it cannot be shown here. Download it instead.');
      }
    } catch (e) {
      if (mounted) setState(() => _error = _plain(e, 'Could not open ${d.filename}'));
    } finally {
      if (mounted) setState(() => _busy.remove(d.id));
    }
  }

  /// Hands the file to the device's app for its type. Returns what to tell the user when it did not open.
  Future<String?> _openOutside(UploadedDoc d, List<int> bytes) async {
    final ext = extensionOf(d.filename);
    final type = ext.isEmpty ? 'this kind of file' : '.$ext files';
    return switch (await _opener.open(d.id, d.filename, bytes)) {
      OpenOutcome.opened => null,
      OpenOutcome.noApp => 'No app on this device opens $type. Download it instead.',
      OpenOutcome.notAllowed => _refusedText(d),
      OpenOutcome.unsupported => 'Opening files in another app is not available here. Download it instead.',
      OpenOutcome.failed => 'Could not open ${d.filename}.',
    };
  }

  String _refusedText(UploadedDoc d) =>
      'PAI does not open ${d.filename} in another app, because files of this type can run code. '
      'Download it if you trust it.';

  Future<bool> _confirmLarge(UploadedDoc d) async =>
      await showDialog<bool>(
        context: context,
        builder: (c) => AlertDialog(
          title: const Text('Open a large file?'),
          content: Text('${d.filename} is ${formatBytes(d.size)}. PAI fetches it to this device to open it.'),
          actions: [
            TextButton(onPressed: () => Navigator.pop(c, false), child: const Text('Cancel')),
            FilledButton(
              key: const Key('confirm-open'),
              onPressed: () => Navigator.pop(c, true),
              child: const Text('Open'),
            ),
          ],
        ),
      ) ==
      true;

  Future<void> _delete(UploadedDoc d) async {
    final ok = await showDialog<bool>(
      context: context,
      builder: (c) => AlertDialog(
        title: const Text('Delete this file?'),
        content: Text('"${d.filename}" and everything indexed from it will be removed from the server.'),
        actions: [
          TextButton(onPressed: () => Navigator.pop(c, false), child: const Text('Keep')),
          FilledButton(
            key: const Key('confirm-delete'),
            onPressed: () => Navigator.pop(c, true),
            child: const Text('Delete'),
          ),
        ],
      ),
    );
    if (ok == true) await _run(d, () => widget.api.delete(d.id), 'Could not delete that file');
  }

  String _label(UploadedDoc d) => switch (d.status) {
    'uploaded' => 'Not indexed',
    'queued' => 'Waiting to index',
    'indexing' => 'Indexing',
    'indexed' => 'Indexed',
    'stopped' => 'Stopped, partly indexed',
    'failed' => 'Failed',
    _ => d.status,
  };

  Color _color(UploadedDoc d, ColorScheme s) => switch (d.status) {
    'indexed' => Colors.green,
    'failed' => s.error,
    'stopped' => Colors.orange,
    'uploaded' => s.outline,
    _ => s.primary,
  };

  @override
  Widget build(BuildContext context) {
    if (!context.design.brackets) return _quietBuild(context);
    final text = Theme.of(context).textTheme;
    final muted = TextStyle(color: context.pai.muted);
    return HudScaffold(
      appBar: HudAppBar(
        title: 'Documents',
        actions: [HudIconButton(tooltip: 'Refresh', icon: Icons.refresh, onPressed: _load)],
      ),
      // Lazy: only the cards on screen are built, so a few thousand documents scroll as smoothly as ten.
      body: BackToTop(
        child: CustomScrollView(
          slivers: [
            SliverPadding(
              padding: const EdgeInsets.fromLTRB(PaiSpacing.md, PaiSpacing.md, PaiSpacing.md, 0),
              sliver: SliverList(
                delegate: SliverChildListDelegate([
                  Card(
                    child: Padding(
                      padding: const EdgeInsets.all(PaiSpacing.md),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text('Upload a file', style: text.titleSmall),
                          const SizedBox(height: 2),
                          Text(
                            'PDF, Word (.docx), Excel (.xlsx), text, Markdown, CSV, JSON. Up to 25 MB. PAI searches indexed files when you ask about them.',
                            style: text.bodySmall?.copyWith(color: context.pai.muted),
                          ),
                          CheckboxListTile(
                            key: const Key('index-after-upload'),
                            contentPadding: EdgeInsets.zero,
                            dense: true,
                            controlAffinity: ListTileControlAffinity.leading,
                            value: _indexAfter,
                            onChanged: _uploading ? null : (v) => setState(() => _indexAfter = v ?? true),
                            title: const Text('Start indexing after upload'),
                          ),
                          Align(
                            alignment: Alignment.centerRight,
                            child: FilledButton.icon(
                              key: const Key('upload-file'),
                              onPressed: _uploading ? null : _upload,
                              icon: _uploading
                                  ? const SizedBox(
                                      width: 16,
                                      height: 16,
                                      child: CircularProgressIndicator(strokeWidth: 2),
                                    )
                                  : const Icon(Icons.upload_file),
                              label: Text(_uploading ? 'Uploading...' : 'Choose file'),
                            ),
                          ),
                        ],
                      ),
                    ),
                  ),
                  if (_error != null)
                    Padding(
                      padding: const EdgeInsets.only(bottom: PaiSpacing.sm),
                      child: Text(
                        _error!,
                        key: const Key('docs-error'),
                        style: TextStyle(color: Theme.of(context).colorScheme.error),
                      ),
                    ),
                  if (_loading)
                    const Padding(
                      padding: EdgeInsets.all(PaiSpacing.lg),
                      child: Center(child: CircularProgressIndicator()),
                    )
                  else if (_docs.isEmpty)
                    Padding(
                      padding: const EdgeInsets.all(PaiSpacing.lg),
                      child: Column(
                        children: [
                          Icon(Icons.description_outlined, size: 48, color: context.pai.muted),
                          const SizedBox(height: PaiSpacing.md),
                          Text('No documents yet', style: text.titleMedium),
                          const SizedBox(height: PaiSpacing.xs),
                          Text('Upload a file above to make it searchable.', textAlign: TextAlign.center, style: muted),
                        ],
                      ),
                    ),
                ]),
              ),
            ),
            if (!_loading && _docs.isNotEmpty)
              SliverPadding(
                padding: const EdgeInsets.fromLTRB(PaiSpacing.md, 0, PaiSpacing.md, PaiSpacing.md),
                sliver: SliverList.builder(
                  itemCount: _docs.length,
                  itemBuilder: (_, i) => _card(_docs[i], text, muted),
                ),
              ),
          ],
        ),
      ),
    );
  }

  Widget _card(UploadedDoc d, TextTheme text, TextStyle muted) {
    final scheme = Theme.of(context).colorScheme;
    final color = _color(d, scheme);
    final busy = _busy.contains(d.id);
    final detail = <String>[
      formatBytes(d.size),
      if (d.madeByPai) 'Made by PAI',
      if (d.status == 'indexed' || d.status == 'stopped') '${d.chunks} passages',
      if (d.active && d.percent != null) '${d.percent!.toStringAsFixed(0)}%',
    ].join(' · ');
    return Card(
      key: Key('doc-${d.id}'),
      margin: const EdgeInsets.only(bottom: PaiSpacing.sm),
      child: Padding(
        padding: const EdgeInsets.all(PaiSpacing.md),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                const Icon(Icons.description_outlined, size: 20),
                const SizedBox(width: PaiSpacing.sm),
                Expanded(
                  child: Text(d.filename, maxLines: 1, overflow: TextOverflow.ellipsis, style: text.titleSmall),
                ),
              ],
            ),
            const SizedBox(height: 2),
            Row(
              children: [
                Icon(Icons.circle, size: 10, color: color),
                const SizedBox(width: 6),
                Text(_label(d), style: text.bodySmall?.copyWith(color: color)),
                const SizedBox(width: PaiSpacing.sm),
                Expanded(
                  child: Text(detail, style: text.bodySmall?.copyWith(color: context.pai.muted)),
                ),
              ],
            ),
            if (d.active) ...[
              const SizedBox(height: PaiSpacing.sm),
              LinearProgressIndicator(
                key: Key('progress-${d.id}'),
                value: d.percent == null || d.percent == 0 ? null : d.percent! / 100,
                minHeight: 6,
              ),
            ],
            if (d.error != null && d.status != 'indexed')
              Padding(
                padding: const EdgeInsets.only(top: PaiSpacing.xs),
                child: Text(d.error!, style: text.bodySmall?.copyWith(color: scheme.error)),
              ),
            const SizedBox(height: PaiSpacing.xs),
            Wrap(
              spacing: PaiSpacing.xs,
              children: [
                TextButton.icon(
                  key: Key('open-${d.id}'),
                  onPressed: busy ? null : () => unawaited(_openDoc(d)),
                  icon: const Icon(Icons.visibility_outlined, size: 18),
                  label: const Text('Open'),
                ),
                TextButton.icon(
                  key: Key('download-${d.id}'),
                  onPressed: busy ? null : () => unawaited(_download(d)),
                  icon: const Icon(Icons.download, size: 18),
                  label: const Text('Download'),
                ),
                if (d.canStart)
                  TextButton.icon(
                    key: Key('start-${d.id}'),
                    onPressed: busy ? null : () => _run(d, () => widget.api.start(d.id), 'Could not start indexing'),
                    icon: const Icon(Icons.play_arrow, size: 18),
                    label: Text(d.status == 'uploaded' ? 'Index' : 'Index again'),
                  ),
                if (d.active) ...[
                  TextButton.icon(
                    key: Key('stop-${d.id}'),
                    onPressed: busy ? null : () => _run(d, () => widget.api.stop(d.id), 'Could not stop indexing'),
                    icon: const Icon(Icons.stop, size: 18),
                    label: const Text('Stop'),
                  ),
                  TextButton.icon(
                    key: Key('cancel-${d.id}'),
                    onPressed: busy ? null : () => _run(d, () => widget.api.cancel(d.id), 'Could not cancel indexing'),
                    icon: const Icon(Icons.close, size: 18),
                    label: const Text('Cancel'),
                  ),
                ],
                if (d.hasIndex)
                  TextButton.icon(
                    key: Key('unindex-${d.id}'),
                    onPressed: busy
                        ? null
                        : () => _run(d, () => widget.api.unindex(d.id), 'Could not remove it from the index'),
                    icon: const Icon(Icons.layers_clear_outlined, size: 18),
                    label: const Text('Remove from index'),
                  ),
                TextButton.icon(
                  key: Key('delete-${d.id}'),
                  onPressed: busy ? null : () => _delete(d),
                  style: TextButton.styleFrom(foregroundColor: scheme.error),
                  icon: const Icon(Icons.delete_outline, size: 18),
                  label: const Text('Delete'),
                ),
              ],
            ),
          ],
        ),
      ),
    );
  }
}
