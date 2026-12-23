import 'dart:async';

import 'package:flutter/material.dart';

import '../../todo/todo.dart';
import '../../todo/todo_api.dart';
import '../theme/theme.dart';

/// What happened in the editor: true when something was saved or deleted.
Future<bool> showTodoEditor(BuildContext context, TodoApi api, {Todo? todo, String list = ''}) async =>
    await showDialog<bool>(
      context: context,
      builder: (_) => _TodoEditor(api: api, todo: todo, list: list),
    ) ??
    false;

/// A new item or an existing one: title, note, list, due day and time, reminder; Delete for an existing one.
class _TodoEditor extends StatefulWidget {
  const _TodoEditor({required this.api, required this.todo, required this.list});
  final TodoApi api;
  final Todo? todo;
  final String list;

  @override
  State<_TodoEditor> createState() => _TodoEditorState();
}

class _TodoEditorState extends State<_TodoEditor> {
  late final _title = TextEditingController(text: widget.todo?.title);
  late final _note = TextEditingController(text: widget.todo?.note);
  late final _list = TextEditingController(text: widget.todo?.list ?? widget.list);
  late TodoDue? _due = widget.todo?.due;
  late bool _remind = widget.todo?.remind ?? false;
  bool _busy = false;
  bool _sureToDelete = false;
  String? _error;

  @override
  void dispose() {
    _title.dispose();
    _note.dispose();
    _list.dispose();
    super.dispose();
  }

  Future<void> _pickDay() async {
    final now = DateTime.now();
    final today = DateTime(now.year, now.month, now.day);
    final day = _due?.day ?? today;
    final picked = await showDatePicker(
      context: context,
      initialDate: day,
      firstDate: day.isBefore(today) ? day : today,
      lastDate: DateTime(now.year + 10),
    );
    if (picked != null && mounted) setState(() => _due = TodoDue(picked, time: _due?.time));
  }

  Future<void> _pickTime(TodoDue due) async {
    final parts = due.time?.split(':').map(int.parse).toList();
    final picked = await showTimePicker(
      context: context,
      initialTime: parts == null ? const TimeOfDay(hour: 9, minute: 0) : TimeOfDay(hour: parts[0], minute: parts[1]),
    );
    if (picked == null || !mounted) return;
    String two(int n) => n.toString().padLeft(2, '0');
    setState(() => _due = TodoDue(due.day, time: '${two(picked.hour)}:${two(picked.minute)}'));
  }

  /// Runs a request; the dialog closes when it worked and says why when it did not.
  Future<void> _send(Future<void> Function() request) async {
    setState(() {
      _busy = true;
      _error = null;
    });
    String? error;
    try {
      await request();
    } on TodoRefusedException catch (e) {
      error = e.message;
    } catch (_) {
      error = "Couldn't save it. Check your connection and try again.";
    }
    if (!mounted) return;
    if (error == null) return Navigator.of(context).pop(true);
    setState(() {
      _busy = false;
      _error = error;
    });
  }

  void _save() {
    if (_busy || _title.text.trim().isEmpty) return;
    final draft = TodoDraft(
      title: _title.text,
      note: _note.text,
      list: _list.text,
      due: _due,
      remind: _due != null && _remind,
    );
    final todo = widget.todo;
    unawaited(_send(() => todo == null ? widget.api.add(draft) : widget.api.save(todo.id, draft)));
  }

  /// The first press asks, the second one deletes.
  void _delete(Todo todo) {
    if (!_sureToDelete) return setState(() => _sureToDelete = true);
    unawaited(_send(() => widget.api.delete(todo.id)));
  }

  @override
  Widget build(BuildContext context) {
    final p = context.pai;
    final due = _due;
    final todo = widget.todo;
    const gap = SizedBox(height: PaiSpacing.md);
    return AlertDialog(
      title: Text(todo == null ? 'New to-do' : 'To-do'),
      content: SizedBox(
        width: 420,
        child: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              TextField(
                key: const Key('todo-title'),
                controller: _title,
                autofocus: todo == null,
                maxLength: 200,
                onChanged: (_) => setState(() {}),
                onSubmitted: (_) => _save(),
                decoration: const InputDecoration(labelText: 'What', counterText: ''),
              ),
              gap,
              TextField(
                key: const Key('todo-note'),
                controller: _note,
                minLines: 1,
                maxLines: 5,
                maxLength: 2000,
                decoration: const InputDecoration(labelText: 'Note', counterText: ''),
              ),
              gap,
              TextField(
                key: const Key('todo-list-name'),
                controller: _list,
                maxLength: 60,
                decoration: const InputDecoration(labelText: 'List', hintText: 'To-do', counterText: ''),
              ),
              gap,
              Wrap(
                spacing: PaiSpacing.sm,
                runSpacing: PaiSpacing.xs,
                children: [
                  OutlinedButton(
                    key: const Key('todo-day'),
                    onPressed: () => unawaited(_pickDay()),
                    child: Text(due == null ? 'Set a due day' : TodoDue(due.day).label(DateTime.now())),
                  ),
                  if (due != null) ...[
                    OutlinedButton(
                      key: const Key('todo-time'),
                      onPressed: () => unawaited(_pickTime(due)),
                      child: Text(due.time ?? 'Add a time'),
                    ),
                    TextButton(
                      key: const Key('todo-no-date'),
                      onPressed: () => setState(() => _due = null),
                      child: const Text('No date'),
                    ),
                  ],
                ],
              ),
              if (due != null)
                SwitchListTile(
                  key: const Key('todo-remind'),
                  contentPadding: EdgeInsets.zero,
                  title: const Text('Remind me'),
                  subtitle: Text(due.time == null ? 'At 09:00 that day' : 'At ${due.time}'),
                  value: _remind,
                  onChanged: (on) => setState(() => _remind = on),
                ),
              if (_error != null)
                Padding(
                  padding: const EdgeInsets.only(top: PaiSpacing.sm),
                  child: Text(
                    _error!,
                    key: const Key('todo-editor-error'),
                    style: TextStyle(color: p.red),
                  ),
                ),
            ],
          ),
        ),
      ),
      actions: [
        if (todo != null)
          TextButton(
            key: const Key('todo-delete'),
            onPressed: _busy ? null : () => _delete(todo),
            child: Text(_sureToDelete ? 'Delete for good?' : 'Delete', style: TextStyle(color: p.red)),
          ),
        TextButton(onPressed: _busy ? null : () => Navigator.of(context).pop(false), child: const Text('Cancel')),
        FilledButton(
          key: const Key('todo-save'),
          onPressed: _busy || _title.text.trim().isEmpty ? null : _save,
          child: const Text('Save'),
        ),
      ],
    );
  }
}
