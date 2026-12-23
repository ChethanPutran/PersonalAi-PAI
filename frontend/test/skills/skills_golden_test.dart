// Pictures of the Skills list and the live checklist in the quiet look (PAI-ORCH-023).
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/appearance/app_look.dart';
import 'package:pai_mobile/chat/request_progress.dart';
import 'package:pai_mobile/skills/skill.dart';
import 'package:pai_mobile/skills/skill_checklist.dart';
import 'package:pai_mobile/skills/skill_draft.dart';
import 'package:pai_mobile/skills/skills_api.dart';
import 'package:pai_mobile/ui/skills/skill_checklist_card.dart';
import 'package:pai_mobile/ui/skills/skill_editor.dart';
import 'package:pai_mobile/ui/skills/skills_screen.dart';

import '../ui/golden_harness.dart';

class _Api implements SkillsApi {
  static const _steps = [SkillStep(id: 'a', label: 'Look'), SkillStep(id: 'b', label: 'Write')];

  @override
  Future<SkillList> list() async => const SkillList(
    skills: [
      Skill(
        id: '1',
        slug: 'weekly-report',
        name: 'Weekly report',
        source: SkillSource.user,
        steps: _steps,
        lastRun: SkillRun(id: 'r', status: SkillRunStatus.completed),
      ),
      Skill(
        id: '2',
        slug: 'check-my-server',
        name: 'Check my server',
        source: SkillSource.builtin,
        steps: _steps,
        needs: ['system_server'],
      ),
      Skill(id: '3', slug: 'research-a-topic', name: 'Research a topic', source: SkillSource.builtin, steps: _steps),
    ],
  );

  @override
  Future<List<SkillRun>> runs(String skillId) async => const [];
  @override
  Future<void> setEnabled(String skillId, {required bool enabled}) async {}
  @override
  Future<void> delete(String skillId) async {}
  @override
  Future<WrittenDraft> write(String description, {SkillDraft? current}) => throw UnimplementedError();
  @override
  Future<void> save(SkillDraft draft, {String? skillId}) async {}
  @override
  Future<void> discardDraft() async {}
  @override
  Future<SkillMatch> match(String message) => throw UnimplementedError();
  @override
  Future<Skill> copy(String skillId) => throw UnimplementedError();
  @override
  Future<List<String>> originalChanges(String skillId) => throw UnimplementedError();
  @override
  Future<void> settleOriginal(String skillId, {required bool take}) async {}
}

void main() {
  setUpAll(loadPaiFonts);

  for (final (name, size) in [('phone', phone), ('desktop', desktop)]) {
    testWidgets('skills list, $name', (t) async {
      await pumpHud(
        t,
        SkillsScreen(api: _Api(), onRun: (_) {}),
        size: size,
        mode: ThemeMode.light,
        look: AppLook.quiet,
      );
      await t.pump();
      await expectGolden(t, 'quiet_skills_$name');
    });
  }

  testWidgets('the editor with a draft PAI wrote', (t) async {
    final start = WrittenDraft(
      draft: SkillDraft.fromJson(const {
        'name': 'Weekly report',
        'description': 'Writes my weekly report.',
        'steps': [
          {'id': 'a', 'say': 'Find my notes of this week'},
          {'id': 'b', 'say': 'Save it', 'do': 'notes.create'},
        ],
      }),
      issues: const [SkillIssue(message: 'notes.create is not available right now.', isError: false, stepId: 'b')],
    );
    await pumpHud(
      t,
      SkillEditor(api: _Api(), start: start),
      size: const Size(420, 980),
      mode: ThemeMode.light,
      look: AppLook.quiet,
    );
    await expectGolden(t, 'quiet_skill_editor');
  });

  testWidgets('a running checklist', (t) async {
    SkillChecklistStep step(int n, String title, SkillStepState state, [String? note]) =>
        SkillChecklistStep(number: n, title: title, state: state, note: note);
    final progress = RequestProgress()
      ..skillStarted(
        SkillChecklist(
          name: 'Weekly report',
          steps: [
            step(1, 'Read my calendar for the last 7 days', SkillStepState.done),
            step(2, 'Find the issues I closed', SkillStepState.failed, 'the server is offline'),
            step(3, 'Write the report', SkillStepState.running),
            step(4, 'Save it as a note', SkillStepState.pending),
          ],
        ),
      );
    await pumpHud(
      t,
      Scaffold(
        body: Padding(
          padding: const EdgeInsets.all(16),
          child: SkillChecklistCard(progress: progress),
        ),
      ),
      size: const Size(420, 260),
      mode: ThemeMode.light,
      look: AppLook.quiet,
    );
    await expectGolden(t, 'quiet_skill_checklist');
  });
}
