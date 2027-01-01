# pai.skills: step-by-step processes and guides a user teaches PAI (PAI-ORCH-023)

A skill is a name, some guidance and ordered steps. Running it makes PAI do exactly those steps, in that order, as one
request. A guide (`kind: guide`) has only guidance: the planner and agents read it when it fits. Off by default (`skills.enabled`, reloadable). Design: `design_docs/01_orchestration/skills.md`.

| Module | What it does |
|---|---|
| `models.py` | `SkillDraft` (what an author writes), `Skill`, `SkillStep` (`say` = words the planner expands, `do` + `with` = one fixed call), `SkillRunInfo` |
| `placeholders.py` | `{{ parameter }}`, `{{ today }}`, `{{ now }}`, `{{ today - days }}`: filled by code, no expressions |
| `files.py` | Built-in skills: `skills/<slug>/SKILL.md` + `steps.yaml` (none for a guide), read at startup |
| `lint.py` | Errors that refuse a save, warnings that come back with it |
| `draft.py` | `SkillDrafter`: PAI writes or changes a skill (route `skill_draft`, prompt `skills.draft`); the answer is a draft, checked by `lint.py` |
| `commands.py` drafts | "make me a skill that ..." = `/skill new`; then `/skill change`, `save`, `discard` |
| `from_plan.py` | "Save as skill": the last finished request as a draft, by code. Values chosen from earlier results become parameters; what a script worked out becomes one step in the user's words |
| `phrases.py` | A whole message that is a skill's phrase starts it |
| `guides.py` | Which guides fit a request (words only, no model) and their text for a prompt |
| `run.py` | `SkillLaunch` (one run, fixed when it starts), `SkillRun` (the outline engine with these steps), `SkillStrategy` (pins it for the request) |
| `pause.py` | Checkpoints: finds, rebuilds and ends the runs that wait for their user |
| `entry.py` | What a chat message means for skills; the one module `TaskOrchestrator.run` asks |
| `scheduled.py` | A skill as a schedulable action (`skill.<id>`): which may run alone, what an approval covers, running the steps |
| `service.py` | `SkillService`: owner-only storage, `/run`, run records, the live checklist events |
| `commands.py` | `/skills`, `/skill show|on|off <name>`, `/run <name> [value ...]` |

How a run goes: the chat message `/run weekly-report recipient=dana` reaches `TaskOrchestrator.run`, which asks
`SkillService.launch` for a `SkillStrategy` and runs the request with it pinned. Everything after that is the
`hierarchical` engine: each step becomes a plan and goes through `_execute_plan`.

With `orchestration.plan_language: script` a worded step is written as one script, alone in its plan, and uses the results of
the steps before it by name (`step1`, `step2_1`; `planning/script/given.py`, design PAI-ORCH-044, section 7).

Rules that must stay true:
- **A skill has no authority.** Nothing here executes or approves anything; every action is authorized, confirmed and
  audited when it happens. `test_a_skill_has_no_authority_of_its_own` holds this.
- No model adds, drops, rewords or reorders a step. A fixed step costs no planner call and is never tried twice.
- A failure stops the run, a denial included. `on_failure: continue` lets the run go on, except for steps that read the
  failed step's result (`$ref`).
- Editing a skill never changes a run that has started; a restart resumes with the steps the run began with.
- A checkpoint ends the request. "Continue" is a new request built from the stored records: nothing waits in memory, no
  finished step runs again, and no approval is carried over.
- A guide is advice: bounded, boundary-escaped, and any problem with reading guides means none is shown.
- A copy of a built-in skill (`forked_from`) replaces it for its user and is never overwritten without their say.
- An admin sees counts only: never the name, steps or owner of a skill a person wrote.
- On a schedule nobody can answer: only fixed calls that pass the schedule check, and an approval ends when the calls change.
- Only the signed-in owner stores a skill. A draft a model wrote waits in memory until they save it.

Tests: `.venv/bin/python -m pytest tests/skills -q -n 4`.
