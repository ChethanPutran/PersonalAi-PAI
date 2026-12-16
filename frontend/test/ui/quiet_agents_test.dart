import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/agents/agent_service.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/ui/agents/agents_screen.dart';
import 'package:pai_mobile/ui/shell/pai_shell.dart';
import 'package:pai_mobile/ui/shell/pai_tab.dart';

import 'golden_harness.dart';

/// The quiet Agents against the Agents / PhoneAgents / StartAgent / PhoneStartAgent boards: the agents beside the
/// selected one's transcript and question, the phone's question card and Working / Earlier groups, and the New agent
/// dialog or sheet. Every control goes through the same service calls as the HUD screen.
final _now = DateTime(2026, 11, 23, 14, 10);

AgentRunInfo _a(
  String id,
  String name,
  AgentRunState s, {
  String goal = '',
  int steps = 3,
  String? q,
  String? error,
  String? result,
}) => AgentRunInfo(
  id: id,
  name: name,
  goal: goal.isEmpty ? name : goal,
  state: s,
  steps: steps,
  pendingQuestion: q,
  error: error,
  result: result,
  tools: const ['files.list'],
);

final _agents = [
  _a(
    'a1',
    'Tidy my downloads',
    AgentRunState.waitingUser,
    goal: 'Sort ~/Downloads into folders by type and tell me what is left over.',
    steps: 4,
    q: 'Should I move the 31 archives (.zip, .tar.gz) into Downloads/Archives, or leave them where they are?',
  ),
  _a('a2', 'Morning research', AgentRunState.running, steps: 4),
  _a('a3', 'Back up phone photos', AgentRunState.completed, result: '412 photos copied to Desk Linux'),
  _a('a4', 'Free up disk space', AgentRunState.failed, error: 'Home server went offline'),
  _a('a5', 'Weekly report draft', AgentRunState.cancelled),
];

class _Svc implements AgentService {
  _Svc(this.agents);
  List<AgentRunInfo> agents;
  final calls = <String>[];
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
  Future<List<String>> suggestTools(String goal) async => [
    'files.list',
    'files.stat',
    'files.du',
    'files.read',
    'notes.create',
  ];
  @override
  Future<AgentRunInfo> start({required String goal, List<String> tools = const [], String? deviceId}) async {
    calls.add('start:$goal:${tools.join(',')}');
    final a = _a('a9', goal, AgentRunState.running, steps: 0);
    agents = [a, ...agents];
    return a;
  }

  @override
  Future<({List<AgentLogEvent> events, int lastSeq})> log(String id, {int after = 0}) async => (
    events: after == 0 && id == 'a1'
        ? const [
            AgentLogEvent(
              seq: 1,
              kind: 'thought',
              data: {'text': 'Start by seeing what is in the folder before moving anything.'},
            ),
            AgentLogEvent(
              seq: 2,
              kind: 'action',
              data: {
                'tool': 'files.list',
                'args': {'path': '~/Downloads'},
              },
            ),
            AgentLogEvent(
              seq: 3,
              kind: 'observation',
              data: {'ok': true, 'preview': '214 files: 96 PDFs, 61 images, 31 archives, 26 other'},
            ),
            AgentLogEvent(
              seq: 4,
              kind: 'thought',
              data: {'text': 'Archives may be installers the user still needs. Ask before moving them.'},
            ),
          ]
        : const <AgentLogEvent>[],
    lastSeq: 4,
  );
}

