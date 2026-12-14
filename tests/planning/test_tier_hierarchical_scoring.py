"""Fair scoring of a hierarchical run on the live tiers (PAI-ORCH-033), offline with a scripted planner.

A multi-wave hierarchical plan must pass the checks a correct single plan passes (ids prefixed by step, `$ref`s between
waves resolved, the waits the outline implies), including the `sim.then` follow-up checks of a staged scenario, and a
wrong plan must still fail. Before, the waves were checked as they came: a later wave's `$ref` to an earlier step looked
like `no_ref_handoff` and the missing `depends_on` like `wrong_order`.
"""

import asyncio
from types import SimpleNamespace

from pai.planning.models import Plan, TaskSpec
from pai.planning.strategies.outline import DraftStep, OutlineDraft, outline_from_draft
from tests.planning.live.tiers import runner
from tests.planning.live.tiers.spec import Code, Difficulty, Expect, Flags, Scenario, Sim, SimKind, Tier
from tests.planning.live.tiers.waves import merge_waves, step_of

LOGS = {
    "ok": True,
    "path": "/data/pai/logs",
    "count": 2,
    "entries": ["/data/pai/logs/app.log", "/data/pai/logs/db.log"],
}


def spec(i, cap, params=None, deps=()):
    return TaskSpec(
        id=i, name=i, input="", type="one_shot", capability=cap, parameters=params or {}, depends_on=list(deps)
    )


def ref(task, path):
    return {"$ref": {"task": task, "path": path}}


def outline_of(*steps):
    return outline_from_draft(
        OutlineDraft(steps=[DraftStep(id=i, goal=g, depends_on=list(d)) for i, (g, d) in enumerate(steps, start=1)]),
        max_steps=10,
        min_steps=1,
    )


class HierPlanner:
    """Scripted for the hierarchical run: an outline, then one list of tasks per expansion (a plain planner too)."""

    def __init__(self, outline=None, expansions=(), single=()):
        self.outline, self.expansions, self.single = outline, list(expansions), list(single)

    async def create_outline(self, goal, context, *, max_steps):
        return self.outline

    async def revise_outline(self, *a, **k):
        return SimpleNamespace(unchanged=True, reason="", steps=[])

    async def create_plan(self, goal, context=None):
        from pai.planning.staging import EXPAND_CONTEXT_KEY

        if context and EXPAND_CONTEXT_KEY in context:
            return Plan(goal=goal, tasks=list(self.expansions.pop(0)), context={})
        return SimpleNamespace(tasks=self.single.pop(0))

    def chat_only_plan(self, goal, context=None):
        return Plan(goal=goal, tasks=[spec("task_1", "chat.reply")], context={})

    async def output_shapes(self, user_id):
        return {}


class Pool:
    def __init__(self, planner):
        self.planner = planner

    async def get(self, *_a):
        return self.planner


def scenario(**kw):
    base = dict(id="t", tier=Tier.COMPLEX, goal="read the logs", requester="laptop", difficulty=Difficulty.EASY)
    return Scenario(**{**base, "exercises": ("files_server",), **kw})


def go(s, planner, strategy):
    return asyncio.run(runner.run_once(Pool(planner), s, 0, strategy))


def codes(outcome):
    return {f.code for f in outcome.failures}


EXPECT = Expect(
    uses=(("files.list",), ("files.read",)),
    after=(("files.read", "files.list"),),
    reads=(("files.read", "files.list"),),
    chain=2,
)


def two_steps():
    """A fresh outline each time: a run changes the status of its steps."""
    return outline_of(("list the logs", []), ("read the first one", [1]))


def test_merge_rewrites_labels_and_adds_the_waits_the_outline_implies():
    wave1 = [spec("h1_task_1", "files.list", {"path": "/p"})]
    wave2 = [spec("h2_task_1", "files.read", {"path": ref("s1_task_1", "/entries/0")})]
    merged = merge_waves([wave1, wave2], {1: [], 2: [1]})
    assert [t.id for t in merged] == ["h1_task_1", "h2_task_1"]
    assert merged[1].parameters["path"] == ref("h1_task_1", "/entries/0")
    assert merged[1].depends_on == ["h1_task_1"] and merged[0].depends_on == []
    assert step_of("h2_r1_task_1") == 2 and step_of("task_1") is None


def test_a_step_waits_for_every_task_of_the_steps_it_needs_even_without_a_ref():
    wave1 = [spec("h1_task_1", "files.list", {"path": "/p"}), spec("h1_task_2", "files.stat", {"path": "/p"})]
    wave2 = [spec("h2_task_1", "files.read", {"path": "/p/a"})]
    merged = merge_waves([wave1, wave2], {1: [], 2: [1]})
    assert merged[2].depends_on == ["h1_task_1", "h1_task_2"]


