import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/core/api/api_client.dart';
import 'package:pai_mobile/plugins/permissions/permission_models.dart';
import 'package:pai_mobile/tasks/confirmation_service.dart';

import 'fakes.dart';

Map<String, dynamic> event({Map<String, dynamic>? confirmation, String key = 'type'}) => {
  key: 'task.confirmation_requested',
  'task_id': 't-1',
  'capability': 'camera.capture',
  'parameters': {'camera': 'front'},
  'reason': 'needs approval',
  'confirmation': ?confirmation,
};

ConfirmationService make(FakeApi api) => ConfirmationService(api: api, sessionId: 's1');

void main() {
  test('a request made by ANOTHER device is not shown here; one made by this device (or unknown) is', () {
    final api = FakeApi()..deviceId = 'phone';
    final svc = make(api)..handleMessage(jsonEncode({...event(), 'requested_by_device': 'desktop'}));
    expect(svc.pending, isNull);
    svc.handleMessage(jsonEncode({...event(), 'requested_by_device': 'phone'}));
    expect(svc.pending, isNotNull);
    final other = make(api)..handleMessage(jsonEncode(event()));
    expect(other.pending, isNotNull); // no origin known: ask here, as before
  });

  test('the socket URL is the WebSocket route the backend serves (WS /tasks/{session}/stream)', () {
    final u = confirmationSocketUri(wsBase: 'ws://h:8000', apiPrefix: '/api/v1', sessionId: 's 1', token: 'a+b');
    expect(u.toString(), 'ws://h:8000/api/v1/tasks/s%201/stream?token=a%2Bb');
    expect(u.path.endsWith('/tasks/stream'), isFalse); // not a WebSocket route
  });

  test('a single-use ticket replaces the login token in the socket URL (ISS-0442)', () {
    final u = confirmationSocketUri(
      wsBase: 'ws://h:8000',
      apiPrefix: '/api/v1',
      sessionId: 's1',
      token: 'jwt',
      ticket: 't+1',
    );
    expect(u.toString(), 'ws://h:8000/api/v1/tasks/s1/stream?ticket=t%2B1');
    expect(u.toString().contains('jwt'), isFalse);
  });

  test('an event with a confirmation block yields the server-provided scopes', () {
    final svc = make(FakeApi())
      ..handleMessage(jsonEncode(event(confirmation: confirmationJson(scopes: const ['once', 'session']))));
    final p = svc.pending!;
    expect(p.taskId, 't-1');
    expect(p.request.allowedScopes, [ConfirmationScope.once, ConfirmationScope.session]);
    expect(p.request.canBindParams, isTrue);
  });

  test('an older event with no confirmation block is "once only" — never wider', () {
    final svc = make(FakeApi())..handleMessage(jsonEncode(event()));
    expect(svc.pending!.request.allowedScopes, [ConfirmationScope.once]);
    expect(svc.pending!.request.canBindParams, isFalse);
  });

  test('the "event" key is accepted as well as "type"; other events are ignored', () {
    final svc = make(FakeApi());
    svc.handleMessage(jsonEncode({'type': 'task.completed', 'task_id': 'x'}));
    expect(svc.pending, isNull);
    svc.handleMessage(jsonEncode(event(key: 'event')));
    expect(svc.pending, isNotNull);
  });

  test('garbage frames are logged and ignored', () async {
    final svc = make(FakeApi());
    final logs = await captureLogs(() async {
      svc.handleMessage('not json');
      svc.handleMessage(jsonEncode({'type': 'task.confirmation_requested'})); // no id
    });
    expect(svc.pending, isNull);
    expect(logs.join('\n'), contains('Error parsing incoming WS message'));
  });

  test('confirmWith posts the exact decision body and clears pending', () async {
    final api = FakeApi()..routes['POST /tasks/t-1/confirm'] = (_) => {'ok': true};
    final svc = make(api)..handleMessage(jsonEncode(event(confirmation: confirmationJson())));
    var notified = 0;
    svc.addListener(() => notified++);
    await svc.confirmWith(ConfirmationDecision.always(binding: ParamBinding.any, days: 30));
    expect(api.calls.single.body, {
      'scope': 'always',
      'binding': {'mode': 'any', 'keys': []},
      'days': 30,
    });
    expect(svc.pending, isNull);
    expect(notified, 1);
  });

  for (final status in [400, 403, 409, 422]) {
    test('server $status is thrown as ConfirmationException and the task stays pending', () async {
      final api = FakeApi()
        ..routes['POST /tasks/t-1/confirm'] = (_) => throw ApiException(status, {'detail': 'nope $status'});
      final svc = make(api)..handleMessage(jsonEncode(event(confirmation: confirmationJson())));
      await expectLater(
        svc.confirmWith(ConfirmationDecision.once()),
        throwsA(isA<ConfirmationException>().having((e) => e.message, 'message', contains('nope'))),
      );
      expect(svc.pending, isNotNull);
    });
  }

  test('a 500 is rethrown as-is and the task stays pending', () async {
    final api = FakeApi()..routes['POST /tasks/t-1/confirm'] = (_) => throw ApiException(500, {'detail': 'boom'});
    final svc = make(api)..handleMessage(jsonEncode(event(confirmation: confirmationJson())));
    await captureLogs(() async {
      await expectLater(svc.confirmWith(ConfirmationDecision.once()), throwsA(isA<ApiException>()));
    });
    expect(svc.pending, isNotNull);
  });

  test('a second question that arrives while the first is being answered is asked next', () async {
    final api = FakeApi();
    final svc = make(api)..handleMessage(jsonEncode(event(confirmation: confirmationJson())));
    api.routes['POST /tasks/t-1/confirm'] = (_) {
      svc.handleMessage(jsonEncode({...event(), 'reason': 'Gmail asks you to confirm this as well.'}));
      return {'ok': true};
    };
    await svc.confirmWith(const ConfirmationDecision.once());
    expect(svc.pending, isNull, reason: 'the first dialog closes before the next one opens');
    await Future<void>.delayed(Duration.zero);
    expect(svc.pending!.reason, 'Gmail asks you to confirm this as well.');
  });

  test('confirmWith with nothing pending says so instead of posting', () async {
    final api = FakeApi();
    await expectLater(make(api).confirmWith(ConfirmationDecision.once()), throwsA(isA<ConfirmationException>()));
    expect(api.calls, isEmpty);
  });

  test('deny posts /deny and clears pending, even if the request fails', () async {
    final api = FakeApi()..routes['POST /tasks/t-1/deny'] = (_) => throw Unreachable();
    final svc = make(api)..handleMessage(jsonEncode(event(confirmation: confirmationJson())));
    await captureLogs(() => svc.deny());
    expect(api.calls.single.path, '/tasks/t-1/deny');
    expect(svc.pending, isNull);
  });

  Map<String, dynamic> paused(String id, {String session = 's1', String? by}) => {
    'id': id,
    'status': 'paused',
    'session_id': session,
    'capability': 'camera.capture',
    'confirmation': {...confirmationJson(), 'requested_by_device': ?by},
  };

  test('what was asked while the socket was down is found; other chats and devices are left out', () async {
    final api = FakeApi()..deviceId = 'phone';
    api.routes['GET /tasks'] = (_) => {
      'tasks': [paused('a', session: 'other'), paused('b', by: 'desktop'), paused('c')],
    };
    final svc = make(api);
    await svc.lookUp();
    expect(svc.pending!.taskId, 'c');
    final same = svc.pending;
    await svc.lookUp();
    expect(svc.pending, same); // the same question is not asked again
    api.routes['GET /tasks'] = (_) => {'tasks': <Object>[]};
    await svc.lookUp();
    expect(svc.pending, isNull); // answered elsewhere meanwhile
  });

  test('an answer given on another screen or device clears the question', () {
    final svc = make(FakeApi())..handleMessage(jsonEncode(event()));
    svc.handleMessage(jsonEncode({'type': 'task.confirmation_resolved', 'task_id': 'other'}));
    expect(svc.pending, isNotNull);
    svc.handleMessage(jsonEncode({'type': 'task.confirmation_resolved', 'task_id': 't-1', 'outcome': 'approved'}));
    expect(svc.pending, isNull);
  });
}
