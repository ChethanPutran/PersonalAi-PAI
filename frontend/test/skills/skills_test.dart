// Skills in the app (PAI-ORCH-023): reading them, the message that starts one, the live checklist, and the screens in
// both looks.
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/chat/chat_stream.dart';
import 'package:pai_mobile/chat/request_progress.dart';
import 'package:pai_mobile/chat/sse_client.dart';
import 'package:pai_mobile/skills/skill.dart';
import 'package:pai_mobile/skills/skill_checklist.dart';
import 'package:pai_mobile/skills/skills_api.dart';
import 'package:pai_mobile/ui/skills/skill_checklist_card.dart';
import 'package:pai_mobile/ui/skills/skills_screen.dart';

import '../ui/golden_harness.dart';

Map<String, Object?> _row(String name, {String source = 'user', List<String> needs = const [], Object? params}) => {
  'id': 'id-$name',
  'slug': name.toLowerCase().replaceAll(' ', '-'),
  'name': name,
  'source': source,
  'description': 'What it is for.',
  'enabled': true,
  'needs': needs,
  'parameters': params ?? const <Object?>[],
  'steps': [
    {'id': 'a', 'do': 'time.now', 'say': ''},
    {'id': 'b', 'say': 'Write the report'},
  ],
  'last_run': {'id': 'r1', 'status': 'failed', 'current_step': 2},
};

const _params = [
  {'name': 'recipient', 'description': 'who gets it', 'required': true},
  {'name': 'days', 'default': 7},
];

class _Api implements SkillsApi {
  _Api(List<Map<String, Object?>> rows) : skills = [for (final r in rows) Skill.tryParse(r)!];
  List<Skill> skills;
  Object? failure;
  final calls = <String>[];

  @override
  Future<List<Skill>> list() async {
    if (failure != null) throw failure!;
    return skills;
  }

  @override
  Future<List<SkillRun>> runs(String skillId) async => const [SkillRun(id: 'r1', status: SkillRunStatus.completed)];

  @override
  Future<void> setEnabled(String skillId, {required bool enabled}) async => calls.add('enabled:$skillId:$enabled');

  @override
  Future<void> delete(String skillId) async {
    calls.add('delete:$skillId');
    skills = [
      for (final s in skills)
        if (s.id != skillId) s,
    ];
  }
}

/// Lets a page or dialog transition end (the HUD backdrop animates forever, so no pumpAndSettle).
Future<void> settle(WidgetTester t) async {
  for (var i = 0; i < 4; i++) {
    await t.pump(const Duration(milliseconds: 200));
  }
}

ChatStreamEvent _frame(String event, String data) => ChatStreamEvent.fromSse(SseEvent(event: event, data: data))!;

