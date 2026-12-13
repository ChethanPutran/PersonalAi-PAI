import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/tasks/request_timeline.dart';
import 'package:pai_mobile/ui/tasks/request_timeline_view.dart';

import 'golden_harness.dart';

RequestTimeline _timeline({String? device}) => RequestTimeline(
  requestId: 'r',
  stages: [
    TimelineStage(
      stage: 1,
      title: 'Planned',
      status: 'completed',
      steps: [
        TimelineStep(
          id: 'task_1',
          name: 'Capture photo',
          capability: 'camera.capture',
          state: PlanStepState.completed,
          deviceId: device,
          taskId: device == null ? null : 't1',
        ),
        const TimelineStep(id: 'task_2', name: 'Reply', capability: 'chat.reply', state: PlanStepState.pending),
      ],
    ),
  ],
);

Widget _page(Widget child) => Scaffold(body: SingleChildScrollView(child: child));

void main() {
  setUpAll(loadPaiFonts);

  testWidgets('steps show their state and, when the task is known, the device by name', (t) async {
    final opened = <String>[];
    await pumpHud(
      t,
      _page(
        RequestTimelineView(
          load: () async => _timeline(device: 'pixel-8'),
          deviceName: (id) => id == 'pixel-8' ? 'Pixel 8' : null,
          onOpenTask: opened.add,
        ),
      ),
    );
    await t.pump();
    expect(find.text('Capture photo'), findsOneWidget);
    expect(find.text('on Pixel 8'), findsOneWidget);
    expect(find.text('DONE'), findsOneWidget);
    expect(find.text('WAITING'), findsOneWidget);
    expect(find.textContaining('on '), findsOneWidget, reason: 'the step with no task shows no device');
    await t.tap(find.text('Capture photo'));
    expect(opened, ['t1']);
  });

  testWidgets('a request with no steps says so', (t) async {
    await pumpHud(
      t,
      _page(
        RequestTimelineView(
          load: () async => const RequestTimeline(requestId: 'r', stages: []),
        ),
      ),
    );
    await t.pump();
    expect(find.byKey(const Key('timeline-empty')), findsOneWidget);
  });

  testWidgets('a failed load says so and Retry loads again', (t) async {
    var calls = 0;
    await pumpHud(
      t,
      _page(
        RequestTimelineView(
          load: () async {
            calls++;
            if (calls == 1) throw StateError('down');
            return _timeline();
          },
        ),
      ),
    );
    await t.pump();
    expect(find.text('Could not load the steps.'), findsOneWidget);
    await t.tap(find.byKey(const Key('timeline-retry')));
    await t.pump();
    expect(find.text('Capture photo'), findsOneWidget);
    expect(calls, 2);
  });
}
