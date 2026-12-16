part of 'notes_screen.dart';

// The quiet look's Notes (boards Notes and PhoneNotes, PAI-FE-011). Desktop: the list (search, tag chips, title, time
// and a two-line preview) beside the open note, which is edited in place and saved a moment after the last keystroke.
// Phone: a large-title list of tiles; a note opens as its own page in the tab. Creating, saving and deleting go
// through the same NotesApi calls as the HUD screen (create stays the HUD's form, a dialog).

/// "10:24" today, "Yesterday", a weekday this week, else "12 Dec".
String quietNoteWhen(DateTime? t) {
  if (t == null) return '';
  final l = t.toLocal();
  final now = PaiClock.now();
  final today = DateTime(now.year, now.month, now.day);
  final day = DateTime(l.year, l.month, l.day);
  final days = today.difference(day).inDays;
  String two(int n) => n.toString().padLeft(2, '0');
  if (days <= 0) return '${two(l.hour)}:${two(l.minute)}';
  if (days == 1) return 'Yesterday';
  const weekdays = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
  if (days < 7) return weekdays[l.weekday - 1];
  const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  return '${l.day} ${months[l.month - 1]}';
}

const _noteTileColors = [
  PaiTileColors.orange,
  PaiTileColors.blue,
  PaiTileColors.teal,
  PaiTileColors.pink,
  PaiTileColors.grey,
];

