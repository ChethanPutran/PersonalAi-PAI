import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../../core/api/api_client.dart';
import '../../core/pai_links.dart';
import '../../notes/notes_api.dart';
import '../../plugins/builtin_plugins.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';
import '../widgets/pai/pai.dart';

part 'notes_quiet.dart';

/// The user's notes: newest first, a search box, a tag filter, and a tap to read one in full. The user can create a
/// note (+), and edit, rename or delete one from its full view. (Asking PAI "save a note: ..." works too.)
class NotesScreen extends StatefulWidget {
  const NotesScreen({
    super.key,
    required this.api,
    this.searchDelay = const Duration(milliseconds: 300),
    this.saveDelay = const Duration(milliseconds: 800),
    this.onPluginOff,
    this.links,
  });
  final NotesApi api;

  /// "Open this note" from search or a notification (quiet look); null = none.
  final PaiLinks? links;
  final Duration searchDelay;

  /// Quiet look: how long after the last keystroke an open note is saved.
  final Duration saveDelay;

  /// Called when the server says the Notes plugin is off (switched off elsewhere since the tab loaded).
  final VoidCallback? onPluginOff;

  @override
  State<NotesScreen> createState() => _NotesScreenState();
}

class _NotesScreenState extends State<NotesScreen> {
  final _search = TextEditingController();
  List<NoteView> _notes = const [];
  Set<String> _allTags = {}; // from the unfiltered list, so the chips stay put while one is selected
  String _tag = '';
  bool _loaded = false;
  String? _error;
  Timer? _debounce;
  int _seq = 0; // a slow older response never overwrites a newer one

  // Quiet look: the note open beside the list (desktop; null = the first one).
  String? _quietSelectedId;

  void _set(VoidCallback change) => setState(change);

  @override
  void initState() {
    super.initState();
    unawaited(_load());
    widget.links?.addListener(_onLink);
  }

  @override
  void dispose() {
    widget.links?.removeListener(_onLink);
    _debounce?.cancel();
    _search.dispose();
    super.dispose();
  }

  Future<void> _load() async {
    final seq = ++_seq;
    final query = _search.text, tag = _tag;
    try {
      final rows = await widget.api.list(query: query, tag: tag);
      if (!mounted || seq != _seq) return;
      setState(() {
        _notes = rows;
        if (query.trim().isEmpty && tag.isEmpty) {
          _allTags = {for (final n in rows) ...n.tags};
        }
        _loaded = true;
        _error = null;
      });
      _onLink();
    } catch (e) {
      if (!mounted || seq != _seq) return;
      if (_isPluginOff(e)) widget.onPluginOff?.call();
      setState(() {
        _loaded = true;
        _error = "Couldn't load your notes. Check your connection and try again.";
      });
    }
  }

  /// Opens the note a search result asked for. A filtered list may not hold it: the filters are cleared first.
  void _onLink() {
    final links = widget.links;
    if (links == null || !mounted || !_loaded || context.design.brackets) return;
    final pending = links.pending;
    if (pending == null || pending.kind != PaiLinkKind.note) return;
    if (!_notes.any((n) => n.id == pending.id) && (_search.text.isNotEmpty || _tag.isNotEmpty)) {
      _search.clear();
      setState(() => _tag = '');
      unawaited(_load());
      return;
    }
    final link = links.take(const {PaiLinkKind.note}, canOpen: (l) => _notes.any((n) => n.id == l.id));
    if (link == null) return;
    final note = _notes.firstWhere((n) => n.id == link.id);
    if (paiIsPhone(context)) {
      unawaited(_openPhoneNote(note));
    } else {
      setState(() => _quietSelectedId = note.id);
    }
  }

  static bool _isPluginOff(Object e) {
    if (e is! ApiException) return false;
    final b = e.body, d = b is Map ? b['detail'] : null;
    return e.statusCode == 403 && d is Map && d['code'] == 'notes_plugin_disabled';
  }

  void _onSearch(String _) {
    _debounce?.cancel();
    _debounce = Timer(widget.searchDelay, () => unawaited(_load()));
  }

  void _pickTag(String tag) {
    setState(() => _tag = _tag == tag ? '' : tag);
    unawaited(_load());
  }

  String _when(DateTime? t) {
    if (t == null) return '';
    final l = t.toLocal();
    String two(int n) => n.toString().padLeft(2, '0');
    return '${l.year}-${two(l.month)}-${two(l.day)} ${two(l.hour)}:${two(l.minute)}';
  }

