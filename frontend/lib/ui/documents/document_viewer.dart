import 'package:flutter/material.dart';

import '../../documents/document_view.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';
import '../widgets/markdown/markdown_message.dart';
import '../widgets/markdown/markdown_safety.dart' show MarkdownLimits;
import '../widgets/pai/pai.dart';

/// A document shown inside the app (PAI-FE-015): text, Markdown (rendered safely: no raw HTML, links confirmed,
/// remote pictures only on tap), a CSV/TSV table or a picture. The header offers "Open in another app" (when the
/// type may be handed out) and Download. Renders in both looks.
class DocumentViewer extends StatelessWidget {
  const DocumentViewer({
    super.key,
    required this.filename,
    required this.preview,
    this.onOpenOutside,
    this.onDownload,
  });

  final String filename;
  final DocPreview preview;

  /// Hands the file to the device's app for its type; null hides the action.
  final VoidCallback? onOpenOutside;

  /// Saves a copy on the device; null hides the action.
  final VoidCallback? onDownload;

  @override
  Widget build(BuildContext context) {
    final body = _ViewerBody(preview: preview);
    if (context.design.brackets) {
      return HudScaffold(
        appBar: HudAppBar(
          title: filename,
          actions: [
            if (onOpenOutside != null)
              HudIconButton(
                key: const Key('viewer-open-outside'),
                tooltip: 'Open in another app',
                icon: Icons.open_in_new,
                onPressed: onOpenOutside,
              ),
            if (onDownload != null)
              HudIconButton(
                key: const Key('viewer-download'),
                tooltip: 'Download',
                icon: Icons.download,
                onPressed: onDownload,
              ),
          ],
        ),
        body: body,
      );
    }
    final d = context.design;
    final p = context.pai;
    Widget action(Key key, PaiGlyph glyph, String tip, VoidCallback onTap) => Tooltip(
      message: tip,
      child: InkResponse(
        key: key,
        radius: 22,
        onTap: onTap,
        child: SizedBox(
          width: 44,
          height: 44,
          child: Center(child: PaiIcon(glyph, size: 19, color: d.accentText)),
        ),
      ),
    );
    return Scaffold(
      backgroundColor: d.base,
      body: SafeArea(
        bottom: false,
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Container(
              padding: const EdgeInsets.symmetric(horizontal: 8),
              decoration: BoxDecoration(
                border: Border(bottom: BorderSide(color: d.hairline)),
              ),
              child: Row(
                children: [
                  Semantics(
                    button: true,
                    label: 'Back to Documents',
                    excludeSemantics: true,
                    child: InkResponse(
                      key: const Key('viewer-back'),
                      radius: 22,
                      onTap: () => Navigator.of(context).maybePop(),
                      child: SizedBox(
                        width: 44,
                        height: 44,
                        child: Center(
                          child: PaiIcon(PaiGlyphs.chevronLeft, size: 22, color: d.accentText, strokeWidth: 2.2),
                        ),
                      ),
                    ),
                  ),
                  Expanded(
                    child: Text(
                      filename,
                      key: const Key('viewer-title'),
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: p.strong),
                    ),
                  ),
                  if (onOpenOutside != null)
                    action(
                      const Key('viewer-open-outside'),
                      PaiGlyphs.arrowUpRight,
                      'Open in another app',
                      onOpenOutside!,
                    ),
                  if (onDownload != null)
                    action(const Key('viewer-download'), PaiGlyphs.arrowDown, 'Download', onDownload!),
                ],
              ),
            ),
            Expanded(child: body),
          ],
        ),
      ),
    );
  }
}

class _ViewerBody extends StatelessWidget {
  const _ViewerBody({required this.preview});
  final DocPreview preview;

  @override
  Widget build(BuildContext context) => switch (preview) {
    final TextPreview t => _text(context, t),
    final TablePreview t => _table(context, t),
    final ImagePreview i => _image(context, i),
  };

  Widget _note(BuildContext context, String text) => Padding(
    padding: const EdgeInsets.fromLTRB(16, 10, 16, 0),
    child: Text(
      text,
      key: const Key('viewer-note'),
      style: TextStyle(fontSize: 12.5, height: 1.35, color: context.pai.muted),
    ),
  );