/// A grey search field with a magnifier (the boards' `.search`).
Widget _quietSearchField(
  BuildContext context, {
  required Key key,
  required TextEditingController controller,
  required ValueChanged<String> onChanged,
  required String hint,
  required bool phone,
}) {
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
            key: key,
            controller: controller,
            onChanged: onChanged,
            textAlignVertical: TextAlignVertical.center,
            style: TextStyle(fontSize: phone ? 16 : 13, color: p.strong),
            decoration: InputDecoration(
              isDense: true,
              contentPadding: EdgeInsets.zero,
              filled: false,
              hintText: hint,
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

/// One filter chip: accent when selected on desktop, the strong colour on phones (as the boards draw them).
Widget _quietChip(
  BuildContext context, {
  required Key key,
  required String label,
  required bool selected,
  required VoidCallback onTap,
}) {
  final d = context.design;
  final p = context.pai;
  final phone = paiIsPhone(context);
  final bg = selected ? (phone ? p.strong : d.accent) : d.field;
  final fg = selected ? (phone ? d.base : d.onAccent) : p.strong;
  return Semantics(
    button: true,
    selected: selected,
    child: InkWell(
      key: key,
      borderRadius: BorderRadius.circular(20),
      onTap: onTap,
      child: Container(
        padding: EdgeInsets.symmetric(horizontal: phone ? 14 : 10, vertical: phone ? 8 : 4),
        decoration: BoxDecoration(color: bg, borderRadius: BorderRadius.circular(20)),
        child: Text(
          label,
          style: TextStyle(fontSize: phone ? 15 : 12.5, fontWeight: FontWeight.w500, color: fg),
        ),
      ),
    ),
  );
}

extension _QuietNotes on _NotesScreenState {
  NoteView? get _quietSelected {
    if (_notes.isEmpty) return null;
    return _notes.where((n) => n.id == _quietSelectedId).firstOrNull ?? _notes.first;
  }

  /// A note saved from the editor replaces its row without reloading the list (the order stays while typing).
  void _replaceNote(NoteView n) => _set(() => _notes = [for (final x in _notes) x.id == n.id ? n : x]);

  Future<void> _quietDelete(NoteView n) async {
    final before = _notes.length;
    await _delete(n);
    if (mounted && _notes.length < before) _set(() => _quietSelectedId = null);
  }

  void _quietShare(NoteView n) {
    unawaited(Clipboard.setData(ClipboardData(text: n.body.isEmpty ? n.title : '${n.title}\n\n${n.body}')));
    _snack('Note copied');
  }

  Future<void> _openPhoneNote(NoteView n) async {
    await Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => _QuietNotePage(
          note: n,
          api: widget.api,
          saveDelay: widget.saveDelay,
          parseTags: _parseTags,
          onSaved: _replaceNote,
          onDelete: (x) async {
            final before = _notes.length;
            await _delete(x);
            return _notes.length < before;
          },
          onShare: _quietShare,
        ),
      ),
    );
    if (mounted) await _load();
  }

  Widget _quietBuild(BuildContext context) {
    final d = context.design;
    final phone = paiIsPhone(context);
    if (phone) return _quietPhone(context);
    final selected = _quietSelected;
    return Scaffold(
      backgroundColor: d.base,
      body: SafeArea(
        bottom: false,
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Container(
              width: 320,
              decoration: BoxDecoration(
                color: d.grouped,
                border: Border(right: BorderSide(color: d.hairline)),
              ),
              child: _quietList(context, selected),
            ),
            Expanded(
              child: selected == null
                  ? Center(
                      child: Text(
                        _loaded ? 'Pick a note, or write a new one.' : '',
                        style: TextStyle(fontSize: 13.5, color: context.pai.muted),
                      ),
                    )
                  : _QuietNoteEditor(
                      key: ValueKey('note-editor-${selected.id}'),
                      note: selected,
                      api: widget.api,
                      saveDelay: widget.saveDelay,
                      parseTags: _parseTags,
                      onSaved: _replaceNote,
                      header: (status) => Container(
                        height: 52,
                        padding: const EdgeInsets.symmetric(horizontal: 20),
                        decoration: BoxDecoration(
                          border: Border(bottom: BorderSide(color: d.hairline)),
                        ),
                        child: Row(
                          children: [
                            Expanded(child: status),
                            PaiIconButton(
                              key: const Key('note-share'),
                              glyph: PaiGlyphs.upload,
                              tooltip: 'Copy the note',
                              onPressed: () => _quietShare(selected),
                            ),
                            const SizedBox(width: 4),
                            _QuietTrash(onPressed: () => unawaited(_quietDelete(selected))),
                          ],
                        ),
                      ),
                    ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _quietChips(BuildContext context) {
    final tags = _allTags.toList()..sort();
    if (tags.isEmpty) return const SizedBox.shrink();
    return SingleChildScrollView(
      scrollDirection: Axis.horizontal,
      child: Row(
        children: [
          _quietChip(
            context,
            key: const Key('tag-all'),
            label: 'All',
            selected: _tag.isEmpty,
            onTap: () {
              if (_tag.isNotEmpty) _pickTag(_tag);
            },
          ),
          for (final t in tags) ...[
            const SizedBox(width: 6),
            _quietChip(context, key: Key('tag-$t'), label: t, selected: _tag == t, onTap: () => _pickTag(t)),
          ],
        ],
      ),
    );
  }

  Widget? _quietMessage(BuildContext context) {
    final p = context.pai;
    if (_error != null) {
      return Text(
        _error!,
        key: const Key('notes-error'),
        style: TextStyle(fontSize: 13, color: p.red),
      );
    }
    if (_loaded && _notes.isEmpty) {
      final filtering = _search.text.trim().isNotEmpty || _tag.isNotEmpty;
      return Text(
        filtering
            ? 'No notes match. Try a different word or tag.'
            : 'No notes yet. Write one with +, or ask PAI: “save a note: call the dentist on Friday”.',
        key: const Key('notes-empty'),
        style: TextStyle(fontSize: 13, height: 1.45, color: p.muted),
      );
    }
    return null;
  }

  Widget _quietList(BuildContext context, NoteView? selected) {
    final d = context.design;
    final p = context.pai;
    final message = _quietMessage(context);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Container(
          height: 52,
          padding: const EdgeInsets.only(left: 20, right: 12),
          decoration: BoxDecoration(
            border: Border(bottom: BorderSide(color: d.hairline)),
          ),
          child: Row(
            children: [
              Expanded(
                child: Text(
                  'Notes',
                  style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: p.strong),
                ),
              ),
              Text(
                _notes.length == 1 ? '1 note' : '${_notes.length} notes',
                key: const Key('notes-count'),
                style: TextStyle(fontSize: 12.5, color: p.muted),
              ),
              const SizedBox(width: 6),
              PaiIconButton(key: const Key('notes-add'), glyph: PaiGlyphs.edit, tooltip: 'New note', onPressed: _edit),
            ],
          ),
        ),
        Padding(
          padding: const EdgeInsets.fromLTRB(14, 12, 14, 8),
          child: _quietSearchField(
            context,
            key: const Key('notes-search'),
            controller: _search,
            onChanged: _onSearch,
            hint: 'Search your notes',
            phone: false,
          ),
        ),
        Padding(padding: const EdgeInsets.fromLTRB(14, 0, 14, 8), child: _quietChips(context)),
        Expanded(
          child: ListView(
            padding: const EdgeInsets.fromLTRB(10, 2, 10, 20),
            children: [
              if (message != null) Padding(padding: const EdgeInsets.all(10), child: message),
              for (final n in _notes) _quietListRow(context, n, n.id == selected?.id),
            ],
          ),
        ),
      ],
    );
  }

  Widget _quietListRow(BuildContext context, NoteView n, bool selected) {
    final d = context.design;
    final p = context.pai;
    return Padding(
      padding: const EdgeInsets.only(bottom: 2),
      child: Material(
        color: selected ? d.selection : Colors.transparent,
        borderRadius: BorderRadius.circular(8),
        child: InkWell(
          key: Key('note-${n.id}'),
          borderRadius: BorderRadius.circular(8),
          onTap: () => _set(() => _quietSelectedId = n.id),
          child: Padding(
            padding: const EdgeInsets.fromLTRB(12, 9, 12, 10),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Row(
                  children: [
                    Expanded(
                      child: Text(
                        n.title,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(fontSize: 14, fontWeight: FontWeight.w600, color: p.strong),
                      ),
                    ),
                    const SizedBox(width: 8),
                    Text(quietNoteWhen(n.updatedAt), style: TextStyle(fontSize: 12, color: p.muted)),
                  ],
                ),
                if (n.body.isNotEmpty) ...[
                  const SizedBox(height: 3),
                  Text(
                    n.body.replaceAll(RegExp(r'\s*\n+\s*'), ' '),
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(fontSize: 12.5, height: 1.4, color: p.muted),
                  ),
                ],
              ],
            ),
          ),
        ),
      ),
    );
  }

  Widget _quietPhone(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final canPop = Navigator.of(context).canPop();
    final message = _quietMessage(context);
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
                  _QuietBack(label: 'More', keyName: 'notes-back', onTap: () => Navigator.of(context).maybePop())
                else
                  const SizedBox(height: 44),
                const Spacer(),
                PaiIconButton(
                  key: const Key('notes-add'),
                  glyph: PaiGlyphs.plus,
                  tooltip: 'New note',
                  onPressed: _edit,
                ),
              ],
            ),
            const SizedBox(height: 14),
            const PaiLargeTitle('Notes'),
            const SizedBox(height: 18),
            _quietSearchField(
              context,
              key: const Key('notes-search'),
              controller: _search,
              onChanged: _onSearch,
              hint: 'Search your notes',
              phone: true,
            ),
            const SizedBox(height: 12),
            _quietChips(context),
            const SizedBox(height: 14),
            if (message != null) Padding(padding: const EdgeInsets.only(bottom: 12), child: message),
            if (_notes.isNotEmpty)
              PaiGroup(
                children: [
                  for (var i = 0; i < _notes.length; i++)
                    PaiRow(
                      key: Key('note-${_notes[i].id}'),
                      leading: PaiTile(PaiGlyphs.file, color: _noteTileColors[i % _noteTileColors.length]),
                      title: _notes[i].title,
                      subtitle: [
                        quietNoteWhen(_notes[i].updatedAt),
                        if (_notes[i].body.isNotEmpty) _notes[i].body.replaceAll(RegExp(r'\s*\n+\s*'), ' '),
                      ].where((s) => s.isNotEmpty).join(' · '),
                      chevron: true,
                      onTap: () => unawaited(_openPhoneNote(_notes[i])),
                    ),
                ],
              ),
            if (_notes.isNotEmpty)
              Padding(
                padding: const EdgeInsets.fromLTRB(16, 10, 16, 0),
                child: Text(
                  '${_notes.length == 1 ? '1 note' : '${_notes.length} notes'}. '
                  'PAI can also read and write these when you ask it in Assistant.',
                  key: const Key('notes-count'),
                  style: TextStyle(fontSize: 13, height: 1.45, color: p.muted),
                ),
              ),
          ],
        ),
      ),
    );
  }
}

