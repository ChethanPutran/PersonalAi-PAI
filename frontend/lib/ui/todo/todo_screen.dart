import 'dart:async';

import 'package:flutter/material.dart';

import '../../todo/todo.dart';
import '../../todo/todo_api.dart';
import '../theme/theme.dart';
import '../widgets/hud/hud.dart';
import '../widgets/pai/pai.dart';
import 'todo_editor.dart';

/// The user's to-do list (PAI-BIP-012): what is overdue, due today, later and undated; a line to add one quickly; a tick
/// with an undo; the ticked-off ones. The same list PAI changes from chat.
class TodoScreen extends StatefulWidget {
  const TodoScreen({super.key, required this.api, required this.onTurnOn, this.events});
  final TodoApi api;

  /// The server's live events: a request PAI has finished may have changed the list.
  final Stream<Map<String, dynamic>>? events;

  /// Switches the user's To-do plugin on.
  final Future<void> Function() onTurnOn;

  @override
  State<TodoScreen> createState() => _TodoScreenState();
}

class _TodoScreenState extends State<TodoScreen> {
  final _quick = TextEditingController();
  StreamSubscription<Map<String, dynamic>>? _events;
  TodoPage? _page; // null until the first answer
  String _list = ''; // empty = every list
  bool _done = false;
  bool _off = false;
  bool _busy = false;
  String? _error;

  @override
  void initState() {
    super.initState();
    _events = widget.events?.listen((event) {
      if (event['type'] == 'plan.completed') unawaited(_load());
    });
    unawaited(_load());
  }

  @override
  void dispose() {
    unawaited(_events?.cancel());
    _quick.dispose();
    super.dispose();
  }

  Future<void> _load() async {
    final (list, done) = (_list, _done);
    TodoPage? page;
    var off = false;
    try {
      page = await widget.api.list(list: list, done: done);
    } on TodoOffException {
      off = true;
    } catch (_) {
      page = null;
    }
    if (!mounted || list != _list || done != _done) return; // another list was chosen meanwhile
    setState(() {
      _off = off;
      _page = page ?? _page;
      _error = page == null && !off ? "Couldn't load your to-dos. Check your connection and try again." : null;
    });
  }

  void _show({String? list, bool? done}) {
    setState(() {
      _list = list ?? _list;
      _done = done ?? _done;
      _page = TodoPage(lists: _page?.lists ?? const []);
    });
    unawaited(_load());
  }

  void _snack(String text, {VoidCallback? undo}) {
    final messenger = ScaffoldMessenger.maybeOf(context);
    messenger?.hideCurrentSnackBar();
    messenger?.showSnackBar(
      SnackBar(
        content: Text(text),
        action: undo == null ? null : SnackBarAction(label: 'Undo', onPressed: undo),
      ),
    );
  }

  /// Runs a change and shows the list as the server has it afterwards. True when it worked.
  Future<bool> _change(Future<void> Function() request) async {
    var worked = false;
    try {
      await request();
      worked = true;
    } on TodoRefusedException catch (e) {
      if (mounted) _snack(e.message);
    } on TodoOffException {
      // the reload below shows the switch
    } catch (_) {
      if (mounted) _snack("Couldn't change that. Try again.");
    }
    if (mounted) await _load();
    return worked;
  }

  Future<void> _tick(Todo todo, {required bool done, bool canUndo = true}) async {
    final worked = await _change(() => widget.api.setDone(todo.id, done: done));
    if (!worked || !mounted || !canUndo) return;
    _snack(
      done ? 'Done: ${todo.title}' : 'Back on the list: ${todo.title}',
      undo: () => unawaited(_tick(todo, done: !done, canUndo: false)),
    );
  }

  Future<void> _quickAdd() async {
    final title = _quick.text.trim();
    if (title.isEmpty || _busy) return;
    setState(() => _busy = true);
    final added = await _change(() => widget.api.add(TodoDraft(title: title, list: _list)));
    if (!mounted) return;
    if (added) _quick.clear();
    setState(() => _busy = false);
  }

  Future<void> _edit([Todo? todo]) async {
    if (await showTodoEditor(context, widget.api, todo: todo, list: _list) && mounted) await _load();
  }

  Future<void> _turnOn() async {
    setState(() => _busy = true);
    await widget.onTurnOn();
    if (!mounted) return;
    await _load();
    if (!mounted) return;
    setState(() => _busy = false);
    if (_off) _snack("Couldn't turn it on. Try again.");
  }

  Widget _row(Todo todo, DateTime now) {
    final p = context.pai;
    final about = [
      if (todo.due != null) todo.due!.label(now),
      if (todo.remind) 'reminder set',
      if (_list.isEmpty && todo.list.isNotEmpty) todo.list,
      if (todo.note.isNotEmpty) todo.note.replaceAll('\n', ' '),
    ].join(' · ');
    return PaiRow(
      key: Key('todo-${todo.id}'),
      title: todo.title,
      subtitle: about.isEmpty ? null : about,
      subtitleColor: todo.overdue ? p.red : null,
      leading: Checkbox(
        key: Key('todo-tick-${todo.id}'),
        value: todo.done,
        semanticLabel: todo.done ? 'Reopen ${todo.title}' : 'Tick off ${todo.title}',
        onChanged: (on) => unawaited(_tick(todo, done: on ?? false)),
      ),
      chevron: false,
      onTap: () => unawaited(_edit(todo)),
    );
  }

