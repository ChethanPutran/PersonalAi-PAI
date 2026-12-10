import 'dart:async';

import 'package:flutter/material.dart';

import '../../notes/notes_api.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';

/// The user's notes: newest first, a search box, a tag filter, and a tap to read one in full. Read-only: to add or
/// change a note, ask PAI ("save a note: ...").
class NotesScreen extends StatefulWidget {
  const NotesScreen({super.key, required this.api, this.searchDelay = const Duration(milliseconds: 300)});
  final NotesApi api;
  final Duration searchDelay;

  @override
  State<NotesScreen> createState() => _NotesScreenState();
}

class _NotesScreenState extends State<NotesScreen> {
  final _search = TextEditingController();
  List<NoteView> _notes = const [];
  Set<String> _allTags = {};       // from the unfiltered list, so the chips stay put while one is selected
  String _tag = '';
  bool _loaded = false;
  String? _error;
  Timer? _debounce;
  int _seq = 0;                    // a slow older response never overwrites a newer one

  @override
  void initState() {
    super.initState();
    unawaited(_load());
  }

  @override
  void dispose() {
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
        if (query.trim().isEmpty && tag.isEmpty) _allTags = {for (final n in rows) ...n.tags};
        _loaded = true;
        _error = null;
      });
    } catch (_) {
      if (!mounted || seq != _seq) return;
      setState(() {
        _loaded = true;
        _error = "Couldn't load your notes. Check your connection and try again.";
      });
    }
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

  Future<void> _open(NoteView n) => showDialog<void>(
        context: context,
        builder: (c) => AlertDialog(
          title: Text(n.title, key: const Key('note-title')),
          content: SingleChildScrollView(
            child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.start, children: [
              SelectableText(n.body.isEmpty ? '(empty note)' : n.body, key: const Key('note-body')),
              if (n.tags.isNotEmpty)
                Padding(
                  padding: const EdgeInsets.only(top: PaiSpacing.md),
                  child: Wrap(spacing: PaiSpacing.xs, children: [for (final t in n.tags) Chip(label: Text(t))]),
                ),
              if (n.updatedAt != null)
                Padding(
                  padding: const EdgeInsets.only(top: PaiSpacing.sm),
                  child: Text('Updated ${_when(n.updatedAt)}', style: TextStyle(fontSize: 12, color: context.pai.muted)),
                ),
            ]),
          ),
          actions: [TextButton(onPressed: () => Navigator.pop(c), child: const Text('Close'))],
        ),
      );

  @override
  Widget build(BuildContext context) {
    final filtering = _search.text.trim().isNotEmpty || _tag.isNotEmpty;
    final tags = _allTags.toList()..sort();
    return HudScaffold(
      appBar: HudAppBar(title: 'Notes', actions: [HudIconButton(tooltip: 'Refresh', icon: Icons.refresh, onPressed: _load)]),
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
              child: Wrap(spacing: PaiSpacing.xs, runSpacing: PaiSpacing.xs, children: [
                for (final t in tags)
                  FilterChip(key: Key('tag-$t'), label: Text(t), selected: _tag == t, onSelected: (_) => _pickTag(t)),
              ]),
            ),
          if (_error != null)
            Padding(
              padding: const EdgeInsets.only(top: PaiSpacing.sm),
              child: Text(_error!, key: const Key('notes-error'), style: TextStyle(color: Theme.of(context).colorScheme.error)),
            ),
          if (_loaded && _notes.isEmpty && _error == null)
            Padding(
              padding: const EdgeInsets.all(PaiSpacing.lg),
              child: Column(children: [
                Icon(Icons.sticky_note_2_outlined, size: 48, color: context.pai.muted),
                const SizedBox(height: PaiSpacing.md),
                Text(filtering ? 'No notes match' : 'No notes yet', style: Theme.of(context).textTheme.titleMedium),
                const SizedBox(height: PaiSpacing.xs),
                Text(
                    filtering
                        ? 'Try a different word or tag.'
                        : 'Turn on the Notes plugin, then ask PAI, e.g. “save a note: call the dentist on Friday”.',
                    key: const Key('notes-empty'),
                    textAlign: TextAlign.center,
                    style: TextStyle(color: context.pai.muted)),
              ]),
            ),
          for (final n in _notes)
            Padding(
              padding: const EdgeInsets.only(top: PaiSpacing.sm),
              child: HudPanel(
                key: Key('note-${n.id}'),
                onTap: () => _open(n),
                padding: const EdgeInsets.all(PaiSpacing.md),
                child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                  Text(n.title, style: Theme.of(context).textTheme.titleSmall),
                  if (n.body.isNotEmpty)
                    Padding(
                      padding: const EdgeInsets.only(top: PaiSpacing.xs),
                      child: Text(n.body, maxLines: 3, overflow: TextOverflow.ellipsis, style: TextStyle(color: context.pai.muted)),
                    ),
                  Padding(
                    padding: const EdgeInsets.only(top: PaiSpacing.xs),
                    child: Text([if (n.tags.isNotEmpty) n.tags.map((t) => '#$t').join(' '), _when(n.updatedAt)].where((s) => s.isNotEmpty).join('  ·  '),
                        style: TextStyle(fontSize: 12, color: context.pai.muted)),
                  ),
                ]),
              ),
            ),
        ],
      ),
    );
  }
}