/// The accent "< label" link the boards put top left.
class _QuietBack extends StatelessWidget {
  const _QuietBack({required this.label, required this.keyName, required this.onTap});
  final String label;
  final String keyName;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final phone = paiIsPhone(context);
    return Semantics(
      button: true,
      label: 'Back to $label',
      excludeSemantics: true,
      child: InkWell(
        key: Key(keyName),
        borderRadius: BorderRadius.circular(8),
        onTap: onTap,
        child: SizedBox(
          height: phone ? 44 : 30,
          child: Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              PaiIcon(PaiGlyphs.chevronLeft, size: phone ? 22 : 15, color: d.accentText, strokeWidth: phone ? 2.2 : 2),
              const SizedBox(width: 2),
              Text(
                label,
                style: TextStyle(fontSize: phone ? 16 : 13, fontWeight: FontWeight.w500, color: d.accentText),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

/// The red trash button.
class _QuietTrash extends StatelessWidget {
  const _QuietTrash({required this.onPressed});
  final VoidCallback onPressed;

  @override
  Widget build(BuildContext context) => Tooltip(
    message: 'Delete the note',
    child: InkResponse(
      key: const Key('note-delete'),
      radius: 18,
      onTap: onPressed,
      child: SizedBox(
        width: 32,
        height: 32,
        child: Center(child: PaiIcon(PaiGlyphs.trash, size: 17, color: context.pai.red)),
      ),
    ),
  );
}

/// A phone note page: back to Notes, share and delete, the editor.
class _QuietNotePage extends StatelessWidget {
  const _QuietNotePage({
    required this.note,
    required this.api,
    required this.saveDelay,
    required this.parseTags,
    required this.onSaved,
    required this.onDelete,
    required this.onShare,
  });
  final NoteView note;
  final NotesApi api;
  final Duration saveDelay;
  final List<String> Function(String) parseTags;
  final ValueChanged<NoteView> onSaved;

  /// Asks, deletes; true when the note is gone.
  final Future<bool> Function(NoteView) onDelete;
  final ValueChanged<NoteView> onShare;

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: context.design.base,
      body: SafeArea(
        bottom: false,
        child: _QuietNoteEditor(
          note: note,
          api: api,
          saveDelay: saveDelay,
          parseTags: parseTags,
          onSaved: onSaved,
          header: (status) => Padding(
            padding: const EdgeInsets.only(left: 14, right: 8),
            child: Row(
              children: [
                _QuietBack(label: 'Notes', keyName: 'note-back', onTap: () => Navigator.of(context).maybePop()),
                const SizedBox(width: 10),
                Expanded(child: status),
                PaiIconButton(
                  key: const Key('note-share'),
                  glyph: PaiGlyphs.upload,
                  tooltip: 'Copy the note',
                  onPressed: () => onShare(note),
                ),
                _QuietTrash(
                  onPressed: () async {
                    final nav = Navigator.of(context);
                    if (await onDelete(note)) nav.maybePop();
                  },
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}

/// The open note, edited in place: title, tags (tap one to remove it, "Add tag" to add) and text. Saved through
/// [NotesApi.update] [saveDelay] after the last change; the status line says Saving / Saved / Couldn't save.
class _QuietNoteEditor extends StatefulWidget {
  const _QuietNoteEditor({
    super.key,
    required this.note,
    required this.api,
    required this.saveDelay,
    required this.parseTags,
    required this.onSaved,
    required this.header,
  });
  final NoteView note;
  final NotesApi api;
  final Duration saveDelay;
  final List<String> Function(String) parseTags;
  final ValueChanged<NoteView> onSaved;
  final Widget Function(Widget status) header;

  @override
  State<_QuietNoteEditor> createState() => _QuietNoteEditorState();
}

enum _SaveState { saved, pending, saving, failed }

class _QuietNoteEditorState extends State<_QuietNoteEditor> {
  late final _title = TextEditingController(text: widget.note.title);
  late final _body = TextEditingController(text: widget.note.body);
  final _tagInput = TextEditingController();
  late List<String> _tags = List.of(widget.note.tags);
  late DateTime? _edited = widget.note.updatedAt;
  _SaveState _state = _SaveState.saved;
  bool _addingTag = false;
  Timer? _timer;

  @override
  void dispose() {
    final pending = _timer?.isActive ?? false;
    _timer?.cancel();
    // Leaving with an unsaved change still saves it (the editor is gone, so no status to show).
    if (pending) unawaited(_write(report: false));
    _title.dispose();
    _body.dispose();
    _tagInput.dispose();
    super.dispose();
  }

  void _changed() {
    _timer?.cancel();
    setState(() => _state = _SaveState.pending);
    _timer = Timer(widget.saveDelay, () => unawaited(_write()));
  }

  Future<void> _write({bool report = true}) async {
    final title = _title.text.trim().isEmpty ? widget.note.title : _title.text.trim();
    final body = _body.text.trim(), tags = List.of(_tags);
    if (report) setState(() => _state = _SaveState.saving);
    try {
      final saved = await widget.api.update(widget.note.id, title: title, body: body, tags: tags);
      widget.onSaved(saved);
      if (!mounted || !report) return;
      setState(() {
        _edited = saved.updatedAt ?? PaiClock.now();
        if (_state == _SaveState.saving) _state = _SaveState.saved;
      });
    } catch (_) {
      if (mounted && report) setState(() => _state = _SaveState.failed);
    }
  }

  void _addTag() {
    final add = widget.parseTags(_tagInput.text).where((t) => !_tags.contains(t)).toList();
    setState(() {
      _addingTag = false;
      _tagInput.clear();
      _tags = [..._tags, ...add];
    });
    if (add.isNotEmpty) _changed();
  }

  Widget _status(BuildContext context) {
    final p = context.pai;
    final (glyph, text, color) = switch (_state) {
      _SaveState.saved => (
        PaiGlyphs.check,
        'Saved${_edited == null ? '' : ' · edited ${quietNoteWhen(_edited)}'}',
        p.green,
      ),
      _SaveState.pending || _SaveState.saving => (null, 'Saving…', p.muted),
      _SaveState.failed => (PaiGlyphs.warning, "Couldn't save. Check your connection.", p.red),
    };
    return Row(
      children: [
        if (glyph != null) ...[PaiIcon(glyph, size: 13, color: color), const SizedBox(width: 6)],
        Flexible(
          child: Text(
            text,
            key: const Key('note-status'),
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
            style: TextStyle(fontSize: 12.5, color: _state == _SaveState.failed ? p.red : p.muted),
          ),
        ),
      ],
    );
  }

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final phone = paiIsPhone(context);
    InputDecoration plain([String? hint]) => InputDecoration(
      isCollapsed: true,
      filled: false,
      hintText: hint,
      hintStyle: TextStyle(color: p.faint),
      border: InputBorder.none,
      enabledBorder: InputBorder.none,
      focusedBorder: InputBorder.none,
    );
    Widget tag(String t) => Tooltip(
      message: 'Remove $t',
      child: InkWell(
        key: Key('note-tag-$t'),
        borderRadius: BorderRadius.circular(20),
        onTap: () {
          setState(
            () => _tags = [
              for (final x in _tags)
                if (x != t) x,
            ],
          );
          _changed();
        },
        child: Container(
          padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
          decoration: BoxDecoration(color: d.accent.withValues(alpha: 0.12), borderRadius: BorderRadius.circular(20)),
          child: Text(
            t,
            style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: d.accentText),
          ),
        ),
      ),
    );
    final addTag = _addingTag
        ? SizedBox(
            width: 140,
            child: TextField(
              key: const Key('note-tag-input'),
              controller: _tagInput,
              autofocus: true,
              style: TextStyle(fontSize: 12.5, color: p.strong),
              decoration: plain('tag'),
              onSubmitted: (_) => _addTag(),
              onTapOutside: (_) => _addTag(),
            ),
          )
        : InkWell(
            key: const Key('note-add-tag'),
            borderRadius: BorderRadius.circular(20),
            onTap: () => setState(() => _addingTag = true),
            child: _DottedChip(label: 'Add tag'),
          );
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        widget.header(_status(context)),
        Expanded(
          child: ListView(
            padding: EdgeInsets.fromLTRB(phone ? 20 : 56, phone ? 8 : 26, phone ? 20 : 56, 60),
            children: [
              TextField(
                key: const Key('note-title-field'),
                controller: _title,
                maxLines: null,
                onChanged: (_) => _changed(),
                style: TextStyle(
                  fontSize: phone ? 28 : 30,
                  fontWeight: FontWeight.w700,
                  letterSpacing: -0.6,
                  height: 1.2,
                  color: p.strong,
                ),
                decoration: plain('Title'),
              ),
              const SizedBox(height: 12),
              Wrap(
                spacing: 6,
                runSpacing: 6,
                crossAxisAlignment: WrapCrossAlignment.center,
                children: [for (final t in _tags) tag(t), addTag],
              ),
              const SizedBox(height: 16),
              TextField(
                key: const Key('note-body-field'),
                controller: _body,
                maxLines: null,
                minLines: 8,
                onChanged: (_) => _changed(),
                style: TextStyle(fontSize: 15, height: 1.65, color: p.strong),
                decoration: plain('Write something'),
              ),
            ],
          ),
        ),
      ],
    );
  }
}

/// The boards' dashed "Add tag" chip.
class _DottedChip extends StatelessWidget {
  const _DottedChip({required this.label});
  final String label;

  @override
  Widget build(BuildContext context) => CustomPaint(
    painter: _DashedPill(context.design.hairlineStrong),
    child: Padding(
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
      child: Text(label, style: TextStyle(fontSize: 12.5, color: context.pai.muted)),
    ),
  );
}

class _DashedPill extends CustomPainter {
  _DashedPill(this.color);
  final Color color;

  @override
  void paint(Canvas canvas, Size size) {
    final paint = Paint()
      ..color = color
      ..style = PaintingStyle.stroke
      ..strokeWidth = 1;
    final path = Path()..addRRect(RRect.fromRectAndRadius(Offset.zero & size, Radius.circular(size.height / 2)));
    for (final m in path.computeMetrics()) {
      for (var d = 0.0; d < m.length; d += 6) {
        canvas.drawPath(m.extractPath(d, d + 3), paint);
      }
    }
  }

  @override
  bool shouldRepaint(_DashedPill old) => old.color != color;
}

/// The Notes tab while the plugin list loads.
class _QuietNotesLoading extends StatelessWidget {
  const _QuietNotesLoading();

  @override
  Widget build(BuildContext context) => Scaffold(
    backgroundColor: context.design.base,
    body: const Center(child: CircularProgressIndicator(strokeWidth: 2)),
  );
}

/// The Notes tab while the user's Notes plugin is off: what it is, and a button to turn it on (the same call as
/// the HUD page and the Capabilities switch).
class _QuietNotesOff extends StatelessWidget {
  const _QuietNotesOff({required this.controller});
  final BuiltinPluginsController controller;

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final p = context.pai;
    final c = controller;
    final busy = c.busy.contains(NotesTab.pluginId);
    final known = c.plugins.any((x) => x.id == NotesTab.pluginId);
    return Scaffold(
      backgroundColor: paiIsPhone(context) ? d.grouped : d.base,
      body: Center(
        child: ConstrainedBox(
          constraints: const BoxConstraints(maxWidth: 420),
          child: Padding(
            padding: const EdgeInsets.all(24),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                const PaiTile(PaiGlyphs.note, color: PaiTileColors.orange, size: 48),
                const SizedBox(height: 16),
                Text(
                  'Notes is turned off',
                  key: const Key('notes-off'),
                  style: TextStyle(fontSize: 20, fontWeight: FontWeight.w700, color: p.strong),
                ),
                const SizedBox(height: 6),
                Text(
                  'Turn on the Notes plugin to write, find and edit your notes here, or ask PAI to do it for you.',
                  textAlign: TextAlign.center,
                  style: TextStyle(fontSize: 14, height: 1.45, color: p.muted),
                ),
                if (c.error != null) ...[
                  const SizedBox(height: 10),
                  Text(
                    c.error!,
                    key: const Key('notes-off-error'),
                    style: TextStyle(fontSize: 13, color: p.red),
                  ),
                ],
                const SizedBox(height: 18),
                if (known)
                  PaiPillButton(
                    key: const Key('notes-enable'),
                    label: busy ? 'Turning on…' : 'Turn on Notes',
                    radius: 8,
                    onPressed: busy ? null : () => unawaited(c.setEnabled(NotesTab.pluginId, true)),
                  )
                else
                  Text('This server does not offer Notes.', style: TextStyle(fontSize: 13, color: p.muted)),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
