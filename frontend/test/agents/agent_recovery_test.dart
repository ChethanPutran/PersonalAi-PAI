import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/agents/agent_recovery.dart';
import 'package:pai_mobile/agents/agent_service.dart';

class _FakeService implements AgentService {
  _FakeService(this.agents);
  final List<AgentRunInfo> agents;
  final calls = <String>[];
  @override
  dynamic noSuchMethod(Invocation i) => super.noSuchMethod(i);
  @override
  Future<List<AgentRunInfo>> list() async => agents;
  @override
  Future<void> resume(String id) async => calls.add('resume:$id');
  @override
  Future<void> cancel(String id) async => calls.add('cancel:$id');
  @override
  Future<void> pause(String id) async => calls.add('pause:$id');
}

AgentRunInfo _a(String id, AgentRunState s, {String? reason}) =>
    AgentRunInfo(id: id, name: id, goal: 'open settings', state: s, pauseReason: reason);

void main() {
  testWidgets('continue resumes a paused agent, stop cancels, finished agents are ignored', (tester) async {
    final key = GlobalKey<NavigatorState>();
    await tester.pumpWidget(MaterialApp(navigatorKey: key, home: const Scaffold()));
    final svc = _FakeService([
      _a('p', AgentRunState.paused, reason: 'device_offline'),
      _a('r', AgentRunState.running),
      _a('done', AgentRunState.completed),
    ]);
    final answers = {'p': RecoveryChoice.keepGoing, 'r': RecoveryChoice.stop};
    final asked = <String>[];
    final rec = AgentRecovery(
      service: svc,
      navigatorKey: key,
      ask: (a) async {
        asked.add(a.id);
        return answers[a.id];
      },
    );
    await rec.check();
    expect(asked, ['p', 'r']);
    expect(svc.calls, ['resume:p', 'cancel:r']);
    await rec.check(); // the same agent+state is not asked twice
    expect(asked, ['p', 'r']);
  });

  testWidgets('the dialog says it was paused because the device went offline', (tester) async {
    final key = GlobalKey<NavigatorState>();
    await tester.pumpWidget(MaterialApp(navigatorKey: key, home: const Scaffold()));
    final a = _a('p', AgentRunState.paused, reason: 'device_offline');
    expect(a.pausedByDeviceLoss, isTrue);
    expect(recoveryMessage(a), contains('went offline'));
    final f = showAgentRecoveryDialog(key.currentContext!, a);
    await tester.pumpAndSettle();
    expect(find.text('Agent recovered'), findsOneWidget);
    await tester.tap(find.byKey(const Key('agent-recovery-continue')));
    await tester.pumpAndSettle();
    expect(await f, RecoveryChoice.keepGoing);
  });
}