  Widget _group(String label, List<Todo> items, DateTime now) => Padding(
    padding: const EdgeInsets.only(bottom: PaiSpacing.lg),
    child: Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        PaiSectionHeader(label),
        const SizedBox(height: PaiSpacing.sm),
        PaiGroup(children: [for (final t in items) _row(t, now)]),
      ],
    ),
  );

  List<Widget> _offView(TextStyle muted) => [
    Text('To-do is turned off', key: const Key('todo-off'), style: Theme.of(context).textTheme.titleMedium),
    const SizedBox(height: PaiSpacing.xs),
    Text('Turn it on to keep your to-dos here, or ask PAI to add, find and tick them off.', style: muted),
    const SizedBox(height: PaiSpacing.md),
    Align(
      alignment: Alignment.centerLeft,
      child: PaiPillButton(
        key: const Key('todo-enable'),
        label: _busy ? 'Turning on…' : 'Turn on To-do',
        onPressed: _busy ? null : () => unawaited(_turnOn()),
      ),
    ),
  ];

  List<Widget> _content(BuildContext context) {
    final muted = TextStyle(fontSize: 13.5, height: 1.45, color: context.pai.muted);
    if (_off) return _offView(muted);
    final page = _page;
    final now = DateTime.now();
    final items = page?.items ?? const <Todo>[];
    return [
      Row(
        children: [
          Expanded(
            child: TextField(
              key: const Key('todo-quick'),
              controller: _quick,
              maxLength: 200,
              textInputAction: TextInputAction.done,
              onSubmitted: (_) => unawaited(_quickAdd()),
              decoration: InputDecoration(
                hintText: _list.isEmpty ? 'Add a to-do' : 'Add to $_list',
                counterText: '',
                suffixIcon: IconButton(
                  key: const Key('todo-quick-add'),
                  tooltip: 'Add',
                  icon: const Icon(Icons.add),
                  onPressed: _busy ? null : () => unawaited(_quickAdd()),
                ),
              ),
            ),
          ),
          const SizedBox(width: PaiSpacing.md),
          PaiSegments<bool>(
            items: const [(false, 'Open', Key('todo-open')), (true, 'Done', Key('todo-done'))],
            value: _done,
            onChanged: (done) => _show(done: done),
          ),
        ],
      ),
      const SizedBox(height: PaiSpacing.md),
      if ((page?.lists.length ?? 0) > 1 || _list.isNotEmpty)
        Padding(
          padding: const EdgeInsets.only(bottom: PaiSpacing.md),
          child: Wrap(
            spacing: PaiSpacing.sm,
            runSpacing: PaiSpacing.xs,
            children: [
              for (final name in {'', ...?page?.lists, _list})
                ChoiceChip(
                  key: Key('todo-list-$name'),
                  label: Text(name.isEmpty ? 'All' : name),
                  selected: name == _list,
                  onSelected: (_) => _show(list: name),
                ),
            ],
          ),
        ),
      if (_error != null)
        Padding(
          padding: const EdgeInsets.only(bottom: PaiSpacing.md),
          child: Text(
            _error!,
            key: const Key('todo-error'),
            style: muted.copyWith(color: context.pai.red),
          ),
        ),
      if (page == null && _error == null) const Center(child: CircularProgressIndicator(strokeWidth: 2)),
      if (_done && items.isNotEmpty) _group('Done', items, now),
      if (!_done)
        for (final bucket in TodoBucket.values)
          if (items.any((t) => t.bucket(now) == bucket))
            _group(bucket.label, [...items.where((t) => t.bucket(now) == bucket)], now),
      if (page != null && items.isEmpty && _error == null)
        Text(_done ? 'Nothing ticked off yet.' : 'Nothing to do.', key: const Key('todo-empty'), style: muted),
    ];
  }

  @override
  Widget build(BuildContext context) {
    final d = context.design;
    final phone = paiIsPhone(context);
    final newButton = _off || _page == null
        ? null
        : PaiPillButton(key: const Key('todo-new'), label: 'New', glyph: PaiGlyphs.plus, onPressed: _edit);
    final list = RefreshIndicator(
      onRefresh: _load,
      child: ListView(
        padding: EdgeInsets.all(phone ? PaiSpacing.lg : 28),
        children: [
          if (!d.brackets && phone)
            Padding(
              padding: const EdgeInsets.only(bottom: 18),
              child: PaiLargeTitle('To-do', trailing: newButton),
            ),
          ..._content(context),
        ],
      ),
    );
    if (d.brackets) {
      return HudScaffold(
        appBar: HudAppBar(
          title: 'To-do',
          actions: [
            if (newButton != null)
              HudIconButton(key: const Key('todo-new'), tooltip: 'New to-do', icon: Icons.add, onPressed: _edit),
            HudIconButton(tooltip: 'Refresh', icon: Icons.refresh, onPressed: _load),
          ],
        ),
        body: list,
      );
    }
    return Scaffold(
      backgroundColor: phone ? d.grouped : d.base,
      body: SafeArea(
        bottom: false,
        child: Column(
          children: [
            if (!phone)
              PaiPageHeader(
                title: 'To-do',
                actions: [
                  PaiIconButton(glyph: PaiGlyphs.refresh, tooltip: 'Refresh', onPressed: _load),
                  ?newButton,
                ],
              ),
            Expanded(child: list),
          ],
        ),
      ),
    );
  }
}
