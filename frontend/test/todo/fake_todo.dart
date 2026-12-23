import 'package:pai_mobile/todo/todo.dart';
import 'package:pai_mobile/todo/todo_api.dart';

/// A list kept in memory: one item in each group, on two lists.
class FakeTodo implements TodoApi {
  FakeTodo(DateTime now) {
    final today = DateTime(now.year, now.month, now.day);
    TodoDue day(int offset, {String? time}) =>
        TodoDue(DateTime(today.year, today.month, today.day + offset), time: time);
    items = [
      Todo(id: 'rent', title: 'Pay rent', list: 'To-do', due: day(-1), overdue: true),
      Todo(
        id: 'call',
        title: 'Call the bank',
        list: 'To-do',
        due: day(0, time: '23:59'),
        remind: true,
      ),
      Todo(id: 'gift', title: 'Buy a gift', list: 'Shopping', due: day(1), note: 'something small'),
      const Todo(id: 'milk', title: 'Milk', list: 'Shopping'),
    ];
  }

  late List<Todo> items;
  final calls = <String>[];
  final sent = <Map<String, Object?>>[];

  /// Thrown by [list], or by the next change.
  Object? listFailure;
  Object? changeFailure;

  void _change(String call) {
    calls.add(call);
    final failure = changeFailure;
    changeFailure = null;
    if (failure != null) throw failure;
  }

  @override
  Future<TodoPage> list({String list = '', bool done = false}) async {
    if (listFailure != null) throw listFailure!;
    return TodoPage(
      items: [
        for (final t in items)
          if (t.done == done && (list.isEmpty || t.list == list)) t,
      ],
      lists: ({for (final t in items) t.list}.toList()..sort()),
    );
  }

  @override
  Future<void> add(TodoDraft draft) async {
    _change('add');
    sent.add(draft.toJson());
    items.add(Todo(id: 'new', title: draft.title, list: draft.list.isEmpty ? 'To-do' : draft.list, due: draft.due));
  }

  @override
  Future<void> save(String id, TodoDraft draft) async {
    _change('save:$id');
    sent.add(draft.toJson());
  }

  @override
  Future<void> setDone(String id, {required bool done}) async {
    _change('done:$id:$done');
    items = [
      for (final t in items) t.id == id ? Todo(id: id, title: t.title, list: t.list, due: t.due, done: done) : t,
    ];
  }

  @override
  Future<void> delete(String id) async {
    _change('delete:$id');
    items = [
      for (final t in items)
        if (t.id != id) t,
    ];
  }
}
