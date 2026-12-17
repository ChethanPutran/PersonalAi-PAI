import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../theme/theme.dart';
import '../widgets/pai/pai.dart';
import 'pai_search.dart';

/// The quiet look's search (design PAI-FE-011, boards Search / PhoneSearch). Desktop: drawn over the content area
/// beside the sidebar, a 44 px field ("Esc to close") above results grouped as Tasks, Notes, Files, Devices; up and
/// down move the highlight, Enter opens it, Esc closes. Phone: a full page with a field and Cancel.
class QuietSearchView extends StatefulWidget {
  const QuietSearchView({
    super.key,
    required this.search,
    required this.onClose,
    this.initialQuery = '',
    this.autofocus = true,
  });

  /// Puts the caret in the field when it opens (off only for pictures in tests).
  final bool autofocus;

  final PaiSearch search;

  /// Closes the search (Esc, Cancel, or after a result was opened).
  final VoidCallback onClose;
  final String initialQuery;

  /// Opens the phone's search page over the whole app.
  static Future<void> open(BuildContext context, PaiSearch search) => Navigator.of(context, rootNavigator: true).push(
    MaterialPageRoute<void>(
      builder: (ctx) => QuietSearchView(search: search, onClose: () => Navigator.of(ctx).pop()),
    ),
  );

  @override
  State<QuietSearchView> createState() => _QuietSearchViewState();
}

class _QuietSearchViewState extends State<QuietSearchView> {
  late final _controller = TextEditingController(text: widget.initialQuery);
  final _focus = FocusNode(debugLabel: 'search');
  List<PaiSearchResult> _results = const [];
  int _highlight = 0;

  /// The highlight shows once the arrows were used (the board's list has none to begin with).
  bool _navigated = false;
  bool _ready = false;

  @override
  void initState() {
    super.initState();
    _controller.addListener(_update);
    widget.search.prepare().whenComplete(() {
      if (!mounted) return;
      _ready = true;
      _update();
    });
    _update();
  }

  @override
  void dispose() {
    _controller.dispose();
    _focus.dispose();
    super.dispose();
  }

  void _update() => setState(() {
    _results = widget.search.query(_controller.text);
    _highlight = _highlight.clamp(0, _results.isEmpty ? 0 : _results.length - 1);
  });

  void _open(PaiSearchResult r) {
    widget.onClose();
    widget.search.onOpen(r);
  }

  KeyEventResult _onKey(FocusNode _, KeyEvent e) {
    if (e is! KeyDownEvent && e is! KeyRepeatEvent) return KeyEventResult.ignored;
    final k = e.logicalKey;
    if (k == LogicalKeyboardKey.escape) {
      widget.onClose();
      return KeyEventResult.handled;
    }
    if (_results.isEmpty) return KeyEventResult.ignored;
    if (k == LogicalKeyboardKey.arrowDown) {
      setState(() {
        _highlight = _navigated ? (_highlight + 1) % _results.length : 0;
        _navigated = true;
      });
      return KeyEventResult.handled;
    }
    if (k == LogicalKeyboardKey.arrowUp) {
      setState(() {
        _highlight = (_highlight - 1 + _results.length) % _results.length;
        _navigated = true;
      });
      return KeyEventResult.handled;
    }
    return KeyEventResult.ignored;
  }

