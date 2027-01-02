part of 'documents_screen.dart';

// The quiet look's Documents (boards Documents and PhoneDocuments, PAI-FE-011). Desktop: the files as a table (type
// badge, name, size, search state) with a drop box under it, and the selected file beside it with its actions. Phone:
// the newest file as a card with its main actions, the others as rows; a row opens the file as a page in the tab.
// Upload, index, stop, cancel, remove from the index and delete call the same DocumentUploadsApi methods as the HUD.
// Open (PAI-FE-015) shows the file in the app's viewer or hands it to the device's app.

/// The file type shown on a badge: "PDF", "XLSX"... and its colour.
(String, Color) _docKind(String filename) {
  final dot = filename.lastIndexOf('.');
  final ext = dot < 0 ? '' : filename.substring(dot + 1).toLowerCase();
  final color = switch (ext) {
    'pdf' => PaiTileColors.red,
    'xlsx' || 'xls' => PaiTileColors.green,
    'docx' || 'doc' => PaiTileColors.blue,
    'csv' => PaiTileColors.teal,
    'json' => PaiTileColors.indigo,
    'md' || 'txt' || 'log' || 'rst' => const Color(0xFF52525B),
    _ => PaiTileColors.grey,
  };
  return (ext.isEmpty ? 'FILE' : ext.toUpperCase(), color);
}

/// A rounded square with the file type in white (desktop) or a document glyph (phone).
class _DocBadge extends StatelessWidget {
  const _DocBadge(this.filename, {this.size = 28, this.glyph = false});
  final String filename;
  final double size;
  final bool glyph;

  @override
  Widget build(BuildContext context) {
    final (label, color) = _docKind(filename);
    if (glyph) {
      final g = label == 'XLSX' || label == 'CSV' ? PaiGlyphs.chart : PaiGlyphs.file;
      return PaiTile(g, color: color, size: size);
    }
    return Container(
      width: size,
      height: size,
      alignment: Alignment.center,
      decoration: BoxDecoration(color: color, borderRadius: BorderRadius.circular(size * 0.25)),
      child: Text(
        label.length > 4 ? label.substring(0, 4) : label,
        maxLines: 1,
        style: TextStyle(
          fontSize: size * (label.length > 3 ? 0.3 : 0.34),
          fontWeight: FontWeight.w700,
          letterSpacing: -0.2,
          color: Colors.white,
        ),
      ),
    );
  }
}

extension _QuietDocuments on _DocumentsScreenState {
  List<UploadedDoc> get _quietShown {
    final q = _quietSearch.text.trim().toLowerCase();
    return q.isEmpty ? _docs : _docs.where((d) => d.filename.toLowerCase().contains(q)).toList();
  }

  UploadedDoc? _quietSelected(List<UploadedDoc> shown) {
    if (shown.isEmpty) return null;
    return shown.where((d) => d.id == _quietSelectedId).firstOrNull ?? shown.first;
  }

  /// The search state in words and its colour.
  (String, Color) _quietState(BuildContext context, UploadedDoc d) {
    final p = context.pai;
    return switch (d.status) {
      'indexed' => ('Indexed', p.green),
      'uploaded' => ('Not indexed', p.muted),
      'queued' => ('Waiting to index', context.design.accentText),
      'indexing' => (
        d.percent == null ? 'Indexing' : 'Indexing ${d.percent!.toStringAsFixed(0)}%',
        context.design.accentText,
      ),
      'stopped' => ('Partly indexed', p.amber),
      'failed' => ('Failed', p.red),
      _ => (d.status, p.muted),
    };
  }

  Future<void> _quietDropped(DropDoneDetails details) async {
    for (final f in details.files) {
      if (!mounted) return;
      await _uploadPicked(PickedUpload(f.name, await f.readAsBytes()));
    }
  }

  void _quietOpenPhone(UploadedDoc d) => Navigator.of(context).push(
    MaterialPageRoute<void>(
      builder: (_) => _QuietDocPage(state: this, docId: d.id),
    ),
  );

