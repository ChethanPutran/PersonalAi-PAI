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
import 'package:pai_mobile/skills/skill_draft.dart';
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
  Future<SkillList> list() async {
    if (failure != null) throw failure!;
    return SkillList(skills: skills, pending: pending);
  }

  WrittenDraft? pending;
  final answers = <Object>[];
  final sent = <Map<String, Object?>>[];

  @override
  Future<WrittenDraft> write(String description, {SkillDraft? current}) async {
    calls.add('write:$description:${current?.name}');
    final next = answers.removeAt(0);
    if (next is WrittenDraft) return next;
    throw next;
  }

  @override
  Future<void> save(SkillDraft draft, {String? skillId}) async {
    calls.add('save:$skillId');
    sent.add(draft.toJson());
    if (answers.isNotEmpty) throw answers.removeAt(0);
  }

  @override
  Future<void> discardDraft() async {
    calls.add('discard');
    pending = null;
  }

  @override
  Future<List<SkillRun>> runs(String skillId) async => const [SkillRun(id: 'r1', status: SkillRunStatus.completed)];

  @override
  Future<void> setEnabled(String skillId, {required bool enabled}) async => calls.add('enabled:$skillId:$enabled');

  SkillMatch found = const SkillMatch();

  @override
  Future<SkillMatch> match(String message) async {
    calls.add('match:$message');
    return found;
  }

  @override
  Future<Skill> copy(String skillId) async {
    calls.add('copy:$skillId');
    return Skill.tryParse(_row('Check my server')..['forked_from'] = 'builtin.check-my-server')!;
  }

  @override
  Future<List<String>> originalChanges(String skillId) async => const ['- mine', '+ theirs'];

  @override
  Future<void> settleOriginal(String skillId, {required bool take}) async => calls.add('original:$skillId:$take');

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

    test('a checkpoint is read with its question', () {
      final p = started();
      final frame = _frame('skill.waiting', '{"step":1,"question":"Is it right?","can_change":true}');
      p.skillWaiting((frame as ChatStreamSkillWaiting).checkpoint);
      expect(p.skill!.checkpoint!.question, 'Is it right?');
      expect(p.skill!.checkpoint!.canChange, isTrue);
      expect(ChatStreamEvent.fromSse(const SseEvent(event: 'skill.waiting', data: '{}')), isNull);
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

    testWidgets('a skill that waits goes on from the list', (t) async {
      final row = _row('Weekly report')..['last_run'] = {'id': 'r1', 'status': 'waiting', 'current_step': 1};
      final sent = <String>[];
      await pumpHud(
        t,
        SkillsScreen(api: _Api([row]), onRun: sent.add),
        look: AppLook.quiet,
      );
      await t.pump();
      expect(find.textContaining('waiting for you'), findsOneWidget);
      await t.tap(find.text('Continue'));
      expect(sent, ['/skill continue weekly-report']);
    });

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

  group('the editor', () {
    WrittenDraft written({List<SkillIssue> issues = const []}) => WrittenDraft(
      draft: SkillDraft.fromJson(const {
        'name': 'Weekly report',
        'description': 'Writes my report.',
        'triggers': ['weekly report'],
        'parameters': [
          {'name': 'days', 'default': 7},
        ],
        'steps': [
          {
            'id': 'sum',
            'say': 'Work it out',
            'do': 'calc.eval',
            'with': {'expression': '{{ days }} * 24', 'note': 'x'},
            'on_failure': 'continue',
          },
          {'id': 'write', 'say': 'Write it'},
        ],
      }),
      issues: issues,
    );

    test('keeps what it has no field for, and a number stays a number', () {
      final json = written().draft.toJson();
      expect(json['triggers'], ['weekly report']);
      expect((json['steps']! as List).first, {
        'id': 'sum',
        'say': 'Work it out',
        'do': 'calc.eval',
        'with': {'expression': '{{ days }} * 24', 'note': 'x'},
        'on_failure': 'continue',
      });
      expect((json['parameters']! as List).single, containsPair('default', 7));
      final draft = written().draft..steps.removeAt(0);
      draft.addStep();
      expect(draft.steps.map((s) => s.id), ['write', 'step_2']);
    });

    test('a fixed value keeps its type, and can be asked for instead', () {
      final draft = SkillDraft.fromJson(const {
        'name': 'x',
        'triggers': ['do x'],
        'steps': [
          {
            'id': 'a',
            'do': 'files.list',
            'with': {
              'path': '/tmp',
              'limit': 5,
              'tags': ['q'],
            },
          },
          {
            'id': 'b',
            'do': 'notes.create',
            'with': {
              'body': {
                r'$ref': {'task': 'a', 'path': '/text'},
              },
            },
          },
        ],
      });
      final step = draft.steps.first
        ..setValue('limit', '7')
        ..setValue('path', '/data');
      expect(step.canEdit('tags'), isFalse);
      expect(draft.steps.last.sourceOf('body', draft.steps), 1);
      draft.askFor(step, 'path');
      draft.phrases = 'do x \n\n run x now';
      final json = draft.toJson();
      expect((json['steps']! as List).first['with'], {
        'path': '{{ path }}',
        'limit': 7,
        'tags': ['q'],
      });
      expect((json['parameters']! as List).single, containsPair('default', '/data'));
      expect(json['triggers'], ['do x', 'run x now']);
    });

    Future<void> tapKey(WidgetTester t, String key) async {
      final f = find.byKey(Key(key));
      await t.ensureVisible(f);
      await t.pump();
      await t.tap(f);
      await settle(t);
    }

    for (final look in [AppLook.quiet, AppLook.hud]) {
      testWidgets('PAI writes it, the user changes it and saves (${look.name})', (t) async {
        final api = _Api([])
          ..answers.add(
            written(
              issues: const [SkillIssue(message: 'It is offline.', isError: false, stepId: 'sum')],
            ),
          );
        await pumpHud(
          t,
          SkillsScreen(api: api, onRun: (_) {}),
          look: look,
          size: const Size(420, 2400),
        );
        await t.pump();
        await tapKey(t, 'skills-new');
        expect(t.widget<FilledButton>(find.byKey(const Key('skill-save'))).onPressed, isNull);
        await t.enterText(find.byKey(const Key('skill-wish')), 'write my weekly report');
        await t.pump();
        await tapKey(t, 'skill-write');
        expect(api.calls, ['write:write my weekly report:null']);
        expect(find.text('Step 1 · always calc.eval'), findsOneWidget);
        expect(find.text('It is offline.'), findsOneWidget);
        expect(api.sent, isEmpty, reason: 'only Save stores it');

        await tapKey(t, 'ask-sum-note');
        expect(find.text('Asked for at the start'), findsNWidgets(2));
        await tapKey(t, 'step-down-0');
        await t.enterText(find.widgetWithText(TextFormField, 'Write it'), 'Write one page');
        await tapKey(t, 'step-checkpoint-0');
        expect(find.text('Then stop and ask me'), findsOneWidget);
        await tapKey(t, 'skill-save');
        expect(api.calls.last, 'save:null');
        expect((api.sent.single['steps']! as List).map((s) => (s as Map)['checkpoint']), [
          'Does this look right?',
          null,
        ]);
        final steps = api.sent.single['steps']! as List;
        expect([for (final s in steps) (s as Map)['say']], ['Write one page', 'Work it out']);
        expect(find.byKey(const Key('skill-save')), findsNothing, reason: 'back on the list');
        expect(t.takeException(), isNull);
      });
    }

    testWidgets('a refused save says why on the step, and leaving asks first', (t) async {
      final api = _Api([_row('Weekly report')])
        ..answers.add(
          const SkillRefusedException(
            'No such tool.',
            issues: [SkillIssue(message: 'Bad step.', isError: true, stepId: 'b')],
          ),
        );
      await pumpHud(
        t,
        SkillsScreen(api: api, onRun: (_) {}),
        look: AppLook.quiet,
        size: const Size(420, 2400),
      );
      await t.pump();
      await t.tap(find.text('Weekly report'));
      await settle(t);
      await tapKey(t, 'skill-edit');
      await t.enterText(find.widgetWithText(TextFormField, 'Write the report'), 'Write');
      await tapKey(t, 'skill-save');
      expect(api.calls, ['save:id-Weekly report']);
      expect(find.text('Bad step.'), findsOneWidget);
      expect(find.byKey(const Key('skill-error')), findsOneWidget);
      await t.tap(find.byTooltip('Back').last);
      await settle(t);
      expect(find.text('Leave without saving?'), findsOneWidget);
      await t.tap(find.text('Leave'));
      await settle(t);
      expect(find.byKey(const Key('skill-save')), findsNothing);
    });

    testWidgets('a draft written in chat waits on the list and can be opened or dropped', (t) async {
      final api = _Api([])..pending = written();
      await pumpHud(
        t,
        SkillsScreen(api: api, onRun: (_) {}),
        look: AppLook.quiet,
        size: const Size(420, 2400),
      );
      await t.pump();
      await t.tap(find.byKey(const Key('skills-pending')));
      await settle(t);
      expect(find.text('Step 2'), findsOneWidget);
      await t.tap(find.byTooltip('Back'));
      await settle(t);
      await tapKey(t, 'skills-pending-discard');
      expect(api.calls, ['discard']);
      expect(find.byKey(const Key('skills-pending')), findsNothing);
    });
  });

  group('guides and copies', () {
    Future<_Api> open(WidgetTester t, List<Map<String, Object?>> rows, AppLook look, {String? page}) async {
      final api = _Api(rows);
      await pumpHud(
        t,
        SkillsScreen(api: api, onRun: (_) => fail('nothing here runs a skill')),
        look: look,
        size: const Size(420, 1800),
      );
      await t.pump();
      if (page != null) {
        await t.tap(find.text(page));
        await settle(t);
      }
      return api;
    }

    Future<void> tapKey(WidgetTester t, String key) async {
      await t.tap(find.byKey(Key(key)));
      await settle(t);
    }

    final guide = _row('Email tone')
      ..['kind'] = 'guide'
      ..['steps'] = const <Object?>[]
      ..['last_run'] = null
      ..['body'] = 'Two sentences.';

    for (final look in [AppLook.quiet, AppLook.hud]) {
      testWidgets('a guide is written without steps and has nothing to run (${look.name})', (t) async {
        final api = await open(t, [guide], look);
        expect(find.text('Guide · PAI reads it when it fits'), findsOneWidget);
        expect(find.text('Run'), findsNothing);
        await t.tap(find.text('Email tone'));
        await settle(t);
        expect(find.text('Two sentences.'), findsOneWidget);
        for (final text in ['Run', 'Steps', 'Last runs']) {
          expect(find.text(text), findsNothing);
        }
        t.state<NavigatorState>(find.byType(Navigator)).pop();
        await settle(t);

        await tapKey(t, 'skills-new');
        await t.tap(find.text('Guide'));
        await t.pump();
        expect(find.byKey(const Key('skill-wish')), findsNothing);
        expect(find.byKey(const Key('skill-add-step')), findsNothing);
        await t.enterText(find.widgetWithText(TextFormField, 'Name'), 'Report style');
        await t.pump();
        expect(t.widget<FilledButton>(find.byKey(const Key('skill-save'))).onPressed, isNull, reason: 'no advice yet');
        await t.enterText(find.widgetWithText(TextFormField, 'What PAI should keep in mind'), 'One page.');
        await t.pump();
        await tapKey(t, 'skill-save');
        expect(api.sent.single, {
          'kind': 'guide',
          'triggers': <String>[],
          'name': 'Report style',
          'description': '',
          'body': 'One page.',
        });
        expect(t.takeException(), isNull);
      });
    }

    testWidgets('a message can be tried', (t) async {
      final api = await open(t, [guide], AppLook.quiet);
      api.found = const SkillMatch(
        guides: ['Email tone'],
        unavailable: {
          'Mail layout': ['gmail'],
        },
      );
      await tapKey(t, 'skills-match');
      await t.enterText(find.byKey(const Key('skill-match-text')), 'email Dana');
      await tapKey(t, 'skill-match-try');
      expect(api.calls, ['match:email Dana']);
      expect(find.text('PAI would read: Email tone.'), findsOneWidget);
      expect(find.text('Mail layout fits too, but needs gmail.'), findsOneWidget);
      api.found = SkillMatch.parse(const {'starts': 'Weekly report'});
      await tapKey(t, 'skill-match-try');
      expect(find.text('It starts Weekly report.'), findsOneWidget);
    });

    testWidgets("a skill that comes with PAI can be switched off and is changed through a copy", (t) async {
      final api = await open(t, [_row('Check my server', source: 'builtin')], AppLook.quiet, page: 'Check my server');
      expect(find.byKey(const Key('skill-edit')), findsNothing);
      expect(find.byKey(const Key('skill-delete')), findsNothing);
      await tapKey(t, 'skill-enabled');
      await tapKey(t, 'skill-copy');
      expect(find.text('Edit skill'), findsOneWidget);
      await tapKey(t, 'skill-save');
      expect(api.calls, ['enabled:id-Check my server:false', 'copy:id-Check my server', 'save:id-Check my server']);
      expect(find.text('From PAI'), findsOneWidget, reason: 'back on the list');
    });

    testWidgets('a skill that mostly fails says so on the list and on its page', (t) async {
      final row = _row('Weekly report')..['mostly_fails'] = true;
      await open(t, [row], AppLook.quiet);
      expect(find.text('Fails more often than it works'), findsOneWidget);
      await open(t, [row], AppLook.quiet, page: 'Weekly report');
      expect(find.byKey(const Key('skill-mostly-fails')), findsOneWidget);
    });

    for (final (key, take) in [('skill-original-take', true), ('skill-original-keep', false)]) {
      testWidgets("PAI's newer version is shown before it is ${take ? 'taken' : 'declined'}", (t) async {
        final row = _row('Check my server')
          ..['forked_from'] = 'builtin.check-my-server'
          ..['update_available'] = true;
        final api = await open(t, [row], AppLook.quiet, page: 'Check my server');
        expect(find.text("Go back to PAI's version"), findsOneWidget);
        await tapKey(t, 'skill-review');
        expect(find.text('− mine'), findsOneWidget);
        expect(find.text('+ theirs'), findsOneWidget);
        await tapKey(t, key);
        expect(api.calls, ['original:id-Check my server:$take']);
      });
    }
  });
}