  @override
  Widget build(BuildContext context) {
    final phone = paiIsPhone(context);
    final d = context.design;
    final p = context.pai;
    final field = TextField(
      key: const Key('search-field'),
      controller: _controller,
      focusNode: _focus,
      autofocus: widget.autofocus,
      textInputAction: TextInputAction.search,
      onSubmitted: (_) {
        if (_results.isNotEmpty) _open(_results[_highlight]);
      },
      style: TextStyle(fontSize: 16, height: 1.2, color: p.strong),
      cursorHeight: 18,
      decoration: InputDecoration(
        isCollapsed: true,
        contentPadding: EdgeInsets.zero,
        filled: false,
        border: InputBorder.none,
        enabledBorder: InputBorder.none,
        focusedBorder: InputBorder.none,
        hintText: 'Search tasks, notes, files and devices',
        hintStyle: TextStyle(fontSize: 16, color: p.faint),
      ),
    );
    final box = Container(
      height: 44,
      padding: EdgeInsets.symmetric(horizontal: phone ? 12 : 14),
      decoration: BoxDecoration(
        color: phone ? d.field : d.raised,
        borderRadius: BorderRadius.circular(12),
        border: phone ? null : Border.all(color: d.hairline),
        boxShadow: phone ? null : d.cardShadow,
      ),
      child: Row(
        children: [
          PaiIcon(PaiGlyphs.search, size: 18, color: p.muted),
          SizedBox(width: phone ? 8 : 10),
          Expanded(child: field),
          if (!phone) ...[
            const SizedBox(width: 10),
            ExcludeSemantics(
              child: Text('Esc to close', style: TextStyle(fontSize: 12, color: p.muted)),
            ),
          ],
        ],
      ),
    );
    final header = phone
        ? Row(
            children: [
              Expanded(child: box),
              const SizedBox(width: 12),
              Semantics(
                button: true,
                child: InkWell(
                  key: const Key('search-cancel'),
                  onTap: widget.onClose,
                  borderRadius: BorderRadius.circular(8),
                  child: SizedBox(
                    height: 44,
                    child: Center(
                      widthFactor: 1,
                      child: Text('Cancel', style: TextStyle(fontSize: 16, color: d.accentText)),
                    ),
                  ),
                ),
              ),
            ],
          )
        : box;

    final children = <Widget>[header];
    final q = _controller.text.trim();
    if (q.isEmpty) {
      children.add(_note(context, 'Type to look through your tasks, notes, files and devices.'));
    } else if (_results.isEmpty) {
      children.add(
        _note(context, _ready ? 'Nothing matches "$q".' : 'Searching…', key: const Key('search-no-results')),
      );
    } else {
      var i = 0;
      for (final kind in PaiSearchKind.values) {
        final group = [
          for (final r in _results)
            if (r.kind == kind) r,
        ];
        if (group.isEmpty) continue;
        final rows = <Widget>[];
        for (final r in group) {
          final index = i++;
          rows.add(
            _ResultRow(result: r, highlighted: !phone && _navigated && index == _highlight, onTap: () => _open(r)),
          );
        }
        children.add(
          Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Padding(
                padding: EdgeInsets.only(left: phone ? 16 : 4, bottom: phone ? 8 : 6),
                child: Semantics(
                  header: true,
                  child: Text(
                    paiSearchGroupTitle(kind),
                    style: TextStyle(
                      fontSize: phone ? 13 : 12,
                      fontWeight: phone ? FontWeight.w500 : FontWeight.w600,
                      color: p.muted,
                    ),
                  ),
                ),
              ),
              PaiGroup(background: d.raised, dividerIndent: phone ? 58 : 56, children: rows),
            ],
          ),
        );
      }
    }

    final list = Focus(
      onKeyEvent: _onKey,
      child: ListView(
        key: const Key('search-view'),
        padding: phone
            ? EdgeInsets.fromLTRB(20, 24 + MediaQuery.paddingOf(context).top, 20, 28)
            : const EdgeInsets.fromLTRB(40, 48, 40, 32),
        children: [
          Center(
            child: ConstrainedBox(
              constraints: BoxConstraints(maxWidth: phone ? double.infinity : 640),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  for (var j = 0; j < children.length; j++) ...[
                    if (j > 0) SizedBox(height: phone ? 18 : 20),
                    children[j],
                  ],
                ],
              ),
            ),
          ),
        ],
      ),
    );
    return Material(color: phone ? d.grouped : d.base, child: list);
  }

  Widget _note(BuildContext context, String text, {Key? key}) => Padding(
    key: key,
    padding: const EdgeInsets.symmetric(horizontal: 4),
    child: Text(text, style: TextStyle(fontSize: 14, color: context.pai.muted)),
  );
}

/// A result: coloured tile, title (semibold), what it is, a chevron.
class _ResultRow extends StatelessWidget {
  const _ResultRow({required this.result, required this.highlighted, required this.onTap});
  final PaiSearchResult result;
  final bool highlighted;
  final VoidCallback onTap;

  static (PaiGlyph, Color) _tile(PaiSearchKind kind) => switch (kind) {
    PaiSearchKind.task => (PaiGlyphs.activity, PaiTileColors.blue),
    PaiSearchKind.note => (PaiGlyphs.note, const Color(0xFFCA8A04)),
    PaiSearchKind.file => (PaiGlyphs.folder, PaiTileColors.blue),
    PaiSearchKind.device => (PaiGlyphs.laptop, PaiTileColors.grey),
    PaiSearchKind.page => (PaiGlyphs.arrowUpRight, PaiTileColors.indigo),
    PaiSearchKind.deviceFiles => (PaiGlyphs.search, PaiTileColors.teal),
  };

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final phone = paiIsPhone(context);
    final (glyph, color) = _tile(result.kind);
    return Semantics(
      button: true,
      selected: highlighted,
      child: Material(
        color: highlighted ? d.selection : Colors.transparent,
        child: InkWell(
          key: Key('search-result-${result.kind.name}-${result.id}'),
          onTap: onTap,
          hoverColor: d.field,
          child: ConstrainedBox(
            constraints: BoxConstraints(minHeight: phone ? 56 : 0),
            child: Padding(
              padding: phone
                  ? const EdgeInsets.symmetric(horizontal: 14, vertical: 10)
                  : const EdgeInsets.symmetric(horizontal: 16, vertical: 9),
              child: Row(
                children: [
                  PaiTile(glyph, color: color, size: phone ? 32 : 28),
                  const SizedBox(width: 12),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          result.title,
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          style: TextStyle(
                            fontSize: phone ? 15 : 14,
                            height: 1.21,
                            fontWeight: FontWeight.w600,
                            color: p.strong,
                          ),
                        ),
                        Text(
                          result.subtitle,
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          style: TextStyle(fontSize: phone ? 13 : 12.5, height: 1.21, color: p.muted),
                        ),
                      ],
                    ),
                  ),
                  const SizedBox(width: 12),
                  PaiIcon(PaiGlyphs.chevronRight, size: 14, color: p.faint),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }
}
