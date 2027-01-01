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

  test('a step the script did not come to stays muted and is not counted', () {
    final p = RequestProgress();
    p.step(const ChatStreamStep(taskId: 'c1', capability: 'files.list', state: 'completed'));
    p.step(
      const ChatStreamStep(
        taskId: 'c2',
        capability: 'notifications.send',
        state: 'not_needed',
        title: 'Telling the phone',
      ),
    );
    p.finish();
    expect(p.entries.last.text, 'Telling the phone · not needed');
    expect(p.entries.last.state, ProgressState.pending);
    expect(p.title, 'Done · 1 step');
  });

  test('status, step and done frames carry the server time', () {
    final st = ChatStreamEvent.fromSse(
      const SseEvent(event: 'status', data: '{"stage":"planning","message":"Planning","elapsed_ms":120}'),
    );
    expect((st as ChatStreamStatus).elapsedMs, 120);
    final step = ChatStreamEvent.fromSse(
      const SseEvent(event: 'step', data: '{"task_id":"t1","state":"completed","duration_ms":800,"elapsed_ms":2900}'),
    );
    expect((step as ChatStreamStep).elapsedMs, 2900);
    final done = ChatStreamEvent.fromSse(
      const SseEvent(event: 'done', data: '{"message":"ok","status":"completed","session_id":"s","elapsed_ms":4200}'),
    );
    expect((done as ChatStreamDone).response.elapsedMs, 4200);
    final old = ChatStreamEvent.fromSse(const SseEvent(event: 'status', data: '{"stage":"x","message":"y"}'));
    expect((old as ChatStreamStatus).elapsedMs, isNull, reason: 'an older server sends no time');
  });

  test('every stage line and step gets its time and the title the total', () {
    final p = RequestProgress();
    p.note('planning', 'Understanding your request...', elapsedMs: 0);
    p.step(const ChatStreamStep(taskId: 't1', capability: 'files.list', state: 'running', elapsedMs: 2100));
    p.step(
      const ChatStreamStep(
        taskId: 't1',
        capability: 'files.list',
        state: 'completed',
        durationMs: 800,
        elapsedMs: 2900,
      ),
    );
    p.note('reply', 'Writing the reply', elapsedMs: 2950);
    p.finish(totalMs: 4200);
    expect(p.entries.map((e) => e.duration?.inMilliseconds), [2100, 800, 1250]);
    expect(p.total, const Duration(milliseconds: 4200));
    expect(p.title, 'Done · 1 step · 4.2 s');
    expect(progressDurationLabel(const Duration(milliseconds: 1250)), '1.3 s');
  });

  test('a planned step that starts ends the stage line before it', () {
    final p = RequestProgress();
    p.note('planning', 'Planning', elapsedMs: 100);
    p.plan(
      const ChatStreamPlan(
        steps: [ChatPlanStep(taskId: 't1', capability: 'files.list')],
      ),
    );
    p.step(const ChatStreamStep(taskId: 't1', capability: 'files.list', state: 'running', elapsedMs: 1600));
    expect(p.entries.first.state, ProgressState.ok);
    expect(p.entries.first.duration, const Duration(milliseconds: 1500));
  });

  test('without server times nothing is timed and the title is as before', () {
    final p = RequestProgress();
    p.note('planning', 'Planning');
    p.step(const ChatStreamStep(taskId: 't1', capability: 'a.b', state: 'running'));
    p.step(const ChatStreamStep(taskId: 't1', capability: 'a.b', state: 'completed'));
    p.finish();
    expect(p.entries.every((e) => e.duration == null), isTrue);
    expect(p.title, 'Done · 1 step');
  });
}