  Widget _quietBuild(BuildContext context) {
    final phone = paiIsPhone(context);
    final body = phone ? _quietPhone(context) : _quietDesktop(context);
    return DropTarget(enable: !_uploading, onDragDone: (d) => unawaited(_quietDropped(d)), child: body);
  }

  Widget _quietSearchBox(BuildContext context, {required bool phone}) {
    final d = context.design;
    final p = context.pai;
    return Container(
      height: phone ? 38 : 30,
      padding: const EdgeInsets.symmetric(horizontal: 10),
      decoration: BoxDecoration(color: d.field, borderRadius: BorderRadius.circular(phone ? 10 : 8)),
      child: Row(
        children: [
          PaiIcon(PaiGlyphs.search, size: phone ? 16 : 14, color: p.muted),
          const SizedBox(width: 8),
          Expanded(
            child: TextField(
              key: const Key('docs-search'),
              controller: _quietSearch,
              onChanged: (_) => _set(() {}),
              textAlignVertical: TextAlignVertical.center,
              style: TextStyle(fontSize: phone ? 16 : 13, color: p.strong),
              decoration: InputDecoration(
                isDense: true,
                contentPadding: EdgeInsets.zero,
                filled: false,
                hintText: phone ? 'Search documents' : 'Search',
                hintStyle: TextStyle(fontSize: phone ? 16 : 13, color: p.faint),
                border: InputBorder.none,
                enabledBorder: InputBorder.none,
                focusedBorder: InputBorder.none,
              ),
            ),
          ),
        ],
      ),
    );
  }

  Widget? _quietNotice(BuildContext context) {
    final p = context.pai;
    if (_error != null) {
      return Text(
        _error!,
        key: const Key('docs-error'),
        style: TextStyle(fontSize: 13, color: p.red),
      );
    }
    if (_uploading) {
      return Row(
        key: const Key('docs-uploading'),
        children: [
          const SizedBox(width: 14, height: 14, child: CircularProgressIndicator(strokeWidth: 2)),
          const SizedBox(width: 8),
          Text('Uploading…', style: TextStyle(fontSize: 13, color: p.muted)),
        ],
      );
    }
    return null;
  }

