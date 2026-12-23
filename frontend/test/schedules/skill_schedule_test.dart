// A skill run on a schedule: from its page into the automation editor, what is sent, and what an approval shows.
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/models/schedule.dart';
import 'package:pai_mobile/models/schedule_capability.dart';
import 'package:pai_mobile/skills/skill.dart';
import 'package:pai_mobile/skills/skills_api.dart';
import 'package:pai_mobile/ui/schedules/consent_widgets.dart';
import 'package:pai_mobile/ui/schedules/schedule_editor_sheet.dart';
import 'package:pai_mobile/ui/skills/skill_page.dart';

import '../ui/golden_harness.dart';
import 'fakes.dart';

class _Skills implements SkillsApi {
  @override
  Future<List<SkillRun>> runs(String skillId) async => const [];
  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

final _skill = Skill.tryParse({
  'id': 'builtin.check-my-server',
  'slug': 'check-my-server',
  'name': 'Check my server',
  'description': 'Load and disk.',
  'source': 'builtin',
  'enabled': true,
  'steps': [
    {'id': 'load', 'say': 'Check the load', 'do': 'system.info'},
  ],
})!;

SchedulableCapability _action({String? blocked}) => SchedulableCapability.fromJson({
  'id': 'skill.builtin.check-my-server',
  'name': 'Check my server',
  'plugin_id': 'skills',
  'device_ids': blocked == null ? ['self'] : <String>[],
  'schedulable': blocked == null,
  'blocked_reason': blocked,
});

Future<void> settle(WidgetTester t) async {
  for (var i = 0; i < 8; i++) {
    await t.pump(const Duration(milliseconds: 100));
  }
}

void main() {
  for (final look in AppLook.values) {
    Future<FakeSchedulesApi> open(WidgetTester t, SchedulableCapability action) async {
      final api = FakeSchedulesApi(caps: [action]);
      await pumpHud(
        t,
        SkillPage(
          skill: _skill,
          api: _Skills(),
          onSchedule: (context, skill) => openScheduleEditor(
            context,
            service: api,
            initialAction: '$kSkillActionPrefix${skill.id}',
            initialTitle: skill.name,
          ),
        ),
        look: look,
        size: const Size(1000, 1400),
      );
      await t.pump();
      await t.tap(find.byKey(const Key('skill-schedule')));
      await settle(t);
      return api;
    }

    Future<void> save(WidgetTester t) async {
      final button = look == AppLook.hud ? find.text('CREATE ACTION') : find.byKey(const Key('editor-save'));
      await t.ensureVisible(button);
      await t.tap(button);
      await settle(t);
    }

    testWidgets('a skill is chosen by name and sent as its action (${look.name})', (t) async {
      final api = await open(t, _action());
      expect(find.textContaining('Runs Check my server on the server'), findsOneWidget);
      expect(find.textContaining('skill.builtin'), findsNothing, reason: 'the id is not for people');
      await save(t);
      final sent = api.created.single;
      expect([sent['title'], sent['capability']], ['Check my server', 'skill.builtin.check-my-server']);
      expect(sent['targetDeviceId'], 'self');
    });

    testWidgets('a skill that cannot run alone says which step prevents it (${look.name})', (t) async {
      const why = 'Step 2 (Write it up) is written in words.';
      final api = await open(t, _action(blocked: why));
      expect(find.text(why), findsWidgets);
      await save(t);
      expect(api.created, isEmpty);
    });
  }

  test('an approval lists the steps it is for', () {
    final text = parametersSummary({
      'days': '3',
      '_steps': [
        {
          'do': 'docker.ps',
          'with': {'all': true},
        },
        {'do': 'camera.snap'},
      ],
    });
    expect(text, 'days: 3\nstep 1: docker.ps {"all":true}\nstep 2: camera.snap');
  });
}