  List<String> _parseTags(String raw) => {
    for (final t in raw.split(RegExp(r'[,\s]+')))
      if (t.replaceAll('#', '').trim().isNotEmpty) t.replaceAll('#', '').trim().toLowerCase(),
  }.toList();

  void _snack(String m) => ScaffoldMessenger.maybeOf(context)?.showSnackBar(SnackBar(content: Text(m)));

  /// The create / edit form. [note] null = a new note.
  Future<void> _edit([NoteView? note]) async {
    final saved = await showDialog<bool>(
      context: context,
      barrierDismissible: false,
      builder: (_) => _NoteEditor(api: widget.api, note: note, parseTags: _parseTags),
    );
    if (saved == true && mounted) {
      _snack(note == null ? 'Note added' : 'Note saved');
      await _load();
    }
  }

  Future<void> _delete(NoteView n) async {
    final sure = !context.design.brackets
        ? await showQuietConfirm(
            context,
            eyebrow: 'Notes · Delete',
            title: 'Delete this note?',
            message: '“${n.title}” will be deleted for good.',
            confirmLabel: 'Delete',
            confirmKey: const Key('delete-confirm'),
          )
        : await showDialog<bool>(
            context: context,
            builder: (c) => AlertDialog(
              title: const Text('Delete this note?'),
              content: Text('"${n.title}" will be deleted for good.'),
              actions: [
                TextButton(onPressed: () => Navigator.pop(c, false), child: const Text('Cancel')),
                FilledButton(
                  key: const Key('delete-confirm'),
                  onPressed: () => Navigator.pop(c, true),
                  child: const Text('Delete'),
                ),
              ],
            ),
          );
    if (sure != true) return;
    try {
      await widget.api.delete(n.id);
      if (!mounted) return;
      _snack('Note deleted');
      await _load();
    } catch (_) {
      if (mounted) _snack("Couldn't delete the note. Try again.");
    }
  }

