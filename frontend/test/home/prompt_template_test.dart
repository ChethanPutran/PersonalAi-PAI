import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/home/prompt_template.dart';

void main() {
  test('blanks are found in order of first appearance, each name once', () {
    final t = PromptTemplate.parse('Copy {file} to {server}, then check {file} on {server} and {user name}.');
    expect(t.placeholders, ['file', 'server', 'user name']);
    expect(t.hasPlaceholders, isTrue);
  });

  test('a prompt without blanks is unchanged, including JSON-looking braces', () {
    final t = PromptTemplate.parse('Parse {"a": 1} and {} and { x } and {1st}.');
    expect(t.hasPlaceholders, isFalse);
    expect(t.fill({}), 'Parse {"a": 1} and {} and { x } and {1st}.');
  });

  test('filling replaces every use of a blank and trims the value', () {
    final t = PromptTemplate.parse('Check {path} then summarize {path} for {who}.');
    expect(t.fill({'path': '  /var/log  ', 'who': 'me'}), 'Check /var/log then summarize /var/log for me.');
  });

  test('doubled braces are literal text and are not asked for', () {
    final t = PromptTemplate.parse('Write {{name}} literally and greet {name}.');
    expect(t.placeholders, ['name']);
    expect(t.fill({'name': 'Ada'}), 'Write {name} literally and greet Ada.');
  });

  test('a value is never expanded again', () {
    final t = PromptTemplate.parse('Say {a} and {b}.');
    expect(t.fill({'a': '{b}', 'b': 'x'}), 'Say {b} and x.');
  });

  test('a missing, blank or over-long value gives no result', () {
    final t = PromptTemplate.parse('Do {x}.');
    expect(t.fill({}), isNull);
    expect(t.fill({'x': '   '}), isNull);
    expect(t.fill({'x': 'a' * (PromptTemplate.maxValueChars + 1)}), isNull);
    expect(t.fill({'x': 'a' * PromptTemplate.maxValueChars}), isNotNull);
    expect(PromptTemplate.isValidValue(' ok '), isTrue);
  });

  test('a name must start with a letter and stay within the length limit', () {
    expect(PromptTemplate.parse('{2fast}').hasPlaceholders, isFalse);
    expect(PromptTemplate.parse('{${'n' * PromptTemplate.maxNameChars}}').hasPlaceholders, isTrue);
    expect(PromptTemplate.parse('{${'n' * (PromptTemplate.maxNameChars + 1)}}').hasPlaceholders, isFalse);
  });
}