  Widget _quietDesktop(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final shown = _quietShown;
    final selected = _quietSelected(shown);
    final notice = _quietNotice(context);
    return Scaffold(
      backgroundColor: d.base,
      body: SafeArea(
        bottom: false,
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Container(
              height: 52,
              padding: const EdgeInsets.symmetric(horizontal: 20),
              decoration: BoxDecoration(
                border: Border(bottom: BorderSide(color: d.hairline)),
              ),
              child: Row(
                children: [
                  Expanded(
                    child: Text(
                      'Documents',
                      style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: p.strong),
                    ),
                  ),
                  SizedBox(width: 220, child: _quietSearchBox(context, phone: false)),
                  const SizedBox(width: 10),
                  PaiPillButton(
                    key: const Key('upload-file'),
                    label: _uploading ? 'Uploading…' : 'Upload',
                    glyph: PaiGlyphs.upload,
                    radius: 8,
                    height: 30,
                    onPressed: _uploading ? null : _upload,
                  ),
                ],
              ),
            ),
            Expanded(
              child: Row(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  Expanded(
                    child: ListView(
                      padding: const EdgeInsets.fromLTRB(32, 32, 32, 32),
                      children: [
                        const PaiLargeTitle(
                          'Documents',
                          subtitle: 'Files you uploaded. PAI can read, summarize and answer questions about them.',
                        ),
                        const SizedBox(height: 16),
                        if (notice != null) Padding(padding: const EdgeInsets.only(bottom: 12), child: notice),
                        if (_loading)
                          const Padding(
                            padding: EdgeInsets.all(24),
                            child: Center(child: CircularProgressIndicator(strokeWidth: 2)),
                          )
                        else if (shown.isEmpty)
                          Text(
                            _docs.isEmpty ? 'No documents yet.' : 'No files match “${_quietSearch.text.trim()}”.',
                            key: const Key('docs-empty'),
                            style: TextStyle(fontSize: 13.5, color: p.muted),
                          )
                        else
                          _quietTable(context, shown, selected),
                        const SizedBox(height: 20),
                        _quietDropBox(context),
                      ],
                    ),
                  ),
                  if (selected != null)
                    Container(
                      width: 340,
                      decoration: BoxDecoration(
                        border: Border(left: BorderSide(color: d.hairline)),
                      ),
                      child: ListView(
                        key: ValueKey('doc-pane-${selected.id}'),
                        padding: const EdgeInsets.fromLTRB(22, 26, 22, 22),
                        children: _quietDetail(context, selected),
                      ),
                    ),
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _quietTable(BuildContext context, List<UploadedDoc> docs, UploadedDoc? selected) {
    final d = context.design;
    final p = context.pai;
    final head = TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: p.muted);
    return Container(
      decoration: BoxDecoration(
        color: d.grouped,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: d.hairline),
      ),
      clipBehavior: Clip.antiAlias,
      child: Column(
        children: [
          Container(
            height: 32,
            padding: const EdgeInsets.symmetric(horizontal: 14),
            decoration: BoxDecoration(
              border: Border(bottom: BorderSide(color: d.hairline)),
            ),
            child: Row(
              children: [
                Expanded(child: Text('Name', style: head)),
                SizedBox(
                  width: 90,
                  child: Text('Size', textAlign: TextAlign.right, style: head),
                ),
                const SizedBox(width: 24),
                SizedBox(width: 130, child: Text('Search', style: head)),
              ],
            ),
          ),
          for (var i = 0; i < docs.length; i++) ...[
            if (i > 0) Divider(height: 1, thickness: 1, indent: 54, color: d.hairline),
            _quietTableRow(context, docs[i], docs[i].id == selected?.id),
          ],
        ],
      ),
    );
  }

  Widget _quietTableRow(BuildContext context, UploadedDoc doc, bool selected) {
    final d = context.design;
    final p = context.pai;
    final (state, color) = _quietState(context, doc);
    return Material(
      color: selected ? d.selection : Colors.transparent,
      child: InkWell(
        key: Key('doc-${doc.id}'),
        onTap: () => _set(() => _quietSelectedId = doc.id),
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 11),
          child: Row(
            children: [
              _DocBadge(doc.filename),
              const SizedBox(width: 12),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      doc.filename,
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: TextStyle(fontSize: 14, fontWeight: FontWeight.w500, color: p.strong),
                    ),
                    if (doc.madeByPai) Text('Made by PAI', style: TextStyle(fontSize: 12, color: p.muted)),
                  ],
                ),
              ),
              SizedBox(
                width: 90,
                child: Text(
                  formatBytes(doc.size),
                  textAlign: TextAlign.right,
                  style: TextStyle(fontSize: 13, color: p.muted),
                ),
              ),
              const SizedBox(width: 24),
              SizedBox(
                width: 130,
                child: Row(
                  children: [
                    Container(
                      width: 6,
                      height: 6,
                      decoration: BoxDecoration(color: color, shape: BoxShape.circle),
                    ),
                    const SizedBox(width: 7),
                    Flexible(
                      child: Text(
                        state,
                        key: Key('state-${doc.id}'),
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(fontSize: 13, fontWeight: FontWeight.w500, color: color),
                      ),
                    ),
                  ],
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _quietDropBox(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    return InkWell(
      key: const Key('docs-drop'),
      borderRadius: BorderRadius.circular(12),
      onTap: _uploading ? null : _upload,
      child: CustomPaint(
        painter: _DashedBox(d.hairlineStrong),
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 22, vertical: 24),
          child: Row(
            children: [
              PaiIcon(PaiGlyphs.upload, size: 18, color: d.accentText),
              const SizedBox(width: 14),
              Expanded(
                child: Text(
                  'Drop files here to upload. Text, PDF, Word, Excel and CSV are read; programs are never stored.',
                  style: TextStyle(fontSize: 13.5, height: 1.35, color: p.muted),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }

  /// The file's head, facts and actions: beside the table on desktop, the page body on a phone.
  List<Widget> _quietDetail(BuildContext context, UploadedDoc doc) {
    final d = context.design;
    final p = context.pai;
    final phone = paiIsPhone(context);
    final busy = _busy.contains(doc.id);
    final (state, color) = _quietState(context, doc);
    final ask = widget.onAsk;
    String indexTrailing() => switch (doc.status) {
      'indexed' => 'Up to date',
      'stopped' => 'Index again',
      'failed' => 'Try again',
      _ => 'Not yet',
    };
    final facts = <(String, String)>[
      ('Size', formatBytes(doc.size)),
      ('Search', state),
      if (doc.hasIndex) ('Passages', '${doc.chunks}'),
    ];
    return [
      Row(
        children: [
          _DocBadge(doc.filename, size: 44),
          const SizedBox(width: 12),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  doc.filename,
                  key: const Key('doc-name'),
                  style: TextStyle(fontSize: 16, fontWeight: FontWeight.w700, color: p.strong),
                ),
                const SizedBox(height: 2),
                Text('${formatBytes(doc.size)} · $state', style: TextStyle(fontSize: 12.5, color: p.muted)),
              ],
            ),
          ),
        ],
      ),
      const SizedBox(height: 16),
      PaiGroup(
        background: phone ? null : d.raised,
        children: [
          for (final (k, v) in facts)
            PaiRow(
              title: k,
              trailing: Text(
                v,
                style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: k == 'Search' ? color : p.strong),
              ),
            ),
        ],
      ),
      if (doc.active) ...[
        const SizedBox(height: 10),
        ClipRRect(
          borderRadius: BorderRadius.circular(3),
          child: LinearProgressIndicator(
            key: Key('progress-${doc.id}'),
            value: doc.percent == null || doc.percent == 0 ? null : doc.percent! / 100,
            minHeight: 5,
          ),
        ),
      ],
      if (doc.error != null && doc.status != 'indexed') ...[
        const SizedBox(height: 10),
        Text(doc.error!, style: TextStyle(fontSize: 12.5, height: 1.4, color: p.red)),
      ],
      const SizedBox(height: 20),
      Padding(
        padding: const EdgeInsets.only(left: 4, bottom: 8),
        child: Text(
          'Actions',
          style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: p.muted),
        ),
      ),
      PaiGroup(
        background: phone ? null : d.raised,
        dividerIndent: 42,
        children: [
          PaiRow(
            key: Key('open-${doc.id}'),
            leading: PaiIcon(PaiGlyphs.eye, size: 16, color: d.accentText),
            title: 'Open',
            chevron: false,
            trailing: Text(
              previewKindFor(doc.filename) != null ? 'In PAI' : 'In its app',
              style: TextStyle(fontSize: 12.5, color: p.muted),
            ),
            onTap: busy ? null : () => unawaited(_openDoc(doc)),
          ),
          if (ask != null) ...[
            PaiRow(
              key: Key('ask-${doc.id}'),
              leading: PaiIcon(PaiGlyphs.assistant, size: 16, color: d.accentText),
              title: 'Ask about it',
              chevron: false,
              onTap: () => ask(doc, 'About ${doc.filename}: '),
            ),
            PaiRow(
              key: Key('summarize-${doc.id}'),
              leading: PaiIcon(PaiGlyphs.file, size: 16, color: d.accentText),
              title: 'Summarize',
              chevron: false,
              onTap: () => ask(doc, 'Summarize ${doc.filename}'),
            ),
          ],
          if (doc.active) ...[
            PaiRow(
              key: Key('stop-${doc.id}'),
              leading: PaiIcon(PaiGlyphs.stop, size: 16, color: d.accentText),
              title: 'Stop indexing',
              chevron: false,
              trailing: Text(state, style: TextStyle(fontSize: 12.5, color: p.muted)),
              onTap: busy ? null : () => _run(doc, () => widget.api.stop(doc.id), 'Could not stop indexing'),
            ),
            PaiRow(
              key: Key('cancel-${doc.id}'),
              leading: PaiIcon(PaiGlyphs.close, size: 16, color: d.accentText),
              title: 'Cancel indexing',
              chevron: false,
              onTap: busy ? null : () => _run(doc, () => widget.api.cancel(doc.id), 'Could not cancel indexing'),
            ),
          ] else
            PaiRow(
              key: Key('start-${doc.id}'),
              leading: PaiIcon(PaiGlyphs.search, size: 16, color: d.accentText),
              title: 'Index for search',
              chevron: false,
              trailing: Text(indexTrailing(), style: TextStyle(fontSize: 12.5, color: p.muted)),
              onTap: busy || !doc.canStart
                  ? null
                  : () => _run(doc, () => widget.api.start(doc.id), 'Could not start indexing'),
            ),
          if (doc.hasIndex)
            PaiRow(
              key: Key('unindex-${doc.id}'),
              leading: PaiIcon(PaiGlyphs.close, size: 16, color: d.accentText),
              title: 'Remove from the index',
              chevron: false,
              onTap: busy
                  ? null
                  : () => _run(doc, () => widget.api.unindex(doc.id), 'Could not remove it from the index'),
            ),
          PaiRow(
            key: Key('download-${doc.id}'),
            leading: PaiIcon(PaiGlyphs.arrowDown, size: 16, color: d.accentText),
            title: 'Download',
            chevron: false,
            onTap: busy ? null : () => unawaited(_download(doc)),
          ),
        ],
      ),
      const SizedBox(height: 18),
      SizedBox(
        height: phone ? 46 : 34,
        child: OutlinedButton(
          key: Key('delete-${doc.id}'),
          style: OutlinedButton.styleFrom(
            backgroundColor: d.raised,
            side: BorderSide(color: d.hairline),
            shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(phone ? 12 : 8)),
          ),
          onPressed: busy ? null : () => _delete(doc),
          child: Text(
            'Delete file',
            style: TextStyle(fontSize: phone ? 15 : 13, fontWeight: FontWeight.w600, color: p.red),
          ),
        ),
      ),
    ];
  }

  Widget _quietPhone(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final canPop = Navigator.of(context).canPop();
    final shown = _quietShown;
    final notice = _quietNotice(context);
    final first = shown.firstOrNull;
    final rest = shown.skip(1).toList();
    return Scaffold(
      backgroundColor: d.grouped,
      body: SafeArea(
        bottom: false,
        child: ListView(
          padding: const EdgeInsets.fromLTRB(20, 0, 20, 110),
          children: [
            Row(
              children: [
                if (canPop)
                  _QuietDocBack(label: 'More', keyName: 'docs-back', onTap: () => Navigator.of(context).maybePop())
                else
                  const SizedBox(height: 44),
                const Spacer(),
                Tooltip(
                  message: 'Upload a file',
                  child: InkResponse(
                    key: const Key('upload-file'),
                    radius: 22,
                    onTap: _uploading ? null : _upload,
                    child: SizedBox(
                      width: 44,
                      height: 44,
                      child: Center(child: PaiIcon(PaiGlyphs.upload, size: 21, color: d.accentText)),
                    ),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 14),
            const PaiLargeTitle('Documents'),
            const SizedBox(height: 18),
            _quietSearchBox(context, phone: true),
            const SizedBox(height: 16),
            if (notice != null) Padding(padding: const EdgeInsets.only(bottom: 12), child: notice),
            if (_loading)
              const Padding(
                padding: EdgeInsets.all(24),
                child: Center(child: CircularProgressIndicator(strokeWidth: 2)),
              )
            else if (first == null)
              Text(
                _docs.isEmpty
                    ? 'No documents yet. Upload one with the arrow above; PAI can then read and summarize it.'
                    : 'No files match “${_quietSearch.text.trim()}”.',
                key: const Key('docs-empty'),
                style: TextStyle(fontSize: 13.5, height: 1.45, color: p.muted),
              )
            else ...[
              _quietPhoneCard(context, first),
              if (rest.isNotEmpty) ...[
                Padding(
                  padding: const EdgeInsets.fromLTRB(16, 22, 16, 8),
                  child: Text(
                    'All files',
                    style: TextStyle(fontSize: 13, fontWeight: FontWeight.w500, color: p.muted),
                  ),
                ),
                PaiGroup(
                  children: [
                    for (final doc in rest)
                      PaiRow(
                        key: Key('doc-${doc.id}'),
                        leading: _DocBadge(doc.filename, glyph: true),
                        title: doc.filename,
                        strong: true,
                        subtitle: [
                          formatBytes(doc.size),
                          if (doc.madeByPai) 'made by PAI',
                          _quietState(context, doc).$1.toLowerCase(),
                        ].join(' · '),
                        trailing: doc.status == 'uploaded'
                            ? Container(
                                padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 3),
                                decoration: BoxDecoration(color: d.field, borderRadius: BorderRadius.circular(20)),
                                child: Text(
                                  'Not indexed',
                                  style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: p.muted),
                                ),
                              )
                            : null,
                        chevron: true,
                        onTap: () => _quietOpenPhone(doc),
                      ),
                  ],
                ),
              ],
            ],
          ],
        ),
      ),
    );
  }

  /// The newest file with its main actions (the board's top card).
  Widget _quietPhoneCard(BuildContext context, UploadedDoc doc) {
    final d = context.design;
    final p = context.pai;
    final ask = widget.onAsk;
    final busy = _busy.contains(doc.id);
    final actions = <(Key, PaiGlyph, String, VoidCallback?)>[
      (Key('open-${doc.id}'), PaiGlyphs.eye, 'Open', busy ? null : () => unawaited(_openDoc(doc))),
      if (ask != null) ...[
        (Key('ask-${doc.id}'), PaiGlyphs.assistant, 'Ask', () => ask(doc, 'About ${doc.filename}: ')),
        (Key('summarize-${doc.id}'), PaiGlyphs.file, 'Summarize', () => ask(doc, 'Summarize ${doc.filename}')),
      ],
      (Key('download-${doc.id}'), PaiGlyphs.arrowDown, 'Download', busy ? null : () => unawaited(_download(doc))),
      if (doc.canStart)
        (
          Key('start-${doc.id}'),
          PaiGlyphs.search,
          'Index',
          busy ? null : () => _run(doc, () => widget.api.start(doc.id), 'Could not start indexing'),
        ),
      (Key('more-${doc.id}'), PaiGlyphs.more, 'More', () => _quietOpenPhone(doc)),
    ].take(3).toList();
    final (state, _) = _quietState(context, doc);
    return Container(
      key: Key('doc-${doc.id}'),
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: d.raised,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: d.hairline),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          InkWell(
            onTap: () => _quietOpenPhone(doc),
            child: Row(
              children: [
                _DocBadge(doc.filename, size: 40, glyph: true),
                const SizedBox(width: 12),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        doc.filename,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(fontSize: 17, fontWeight: FontWeight.w600, color: p.strong),
                      ),
                      Text(
                        '${formatBytes(doc.size)} · ${state.toLowerCase()}',
                        style: TextStyle(fontSize: 13, color: p.muted),
                      ),
                    ],
                  ),
                ),
              ],
            ),
          ),
          const SizedBox(height: 12),
          Row(
            children: [
              for (var i = 0; i < actions.length; i++) ...[
                if (i > 0) const SizedBox(width: 8),
                Expanded(
                  child: Material(
                    color: d.field,
                    borderRadius: BorderRadius.circular(10),
                    child: InkWell(
                      key: actions[i].$1,
                      borderRadius: BorderRadius.circular(10),
                      onTap: actions[i].$4,
                      child: Padding(
                        padding: const EdgeInsets.symmetric(vertical: 10),
                        child: Column(
                          children: [
                            PaiIcon(actions[i].$2, size: 17, color: d.accentText),
                            const SizedBox(height: 5),
                            Text(
                              actions[i].$3,
                              style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: p.strong),
                            ),
                          ],
                        ),
                      ),
                    ),
                  ),
                ),
              ],
            ],
          ),
        ],
      ),
    );
  }
}

