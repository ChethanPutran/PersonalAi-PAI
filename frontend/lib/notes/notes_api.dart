// lib/notes/notes_api.dart
//
// The backend's /notes API as the app's Notes screen uses it: list, search, read, create, edit/rename and delete the
// user's own notes (asking PAI "save a note: ..." works too).
import 'package:flutter/foundation.dart';

import '../core/api/api_client.dart';

@immutable
class NoteView {
  const NoteView({
    required this.id,
    required this.title,
    required this.body,
    this.tags = const [],
    this.updatedAt,
  });

  final String id;
  final String title;
  final String body;
  final List<String> tags;
  final DateTime? updatedAt;

  /// Null when [raw] is not a usable note (no id): such a row is dropped, never guessed at.
  static NoteView? tryParse(Object? raw) {
    if (raw is! Map) return null;
    final id = raw['id'];
    if (id is! String || id.isEmpty) return null;
    final title = raw['title'] is String ? (raw['title'] as String).trim() : '';
    return NoteView(
      id: id,
      title: title.isEmpty ? 'Untitled' : title,
      body: raw['body'] is String ? raw['body'] as String : '',
      tags: raw['tags'] is List
          ? [
              for (final t in raw['tags'] as List)
                if (t is String && t.isNotEmpty) t,
            ]
          : const [],
      updatedAt: raw['updated_at'] is String
          ? DateTime.tryParse(raw['updated_at'] as String)
          : null,
    );
  }
}

/// What the screen needs from the backend (a fake in tests).
abstract class NotesApi {
  Future<List<NoteView>> list({String query = '', String tag = ''});
  Future<NoteView> create({
    required String title,
    String body = '',
    List<String> tags = const [],
  });

  /// Only the fields given change (a rename sends just [title]).
  Future<NoteView> update(
    String id, {
    String? title,
    String? body,
    List<String>? tags,
  });
  Future<void> delete(String id);
}

class HttpNotesApi implements NotesApi {
  HttpNotesApi(this.api);
  final ApiClient api;

  @override
  Future<List<NoteView>> list({String query = '', String tag = ''}) async {
    final params = <String, String>{
      if (query.trim().isNotEmpty) 'query': query.trim(),
      if (tag.isNotEmpty) 'tag': tag,
    };
    final path = params.isEmpty
        ? '/notes'
        : '/notes?${Uri(queryParameters: params).query}';
    final raw = await api.get(path);
    final rows = raw is Map && raw['notes'] is List
        ? raw['notes'] as List
        : const [];
    return [for (final r in rows) ?NoteView.tryParse(r)];
  }

  NoteView _one(Object? raw) =>
      NoteView.tryParse(raw) ??
      (throw const FormatException('unexpected note response'));

  @override
  Future<NoteView> create({
    required String title,
    String body = '',
    List<String> tags = const [],
  }) async => _one(
    await api.post('/notes', {'title': title, 'body': body, 'tags': tags}),
  );

  @override
  Future<NoteView> update(
    String id, {
    String? title,
    String? body,
    List<String>? tags,
  }) async => _one(
    await api.put('/notes/${Uri.encodeComponent(id)}', {
      'title': ?title,
      'body': ?body,
      'tags': ?tags,
    }),
  );

  @override
  Future<void> delete(String id) async {
    await api.delete('/notes/${Uri.encodeComponent(id)}');
  }
}
