import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/plugins/permissions/permission_models.dart';
import 'package:pai_mobile/tasks/confirmation_service.dart';

import 'fakes.dart';

/// Several steps that wait, answered together (PAI-ORCH-045, 4.2): which question is shown, what is sent, and what
/// happens when an answer is given elsewhere or a message was missed.

String ask(String id, {String reason = 'needs approval', String? by}) => jsonEncode({
  'type': 'task.confirmation_requested',
  'task_id': id,
  'capability': 'files.write',
  'reason': reason,
  'confirmation': confirmationJson(capability: 'files.write'),
  'requested_by_device': ?by,
});

String done(String id) => jsonEncode({'type': 'task.confirmation_resolved', 'task_id': id, 'outcome': 'approved'});

Map<String, dynamic> groupJson(
  String id,
  List<String> steps, {
  String status = 'open',
  String session = 's1',
  String? by,
}) => {
  'id': id,
  'status': status,
  'session_id': session,
  'requested_by_device': by,
  'items': [
    for (final step in steps)
      {
        'task_id': step,
        'title': 'Step $step',
        'alone': false,
        'confirmation': confirmationJson(capability: 'files.write'),
      },
  ],
};

String group(String id, List<String> steps, {String status = 'open', String? by}) =>
    jsonEncode({'type': 'approval.group', ...groupJson(id, steps, status: status, by: by)});

