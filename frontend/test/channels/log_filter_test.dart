import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/channels/channel_frames.dart';
import 'package:pai_mobile/channels/log_filter.dart';

List<LogLine> lines(List<String> t) => [for (var i = 0; i < t.length; i++) LogLine(i + 1, t[i], 0)];

void main() {
  group('levelOf', () {
    test('reads the level a line states, worst first', () {
      expect(levelOf('2026-12-01 10:00 ERROR step failed'), LogLevel.error);
      expect(levelOf('Traceback (most recent call last):'), LogLevel.error);
      expect(levelOf('RuntimeError: CUDA out of memory'), isNull); // no level word: not guessed
      expect(levelOf('RuntimeError: CUDA out of memory Exception'), LogLevel.error);
      expect(levelOf('[WARNING] disk 91% full'), LogLevel.warn);
      expect(levelOf('INFO starting'), LogLevel.info);
      expect(levelOf('debug: cache miss'), LogLevel.debug);
      expect(levelOf('step 4200 loss=1.8'), isNull);
      expect(levelOf('terror alert'), isNull); // a word boundary, not a substring
      expect(levelOf('ERROR and WARN together'), LogLevel.error);
    });
  });

  group('checkPattern', () {
    test('accepts ordinary patterns and refuses the dangerous or broken ones in plain words', () {
      expect(checkPattern(r'step (\d+)'), isNull);
      expect(checkPattern(r'ERROR|WARN'), isNull);
      for (final bad in ['(a+)+\$', '(.*)*x', '([a-z]+)*', '(', '[a-', 'x' * 201]) {
        expect(checkPattern(bad), isNotNull, reason: bad);
      }
      expect(checkPattern('('), contains('not a valid'));
      expect(checkPattern('(a+)+'), contains('slow'));
    });
  });

  group('LogFilter', () {
    final data = lines([
      'INFO starting',
      'step 1 loss=2.1',
      'WARNING slow disk',
      'step 2 loss=1.9',
      'ERROR boom',
      '  at main.py:3',
    ]);

    test('an empty filter returns the same lines untouched', () {
      final r = const LogFilter().compile()!.apply(data);
      expect(identical(r.lines, data), isTrue);
    });

    test('a plain search is literal: regex characters mean themselves', () {
      final d = lines(['a.b', 'axb', 'cost (usd)', '1+1']);
      expect(const LogFilter(query: 'a.b').compile()!.apply(d).lines.map((l) => l.text), ['a.b']);
      expect(const LogFilter(query: '(usd)').compile()!.apply(d).lines.map((l) => l.text), ['cost (usd)']);
      expect(const LogFilter(query: '1+1').compile()!.apply(d).lines.map((l) => l.text), ['1+1']);
    });

    test('search ignores case unless asked, and regex mode uses the expression', () {
      expect(const LogFilter(query: 'ERROR').compile()!.apply(lines(['error x', 'ERROR y'])).lines.length, 2);
      expect(
        const LogFilter(
          query: 'ERROR',
          caseSensitive: true,
        ).compile()!.apply(lines(['error x', 'ERROR y'])).lines.length,
        1,
      );
      final r = const LogFilter(query: r'step \d+ loss=1\.', regex: true).compile()!.apply(data);
      expect(r.lines.map((l) => l.seq), [4]);
    });

    test('a bad or dangerous pattern cannot be compiled, and says why', () {
      const bad = LogFilter(query: '(a+)+', regex: true);
      expect(bad.compile(), isNull);
      expect(bad.problem, isNotNull);
      expect(LogFilter(query: 'x' * 201).problem, contains('too long'));
      expect(const LogFilter(query: '(a+)+').problem, isNull); // the same text is harmless as a literal
    });

    test('the level filter keeps that level and worse, and hides lines that state none', () {
      final warn = const LogFilter(minLevel: LogLevel.warn).compile()!.apply(data);
      expect(warn.lines.map((l) => l.seq), [3, 5]);
      final err = const LogFilter(minLevel: LogLevel.error).compile()!.apply(data);
      expect(err.lines.map((l) => l.seq), [5]);
      final both = const LogFilter(query: 'boom', minLevel: LogLevel.warn).compile()!.apply(data);
      expect(both.lines.map((l) => l.seq), [5]);
    });

    test('match ranges are for highlighting: bounded, never empty', () {
      final c = const LogFilter(query: 'a', caseSensitive: true).compile()!;
      expect(c.ranges('banana'), [(start: 1, end: 2), (start: 3, end: 4), (start: 5, end: 6)]);
      expect(c.ranges('xyz'), isEmpty);
      expect(c.ranges('a' * 500, max: 5).length, 5);
      expect(
        const LogFilter(query: r'x*', regex: true).compile()!.ranges('abc'),
        isEmpty,
      ); // empty matches highlight nothing
      expect(const LogFilter().compile()!.ranges('abc'), isEmpty);
    });

    test('a very long line is only searched up to the bound', () {
      final long = '${'z' * 3000}NEEDLE';
      expect(const LogFilter(query: 'NEEDLE').compile()!.accepts(long), isFalse);
      expect(const LogFilter(query: 'zzz').compile()!.accepts(long), isTrue);
    });

    test('a pass over the buffer stops at its time budget and keeps the newest matches', () {
      final big = lines([for (var i = 0; i < 5000; i++) 'line $i']);
      final watch = Stopwatch()..start();
      final r = const LogFilter(query: 'line').compile()!.apply(big, budget: Duration.zero, clock: watch);
      expect(r.stoppedEarly, isTrue);
      expect(r.lines.length, lessThan(5000));
      final all = const LogFilter(query: 'line').compile()!.apply(big);
      expect(all.stoppedEarly, isFalse);
      expect(all.lines.length, 5000);
    });

    test('a full buffer is filtered well inside the budget', () {
      final big = lines([for (var i = 0; i < 5000; i++) 'step $i loss=${i / 7} ${i % 50 == 0 ? 'ERROR' : 'ok'}']);
      final watch = Stopwatch()..start();
      final r = const LogFilter(query: r'loss=\d+\.\d+ .*ERROR', regex: true).compile()!.apply(big);
      expect(r.lines.length, 100);
      expect(watch.elapsedMilliseconds, lessThan(kFilterBudget.inMilliseconds));
    });
  });
}
