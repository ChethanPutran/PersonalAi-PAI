import 'dart:math' as math;

import '../models/schedule.dart';

/// Whether a line is in both versions of a script, or only in one.
enum LineChange { same, added, removed }

/// Longer scripts are shown whole: comparing them would take too long on a phone.
const int kMaxComparedLines = 600;

List<String> _lines(String text) => text.trimRight().split('\n').map((l) => l.trimRight()).toList();

/// For every pair of positions: how many lines the rest of [a] and the rest of [b] have in common.
List<List<int>> _common(List<String> a, List<String> b) {
  final n = List.generate(a.length + 1, (_) => List.filled(b.length + 1, 0));
  for (var i = a.length - 1; i >= 0; i--) {
    for (var j = b.length - 1; j >= 0; j--) {
      n[i][j] = a[i] == b[j] ? n[i + 1][j + 1] + 1 : math.max(n[i + 1][j], n[i][j + 1]);
    }
  }
  return n;
}

/// Both versions line by line, or null when they are too long to compare.
List<(LineChange, String)>? compareLines(String before, String after) {
  final a = _lines(before), b = _lines(after);
  if (math.max(a.length, b.length) > kMaxComparedLines) return null;
  final n = _common(a, b);
  final out = <(LineChange, String)>[];
  var i = 0, j = 0;
  while (i < a.length || j < b.length) {
    if (i < a.length && j < b.length && a[i] == b[j]) {
      out.add((LineChange.same, a[i]));
      i++;
      j++;
    } else if (j == b.length || (i < a.length && n[i + 1][j] >= n[i][j + 1])) {
      out.add((LineChange.removed, a[i++]));
    } else {
      out.add((LineChange.added, b[j++]));
    }
  }
  return out;
}

/// The schedule that [s] is most likely a new version of: an older script with the same title, or with at least half of
/// its lines in common. A script is changed by asking for a new one, and nothing says which one it replaces.
Schedule? earlierVersion(Schedule s, Iterable<Schedule> all) {
  final mine = s.script;
  if (mine == null) return null;
  Schedule? best;
  var most = -1;
  for (final other in all) {
    final script = other.script;
    if (script == null || script.text.isEmpty || other.id == s.id || !other.createdAt.isBefore(s.createdAt)) continue;
    final compared = compareLines(script.text, mine.text);
    if (compared == null) continue;
    final common = compared.where((l) => l.$1 == LineChange.same && l.$2.isNotEmpty).length;
    final longest = math.max(_filled(script.text), _filled(mine.text));
    final sameTitle = other.title.trim().toLowerCase() == s.title.trim().toLowerCase();
    if ((sameTitle || common * 2 >= longest) && common > most) {
      best = other;
      most = common;
    }
  }
  return best;
}

int _filled(String text) => _lines(text).where((l) => l.isNotEmpty).length;