/// A phone file page: back to Documents and the same head, facts and actions as the desktop pane. It reads the
/// screen's state, so indexing progress and a delete show here as they happen.
class _QuietDocPage extends StatefulWidget {
  const _QuietDocPage({required this.state, required this.docId});
  final _DocumentsScreenState state;
  final String docId;

  @override
  State<_QuietDocPage> createState() => _QuietDocPageState();
}

class _QuietDocPageState extends State<_QuietDocPage> {
  Timer? _tick;

  @override
  void initState() {
    super.initState();
    // The screen's own poll updates its list; repaint this page with it.
    _tick = Timer.periodic(const Duration(milliseconds: 500), (_) {
      if (mounted) setState(() {});
    });
  }

  @override
  void dispose() {
    _tick?.cancel();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final s = widget.state;
    final doc = s._docs.where((d) => d.id == widget.docId).firstOrNull;
    return Scaffold(
      backgroundColor: context.design.grouped,
      body: SafeArea(
        bottom: false,
        child: ListView(
          padding: const EdgeInsets.fromLTRB(20, 0, 20, 40),
          children: [
            Align(
              alignment: Alignment.centerLeft,
              child: _QuietDocBack(
                label: 'Documents',
                keyName: 'doc-back',
                onTap: () => Navigator.of(context).maybePop(),
              ),
            ),
            const SizedBox(height: 8),
            if (doc == null)
              Text('This file was deleted.', style: TextStyle(fontSize: 14, color: context.pai.muted))
            else
              ...s._quietDetail(context, doc),
          ],
        ),
      ),
    );
  }
}

