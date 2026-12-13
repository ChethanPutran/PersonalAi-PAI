import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/chat/chat_stream.dart';
import 'package:pai_mobile/chat/request_progress.dart';
import 'package:pai_mobile/chat/sse_client.dart';

void main() {
  test('step events parse', () {
    final e = ChatStreamEvent.fromSse(
      const SseEvent(event: 'step', data: '{"task_id":"t1","capability":"web.search","state":"running","error":null}'),
    );
    expect(e, isA<ChatStreamStep>());
    expect((e as ChatStreamStep).capability, 'web.search');
    expect(e.error, isNull);
  });

  test('stages and steps keep their order and settle', () {
    final p = RequestProgress();
    p.note('planning', 'Understanding your request...');
    p.note('executing', 'Running tools...');
    p.step(const ChatStreamStep(taskId: 't1', capability: 'web.search', state: 'running'));
    expect(p.title, 'Running web.search');
    p.step(const ChatStreamStep(taskId: 't1', capability: 'web.search', state: 'completed'));
    p.step(const ChatStreamStep(taskId: 't2', capability: 'files.read', state: 'failed', error: 'denied'));
    p.finish();
    expect(p.entries.map((e) => e.text), [
      'Understanding your request…',
      'Running tools…',
      'Finished web.search',
      'Failed files.read — denied',
    ]);
    expect(p.entries.map((e) => e.state), [ProgressState.ok, ProgressState.ok, ProgressState.ok, ProgressState.failed]);
    expect(p.title, 'Done · 2 steps');
    expect(p.finished, isTrue);
  });

  test('a step still running when the request ends is settled; a failed turn says so', () {
    final p = RequestProgress();
    p.step(const ChatStreamStep(taskId: 't1', capability: 'a.b', state: 'running'));
    p.finish(failed: true);
    expect(p.entries.single.state, ProgressState.ok);
    expect(p.title, 'Failed · 1 step');
  });
}
