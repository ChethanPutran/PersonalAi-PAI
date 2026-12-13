import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/tasks/request_timeline.dart';
import 'package:pai_mobile/tasks/task.dart';
import 'package:pai_mobile/tasks/task_service.dart';

import 'helpers.dart';

const _body = {
  'goal_id': 'req-1',
  'stages': [
    {
      'stage': 1,
      'title': 'Planned',
      'status': 'completed',
      'steps': [
        {'id': 'task_1', 'name': 'Find logs', 'capability': 'files.list', 'status': 'completed'},
        {'id': 'task_2', 'name': 'Reply', 'capability': 'chat.reply', 'status': 'brand_new_status'},
      ],
    },
  ],
};

class _Api extends ApiClient {
  _Api(this.timeline, this.tasks) : super(baseUrl: 'http://test', apiPrefix: '/api/v1');
  final Object? timeline;
  final Object? tasks; // a thrown value fails the task list
  @override
  Future<dynamic> get(String path, {Map<String, String>? query}) async {
    if (path.endsWith('/timeline')) return timeline;
    if (tasks is Exception) throw tasks!;
    return tasks;
  }
}

Task _step(String id, String step, {int stage = 1, String request = 'req-1'}) => Task.fromJson({
  'id': id,
  'title': 't',
  'status': 'completed',
  'trace_id': request,
  'step_id': step,
  'stage': stage,
  'device_id': 'pixel-8',
});

void main() {
  test('a task reads its request, step and stage from the server fields', () {
    final task = _step('t1', 'task_1', stage: 2);
    expect((task.requestId, task.stepId, task.stage), ('req-1', 'task_1', 2));
    final plain = Task.fromJson({'id': 't2', 'title': 'x', 'status': 'queued'});
    expect((plain.requestId, plain.stepId, plain.stage), (null, null, 1));
    expect(task.copyWith(title: 'renamed').stepId, 'task_1', reason: 'copyWith keeps the link');
  });

  test('the timeline reads stages and steps, and an unknown step status is unknown, not an error', () {
    final timeline = RequestTimeline.fromJson('req-1', _body);
    expect(timeline.stages.single.steps.map((s) => s.state), [PlanStepState.completed, PlanStepState.unknown]);
    expect(RequestTimeline.fromJson('x', 'nonsense').stages, isEmpty);
  });

  test('joining gives a step its task device by stage and step id, and never guesses one', () {
    final joined = RequestTimeline.fromJson('req-1', _body).joinTasks([
      _step('t1', 'task_1'),
      _step('t9', 'task_2', stage: 2), // same step id, other stage: not this step
      _step('t8', 'task_1', request: 'other'), // other request
    ]);
    final steps = joined.stages.single.steps;
    expect((steps[0].deviceId, steps[0].taskId), ('pixel-8', 't1'));
    expect((steps[1].deviceId, steps[1].taskId), (null, null));
  });

  test('the service joins the user tasks, and still returns the steps when the task list fails', () async {
    final tasksJson = {
      'tasks': [
        {'id': 't1', 'title': 't', 'status': 'completed', 'trace_id': 'req-1', 'step_id': 'task_1', 'device_id': 'd1'},
      ],
    };
    final ok = await TaskService(_Api(_body, tasksJson)).getRequestTimeline('req-1');
    expect(ok.stages.single.steps.first.deviceId, 'd1');
    final degraded = await TaskService(_Api(_body, StateError('down'))).getRequestTimeline('req-1');
    expect(degraded.stages.single.steps, hasLength(2));
    expect(degraded.stages.single.steps.first.deviceId, isNull);
  });

  test('helpers still build', () => expect(mk('a').requestId, isNull));
}
