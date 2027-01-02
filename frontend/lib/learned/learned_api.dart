// What PAI has learned from this account's requests (PAI-MEM-014): `/account/learned`.
import '../core/api/api_client.dart';

class LearnedItem {
  const LearnedItem({required this.kind, required this.id, required this.text});

  final String kind;
  final String id;

  /// Written by the server's code.
  final String text;

  factory LearnedItem.fromJson(Map<String, dynamic> j) =>
      LearnedItem(kind: '${j['kind']}', id: '${j['id']}', text: '${j['text']}');
}

class LearnedApi {
  const LearnedApi(this.api);

  final ApiClient api;

  Future<List<LearnedItem>> list() async {
    final r = await api.get('/account/learned');
    return [for (final j in (r as Map)['items'] as List) LearnedItem.fromJson(Map<String, dynamic>.from(j as Map))];
  }

  Future<void> forget(LearnedItem item) => _delete('/account/learned/${item.kind}/${Uri.encodeComponent(item.id)}');

  /// The names PAI asks about, each with its question. Empty when none, off or not reachable.
  Future<List<({String id, String text})>> proposals() async {
    try {
      final r = await api.get('/account/learned/proposals');
      return [for (final j in (r as Map)['proposals'] as List) (id: '${(j as Map)['id']}', text: '${j['text']}')];
    } catch (_) {
      return const [];
    }
  }

  Future<void> remember(String id) async {
    try {
      await api.post('/account/learned/names/${Uri.encodeComponent(id)}', const {});
    } on ApiException catch (e) {
      if (e.statusCode != 404) rethrow; // already answered
    }
  }

  Future<void> decline(String id) => _delete('/account/learned/proposals/${Uri.encodeComponent(id)}');

  Future<void> forgetAll() => _delete('/account/learned');

  Future<void> _delete(String path) async {
    try {
      await api.delete(path);
    } on ApiException catch (e) {
      if (e.statusCode != 404) rethrow; // already forgotten elsewhere
    }
  }
}