void main() {
  setUpAll(loadPaiFonts);

  group('a skill', () {
    test('is read from the server, and a row without an id is dropped', () {
      final s = Skill.tryParse(_row('Weekly report', params: _params))!;
      expect(s.steps.map((x) => (x.label, x.tool)), [('time.now', 'time.now'), ('Write the report', null)]);
      expect(s.parameters.map((p) => (p.name, p.mustFill, p.defaultValue)), [
        ('recipient', true, null),
        ('days', false, '7'),
      ]);
      expect(s.lastRun!.outcome, 'Failed at step 2');
      expect(Skill.tryParse({'name': 'no id'}), isNull);
      expect(SkillRunStatus.fromWire('new state'), SkillRunStatus.unknown);
    });

    test('starts with a /run message whose values are quoted as shell words', () {
      final s = Skill.tryParse(_row('Weekly report'))!;
      expect(s.runMessage(), '/run weekly-report');
      expect(s.runMessage({'recipient': ' dana ', 'days': ''}), '/run weekly-report recipient=dana');
      expect(s.runMessage({'topic': "what's new"}), "/run weekly-report 'topic=what'\"'\"'s new'");
    });
  });

  group('the checklist', () {
    RequestProgress started() {
      final p = RequestProgress();
      final run = _frame(
        'skill.run',
        '{"name":"Weekly report","steps":[{"step":1,"title":"Look","status":"pending"},'
            '{"step":2,"title":"Write","status":"pending"}]}',
      );
      p.skillStarted((run as ChatStreamSkillRun).checklist);
      return p;
    }

    void step(RequestProgress p, String data) => p.skillStep((_frame('skill.step', data) as ChatStreamSkillStep).step);

    test('follows the frames; an unknown step changes nothing', () {
      final p = started();
      step(p, '{"step":1,"title":"Look","status":"done"}');
      step(p, '{"step":2,"title":"Write","status":"failed","note":"it is offline"}');
      step(p, '{"step":9,"title":"?","status":"done"}');
      expect(p.skill!.steps.map((s) => s.state), [SkillStepState.done, SkillStepState.failed]);
      expect(p.skill!.steps.last.note, 'it is offline');
      expect(p.skill!.finishedCount, 1);
      expect(ChatStreamEvent.fromSse(const SseEvent(event: 'skill.step', data: '{}')), isNull);
    });

    for (final look in [AppLook.quiet, AppLook.hud]) {
      testWidgets('is drawn live (${look.name}); an ordinary request draws nothing', (t) async {
        final p = started();
        await pumpHud(
          t,
          Scaffold(body: SkillChecklistCard(progress: p)),
          look: look,
        );
        expect(find.text('0 of 2 done'), findsOneWidget);
        step(p, '{"step":1,"title":"Look","status":"expanding"}');
        await t.pump();
        expect(find.byType(CircularProgressIndicator), findsOneWidget);
        step(p, '{"step":1,"title":"Look","status":"failed","note":"it is offline"}');
        await t.pump();
        expect(find.byType(CircularProgressIndicator), findsNothing);
        expect(find.text('it is offline'), findsOneWidget);

        await pumpHud(
          t,
          Scaffold(body: SkillChecklistCard(progress: RequestProgress())),
          look: look,
        );
        expect(find.byKey(const Key('skill-checklist')), findsNothing);
      });
    }
  });

  group('the screen', () {
    for (final look in [AppLook.quiet, AppLook.hud]) {
      for (final size in [phone, desktop]) {
        testWidgets('lists, runs with values and opens a skill (${look.name}, ${size.width.round()})', (t) async {
          final api = _Api([
            _row('Weekly report', params: _params),
            _row('Research a topic', source: 'builtin'),
            _row('Check my server', source: 'builtin', needs: ['system_server']),
          ]);
          final sent = <String>[];
          await pumpHud(
            t,
            SkillsScreen(api: api, onRun: sent.add),
            look: look,
            size: size,
          );
          await t.pump();
          expect(find.text('Needs system_server'), findsOneWidget);
          expect(find.byKey(const Key('skill-run-check-my-server')), findsNothing);
          await t.tap(find.text('Check my server'));
          await settle(t);
          expect(
            find.byKey(const Key('skill-needs')),
            findsOneWidget,
            reason: 'its page opens and says what is missing',
          );
          t.state<NavigatorState>(find.byType(Navigator)).pop();
          await settle(t);

          await t.tap(find.byKey(const Key('skill-run-research-a-topic')));
          expect(sent, ['/run research-a-topic']);

          await t.tap(find.byKey(const Key('skill-run-weekly-report')));
          await settle(t);
          FilledButton run() => t.widget<FilledButton>(find.byKey(const Key('skill-run-confirm')));
          expect(run().onPressed, isNull, reason: 'the needed value is missing');
          await t.enterText(find.byKey(const Key('skill-param-recipient')), 'dana');
          await t.pump();
          await t.tap(find.byKey(const Key('skill-run-confirm')));
          await settle(t);
          expect(sent.last, '/run weekly-report recipient=dana');

          await t.tap(find.text('Weekly report'));
          await settle(t);
          expect(find.text('2. Write the report'), findsOneWidget);
          expect(t.takeException(), isNull);
        });
      }
    }

    testWidgets("the user's own skill can be switched off and deleted", (t) async {
      final api = _Api([_row('Weekly report')]);
      await pumpHud(
        t,
        SkillsScreen(api: api, onRun: (_) {}),
        look: AppLook.quiet,
        size: const Size(960, 1100),
      );
      await t.pump();
      await t.tap(find.text('Weekly report'));
      await settle(t);
      await settle(t);
      await t.tap(find.byKey(const Key('skill-enabled')));
      await t.pump();
      expect(t.widget<Switch>(find.byKey(const Key('skill-enabled'))).value, isFalse);
      await t.tap(find.byKey(const Key('skill-delete')));
      await settle(t);
      await t.tap(find.text('Delete'));
      await settle(t);
      expect(api.calls, ['enabled:id-Weekly report:false', 'delete:id-Weekly report']);
      expect(find.byKey(const Key('skills-empty')), findsOneWidget);
    });

    testWidgets('says when skills are off, and when they cannot be loaded', (t) async {
      final api = _Api([])..failure = const SkillsDisabledException();
      await pumpHud(
        t,
        SkillsScreen(key: const Key('a'), api: api, onRun: (_) {}),
        look: AppLook.quiet,
      );
      await t.pump();
      expect(find.byKey(const Key('skills-off')), findsOneWidget);
      api.failure = StateError('offline');
      await pumpHud(
        t,
        SkillsScreen(key: const Key('b'), api: api, onRun: (_) {}),
        look: AppLook.quiet,
      );
      await t.pump();
      expect(find.byKey(const Key('skills-error')), findsOneWidget);
    });
  });
}
