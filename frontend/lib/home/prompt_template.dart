/// A saved prompt with named blanks written `{name}`, and the rules for filling them.
///
/// Pure text work, no server involved. `{{` and `}}` are a literal `{` and `}`; any other brace is left as written.
/// Substitution is a single pass, so a value that itself contains `{braces}` is never expanded again.
class PromptTemplate {
  PromptTemplate._(this.text, this.placeholders);

  /// Reads the blanks of [text], in order of first appearance, each name once.
  factory PromptTemplate.parse(String text) {
    final names = <String>[];
    for (final match in _token.allMatches(text)) {
      final name = match.group(1);
      if (name != null && !names.contains(name)) names.add(name);
    }
    return PromptTemplate._(text, List.unmodifiable(names));
  }

  /// The prompt as saved.
  final String text;

  /// The blank names, in order of first appearance.
  final List<String> placeholders;

  /// Longest value accepted for one blank.
  static const int maxValueChars = 500;

  /// Longest blank name.
  static const int maxNameChars = 30;

  // One alternative per token kind, so `{{` and `}}` are consumed before a single `{name}` is looked for.
  static final RegExp _token = RegExp(r'\{\{|\}\}|\{([A-Za-z][A-Za-z0-9_ ]{0,29})\}');

  /// The prompt cut into plain text and blanks, in order, for drawing the blanks as chips. Escaped braces are single
  /// braces in the plain parts; neighbouring plain text is one part.
  List<({String text, bool blank})> get segments {
    final parts = <({String text, bool blank})>[];
    final plain = StringBuffer();
    void flush() {
      if (plain.isEmpty) return;
      parts.add((text: plain.toString(), blank: false));
      plain.clear();
    }

    var at = 0;
    for (final match in _token.allMatches(text)) {
      plain.write(text.substring(at, match.start));
      at = match.end;
      final name = match.group(1);
      if (name == null) {
        plain.write(match.group(0) == '{{' ? '{' : '}');
        continue;
      }
      flush();
      parts.add((text: name, blank: true));
    }
    plain.write(text.substring(at));
    flush();
    return parts;
  }

  /// True when there is at least one blank to ask for.
  bool get hasPlaceholders => placeholders.isNotEmpty;

  /// Whether [value] may fill a blank: non-empty after trimming, at most [maxValueChars] characters.
  static bool isValidValue(String value) {
    final trimmed = value.trim();
    return trimmed.isNotEmpty && trimmed.length <= maxValueChars;
  }

  /// The prompt with each blank replaced by its trimmed value from [values]. Returns null when any blank has no valid
  /// value. Escaped braces become single braces.
  String? fill(Map<String, String> values) {
    for (final name in placeholders) {
      final value = values[name];
      if (value == null || !isValidValue(value)) return null;
    }
    return text.replaceAllMapped(_token, (match) {
      final whole = match.group(0)!;
      if (whole == '{{') return '{';
      if (whole == '}}') return '}';
      return values[match.group(1)!]!.trim();
    });
  }
}
