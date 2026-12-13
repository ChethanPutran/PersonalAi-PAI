import 'package:flutter/foundation.dart';

import '../core/api/api_client.dart';
import 'saved_prompt.dart';

/// The user's saved prompts: loads, saves, deletes and notes use through `/saved-prompts`.
///
/// It only keeps text. Running a prompt again is the caller putting [SavedPrompt.text] into the normal request input,
/// so approvals are decided when it is sent, not here.
class SavedPromptsController extends ChangeNotifier {
  /// Creates the controller.
  SavedPromptsController({required this.api});

  /// The authenticated client.
  final ApiClient api;

  List<SavedPrompt> _prompts = const [];
  bool _loaded = false;
  String? _error;
  bool _disposed = false;

  /// The saved prompts, most recently used first.
  List<SavedPrompt> get prompts => _prompts;

  /// True once a load succeeded; until then the section says nothing instead of "no saved prompts".
  bool get isLoaded => _loaded;

  /// The last failure in plain words, cleared by the next action.
  String? get error => _error;

  /// Loads the list. A failure keeps what was shown and sets [error].
  Future<void> load() async {
    try {
      final body = await api.get('/saved-prompts');
      final raw = body is Map && body['prompts'] is List ? body['prompts'] as List : const [];
      _prompts = [
        for (final item in raw)
          if (item is Map) SavedPrompt.fromJson(Map<String, dynamic>.from(item)),
      ];
      _loaded = true;
      _error = null;
    } on Object catch (e) {
      debugPrint('[SavedPrompts] load failed: $e');
      _error = 'Could not load your saved prompts.';
    }
    _notify();
  }

  /// Saves [text]; returns true on success. The server's own message is shown when it refuses (for example the limit).
  Future<bool> save(String text) async {
    final trimmed = text.trim();
    if (trimmed.isEmpty) return false;
    try {
      await api.post('/saved-prompts', {'text': trimmed});
      _error = null;
      await load();
      return true;
    } on Object catch (e) {
      debugPrint('[SavedPrompts] save failed: $e');
      _error = _reason(e, 'Could not save this request.');
      _notify();
      return false;
    }
  }

  /// Notes that [prompt] was run again (it moves to the top). A failure is ignored: it only reorders the list.
  Future<void> markUsed(SavedPrompt prompt) async {
    try {
      await api.post('/saved-prompts/${prompt.id}/used', {});
      await load();
    } on Object catch (e) {
      debugPrint('[SavedPrompts] mark used failed: $e');
    }
  }

  /// Deletes [prompt]; returns true on success.
  Future<bool> delete(SavedPrompt prompt) async {
    try {
      await api.delete('/saved-prompts/${prompt.id}');
      _prompts = [
        for (final p in _prompts)
          if (p.id != prompt.id) p,
      ];
      _error = null;
      _notify();
      return true;
    } on Object catch (e) {
      debugPrint('[SavedPrompts] delete failed: $e');
      _error = _reason(e, 'Could not delete this prompt.');
      _notify();
      return false;
    }
  }

  static String _reason(Object e, String fallback) {
    if (e is ApiException) {
      final detail = e.body is Map ? (e.body as Map)['detail'] : null;
      if (detail is Map && detail['message'] != null) return detail['message'].toString();
      if (detail is String && detail.isNotEmpty) return detail;
    }
    return fallback;
  }

  void _notify() {
    if (!_disposed) notifyListeners();
  }

  @override
  void dispose() {
    _disposed = true;
    super.dispose();
  }
}