  Widget _text(BuildContext context, TextPreview t) {
    final p = context.pai;
    final cut = t.truncated
        ? 'Showing the first ${_count(t.text.length)} of ${_count(t.totalChars)} characters. '
              'Open it in another app or download it for the rest.'
        : null;
    if (t.text.trim().isEmpty) {
      return Center(
        child: Text('This file is empty.', key: const Key('viewer-empty'), style: TextStyle(color: p.muted)),
      );
    }
    return ListView(
      key: const Key('viewer-scroll'),
      padding: const EdgeInsets.only(bottom: 32),
      children: [
        if (cut != null) _note(context, cut),
        Padding(
          padding: const EdgeInsets.fromLTRB(16, 14, 16, 0),
          child: t.markdown
              ? MarkdownMessage(
                  key: const Key('viewer-markdown'),
                  data: t.text,
                  limits: const MarkdownLimits(maxChars: kPreviewMaxTextChars),
                )
              : SelectableText(t.text, key: const Key('viewer-text'), style: p.mono(size: 13, strong: true)),
        ),
      ],
    );
  }

  Widget _table(BuildContext context, TablePreview t) {
    final p = context.pai;
    final d = context.design;
    if (t.rows.isEmpty) {
      return Center(
        child: Text('This table is empty.', key: const Key('viewer-empty'), style: TextStyle(color: p.muted)),
      );
    }
    const colWidth = 168.0;
    final cols = t.rows.fold<int>(0, (m, r) => r.length > m ? r.length : m);
    final header = t.rows.first;
    final body = t.rows.skip(1).toList();
    final notes = [
      if (t.rowsCut) 'Showing the first ${_count(body.length)} of ${_count(t.totalRows - 1)} rows.',
      if (t.columnsCut) 'Showing the first $kPreviewMaxTableCols columns.',
    ];
    Widget row(List<String> cells, {bool head = false}) => Row(
      children: [
        for (var c = 0; c < cols; c++)
          Container(
            width: colWidth,
            padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
            decoration: BoxDecoration(
              border: Border(
                right: BorderSide(color: d.hairline),
                bottom: BorderSide(color: d.hairline),
              ),
            ),
            child: Text(
              c < cells.length ? cells[c] : '',
              maxLines: head ? 2 : 3,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(
                fontSize: 13,
                fontWeight: head ? FontWeight.w600 : FontWeight.w400,
                color: head ? p.strong : p.strong.withValues(alpha: 0.9),
              ),
            ),
          ),
      ],
    );
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        if (notes.isNotEmpty) _note(context, '${notes.join(' ')} Open it in another app or download it for the rest.'),
        Expanded(
          child: Padding(
            padding: const EdgeInsets.fromLTRB(16, 12, 16, 16),
            child: SingleChildScrollView(
              scrollDirection: Axis.horizontal,
              child: SizedBox(
                width: cols * colWidth,
                child: Column(
                  key: const Key('viewer-table'),
                  children: [
                    Container(color: d.raised, child: row(header, head: true)),
                    Expanded(
                      child: ListView.builder(
                        itemCount: body.length,
                        itemBuilder: (_, i) => row(body[i]),
                      ),
                    ),
                  ],
                ),
              ),
            ),
          ),
        ),
      ],
    );
  }

  Widget _image(BuildContext context, ImagePreview i) => InteractiveViewer(
    maxScale: 8,
    child: Center(
      child: Image.memory(
        i.bytes,
        key: const Key('viewer-image'),
        fit: BoxFit.contain,
        errorBuilder: (context, _, _) => Text(
          'This picture cannot be shown here. Open it in another app.',
          key: const Key('viewer-bad-image'),
          style: TextStyle(color: context.pai.muted),
        ),
      ),
    ),
  );

  static String _count(int n) {
    final s = n.toString();
    final b = StringBuffer();
    for (var i = 0; i < s.length; i++) {
      if (i > 0 && (s.length - i) % 3 == 0) b.write(',');
      b.write(s[i]);
    }
    return b.toString();
  }
}
