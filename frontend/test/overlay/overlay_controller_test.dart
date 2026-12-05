import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/agents/agent_service.dart';
import 'package:pai_mobile/overlay/overlay_controller.dart';
import 'package:pai_mobile/plugins/permissions/permission_models.dart';
import 'package:pai_mobile/tasks/task.dart';
import 'package:pai_mobile/tasks/task_service.dart';

Task _waiting(String id, {bool waiting = true, String? by}) => Task.fromJson({
      'id': id,
      'status': waiting ? 'paused' : 'running',
      'capability': 'computer.click',
      'confirmation': waiting
          ? {
              'capability': 'computer.click',
              'risk': 'high',
              'requested_by_device': ?by,
              'allowed_scopes': ['once', 'session'],
              'default_binding': {'mode': 'any'},
              'agent_tools': ['computer.type'],
              'parameters_summary': [
                {'name': 'element_id', 'value_preview': '7'}
              ],
            }
          : null,
    });

class _Tasks implements TaskService {
  _Tasks(this.paused);
  List<Task> paused;
  final calls = <String>[];
  @override
  dynamic noSuchMethod(Invocation i) => super.noSuchMethod(i);
  @override
  Future<List<Task>> getTasks({String? status}) async => paused;
  @override
  Future<void> confirm(String id, ConfirmationDecision d) async =>
      calls.add('confirm:$id:${d.scope.name}${d.agentTools ? ':tools' : ''}${d.binding == ParamBinding.any ? ':any' : ''}');
  @override
  Future<void> deny(String id) async => calls.add('deny:$id');
}

class _Agents implements AgentService {
  _Agents(this.list_);
  final List<AgentRunInfo> list_;
  final calls = <String>[];
  @override
  dynamic noSuchMethod(Invocation i) => super.noSuchMethod(i);
  @override
  Future<List<AgentRunInfo>> list() async => list_;
  @override
  Future<void> cancel(String id) async => calls.add('cancel:$id');
}

AgentRunInfo _agent(AgentRunState s) =>
    AgentRunInfo(id: 'a1', name: 'n', goal: 'open settings', state: s, steps: 3);

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  test('summary: running agent + a waiting approval', () {
    final s = summarize([_agent(AgentRunState.running)], [_waiting('t1')]);
    expect(s.agentActive, isTrue);
    expect(s.status, contains('open settings'));
    expect(s.approval!['taskId'], 't1');
    expect(s.approval!['risk'], 'high');
    expect(s.approval!['detail'], contains('element_id: 7'));
    expect(s.approval!['scopes'], 'once,session');       // the panel offers only what the server allows
    expect(s.approval!['agentTools'], 'true');
  });

  test('summary: nothing running, nothing waiting', () {
    final s = summarize([_agent(AgentRunState.completed)], [_waiting('t1', waiting: false)]);
    expect(s.agentActive, isFalse);
    expect(s.approval, isNull);
    expect(s.status, 'No agent is running');
  });

  group('who is asked, and where', () {
    final agents = [_agent(AgentRunState.running)];

    test('only the device that made the request is asked', () {
      final t = _waiting('t1', by: 'desktop');
      expect(summarize(agents, [t], thisDeviceId: 'phone').approval, isNull);
      expect(summarize(agents, [t], thisDeviceId: 'desktop').approval!['taskId'], 't1');
    });

    test('a request with no known origin is shown on any device', () {
      expect(summarize(agents, [_waiting('t1')], thisDeviceId: 'phone').approval, isNotNull);
    });

    test('with the app in front the panel stays quiet: the app shows the approval itself', () {
      final t = _waiting('t1', by: 'phone');
      expect(summarize(agents, [t], thisDeviceId: 'phone', appInForeground: true).approval, isNull);
      expect(summarize(agents, [t], thisDeviceId: 'phone', appInForeground: false).approval, isNotNull);
    });
  });

  group('panel taps', () {
    late _Tasks tasks;
    late _Agents agents;
    late OverlayController c;
    final pushed = <MethodCall>[];
    var voice = 0;

    setUp(() {
      pushed.clear();
      voice = 0;
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(const MethodChannel('pai/overlay'), (call) async {
        pushed.add(call);
        return null;
      });
      tasks = _Tasks([_waiting('t1')]);
      agents = _Agents([_agent(AgentRunState.running)]);
      c = OverlayController(agents: agents, tasks: tasks, openVoice: () async => voice++)..start();
    });
    tearDown(() => c.stop());

    test('approve is "once", for the task the server still has waiting', () async {
      await c.handleAction('approve', {'taskId': 't1'});
      expect(tasks.calls, ['confirm:t1:once']);
    });

    test('approve for this session (with the agent tools) when the server allows it', () async {
      await c.handleAction('approve', {'taskId': 't1', 'scope': 'session', 'agentTools': true});
      expect(tasks.calls, ['confirm:t1:session:tools:any']);
    });

    test('a scope the server did not allow falls back to once', () async {
      await c.handleAction('approve', {'taskId': 't1', 'scope': 'always'});
      expect(tasks.calls, ['confirm:t1:once']);
    });

    test('a stale approve (task no longer waiting) does nothing', () async {
      tasks.paused = [];
      await c.handleAction('approve', {'taskId': 't1'});
      expect(tasks.calls, isEmpty);
    });

    test('deny, stop and talk', () async {
      await c.handleAction('deny', {'taskId': 't1'});
      await c.handleAction('stop', {'agentId': 'a1'});
      await c.handleAction('talk', {});
      expect(tasks.calls, ['deny:t1']);
      expect(agents.calls, ['cancel:a1']);
      expect(voice, 1);
    });
  });
}
