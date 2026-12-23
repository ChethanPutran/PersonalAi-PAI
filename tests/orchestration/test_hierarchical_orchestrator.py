"""The orchestrator's side of the hierarchical strategy, with a scripted planner and a fake scheduler.

The real ``_execute_plan`` runs every wave (so plan records, the plan.completed event and the reply are the real ones);
only the planner, the scheduler and the reply model are stand-ins. What is checked: nothing is executed outside
``_execute_plan``, one reply is composed from all steps, a denial or a timeout stops the run, cancel stops the planning,
and an interrupted outline continues after a restart without any approval being carried over.
"""

import asyncio
from collections import OrderedDict

import pytest

import pai.orchestration.builtin_plugin_list  # noqa: F401  (registers which built-ins return trusted data)
from pai.common.enums.planning import PlanningStrategyName
from pai.config.models.orchestration import OrchestratorConfig
from pai.llm.limits import UsageLimitExceeded
from pai.orchestration.execution_context import ExecutionContext
from pai.orchestration.orchestrator import REQUEST_STRATEGY, TaskOrchestrator
from pai.orchestration.resume_flow import ResumeFlow
from pai.planning.dag_models import DagResult, DagStatus, SkippedTask
from pai.planning.models import Plan, TaskSpec
from pai.planning.staging import EXPAND_CONTEXT_KEY
from pai.planning.strategies import build_registry
from pai.planning.strategies.outline import DraftStep, OutlineDraft, outline_from_draft
from pai.tasks.models import TaskResult

HIER = PlanningStrategyName.HIERARCHICAL
CTX = ExecutionContext(user_id="u1", session_id="s1", request_id="req-1")


def spec(i, cap, params=None, deps=()):
    return TaskSpec(
        id=i, name=i, input="", type="one_shot", capability=cap, parameters=params or {}, depends_on=list(deps)
    )


def one(cap, params=None):
    return [spec("task_1", cap, params)]


def outline(*steps):
    return outline_from_draft(
        OutlineDraft(steps=[DraftStep(id=i, goal=g, depends_on=list(d)) for i, (g, d) in enumerate(steps, start=1)]),
        max_steps=10,
    )


CHAIN = (("find papers", []), ("write a note", [1]), ("remind me", [2]))


class Planner:
    def __init__(self, steps=CHAIN, plans=None):
        self.outline, self.plans, self.contexts, self.replan_calls = outline(*steps), list(plans or []), [], 0

    async def create_outline(self, goal, context, *, max_steps):
        return self.outline.model_copy(deep=True)

    async def revise_outline(self, *a, **k):
        raise AssertionError("no revision expected")

    async def create_plan(self, goal, context=None):
        self.contexts.append(context)
        if context.get("recovery"):
            self.replan_calls += 1
        nxt = self.plans.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return Plan(goal=goal, tasks=list(nxt), context={})

    def chat_only_plan(self, goal, context=None):
        return Plan(goal=goal, tasks=[spec("task_1", "chat.reply")], context={})

    async def output_shapes(self, user_id):
        return {}


class Dag:
    """A scheduler stand-in: records every call; ``fail`` maps capability -> (failure_class, error)."""

    def __init__(self, fail=None, on_run=None):
        self.fail, self.runs, self.on_run = fail or {}, [], on_run

    async def execute(self, tasks, context, **kw):
        self.runs.append({"tasks": [t.id for t in tasks], "stage": context.stage, **kw})
        results, completed, failed, skipped = [], [], [], []
        for t in tasks:
            if t.capability in self.fail:
                cls, err = self.fail[t.capability]
                results.append(
                    TaskResult(
                        task_id=f"rt-{t.id}",
                        success=False,
                        error=err,
                        capability=t.capability,
                        spec_id=t.id,
                        failure_class=cls,
                    )
                )
                failed.append(t.id)
            elif set(t.depends_on) & set(failed):
                results.append(SkippedTask(task_id=t.id, error="dependency failed", capability=t.capability))
                skipped.append(t.id)
            else:
                results.append(
                    TaskResult(
                        task_id=f"rt-{t.id}", success=True, output={"ok": t.id}, capability=t.capability, spec_id=t.id
                    )
                )
                completed.append(t.id)
        status = DagStatus.FAILED if failed or skipped else DagStatus.COMPLETED
        if self.on_run:
            self.on_run(len(self.runs))
        return DagResult(status=status, results=results, completed=completed, failed=failed, skipped=skipped)