  Future<void> _open(NoteView n) => showDialog<void>(
    context: context,
    builder: (c) => AlertDialog(
      title: Text(n.title, key: const Key('note-title')),
      content: SingleChildScrollView(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            SelectableText(n.body.isEmpty ? '(empty note)' : n.body, key: const Key('note-body')),
            if (n.tags.isNotEmpty)
              Padding(
                padding: const EdgeInsets.only(top: PaiSpacing.md),
                child: Wrap(
                  spacing: PaiSpacing.xs,
                  children: [for (final t in n.tags) Chip(label: Text(t))],
                ),
              ),
            if (n.updatedAt != null)
              Padding(
                padding: const EdgeInsets.only(top: PaiSpacing.sm),
                child: Text('Updated ${_when(n.updatedAt)}', style: TextStyle(fontSize: 12, color: context.pai.muted)),
              ),
          ],
        ),
      ),
      actions: [
        TextButton(
          key: const Key('note-delete'),
          onPressed: () {
            Navigator.pop(c);
            unawaited(_delete(n));
          },
          child: Text('Delete', style: TextStyle(color: Theme.of(c).colorScheme.error)),
        ),
        TextButton(
          key: const Key('note-edit'),
          onPressed: () {
            Navigator.pop(c);
            unawaited(_edit(n));
          },
          child: const Text('Edit'),
        ),
        TextButton(onPressed: () => Navigator.pop(c), child: const Text('Close')),
      ],
    ),
  );

  @override
  Widget build(BuildContext context) {
    if (!context.design.brackets) return _quietBuild(context);
    final filtering = _search.text.trim().isNotEmpty || _tag.isNotEmpty;
    final tags = _allTags.toList()..sort();
    return HudScaffold(
      appBar: HudAppBar(
        title: 'Notes',
        actions: [
          HudIconButton(key: const Key('notes-add'), tooltip: 'New note', icon: Icons.add, onPressed: _edit),
          HudIconButton(tooltip: 'Refresh', icon: Icons.refresh, onPressed: _load),
        ],
      ),
      body: ListView(
        padding: const EdgeInsets.all(PaiSpacing.md),
        children: [
          TextField(
            key: const Key('notes-search'),
            controller: _search,
            onChanged: _onSearch,
            decoration: const InputDecoration(prefixIcon: Icon(Icons.search), hintText: 'Search your notes'),
          ),
          if (tags.isNotEmpty)
            Padding(
              padding: const EdgeInsets.symmetric(vertical: PaiSpacing.sm),
              child: Wrap(
                spacing: PaiSpacing.xs,
                runSpacing: PaiSpacing.xs,
                children: [
                  for (final t in tags)
                    FilterChip(key: Key('tag-$t'), label: Text(t), selected: _tag == t, onSelected: (_) => _pickTag(t)),
                ],
              ),
            ),
          if (_error != null)
            Padding(
              padding: const EdgeInsets.only(top: PaiSpacing.sm),
              child: Text(
                _error!,
                key: const Key('notes-error'),
                style: TextStyle(color: Theme.of(context).colorScheme.error),
              ),
            ),
          if (_loaded && _notes.isEmpty && _error == null)
            Padding(
              padding: const EdgeInsets.all(PaiSpacing.lg),
              child: Column(
                children: [
                  Icon(Icons.sticky_note_2_outlined, size: 48, color: context.pai.muted),
                  const SizedBox(height: PaiSpacing.md),
                  Text(filtering ? 'No notes match' : 'No notes yet', style: Theme.of(context).textTheme.titleMedium),
                  const SizedBox(height: PaiSpacing.xs),
                  Text(
                    filtering
                        ? 'Try a different word or tag.'
                        : 'Tap + to add one, or ask PAI, e.g. “save a note: call the dentist on Friday”.',
                    key: const Key('notes-empty'),
                    textAlign: TextAlign.center,
                    style: TextStyle(color: context.pai.muted),
                  ),
                ],
              ),
            ),
          for (final n in _notes)
            Padding(
              padding: const EdgeInsets.only(top: PaiSpacing.sm),
              child: HudPanel(
                key: Key('note-${n.id}'),
                onTap: () => _open(n),
                padding: const EdgeInsets.all(PaiSpacing.md),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(n.title, style: Theme.of(context).textTheme.titleSmall),
                    if (n.body.isNotEmpty)
                      Padding(
                        padding: const EdgeInsets.only(top: PaiSpacing.xs),
                        child: Text(
                          n.body,
                          maxLines: 3,
                          overflow: TextOverflow.ellipsis,
                          style: TextStyle(color: context.pai.muted),
                        ),
                      ),
                    Padding(
                      padding: const EdgeInsets.only(top: PaiSpacing.xs),
                      child: Text(
                        [
                          if (n.tags.isNotEmpty) n.tags.map((t) => '#$t').join(' '),
                          _when(n.updatedAt),
                        ].where((s) => s.isNotEmpty).join('  ·  '),
                        style: TextStyle(fontSize: 12, color: context.pai.muted),
                      ),
                    ),
                  ],
                ),
              ),
            ),
        ],
      ),
    );
  }
}

/// The note form. Owns its text controllers so they outlive the dialog's closing animation.
class _NoteEditor extends StatefulWidget {
  const _NoteEditor({required this.api, required this.note, required this.parseTags});
  final NotesApi api;
  final NoteView? note;
  final List<String> Function(String) parseTags;

  @override
  State<_NoteEditor> createState() => _NoteEditorState();
}

class _NoteEditorState extends State<_NoteEditor> {
  late final _title = TextEditingController(text: widget.note?.title ?? '');
  late final _body = TextEditingController(text: widget.note?.body ?? '');
  late final _tags = TextEditingController(text: widget.note?.tags.join(', ') ?? '');
  String? _problem;
  bool _saving = false;

  @override
  void dispose() {
    _title.dispose();
    _body.dispose();
    _tags.dispose();
    super.dispose();
  }