void main() {
  setUpAll(loadPaiFonts);

  Future<_Svc> pump(WidgetTester t, Size size, ThemeMode mode, {VoidCallback? onTerminal}) async {
    final svc = _Svc(List.of(_agents));
    await pumpHud(
      t,
      PaiShell(
        index: PaiTab.agents.index,
        onSelect: (_) {},
        onSignOut: () {},
        onHelp: () {},
        animateBackground: false,
        destinations: [for (final x in PaiTab.values) x.destination],
        body: Navigator(
          onDidRemovePage: (_) {},
          pages: [
            const MaterialPage<void>(child: SizedBox()),
            MaterialPage<void>(
              child: AgentsScreen(
                service: svc,
                deviceId: 'desk',
                pollEvery: const Duration(hours: 1),
                onOpenTerminal: onTerminal ?? () {},
              ),
            ),
          ],
        ),
      ),
      size: size,
      mode: mode,
      look: AppLook.quiet,
      now: _now,
    );
    for (var i = 0; i < 4; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    return svc;
  }

  Future<void> openStart(WidgetTester t) async {
    await t.tap(find.byKey(const Key('new-agent')));
    for (var i = 0; i < 6; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    await t.enterText(
      find.byKey(const Key('agent-goal')),
      'Go through my Downloads folder on Desk Linux, group the files by type, and tell me which ones are older than a year.',
    );
    await t.pump();
    await t.tap(find.byKey(const Key('preview-tools')));
    for (var i = 0; i < 4; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
  }

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    for (final (name, size) in [('desktop', const Size(1280, 800)), ('phone', const Size(390, 844))]) {
      testWidgets('agents, $name, ${mode.name}', (t) async {
        await pump(t, size, mode);
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_agents_${name}_${mode.name}');
      });
      testWidgets('start agent, $name, ${mode.name}', (t) async {
        await pump(t, size, mode);
        await openStart(t);
        expect(t.takeException(), isNull);
        await expectGolden(t, 'quiet_start_agent_${name}_${mode.name}');
      });
    }
  }

  testWidgets('desktop: the waiting agent is shown beside the list with its transcript and question', (t) async {
    await pump(t, const Size(1280, 800), ThemeMode.light);
    expect(find.byKey(const ValueKey('agent-pane-a1')), findsOneWidget);
    expect(find.text('files.list path=~/Downloads'), findsOneWidget);
    expect(find.byKey(const Key('pending-question')), findsOneWidget);
    expect(find.text('Goal: Sort ~/Downloads into folders by type and tell me what is left over.'), findsOneWidget);
  });

  testWidgets('desktop: answering sends the text to the agent; Stop cancels it', (t) async {
    final svc = await pump(t, const Size(1280, 800), ThemeMode.light);
    await t.enterText(find.byKey(const Key('say-box')), 'Leave them');
    await t.tap(find.byKey(const Key('say-send')));
    await t.pump(const Duration(milliseconds: 100));
    expect(svc.calls, contains('say:a1:Leave them'));
    await t.tap(find.byKey(const Key('agent-stop')));
    await t.pump(const Duration(milliseconds: 100));
    expect(svc.calls, contains('cancel:a1'));
  });

  testWidgets('desktop: picking another agent shows it in the pane', (t) async {
    await pump(t, const Size(1280, 800), ThemeMode.light);
    await t.tap(find.byKey(const Key('agent-a4')));
    for (var i = 0; i < 3; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    expect(find.byKey(const ValueKey('agent-pane-a4')), findsOneWidget);
    expect(find.byKey(const Key('agent-stop')), findsNothing);
  });

  testWidgets('phone: the question card answers the agent', (t) async {
    final svc = await pump(t, const Size(390, 844), ThemeMode.light);
    expect(find.byKey(const Key('agent-question-a1')), findsOneWidget);
    expect(find.text('Working'), findsOneWidget);
    expect(find.text('Earlier'), findsOneWidget);
    await t.enterText(find.byKey(const Key('agent-answer')), 'Move them');
    await t.tap(find.byKey(const Key('agent-answer-send')));
    await t.pump(const Duration(milliseconds: 100));
    expect(svc.calls, contains('say:a1:Move them'));
  });

  testWidgets('phone: a row opens the agent page inside the tab, and back returns', (t) async {
    await pump(t, const Size(390, 844), ThemeMode.light);
    await t.tap(find.byKey(const Key('agent-a2')));
    for (var i = 0; i < 10; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    expect(find.byKey(const Key('agent-title')), findsOneWidget);
    expect(find.text('Agents'), findsWidgets);
    await t.tap(find.byKey(const Key('agent-back')));
    for (var i = 0; i < 10; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    expect(find.byKey(const Key('agent-title')), findsNothing);
  });

  testWidgets('Start agent: choose for me sends no tools and selects the new agent', (t) async {
    final svc = await pump(t, const Size(1280, 800), ThemeMode.light);
    await openStart(t);
    expect(find.text('notes.create'), findsOneWidget);
    await t.tap(find.byKey(const Key('start-agent')));
    for (var i = 0; i < 6; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
    expect(svc.calls.where((c) => c.startsWith('start:')).single, endsWith(':'));
    expect(find.byKey(const ValueKey('agent-pane-a9')), findsOneWidget);
  });
}