class Repo:
    def __init__(self):
        self.rows, self.ended = {}, []

    async def create(self, values):
        self.rows[values["id"]] = {**values, "status": values.get("status", "executing"), "created_at": None}

    async def set_status(self, plan_id, status, outcome=None):
        self.ended.append((plan_id, status))
        if plan_id in self.rows:
            self.rows[plan_id]["status"] = status
        return True

    async def get(self, plan_id, *, user_id=None):
        return self.rows.get(plan_id)

    async def list_for_goal(self, goal_id, *, user_id=None):
        return [r for r in self.rows.values() if r["goal_id"] == goal_id]


def make(planner, dag, *, replan=False, config=None):
    o = TaskOrchestrator.__new__(TaskOrchestrator)
    o.planner, o.dag_scheduler, o.plan_repo = planner, dag, Repo()
    o.replan_on_failure, o.replan_max_attempts, o.staged_max_stages, o.staged_planning = replan, 1, 2, False
    o.strategies = build_registry(config or OrchestratorConfig(planning_strategy="hierarchical"))
    o.emitted, o.published, o.replies, o.said = [], [], [], []
    o._emit = lambda event, payload: o.emitted.append(payload)
    o._cancel_requested = OrderedDict()
    o.task_manager = None

    async def publish(name, data=None, **kw):
        o.published.append(name)

    async def chat_reply(**kw):
        o.replies.append(kw)
        return "composed reply"

    async def say(*, answer, context, reply_sink=None):
        o.said.append(answer)
        return answer

    o._publish, o._chat_reply, o._say_directly = publish, chat_reply, say
    return o


async def request(o, ctx=CTX, sink=None):
    """What ``_run`` does for a hierarchical request, from the first plan to the final result."""
    strategy = o.strategies.get(HIER)
    start = await o._hier.start(
        strategy, "the goal", {"user_id": "u1", "session_id": "s1", "request_id": ctx.request_id}
    )
    assert start.run is not None, start.fallback_reason
    first = await o._execute_plan(
        plan=start.plan, task_specs=start.plan.tasks, context=ctx, reply_sink=sink, allow_replan=False
    )
    return await o._hier.drive(start.run, start.plan, first, context=ctx, reply_sink=sink)


def chain_plans():
    return [
        one("web.search", {"query": "gnn"}),
        one("notes.create", {"body": {"$ref": {"task": "s1_task_1", "path": "/ok"}}}),
        one("schedule.create", {"title": "read it"}),
    ]


def run(coro):
    return asyncio.run(coro)


def test_a_chain_runs_each_step_through_the_scheduler_and_one_reply_is_composed_from_all_of_them():
    planner, dag = Planner(plans=chain_plans()), Dag()
    o = make(planner, dag)
    _plan, tasks, result = run(request(o))
    assert [r["stage"] for r in dag.runs] == [1, 2, 3] and [r["tasks"] for r in dag.runs] == [
        ["h1_task_1"],
        ["h2_task_1"],
        ["h3_task_1"],
    ]
    assert result["status"] == "completed" and [t.capability for t in tasks] == ["chat.reply"]
    assert len(o.replies) == 1  # ONE reply, written after the last step
    seen = [r["capability"] for r in o.replies[0]["prior_results"]]
    assert seen[:3] == ["web.search", "notes.create", "schedule.create"]
    assert o.published == ["plan.completed"]  # not one per wave


def test_the_scheduler_resolves_references_to_earlier_steps_from_the_labels_it_is_given():
    dag = Dag()
    run(request(make(Planner(plans=chain_plans()), dag)))
    assert not dag.runs[0]["context_outputs"]
    assert set(dag.runs[1]["context_outputs"]) == {"s1_task_1"}
    assert dag.runs[1]["context_outputs"]["s1_task_1"]["output"] == {"ok": "h1_task_1"}
    assert set(dag.runs[2]["context_outputs"]) == {"s1_task_1", "s2_task_1"}


