import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/chat/pending_prompt.dart';

void main() {
  test('a submitted request is trimmed, waits, and is handed over once', () {
    final prompt = PendingPrompt();
    expect(prompt.hasPrompt, isFalse);
    prompt.submit('  Build me a website.  ');
    expect(prompt.hasPrompt, isTrue);
    expect(prompt.take(), 'Build me a website.');
    expect(prompt.hasPrompt, isFalse);
    expect(prompt.take(), isNull);
  });

  test('blank text is ignored and does not notify', () {
    final prompt = PendingPrompt();
    var calls = 0;
    prompt.addListener(() => calls++);
    prompt.submit('   ');
    prompt.submit('');
    expect(prompt.hasPrompt, isFalse);
    expect(calls, 0);
  });

  test('listeners hear a new request, and a newer one replaces one nobody took', () {
    final prompt = PendingPrompt();
    var calls = 0;
    prompt.addListener(() => calls++);
    prompt.submit('first');
    prompt.submit('second');
    expect(calls, 2);
    expect(prompt.take(), 'second');
  });
}
