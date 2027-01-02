// What PAI noticed and offers to do (PAI-AGT-008): `/suggestions`. Taking an offer is not here: it is an ordinary chat
// message that carries the offer's id.
import '../core/api/api_client.dart';

/// One offer that waits for an answer.
class Suggestion {
  const Suggestion({required this.id, required this.title, required this.requestText});

  final String id;

  /// What happened.
  final String title;

  /// What taking it asks for, shown in full before it is taken; empty = PAI only told.
  final String requestText;

  factory Suggestion.fromJson(Map<String, dynamic> j) => Suggestion(
    id: j['id'].toString(),
    title: j['title']?.toString() ?? '',
    requestText: j['request_text']?.toString() ?? '',
  );
}

/// How much PAI does about each kind, and the hours without a push.
class SuggestionLevels {
  const SuggestionLevels({required this.levels, this.quietStart, this.quietEnd});

  final Map<String, String> levels;
  final int? quietStart;
  final int? quietEnd;

  factory SuggestionLevels.fromJson(Map<String, dynamic> j) {
    final quiet = j['quiet_hours'];
    return SuggestionLevels(
      levels: {for (final e in (j['levels'] as Map? ?? const {}).entries) '${e.key}': '${e.value}'},
      quietStart: quiet is Map ? (quiet['start'] as num?)?.toInt() : null,
      quietEnd: quiet is Map ? (quiet['end'] as num?)?.toInt() : null,
    );
  }
}

class SuggestionApi {
  const SuggestionApi(this.api);

  final ApiClient api;

  /// The offers to show. Empty when there are none, the server has suggestions off or it cannot be reached.
  Future<List<Suggestion>> offers() async {
    try {
      final r = await api.get('/suggestions');
      return [
        for (final j in (r as Map)['suggestions'] as List) Suggestion.fromJson(Map<String, dynamic>.from(j as Map)),
      ].where((s) => s.requestText.isNotEmpty).toList();
    } catch (_) {
      return const [];
    }
  }

  Future<void> dismiss(String id) async {
    try {
      await api.post('/suggestions/${Uri.encodeComponent(id)}/dismiss', const {});
    } on ApiException catch (e) {
      if (e.statusCode != 404) rethrow; // already answered elsewhere
    }
  }

  /// Null when suggestions are off on this server.
  Future<SuggestionLevels?> levels() async {
    try {
      return SuggestionLevels.fromJson(Map<String, dynamic>.from(await api.get('/suggestions/levels') as Map));
    } on ApiException catch (e) {
      if (e.statusCode == 404) return null;
      rethrow;
    }
  }

  Future<SuggestionLevels> save(Map<String, dynamic> change) async =>
      SuggestionLevels.fromJson(Map<String, dynamic>.from(await api.put('/suggestions/levels', change) as Map));
}