def test_the_strategy_replans_a_failed_step_itself_so_replan_on_failure_is_not_also_applied_inside_a_wave():
    planner = Planner(plans=[one("web.search", {"query": ""}), one("web.search", {"query": "ok"}), *chain_plans()[1:]])
    dag = Dag(fail={"web.search": ("invalid_input", "bad query")})
    calls = []
    dag.on_run = lambda n: calls.append(n) or (setattr(dag, "fail", {}) if n == 1 else None)
    o = make(planner, dag, replan=True)  # the flag is on, yet no "recovery" planning happens inside a wave
    _p, _t, result = run(request(o))
    assert planner.replan_calls == 0 and result["status"] == "completed" and len(dag.runs) == 4
    assert o.published == ["plan.completed"]


@pytest.mark.parametrize("failure", [("permission", "the user declined"), ("timeout", "no answer in time")])
def test_a_denial_or_a_timeout_stops_the_outline_and_the_reply_says_what_ran_and_what_did_not(failure):
    planner = Planner(plans=[one("web.search"), one("notes.create"), one("schedule.create")])
    dag = Dag(fail={"notes.create": failure})
    o = make(planner, dag, replan=True)
    _p, _t, result = run(request(o))
    assert (
        result["status"] == "failed" and len(dag.runs) == 2 and len(planner.contexts) == 2
    )  # nothing after the failure
    assert planner.replan_calls == 0 and o.published == ["plan.failed"]
    note = next(r for r in o.replies[0]["prior_results"] if r["capability"] == "plan.outline")["output"]
    assert note["stopped_by"] == "step_failed" and [s["status"] for s in note["steps"]] == ["done", "failed", "skipped"]
    assert "outline" in result["failed"]


def test_cancel_stops_the_planning_of_further_steps_and_composes_no_reply():
    planner, dag = Planner(plans=chain_plans()), Dag()
    o = make(planner, dag)
    dag.on_run = lambda n: o._cancel_requested.__setitem__(CTX.request_id, None) if n == 1 else None
    _p, _t, result = run(request(o))
    assert result["cancelled"] is True and len(dag.runs) == 1 and len(planner.contexts) == 1 and o.replies == []
    assert o.published == []  # a cancelled run is not "completed" or "failed"


def test_progress_is_reported_per_finished_step_and_to_a_sink_that_takes_it():
    class Sink:
        def __init__(self):
            self.lines = []

        async def on_progress(self, text):
            self.lines.append(text)

        async def on_delta(self, text):
            pass

        async def on_done(self, text):
            pass

    sink, o = Sink(), make(Planner(plans=chain_plans()), Dag())
    run(request(o, sink=sink))
    done = [e for e in o.emitted if e.get("stage") == "step_done"]
    assert [e["outline_step"] for e in done] == [1, 2, 3] and done[0]["outline_total"] == 3
    assert sink.lines[0].startswith("Step 1 of 3 done: find papers") and len(sink.lines) == 3
    assert o.emitted[0]["stage"] == "outline"


def test_a_sink_without_progress_support_is_fine():
    o = make(Planner(plans=chain_plans()), Dag())
    _p, _t, result = run(request(o, sink=object()))
    assert result["status"] == "completed"


def test_the_usage_limit_stops_planning_cleanly_and_the_reply_says_why_without_another_model_call():
    planner = Planner(plans=[one("web.search"), UsageLimitExceeded("u1", 5.0, 5.0)])
    o = make(planner, Dag())
    _p, _t, result = run(request(o))
    assert (
        result["status"] == "failed" and o.replies == [] and "usage limit" in o.said[0] and "find papers" in o.said[0]
    )
    assert o.published == ["plan.failed"]


