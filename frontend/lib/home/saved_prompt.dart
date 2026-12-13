/// A request the user saved to run again, as `GET /saved-prompts` returns it.
class SavedPrompt {
  /// Creates a saved prompt.
  const SavedPrompt({required this.id, required this.title, required this.text, this.lastUsedAt});

  /// Reads one entry; a missing title falls back to the text.
  factory SavedPrompt.fromJson(Map<String, dynamic> json) {
    final text = (json['text'] ?? '').toString();
    final title = (json['title'] ?? '').toString();
    return SavedPrompt(
      id: (json['id'] ?? '').toString(),
      title: title.isEmpty ? text : title,
      text: text,
      lastUsedAt: DateTime.tryParse((json['last_used_at'] ?? '').toString()),
    );
  }

  /// The server's id.
  final String id;

  /// The label shown in the list.
  final String title;

  /// The request, exactly as it goes into the input.
  final String text;

  /// When it was last run again, or null.
  final DateTime? lastUsedAt;
}