void main() {
  late FakeApi api;
  late ConfirmationService svc;
  late int notified;

  setUp(() {
    api = FakeApi()..deviceId = 'phone';
    svc = ConfirmationService(api: api, sessionId: 's1');
    notified = 0;
    svc.addListener(() => notified++);
  });

  List<String>? shown() => svc.group?.items.map((one) => one.taskId).toList();

  Map<String, dynamic> paused(String id) => {
    'id': id,
    'status': 'paused',
    'session_id': 's1',
    'capability': 'files.write',
    'confirmation': confirmationJson(capability: 'files.write'),
  };

  test('a group takes the place of the questions about its steps', () {
    svc
      ..handleMessage(ask('a'))
      ..handleMessage(ask('b'));
    expect(svc.pending!.taskId, 'a');
    expect(notified, 1, reason: 'the question that is shown did not change with the second');
    svc.handleMessage(group('g', ['a', 'b']));
    expect(svc.pending, isNull);
    expect(shown(), ['a', 'b']);
  });

  test('the name of a frame is its "event"; "type" can be the kind of the task', () {
    Map<String, dynamic> frame(String raw, String event) => {
      ...jsonDecode(raw) as Map<String, dynamic>,
      'type': 'one_shot',
      'event': event,
    };
    svc.handleMessage(frame(ask('a'), 'task.confirmation_requested'));
    expect(svc.pending!.taskId, 'a');
    svc.handleMessage(frame(group('g', ['a', 'b']), 'approval.group'));
    expect(shown(), ['a', 'b']);
    svc.handleMessage(frame(done('a'), 'task.confirmation_resolved'));
    expect(shown(), ['b']);
  });

  test('a question that is in no group stays until it is answered, then the group comes', () {
    svc
      ..handleMessage(ask('shell'))
      ..handleMessage(group('g', ['a', 'b']));
    expect(svc.pending!.taskId, 'shell');
    expect(svc.group, isNull);
    svc.handleMessage(done('shell'));
    expect(shown(), ['a', 'b']);
  });

  test('a step answered elsewhere leaves the group; the last one ends it', () {
    svc
      ..handleMessage(group('g', ['a', 'b']))
      ..handleMessage(done('a'));
    expect(shown(), ['b']);
    svc.handleMessage(done('b'));
    expect(svc.group, isNull);
  });

  test('a group of another device is not asked here, and the end of another group changes nothing', () {
    svc.handleMessage(group('g', ['a', 'b'], by: 'desktop'));
    expect(svc.group, isNull);
    svc
      ..handleMessage(group('g', ['a', 'b'], by: 'phone'))
      ..handleMessage(group('old', [], status: 'expired'));
    expect(shown(), ['a', 'b']);
  });

  test('the answer names every step, and nothing waits afterwards', () async {
    api.routes['POST /approvals/g'] = (_) => {
      'results': [
        {'task_id': 'b', 'outcome': 'declined'},
        {'task_id': 'a', 'outcome': 'approved'},
      ],
    };
    svc
      ..handleMessage(ask('a'))
      ..handleMessage(ask('b'))
      ..handleMessage(group('g', ['a', 'b']));
    await svc.answerGroup(approve: ['a'], decline: ['b']);
    expect(api.calls.single.body, {
      'approve': ['a'],
      'decline': ['b'],
    });
    expect(svc.group, isNull);
    expect(svc.pending, isNull);
  });

  test('a step the server did not take the answer for is looked up, with what it asks now', () async {
    api.routes['POST /approvals/g'] = (_) => {
      'results': [
        {'task_id': 'a', 'outcome': 'not_answered', 'code': 'not_waiting'},
        {'task_id': 'b', 'outcome': 'not_answered', 'code': 'not_waiting'},
      ],
    };
    api.routes['GET /tasks'] = (_) => {
      'tasks': [
        {...paused('b'), 'confirmation': confirmationJson(capability: 'files.write', reason: 'It asks as well.')},
      ],
    };
    svc
      ..handleMessage(ask('a'))
      ..handleMessage(ask('b'))
      ..handleMessage(group('g', ['a', 'b']));
    await svc.answerGroup(approve: ['a', 'b'], decline: []);
    expect(svc.pending, isNull);
    await pumpEventQueue();
    expect(svc.pending!.taskId, 'b');
    expect(svc.pending!.reason, 'It asks as well.');
  });

  test('what arrives while the answer is on its way is handled after it, in order', () async {
    api.routes['POST /approvals/g'] = (_) {
      svc
        ..handleMessage(done('a'))
        ..handleMessage(ask('a', reason: 'The service asks as well.'))
        ..handleMessage(group('g', [], status: 'answered'));
      return {'results': <Object>[]};
    };
    svc
      ..handleMessage(ask('a'))
      ..handleMessage(ask('b'))
      ..handleMessage(group('g', ['a', 'b']));
    await svc.answerGroup(approve: ['a', 'b'], decline: []);
    expect(svc.pending, isNull);
    await Future<void>.delayed(Duration.zero);
    expect(svc.pending!.reason, 'The service asks as well.');
  });

  test('a refusal is thrown and the question stays; an unreachable server too', () async {
    svc.handleMessage(group('g', ['a', 'b']));
    api.routes['POST /approvals/g'] = (_) => throw ApiException(409, {
      'detail': {'code': 'invalid_state', 'message': 'This question is being answered already.'},
    });
    await expectLater(
      svc.answerGroup(approve: ['a'], decline: ['b']),
      throwsA(isA<ConfirmationException>().having((e) => e.message, 'message', contains('already'))),
    );
    api.routes['POST /approvals/g'] = (_) => throw Unreachable();
    await expectLater(svc.answerGroup(approve: ['a'], decline: ['b']), throwsA(isA<Unreachable>()));
    expect(shown(), ['a', 'b']);
  });

  test('a group that is not open any more goes away, and what still waits is looked up', () async {
    svc
      ..handleMessage(ask('a'))
      ..handleMessage(ask('b'))
      ..handleMessage(group('g', ['a', 'b']));
    api.routes['GET /tasks'] = (_) => {
      'tasks': [paused('b')],
    };
    await svc.answerGroup(approve: ['a', 'b'], decline: []); // 404: no such route
    await pumpEventQueue();
    expect(svc.group, isNull);
    expect(svc.pending!.taskId, 'b');
  });

  test(
    'a group that opened while the socket was down is found; those of other chats and devices are left out',
    () async {
      api.routes['GET /tasks'] = (_) => {
        'tasks': [paused('a'), paused('b')],
      };
      api.routes['GET /approvals'] = (_) => {
        'groups': [
          groupJson('x', ['m', 'n'], session: 'other'),
          groupJson('y', ['o', 'p'], by: 'desktop'),
          groupJson('g', ['a', 'b']),
        ],
      };
      await svc.lookUp();
      expect(svc.group!.id, 'g');
      final same = svc.group;
      await svc.lookUp();
      expect(svc.group, same, reason: 'the same question is not asked again');
      expect(notified, 1);
    },
  );

  test('a server without group questions: each step is asked by itself', () async {
    api.routes['GET /tasks'] = (_) => {
      'tasks': [paused('a'), paused('b')],
    };
    await svc.lookUp();
    expect(svc.pending!.taskId, 'a');
    svc.handleMessage(done('a'));
    expect(svc.pending!.taskId, 'b');
  });

  test('a list that is older than an answer is not used', () async {
    svc.handleMessage(ask('a'));
    api.routes['GET /tasks'] = (_) {
      svc.handleMessage(done('a'));
      return {
        'tasks': [paused('a')],
      };
    };
    await svc.lookUp();
    expect(svc.pending, isNull);
  });

  test('a frame without usable steps opens nothing', () async {
    final logs = await captureLogs(() async {
      svc
        ..handleMessage(jsonEncode({'type': 'approval.group', 'id': 'g', 'status': 'open', 'items': 'x'}))
        ..handleMessage(
          jsonEncode({
            'type': 'approval.group',
            'id': 'g',
            'status': 'open',
            'items': <Object>[{}],
          }),
        )
        ..handleMessage(jsonEncode({'type': 'approval.group'}));
    });
    expect(svc.group, isNull);
    expect(logs, isEmpty);
  });
}
