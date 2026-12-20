import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/chat/chat_stream.dart';
import 'package:pai_mobile/chat/request_progress.dart';
import 'package:pai_mobile/chat/sse_client.dart';
import 'package:pai_mobile/models/chat.dart';
import 'package:pai_mobile/ui/chat/chat_quiet.dart';

import '../ui/golden_harness.dart';

/// The plan card's data from `POST /chat/stream` (plan, step, confirm frames) and how the quiet card shows it, as on
/// the Assistant / PhoneAssistant boards.
void main() {
  setUpAll(loadPaiFonts);

  const planJson =
      '{"stage":1,"steps":['
      '{"task_id":"t1","capability":"files.read","title":"Read disk-policy.md","device_id":"d1",'
      '"device_name":"Desk Linux","depends_on":[]},'
      '{"task_id":"t2","capability":"shell.exec","title":"Measure the folders in /var/log","device_id":"d1",'
      '"device_name":"Desk Linux","depends_on":["t1"]},'
      '{"task_id":"t3","capability":"text.compare","title":"Compare the 3 largest with the rules","device_id":null,'
      '"device_name":null,"depends_on":["t2"]}]}';

  RequestProgress board() {
    final p = RequestProgress();
    p.plan(ChatStreamEvent.fromSse(const SseEvent(event: 'plan', data: planJson))! as ChatStreamPlan);
    p.step(
      ChatStreamEvent.fromSse(
            const SseEvent(
              event: 'step',
              data:
                  '{"task_id":"t1","capability":"files.read","state":"running","title":"Read disk-policy.md",'
                  '"device_id":"d1","device_name":"Desk Linux"}',
            ),
          )!
          as ChatStreamStep,
    );
    p.step(
      const ChatStreamStep(
        taskId: 't1',
        capability: 'files.read',
        state: 'completed',
        title: 'Read disk-policy.md',
        deviceName: 'Desk Linux',
        durationMs: 412,
        summary: '48 lines',
      ),
    );
    p.step(const ChatStreamStep(taskId: 't2', capability: 'shell.exec', state: 'running'));
    final confirm =
        ChatStreamEvent.fromSse(const SseEvent(event: 'confirm', data: '{"task_id":"t2"}'))! as ChatStreamConfirm;
    p.confirm(confirm.taskId, waiting: !confirm.done);
    return p;
  }

  test('a plan frame lists every step as pending, in order, with titles and devices', () {
    final p = RequestProgress();
    p.plan(ChatStreamEvent.fromSse(const SseEvent(event: 'plan', data: planJson))! as ChatStreamPlan);
    expect(p.entries.map((e) => e.text), [
      'Read disk-policy.md',
      'Measure the folders in /var/log',
      'Compare the 3 largest with the rules',
    ]);
    expect(p.entries.every((e) => e.state == ProgressState.pending), isTrue);
    expect(p.stepCount, 0, reason: 'nothing has run yet');
    expect(p.deviceName, 'Desk Linux');
  });

  test('steps keep their title; duration on finish; a confirm marks the step as needing you until it ends', () {
    final p = board();
    expect(p.entries[0].state, ProgressState.ok);
    expect(p.entries[0].duration, const Duration(milliseconds: 412));
    expect(p.entries[1].state, ProgressState.waiting);
    expect(p.entries[1].text, 'Measure the folders in /var/log', reason: 'the plan title survives a step without one');
    // A repeated "running" step event does not hide the approval.
    p.step(const ChatStreamStep(taskId: 't2', capability: 'shell.exec', state: 'running'));
    expect(p.entries[1].state, ProgressState.waiting);
    final done =
        ChatStreamEvent.fromSse(const SseEvent(event: 'confirm_done', data: '{"task_id":"t2"}'))! as ChatStreamConfirm;
    p.confirm(done.taskId, waiting: !done.done);
    expect(p.entries[1].state, ProgressState.running);
    p.finish();
    expect(p.entries[2].state, ProgressState.pending, reason: 'a step that never ran is not reported done');
    expect(p.title, 'Done · 2 steps');
  });

  test('a finished step keeps what it produced; a failed or running one shows none', () {
    final p = board();
    expect(p.entries[0].summary, '48 lines');
    expect(p.entries[1].summary, isNull);
    p.step(const ChatStreamStep(taskId: 't3', capability: 'text.compare', state: 'failed', summary: 'ignored'));
    expect(p.entries[2].summary, isNull, reason: 'a result line only for a step that worked');
    final parsed =
        ChatStreamEvent.fromSse(
              const SseEvent(event: 'step', data: '{"task_id":"t1","state":"completed","summary":"12 entries"}'),
            )!
            as ChatStreamStep;
    expect(parsed.summary, '12 entries');
  });

  test('once the steps are listed, "Plan ready" and "Running N tool tasks" only move the title', () {
    final p = RequestProgress()..note('planning', 'Understanding your request...', elapsedMs: 0);
    p.plan(ChatStreamEvent.fromSse(const SseEvent(event: 'plan', data: planJson))! as ChatStreamPlan);
    p.note('planned', 'Plan ready: 3 step(s)', elapsedMs: 1900);
    p.note('executing', 'Running 3 tool task(s)...', elapsedMs: 1950);
    expect(p.entries.where((e) => e.taskId == null).map((e) => e.text), ['Understanding your request…']);
    expect(p.title, 'Running 3 tool task(s)…');
    p.note('replying', 'Composing reply...', elapsedMs: 4000);
    expect(p.entries.last.text, 'Composing reply…', reason: 'a stage after the steps is still a line');
  });

  test('a step frame from an older server (no title) keeps the old wording', () {
    final p = RequestProgress()..step(const ChatStreamStep(taskId: 'x', capability: 'web.search', state: 'running'));
    expect(p.entries.single.text, 'Running web.search');
  });

  test('sessions read the preview; messages the attachment sizes', () {
    final s = ChatSessionSummary.fromJson({
      'id': 's',
      'title': 'Logs',
      'message_count': 2,
      'preview': 'Waiting for your approval',
    });
    expect(chatSnippet(s, DateTime(2026, 11, 23)), 'Waiting for your approval');
    final m = ChatMessage.fromJson({
      'id': 'm',
      'role': 'user',
      'content': 'hi',
      'created_at': '2026-11-23T10:00:00Z',
      'attachments': [
        {'id': 'a', 'name': 'disk-policy.md', 'size': 4096},
        {'id': 'b', 'name': 'old.txt', 'size': null},
      ],
    });
    expect(m.attachmentSizes, {'disk-policy.md': 4096});
  });

  for (final (name, size) in [('desktop', const Size(1280, 800)), ('phone', const Size(390, 844))]) {
    testWidgets('the quiet card shows the board\'s states ($name)', (t) async {
      final p = board();
      await pumpHud(
        t,
        Scaffold(
          body: Padding(
            padding: const EdgeInsets.all(16),
            child: QuietPlanCard(progress: p, live: true),
          ),
        ),
        size: size,
        mode: ThemeMode.light,
        look: AppLook.quiet,
      );
      expect(find.text('Plan · 3 steps'), findsOneWidget);
      expect(find.text('Needs you'), findsOneWidget);
      expect(find.text('⎿ 48 lines'), findsOneWidget, reason: 'what the finished step produced, under it');
      if (name == 'desktop') {
        expect(find.text('0.4 s'), findsOneWidget);
        expect(find.byKey(const Key('chat-plan-device')), findsOneWidget);
        expect(find.text('Next'), findsNothing);
      } else {
        expect(find.text('Desk Linux · 0.4 s'), findsOneWidget, reason: 'the device that ran the step, and its time');
        expect(find.text('Next'), findsOneWidget);
      }
      expect(t.takeException(), isNull);
    });
  }

  test('durations read like the board', () {
    expect(QuietPlanCard.durationLabel(const Duration(milliseconds: 412)), '0.4 s');
    expect(QuietPlanCard.durationLabel(const Duration(seconds: 12)), '12 s');
    expect(QuietPlanCard.durationLabel(const Duration(minutes: 3)), '3 min');
  });
}