class _QuietDocBack extends StatelessWidget {
  const _QuietDocBack({required this.label, required this.keyName, required this.onTap});
  final String label;
  final String keyName;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    return Semantics(
      button: true,
      label: 'Back to $label',
      excludeSemantics: true,
      child: InkWell(
        key: Key(keyName),
        borderRadius: BorderRadius.circular(8),
        onTap: onTap,
        child: SizedBox(
          height: 44,
          child: Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              PaiIcon(PaiGlyphs.chevronLeft, size: 22, color: d.accentText, strokeWidth: 2.2),
              const SizedBox(width: 2),
              Text(
                label,
                style: TextStyle(fontSize: 16, fontWeight: FontWeight.w500, color: d.accentText),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class _DashedBox extends CustomPainter {
  _DashedBox(this.color);
  final Color color;

  @override
  void paint(Canvas canvas, Size size) {
    final paint = Paint()
      ..color = color
      ..style = PaintingStyle.stroke
      ..strokeWidth = 1;
    final path = Path()..addRRect(RRect.fromRectAndRadius(Offset.zero & size, const Radius.circular(12)));
    for (final m in path.computeMetrics()) {
      for (var d = 0.0; d < m.length; d += 7) {
        canvas.drawPath(m.extractPath(d, d + 4), paint);
      }
    }
  }

  @override
  bool shouldRepaint(_DashedBox old) => old.color != color;
}