  Future<void> _save() async {
    final note = widget.note;
    if (_title.text.trim().isEmpty) {
      setState(() => _problem = 'A note needs a title.');
      return;
    }
    setState(() {
      _saving = true;
      _problem = null;
    });
    try {
      final tags = widget.parseTags(_tags.text);
      if (note == null) {
        await widget.api.create(title: _title.text.trim(), body: _body.text.trim(), tags: tags);
      } else {
        await widget.api.update(note.id, title: _title.text.trim(), body: _body.text.trim(), tags: tags);
      }
      if (mounted) Navigator.pop(context, true);
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _saving = false;
        _problem = "Couldn't save the note. Check your connection and try again.";
      });
    }
  }

  @override
  Widget build(BuildContext context) => AlertDialog(
    title: Text(widget.note == null ? 'New note' : 'Edit note'),
    content: SingleChildScrollView(
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          TextField(
            key: const Key('edit-title'),
            controller: _title,
            maxLength: 200,
            decoration: const InputDecoration(labelText: 'Title'),
          ),
          TextField(
            key: const Key('edit-body'),
            controller: _body,
            minLines: 4,
            maxLines: 12,
            decoration: const InputDecoration(labelText: 'Text', alignLabelWithHint: true),
          ),
          TextField(
            key: const Key('edit-tags'),
            controller: _tags,
            decoration: const InputDecoration(labelText: 'Tags (comma separated)'),
          ),
          if (_problem != null)
            Padding(
              padding: const EdgeInsets.only(top: PaiSpacing.sm),
              child: Text(
                _problem!,
                key: const Key('edit-error'),
                style: TextStyle(color: Theme.of(context).colorScheme.error),
              ),
            ),
        ],
      ),
    ),
    actions: [
      TextButton(onPressed: _saving ? null : () => Navigator.pop(context, false), child: const Text('Cancel')),
      FilledButton(
        key: const Key('edit-save'),
        onPressed: _saving ? null : _save,
        child: Text(_saving ? 'Saving…' : 'Save'),
      ),
    ],
  );
}

/// The Notes tab: the notes screen while the user's Notes plugin is on, otherwise a plain "turned off" page with a
/// button to turn it on. (The server refuses the notes routes while it is off, so this is not just cosmetic.)
class NotesTab extends StatefulWidget {
  const NotesTab({super.key, required this.api, required this.plugins, this.links});
  final NotesApi api;
  final BuiltinPluginsController plugins;

  /// Passed to the notes screen ("open this note").
  final PaiLinks? links;

  static const pluginId = 'notes';

  @override
  State<NotesTab> createState() => _NotesTabState();
}

class _NotesTabState extends State<NotesTab> {
  @override
  void initState() {
    super.initState();
    if (!widget.plugins.loaded) unawaited(widget.plugins.load());
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: widget.plugins,
    builder: (context, _) {
      final c = widget.plugins;
      final quiet = !context.design.brackets;
      if (!c.loaded) {
        // Still loading: wait. A failed load falls through to the screen, where the server has the final word.
        if (c.loading && quiet) return const _QuietNotesLoading();
        if (c.loading) {
          return const HudScaffold(
            appBar: HudAppBar(title: 'Notes'),
            body: Center(child: CircularProgressIndicator()),
          );
        }
        return NotesScreen(api: widget.api, links: widget.links, onPluginOff: () => unawaited(c.load()));
      }
      final on = c.plugins.any((p) => p.id == NotesTab.pluginId && p.enabled);
      if (!on) return quiet ? _QuietNotesOff(controller: c) : _off(context, c);
      return NotesScreen(
        key: const ValueKey('notes-on'),
        api: widget.api,
        links: widget.links,
        onPluginOff: () => unawaited(c.load()),
      );
    },
  );

  Widget _off(BuildContext context, BuiltinPluginsController c) {
    final busy = c.busy.contains(NotesTab.pluginId);
    final known = c.plugins.any((p) => p.id == NotesTab.pluginId);
    return HudScaffold(
      appBar: const HudAppBar(title: 'Notes'),
      body: Center(
        child: Padding(
          padding: const EdgeInsets.all(PaiSpacing.lg),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              Icon(Icons.sticky_note_2_outlined, size: 48, color: context.pai.muted),
              const SizedBox(height: PaiSpacing.md),
              Text('Notes is turned off', key: const Key('notes-off'), style: Theme.of(context).textTheme.titleMedium),
              const SizedBox(height: PaiSpacing.xs),
              Text(
                'Turn on the Notes plugin to write, find and edit your notes here, or ask PAI to do it for you.',
                textAlign: TextAlign.center,
                style: TextStyle(color: context.pai.muted),
              ),
              if (c.error != null)
                Padding(
                  padding: const EdgeInsets.only(top: PaiSpacing.sm),
                  child: Text(
                    c.error!,
                    key: const Key('notes-off-error'),
                    style: TextStyle(color: Theme.of(context).colorScheme.error),
                  ),
                ),
              const SizedBox(height: PaiSpacing.md),
              if (known)
                FilledButton(
                  key: const Key('notes-enable'),
                  onPressed: busy ? null : () => unawaited(c.setEnabled(NotesTab.pluginId, true)),
                  child: Text(busy ? 'Turning on…' : 'Turn on Notes'),
                )
              else
                Text('This server does not offer Notes.', style: TextStyle(color: context.pai.muted)),
            ],
          ),
        ),
      ),
    );
  }
}