def test_every_wave_is_recorded_with_the_outline_so_a_restart_can_continue_it():
    o = make(Planner(plans=chain_plans()), Dag())
    run(request(o))
    rows = list(o.plan_repo.rows.values())
    waves = rows[:3]
    assert [r["stage"] for r in rows] == [1, 2, 3, 4] and all(r["extra"].get("outline_wave") for r in waves)
    assert [r["kind"] for r in rows] == ["initial", "stage", "stage", "stage"]
    assert waves[1]["extra"]["outline"]["steps"][0]["status"] == "done"  # step 1 had finished when wave 2 started
    assert waves[1]["parent_plan_id"] == waves[0]["id"]


def test_when_the_outline_is_unusable_the_goal_is_planned_in_one_shot_with_the_normal_replan_rules():
    class Short(Planner):
        async def create_outline(self, goal, context, *, max_steps):
            return await super().create_outline(goal, context, max_steps=max_steps)

    planner = Planner(steps=CHAIN, plans=[])
    planner.outline = None
    o = make(planner, Dag())

    async def go():
        async def broken(goal, context, *, max_steps):
            raise RuntimeError("model down")

        planner.create_outline = broken
        planner.plans = [[spec("task_1", "web.search"), spec("task_2", "chat.reply", deps=["task_1"])]]
        return await o._hier.start(o.strategies.get(HIER), "the goal", {"user_id": "u1"})

    start = run(go())
    assert start.run is None and start.fallback_reason == "outline_call_failed"
    assert [t.capability for t in start.plan.tasks] == ["web.search", "chat.reply"]


# ------------------------------------------------------------------ restart: an interrupted outline continues


class Attempts:
    """Stored outputs of completed tasks per stage (what ``task_attempts`` keeps)."""

    def __init__(self, by_stage):
        self.by_stage = by_stage

    async def latest_completed_outputs(self, request_ids, *, user_id, stage=1):
        return self.by_stage.get(stage, {})

    async def for_request(self, *a, **k):
        return []


def test_an_outline_interrupted_in_a_wave_continues_from_that_wave_after_a_restart_with_no_approval_carried():
    # Before the restart: wave 1 (step 1) finished, wave 2 (step 2) was running when the server stopped.
    before_planner, before_dag = Planner(plans=chain_plans()), Dag()
    before = make(before_planner, before_dag)
    run(request(before))
    rows = before.plan_repo.rows
    interrupted = next(r for r in rows.values() if r["stage"] == 2)
    interrupted["status"] = "interrupted"
    stored = {1: {"h1_task_1": {"output": {"ok": "h1_task_1"}, "task_id": "rt-h1_task_1", "device_id": "d1"}}}

    # After it: a fresh orchestrator, the same plan store; only step 3 still has to be planned.
    after_planner, after_dag = Planner(plans=[one("schedule.create", {"title": "read it"})]), Dag()
    after = make(after_planner, after_dag)
    after.plan_repo = before.plan_repo
    after.task_manager = type("TM", (), {"attempt_repo": Attempts(stored)})()
    job = run(after.prepare_resume(plan_id=interrupted["id"], user_id="u1"))
    assert job.plan.metadata["outline"]["steps"][1]["status"] == "running"  # the outline travels with the resume
    result = run(after.run_resume(job))
    assert result["status"] == "completed" and result["resumed_from"] == interrupted["id"]
    assert [r["stage"] for r in after_dag.runs] == [2, 3]  # the interrupted wave again, then step 3
    assert after_dag.runs[0]["tasks"] == ["h2_task_1"]
    assert len(after_planner.contexts) == 1  # only step 3 was planned: no outline call, no re-planning of steps 1 and 2
    ctx = after_planner.contexts[0]
    assert ctx[EXPAND_CONTEXT_KEY] == "remind me" and set(ctx["prior_tasks"]) == {"s1_task_1", "s2_task_1"}
    assert after_dag.runs[0]["context_outputs"]["s1_task_1"]["output"] == {"ok": "h1_task_1"}  # restored from storage
    assert len(after.replies) == 1  # one reply for the whole outline
    assert REQUEST_STRATEGY.get() is None  # the strategy pinned for the resume does not leak


def test_a_plan_that_is_not_part_of_an_outline_resumes_exactly_as_before():
    o = make(Planner(plans=[]), Dag())
    job = type("Job", (), {"row": {"extra": {}}})()
    assert run(ResumeFlow(o)._run_outline(job)) is None
