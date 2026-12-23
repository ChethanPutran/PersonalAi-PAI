import '../core/api/api_client.dart';
import 'todo.dart';

/// The user's To-do plugin is switched off.
class TodoOffException implements Exception {
  const TodoOffException();
}

/// The server refused a change, in words for the user.
class TodoRefusedException implements Exception {
  const TodoRefusedException(this.message);
  final String message;
}

/// What the To-do screen needs from the backend (a fake in tests).
abstract class TodoApi {
  /// The open items, soonest due first, or the ticked-off ones. Throws [TodoOffException].
  Future<TodoPage> list({String list = '', bool done = false});

  /// Throws [TodoRefusedException] (a reminder in the past, a text that is too long).
  Future<void> add(TodoDraft draft);
  Future<void> save(String id, TodoDraft draft);
  Future<void> setDone(String id, {required bool done});
  Future<void> delete(String id);
}

class HttpTodoApi implements TodoApi {
  HttpTodoApi(this.api);
  final ApiClient api;

  static String _path(String id) => '/todos/${Uri.encodeComponent(id)}';

  Future<T> _explained<T>(Future<T> Function() call) async {
    try {
      return await call();
    } on ApiException catch (e) {
      final body = e.body, detail = body is Map ? body['detail'] : null;
      if (detail is Map && detail['code'] == 'todo_plugin_disabled') throw const TodoOffException();
      if (detail is String && e.statusCode == 422) throw TodoRefusedException(detail);
      rethrow;
    }
  }

  @override
  Future<TodoPage> list({String list = '', bool done = false}) => _explained(() async {
    final query = Uri(queryParameters: {'done': '$done', if (list.isNotEmpty) 'list': list}).query;
    final raw = await api.get('/todos?$query');
    final items = raw is Map ? raw['items'] : null, lists = raw is Map ? raw['lists'] : null;
    return TodoPage(
      items: [for (final r in items is List ? items : const <Object?>[]) ?Todo.tryParse(r)],
      lists: [
        for (final l in lists is List ? lists : const <Object?>[])
          if (l is String) l,
      ],
    );
  });

  @override
  Future<void> add(TodoDraft draft) => _explained(() async => api.post('/todos', draft.toJson()));

  @override
  Future<void> save(String id, TodoDraft draft) => _explained(() async => api.patch(_path(id), draft.toJson()));

  @override
  Future<void> setDone(String id, {required bool done}) => _explained(() async => api.patch(_path(id), {'done': done}));

  @override
  Future<void> delete(String id) => _explained(() async => api.delete(_path(id)));
}
