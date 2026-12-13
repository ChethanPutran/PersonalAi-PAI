import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/agents/agent_service.dart';
import 'package:pai_mobile/ui/agents/agent_detail_screen.dart';
import 'package:pai_mobile/ui/agents/agents_screen.dart';

AgentRunInfo _a(String id, AgentRunState s, {String goal = 'open settings', String? reason, String? q}) => AgentRunInfo(
  id: id,
  name: id,
  goal: goal,
  state: s,
  steps: 3,
  pauseReason: reason,
  pendingQuestion: q,
  tools: const ['computer.click'],
);

class _Svc implements AgentService {
  _Svc(this.agents);
  List<AgentRunInfo> agents;
  final calls = <String>[];
  List<String> startedTools = const [];
  String? startedGoal;
  @override
  dynamic noSuchMethod(Invocation i) => super.noSuchMethod(i);
  @override
  Future<List<AgentRunInfo>> list() async => agents;
  @override
  Future<AgentRunInfo> get(String id) async => agents.firstWhere((a) => a.id == id);
  @override
  Future<void> pause(String id) async => calls.add('pause:$id');
  @override
  Future<void> resume(String id) async => calls.add('resume:$id');
  @override
  Future<void> cancel(String id) async => calls.add('cancel:$id');
  @override
  Future<void> message(String id, String t) async => calls.add('say:$id:$t');
  @override
  Future<List<AgentToolInfo>> availableTools() async => const [
    AgentToolInfo('files.read', 'Read a file'),
    AgentToolInfo('files.list', 'List'),
    AgentToolInfo('shell.exec', 'Run'),
  ];
  @override
  Future<List<String>> suggestTools(String goal) async => ['computer.click', 'computer.observe'];
  @override
  Future<({List<AgentLogEvent> events, int lastSeq})> log(String id, {int after = 0}) async => (
    events: after == 0
        ? [
            const AgentLogEvent(seq: 1, kind: 'thought', data: {'text': 'I should open settings'}),
            const AgentLogEvent(
              seq: 2,
              kind: 'action',
              data: {
                'tool': 'computer.click',
                'args': {'element_id': '7'},
              },
            ),
          ]
        : <AgentLogEvent>[],
    lastSeq: 2,
  );
  @override
  Future<AgentRunInfo> start({required String goal, List<String> tools = const [], String? deviceId}) async {
    startedGoal = goal;
    startedTools = tools;
    return _a('new', AgentRunState.running, goal: goal);
  }
}

/// The HUD backdrop animates forever, so pumpAndSettle never returns: pump a fixed few frames instead.
Future<void> _settle(WidgetTester tester) async {
  for (var i = 0; i < 6; i++) {
    await tester.pump(const Duration(milliseconds: 100));
  }
}

Widget _wrap(Widget w) => MaterialApp(theme: ThemeData.dark(), home: w);

void main() {
  testWidgets('lists running and finished agents; pause / stop call the service', (tester) async {
    final svc = _Svc([_a('r', AgentRunState.running), _a('d', AgentRunState.completed, goal: 'done thing')]);
    await tester.pumpWidget(_wrap(AgentsScreen(service: svc, pollEvery: const Duration(hours: 1))));
    await _settle(tester);
    expect(find.text('RUNNING'), findsOneWidget);
    expect(find.text('FINISHED'), findsOneWidget);
    await tester.tap(find.byTooltip('Pause'));
    await _settle(tester);
    await tester.tap(find.byTooltip('Stop'));
    await _settle(tester);
    expect(svc.calls, ['pause:r', 'cancel:r']);
  });

  testWidgets('a paused agent says why and offers Resume', (tester) async {
    final svc = _Svc([_a('p', AgentRunState.paused, reason: 'server_restart')]);
    await tester.pumpWidget(_wrap(AgentsScreen(service: svc, pollEvery: const Duration(hours: 1))));
    await _settle(tester);
    expect(find.textContaining('server restarted'), findsOneWidget);
    await tester.tap(find.byTooltip('Resume'));
    await _settle(tester);
    expect(svc.calls, ['resume:p']);
  });

  testWidgets('New agent: "choose for me" starts with no tools (the server picks)', (tester) async {
    final svc = _Svc([]);
    await tester.pumpWidget(_wrap(AgentsScreen(service: svc, pollEvery: const Duration(hours: 1))));
    await _settle(tester);
    await tester.tap(find.byKey(const Key('new-agent')));
    await _settle(tester);
    expect(tester.widget<FilledButton>(find.byKey(const Key('start-agent'))).onPressed, isNull); // needs a goal
    await tester.enterText(find.byKey(const Key('agent-goal')), 'scroll to Google settings');
    await tester.pump();
    await tester.ensureVisible(find.byKey(const Key('start-agent')));
    await tester.pump();
    await tester.tap(find.byKey(const Key('start-agent')), warnIfMissed: true);
    await _settle(tester);
    expect(svc.startedGoal, 'scroll to Google settings');
    expect(svc.startedTools, isEmpty);
  });

  testWidgets('New agent: "I\'ll pick" sends exactly the ticked tools', (tester) async {
    final svc = _Svc([]);
    await tester.pumpWidget(_wrap(AgentsScreen(service: svc, pollEvery: const Duration(hours: 1))));
    await _settle(tester);
    await tester.tap(find.byKey(const Key('new-agent')));
    await _settle(tester);
    await tester.enterText(find.byKey(const Key('agent-goal')), 'read my notes');
    await tester.tap(find.text("I'll pick"));
    await _settle(tester);
    await tester.tap(find.byKey(const Key('family-files')));
    await _settle(tester);
    await tester.tap(find.byKey(const Key('tool-files.read')));
    await tester.pump();
    await tester.tap(find.byKey(const Key('start-agent')));
    await _settle(tester);
    expect(svc.startedTools, ['files.read']);
  });

  testWidgets('detail shows the feed, the pending question, and sends a message', (tester) async {
    final svc = _Svc([_a('q', AgentRunState.waitingUser, q: 'Which account?')]);
    await tester.pumpWidget(
      _wrap(AgentDetailScreen(service: svc, initial: svc.agents.first, pollEvery: const Duration(hours: 1))),
    );
    await _settle(tester);
    expect(find.text('I should open settings'), findsOneWidget);
    expect(find.textContaining('computer.click'), findsWidgets);
    expect(find.byKey(const Key('pending-question')), findsOneWidget);
    await tester.enterText(find.byKey(const Key('say-box')), 'the work one');
    await tester.tap(find.byKey(const Key('say-send')));
    await _settle(tester);
    expect(svc.calls, contains('say:q:the work one'));
  });
}
