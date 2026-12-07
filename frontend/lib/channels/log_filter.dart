// lib/channels/log_filter.dart
//
// Search, filter and level highlighting for the log window (design 4.4, tier A: it runs in the app over the lines the
// app already holds; nothing new leaves the device). A filter is data, not code, and it is bounded like a watch
// pattern: at most 200 characters, no repeated group inside a repeat, and a time budget for one pass over the buffer.
import 'channel_frames.dart';

const int kMaxPatternLength = 200;
const int kMaxMatchedLineChars = 2000;                       // a longer line is only searched up to here
const Duration kFilterBudget = Duration(milliseconds: 150);  // one pass over the buffer; over it the pass stops, with a message

// A repeated group inside a repeat, such as (a+)+ or (.*)*: some regex engines take exponential time on these.
// Same rule as the backend and the device (pai.watch.models).
final RegExp _nestedQuantifier = RegExp(r'\((?:[^()\\]|\\.)*[+*](?:[^()\\]|\\.)*\)\s*[+*{]');

enum LogLevel { debug, info, warn, error }

final RegExp _error = RegExp(r'\b(?:ERROR|FATAL|CRITICAL|Traceback|Exception|panic)\b|\bE\d{4}\b', caseSensitive: false);
final RegExp _warn = RegExp(r'\b(?:WARN|WARNING)\b', caseSensitive: false);
final RegExp _info = RegExp(r'\bINFO\b', caseSensitive: false);
final RegExp _debug = RegExp(r'\b(?:DEBUG|TRACE)\b', caseSensitive: false);

/// The level a line says it has, or null when it says none (a progress line, a continuation line).
LogLevel? levelOf(String line) {
  final s = line.length > kMaxMatchedLineChars ? line.substring(0, kMaxMatchedLineChars) : line;
  if (_error.hasMatch(s)) return LogLevel.error;
  if (_warn.hasMatch(s)) return LogLevel.warn;
  if (_info.hasMatch(s)) return LogLevel.info;
  if (_debug.hasMatch(s)) return LogLevel.debug;
  return null;
}

/// Why [pattern] cannot be used as a search expression, in plain words; null when it is fine.
String? checkPattern(String pattern) {
  if (pattern.length > kMaxPatternLength) return 'That pattern is too long (at most $kMaxPatternLength characters).';
  if (_nestedQuantifier.hasMatch(pattern)) {
    return 'That pattern can be very slow (a repeated group inside a repeat). Simplify it.';
  }
  try {
    RegExp(pattern);
  } on FormatException {
    return 'That is not a valid regular expression.';
  }
  return null;
}

/// What the viewer shows: which lines (by text and by level), and where the text matched.
class LogFilter {
  const LogFilter({this.query = '', this.regex = false, this.caseSensitive = false, this.minLevel});

  final String query;
  final bool regex;
  final bool caseSensitive;

  /// Show only lines at this level or worse. Lines that state no level are hidden then (they are usually
  /// continuation lines); choose "All" to see them.
  final LogLevel? minLevel;

  bool get isEmpty => query.isEmpty && minLevel == null;

  LogFilter copyWith({String? query, bool? regex, bool? caseSensitive, Object? minLevel = _keep}) => LogFilter(
        query: query ?? this.query,
        regex: regex ?? this.regex,
        caseSensitive: caseSensitive ?? this.caseSensitive,
        minLevel: identical(minLevel, _keep) ? this.minLevel : minLevel as LogLevel?,
      );

  @override
  bool operator ==(Object other) =>
      other is LogFilter && other.query == query && other.regex == regex && other.caseSensitive == caseSensitive && other.minLevel == minLevel;

  @override
  int get hashCode => Object.hash(query, regex, caseSensitive, minLevel);

  /// Null when the query cannot be used (see [problem]); an empty query matches every line.
  CompiledLogFilter? compile() => problem == null ? CompiledLogFilter._(this, _build()) : null;

  /// Plain-words reason the query is unusable, or null.
  String? get problem {
    if (query.isEmpty) return null;
    if (query.length > kMaxPatternLength) return 'That search is too long (at most $kMaxPatternLength characters).';
    return regex ? checkPattern(query) : null;
  }

  RegExp? _build() {
    if (query.isEmpty) return null;
    return RegExp(regex ? query : RegExp.escape(query), caseSensitive: caseSensitive);
  }
}

const Object _keep = Object();

class FilterResult {
  const FilterResult(this.lines, {this.stoppedEarly = false, this.total = 0});
  final List<LogLine> lines;
  final bool stoppedEarly;     // the time budget ran out: [lines] is what was found so far, from the newest side
  final int total;
}

class CompiledLogFilter {
  CompiledLogFilter._(this.filter, this._re);
  final LogFilter filter;
  final RegExp? _re;

  static int _rank(LogLevel l) => l.index;

  bool matches(String text) {
    final re = _re;
    if (re == null) return true;
    final s = text.length > kMaxMatchedLineChars ? text.substring(0, kMaxMatchedLineChars) : text;
    return re.hasMatch(s);
  }

  bool accepts(String text) {
    final min = filter.minLevel;
    if (min != null) {
      final level = levelOf(text);
      if (level == null || _rank(level) < _rank(min)) return false;
    }
    return matches(text);
  }

  /// The ranges of [text] that matched the query (for highlighting). Empty with no query. Bounded like [matches].
  List<({int start, int end})> ranges(String text, {int max = 50}) {
    final re = _re;
    if (re == null) return const [];
    final s = text.length > kMaxMatchedLineChars ? text.substring(0, kMaxMatchedLineChars) : text;
    final out = <({int start, int end})>[];
    for (final m in re.allMatches(s)) {
      if (m.end == m.start) continue;               // an empty match highlights nothing
      out.add((start: m.start, end: m.end));
      if (out.length >= max) break;
    }
    return out;
  }

  /// One pass over [lines], newest first so a stop leaves the most recent matches. [clock] is injectable for tests.
  FilterResult apply(List<LogLine> lines, {Duration budget = kFilterBudget, Stopwatch? clock}) {
    if (filter.isEmpty) return FilterResult(lines, total: lines.length);
    final watch = clock ?? (Stopwatch()..start());
    final kept = <LogLine>[];
    var stopped = false;
    for (var i = lines.length - 1; i >= 0; i--) {
      if (((lines.length - 1 - i) & 63) == 0 && watch.elapsed > budget) {
        stopped = true;
        break;
      }
      if (accepts(lines[i].text)) kept.add(lines[i]);
    }
    return FilterResult(kept.reversed.toList(growable: false), stoppedEarly: stopped, total: lines.length);
  }
}
