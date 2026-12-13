import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/home/saved_prompt.dart';
import 'package:pai_mobile/home/saved_prompts_controller.dart';

class _Api extends ApiClient {
  _Api() : super(baseUrl: 'http://test', apiPrefix: '/api/v1');

  final calls = <String>[];
  final posts = <Map<String, dynamic>>[];
  List<Map<String, dynamic>> stored = [];
  Object? failWith;

  @override
  Future<dynamic> get(String path, {Map<String, String>? query}) async {
    calls.add('GET $path');
    if (failWith != null) throw failWith!;
    return {'prompts': stored, 'count': stored.length};
  }

  @override
  Future<dynamic> post(String path, Map<String, dynamic> body, {Map<String, String>? headers}) async {
    calls.add('POST $path');
    posts.add(body);
    if (failWith != null) throw failWith!;
    if (path == '/saved-prompts')
      stored = [
        {'id': 'n${stored.length}', 'title': body['text'], 'text': body['text']},
        ...stored,
      ];
    return {};
  }

  @override
  Future<dynamic> delete(String path) async {
    calls.add('DELETE $path');
    if (failWith != null) throw failWith!;
    return null;
  }
}

void main() {
  test('load reads the prompts; a missing title falls back to the text', () async {
    final api = _Api()
      ..stored = [
        {'id': 'a', 'title': 'Disk', 'text': 'Check disk space.', 'last_used_at': '2026-12-13T10:00:00Z'},
        {'id': 'b', 'title': '', 'text': 'Summarize my inbox.'},
      ];
    final c = SavedPromptsController(api: api);
    expect(c.isLoaded, isFalse);
    await c.load();
    expect(c.isLoaded, isTrue);
    expect(c.prompts.map((p) => p.title), ['Disk', 'Summarize my inbox.']);
    expect(c.prompts.first.lastUsedAt, isNotNull);
  });

  test('a failed first load says so and does not pretend the list is empty', () async {
    final api = _Api()..failWith = StateError('down');
    final c = SavedPromptsController(api: api);
    await c.load();
    expect(c.isLoaded, isFalse);
    expect(c.error, 'Could not load your saved prompts.');
  });

  test('save sends the trimmed text, reloads, and refuses blank text without a call', () async {
    final api = _Api();
    final c = SavedPromptsController(api: api);
    expect(await c.save('   '), isFalse);
    expect(api.calls, isEmpty);
    expect(await c.save('  Check disk space.  '), isTrue);
    expect(api.posts.single, {'text': 'Check disk space.'});
    expect(c.prompts.single.text, 'Check disk space.');
  });

  test('when the server refuses (the limit) its own message is shown', () async {
    final api = _Api()
      ..failWith = ApiException(409, {
        'detail': {'code': 'saved_prompt_limit', 'message': 'You can keep up to 100 saved prompts. Delete one first.'},
      });
    final c = SavedPromptsController(api: api);
    expect(await c.save('one more'), isFalse);
    expect(c.error, 'You can keep up to 100 saved prompts. Delete one first.');
  });

  test('delete removes it from the list; a failed delete keeps it and says so', () async {
    final api = _Api()
      ..stored = [
        {'id': 'a', 'title': 'A', 'text': 'A'},
      ];
    final c = SavedPromptsController(api: api);
    await c.load();
    api.failWith = StateError('x');
    expect(await c.delete(c.prompts.single), isFalse);
    expect(c.prompts, hasLength(1));
    expect(c.error, 'Could not delete this prompt.');
    api.failWith = null;
    expect(await c.delete(const SavedPrompt(id: 'a', title: 'A', text: 'A')), isTrue);
    expect(c.prompts, isEmpty);
    expect(api.calls, contains('DELETE /saved-prompts/a'));
  });

  test('marking a prompt used asks the server and reloads; a failure is swallowed', () async {
    final api = _Api()
      ..stored = [
        {'id': 'a', 'title': 'A', 'text': 'A'},
      ];
    final c = SavedPromptsController(api: api);
    await c.load();
    await c.markUsed(c.prompts.single);
    expect(api.calls, contains('POST /saved-prompts/a/used'));
    api.failWith = StateError('x');
    await c.markUsed(c.prompts.single);
  });
}
