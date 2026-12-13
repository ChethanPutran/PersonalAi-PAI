import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/tasks/request_timeline.dart';
import 'package:pai_mobile/tasks/task.dart';
import 'package:pai_mobile/ui/tasks/task_detail_screen.dart';

import '../ui/golden_harness.dart';
import 'helpers.dart';

class _Service extends CountingTaskService {
  _Service(super.items);
  final requested = <String>[];

  @override
  Future<RequestTimeline> getRequestTimeline(String requestId) async {
    requested.add(requestId);
    return RequestTimeline.fromJson(requestId, {
      'stages': [
        {
          'stage': 1,
          'title': 'Planned',
          'status': 'executing',
          'steps': [
            {'id': 'task_1', 'name': 'Capture photo', 'capability': 'camera.capture', 'status': 'pending'},
          ],
        },
      ],
    });
  }
}

void main() {
  setUpAll(loadPaiFonts);

  testWidgets('a task that came from a plan shows its request steps', (t) async {
    final task = mk('a').copyWith(); // no request: nothing to show
    final planned = Task.fromJson({...task.toJson(), 'trace_id': 'req-7', 'step_id': 'task_1'});
    final service = _Service([planned]);
    await pumpHud(t, TaskDetailScreen(initialTask: planned, service: service));
    await t.pump(const Duration(seconds: 1));
    expect(service.requested, ['req-7']);
    expect(find.byKey(const Key('request-timeline')), findsOneWidget);
    expect(find.text('Capture photo'), findsOneWidget);
  });

  testWidgets('a task no plan created has no steps section and asks for no timeline', (t) async {
    final plain = mk('b');
    final service = _Service([plain]);
    await pumpHud(t, TaskDetailScreen(initialTask: plain, service: service));
    await t.pump(const Duration(seconds: 1));
    expect(service.requested, isEmpty);
    expect(find.byKey(const Key('request-timeline')), findsNothing);
  });
}