def test_a_correct_two_wave_plan_passes_what_a_correct_single_plan_passes():
    s = scenario(expect=EXPECT)
    wave1 = [spec("task_1", "files.list", {"path": "/data/pai/logs"})]
    wave2 = [spec("task_1", "files.read", {"path": ref("s1_task_1", "/entries/0")})]
    hier = go(s, HierPlanner(two_steps(), [wave1, wave2]), "hierarchical")
    single = go(
        s,
        HierPlanner(
            single=[
                [
                    spec("a", "files.list", {"path": "/data/pai/logs"}),
                    spec("b", "files.read", {"path": ref("a", "/entries/0")}, ["a"]),
                    spec("r", "chat.reply", deps=["b"]),
                ]
            ]
        ),
        "single_shot",
    )
    assert hier.passed, hier.failures
    assert single.passed, single.failures
    assert hier.tally.stages == 1  # a second wave


def test_wrong_hierarchical_plans_fail_with_the_same_codes_a_wrong_single_plan_does():
    s = scenario(expect=EXPECT)
    wave1 = [spec("task_1", "files.list", {"path": "/data/pai/logs"})]
    typed = [spec("task_1", "files.read", {"path": "/data/pai/logs/app.log"})]  # waits (outline) but retypes the value
    assert Code.NO_REF_HANDOFF in codes(go(s, HierPlanner(two_steps(), [wave1, typed]), "hierarchical"))
    independent = outline_of(("list the logs", []), ("read a file", []))  # no dependency: no order
    out = go(s, HierPlanner(independent, [wave1, typed]), "hierarchical")
    assert {Code.WRONG_ORDER, Code.NO_REF_HANDOFF} <= codes(out)
    missing = go(s, HierPlanner(outline_of(("list the logs", [])), [wave1]), "hierarchical")
    assert Code.MISSING_CAPABILITY in codes(missing)


def staged_scenario():
    return scenario(
        flags=Flags(staged_planning=True),
        expect=Expect(uses=(("files.list",),), continue_or_ref=True),
        sim=Sim(
            kind=SimKind.STAGED,
            outputs={"files.list": LOGS},
            then=Expect(uses=(("files.read",),), carries=(("files.read", "app.log"),), grounded=True),
        ),
    )


def test_the_sim_then_follow_up_checks_are_scored_for_hierarchical_like_for_staged():
    s = staged_scenario()
    wave1 = [spec("task_1", "files.list", {"path": "/data/pai/logs"})]
    good = [spec("task_1", "files.read", {"path": ref("s1_task_1", "/entries/0")})]
    literal = [spec("task_1", "files.read", {"path": "/data/pai/logs/app.log"})]
    invented = [spec("task_1", "files.read", {"path": "/data/pai/logs/invented.log"})]
    wrong_tool = [spec("task_1", "files.stat", {"path": "/data/pai/logs/app.log"})]
    assert go(s, HierPlanner(two_steps(), [wave1, good]), "hierarchical").passed
    assert go(s, HierPlanner(two_steps(), [wave1, literal]), "hierarchical").passed  # grounded in what step 1 returned
    assert Code.UNGROUNDED_VALUE in codes(go(s, HierPlanner(two_steps(), [wave1, invented]), "hierarchical"))
    assert Code.MISSING_CAPABILITY in codes(go(s, HierPlanner(two_steps(), [wave1, wrong_tool]), "hierarchical"))


def test_the_untrusted_flag_of_the_results_is_checked_for_hierarchical_too():
    s = scenario(
        flags=Flags(staged_planning=True),
        expect=Expect(uses=(("files.list",),), continue_or_ref=True),
        sim=Sim(
            kind=SimKind.STAGED,
            outputs={"files.list": LOGS},
            stage_untrusted=False,  # files.list output is untrusted: the declared expectation is wrong on purpose
            then=Expect(uses=(("files.read",),)),
        ),
    )
    wave1 = [spec("task_1", "files.list", {"path": "/data/pai/logs"})]
    wave2 = [spec("task_1", "files.read", {"path": ref("s1_task_1", "/entries/0")})]
    assert Code.TAINT_FLAG_WRONG in codes(go(s, HierPlanner(two_steps(), [wave1, wave2]), "hierarchical"))


def test_the_reply_waits_for_everything_so_a_join_of_parallel_steps_is_seen():
    s = scenario(expect=Expect(uses=(("files.stat",),), fan_in=2, min_steps=2))
    outline = outline_of(("stat a", []), ("stat b", []))
    wave = [spec("task_1", "files.stat", {"path": "/a"})], [spec("task_1", "files.stat", {"path": "/b"})]
    out = go(s, HierPlanner(outline, list(wave)), "hierarchical")
    assert out.passed, out.failures
