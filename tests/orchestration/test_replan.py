"""Replacing the failed part of a plan inside its own run: what the planner is shown, what runs, what carries over."""

import asyncio

import pai.orchestration.builtin_plugin_list  # noqa: F401
from pai.orchestration.execution_context import ExecutionContext
from pai.orchestration.orchestrator import TaskOrchestrator
from pai.orchestration.recovery_flow import RecoveryFlow
from pai.planning.dag_models import DagResult, DagStatus, SkippedTask
from pai.planning.models import Plan, TaskSpec
from pai.planning.taint import TAINTED_INPUTS_KEY
from pai.tasks.models import TaskResult

CTX = ExecutionContext(user_id="u1", session_id="s", request_id="req-1")


def spec(i, cap, params=None, deps=()):
    return TaskSpec(
        id=i, name=i, input="", type="one_shot", capability=cap, parameters=params or {}, depends_on=list(deps)
    )


class Planner:
    def __init__(self, plan=None, error=None):
        self.plan, self.error, self.calls = plan, error, []

    async def create_plan(self, goal, context):
        self.calls.append((goal, context))
        if self.error:
            raise self.error
        return self.plan


class Dag:
    def __init__(self, results=None, raises=None):
        self.results, self.raises, self.runs = results, raises, []

    async def execute(self, tasks, context, **kw):
        self.runs.append((list(tasks), context))
        self.kwargs = kw
        if self.raises:
            raise self.raises
        return self.results(tasks)


class Repo:
    def __init__(self):
        self.created, self.ended = [], []

    async def create(self, v):
        self.created.append(v)

    async def set_status(self, pid, status, outcome=None):
        self.ended.append((pid, status, outcome))
        return True


def make(planner, dag, repo=None, max_attempts=1):
    o = TaskOrchestrator.__new__(TaskOrchestrator)
    o.planner, o.dag_scheduler, o.plan_repo = planner, dag, repo
    o.replan_on_failure, o.replan_max_attempts, o.staged_max_stages = True, max_attempts, 2
    o.staged_planning = False
    o._emit = lambda *a, **k: None
    return o


def ok(spec_id, cap, output=None):
    return TaskResult(task_id=f"rt-{spec_id}", success=True, output=output, capability=cap, spec_id=spec_id)


def completed_dag(tasks):
    return DagResult(
        status=DagStatus.COMPLETED,
        completed=[t.id for t in tasks],
        results=[ok(t.id, t.capability, {"ok": t.id}) for t in tasks],
    )


def state():
    """a (worked), b (failed on invalid input), c (skipped because b failed)."""
    results = [
        {
            "task_id": "rt-a",
            "spec_id": "a",
            "capability": "files.list",
            "success": True,
            "output": {"entries": ["/data/a.log"]},
        },
        {
            "task_id": "rt-b",
            "spec_id": "b",
            "capability": "files.read",
            "success": False,
            "failure_class": "invalid_input",
            "error": "invalid parameter 'path'",
            "status": "failed",
        },
        {"task_id": "c", "status": "skipped", "capability": "files.hash", "error": "dependency failed: ['b']"},
    ]
    return results, ["a"], ["b", "c"]


def ran():
    return [
        spec("a", "files.list"),
        spec("b", "files.read", {"path": "/data/a.log "}, ["a"]),
        spec("c", "files.hash", {}, ["b"]),
    ]


def run(o, plan, results, completed, failed, **kw):
    failed_entries = [results[1]]
    return asyncio.run(
        RecoveryFlow(o).replan(
            plan=plan,
            ran_specs=ran(),
            failed=failed_entries,
            context=CTX,
            stage=kw.get("stage", 1),
            attempt=kw.get("attempt", 1),
            all_results=results,
            all_completed=completed,
            all_failed=failed,
        )
    )


def old_plan():
    return Plan(goal="read and hash the log", tasks=ran(), context={"user_id": "u1"})


def test_the_failed_part_is_replaced_the_rest_is_kept_and_a_note_says_what_changed():
    new = Plan(goal="g", tasks=[spec("task_1", "files.read", {"path": "/data/a.log"}), spec("task_2", "chat.reply")])
    planner, dag, repo = Planner(new), Dag(completed_dag), Repo()
    results, completed, failed = state()
    original = old_plan()
    out = run(make(planner, dag, repo), original, results, completed, failed)

    assert [t.id for t in out] == ["r1_task_1"]  # renamed; the chat step is not run here
    goal, ctx = planner.calls[0]
    assert goal == "read and hash the log" and ctx["recovery"] is True and ctx["stage"] == 2
    assert "a (files.list) returned" in ctx["stage_results"]
    assert (
        "b (files.read): did not succeed (invalid_input)" in ctx["stage_results"]
    )  # the planner sees what failed and why
    tasks, run_ctx = dag.runs[0]
    assert tasks[0].metadata[TAINTED_INPUTS_KEY] == ["stage_results"]  # replacement steps ask again, once
    assert run_ctx.stage == 101 and run_ctx.request_id == "req-1"  # own key space, same request
    assert failed == [] and completed == ["a", "r1_task_1"]
    caps = [(r.get("capability"), r.get("spec_id")) for r in results]
    assert caps == [("files.list", "a"), ("plan.replan", None), ("files.read", "r1_task_1")]
    note = results[1]
    assert note["output"]["replaced_steps"] == ["b"] and "invalid parameter" in note["output"]["why"][0]
    row = repo.created[0]
    assert (row["kind"], row["version"], row["stage"], row["goal_id"], row["parent_plan_id"]) == (
        "replan",
        2,
        101,
        "req-1",
        original.id,
    )  # a new version, the original is its parent
    assert row["extra"]["request_id"] == "req-1"
    assert repo.ended[0][1] == "completed"


def test_a_replacement_that_repeats_the_failed_call_is_not_run():
    new = Plan(goal="g", tasks=[spec("task_1", "files.read", {"path": "/data/a.log "}), spec("task_2", "chat.reply")])
    planner, dag = Planner(new), Dag(completed_dag)
    results, completed, failed = state()
    before = [dict(r) for r in results]
    assert run(make(planner, dag), old_plan(), results, completed, failed) is None
    assert dag.runs == [] and results == before and failed == ["b", "c"]  # nothing changed, the failures stand


class SequencePlanner(Planner):
    def __init__(self, *plans):
        super().__init__(None)
        self.plans = list(plans)

    async def create_plan(self, goal, context):
        self.calls.append((goal, context))
        return self.plans.pop(0) if len(self.plans) > 1 else self.plans[0]


def test_a_repeat_is_asked_about_once_more_with_only_that_fact_and_never_run():
    repeat = Plan(goal="g", tasks=[spec("task_1", "files.read", {"path": "/data/a.log "}), spec("task_2", "chat.reply")])
    planner, dag = SequencePlanner(repeat), Dag(completed_dag)
    results, completed, failed = state()
    assert run(make(planner, dag), old_plan(), results, completed, failed) is None
    assert len(planner.calls) == 2  # one re-ask, never a loop
    assert "SYSTEM NOTE" not in planner.calls[0][1]["stage_results"]
    assert "SYSTEM NOTE" in planner.calls[1][1]["stage_results"] and "files.read" in planner.calls[1][1]["stage_results"]
    assert "/data/a.log" not in planner.calls[1][1]["stage_results"].split("SYSTEM NOTE")[1]  # no parameters echoed
    assert dag.runs == [] and failed == ["b", "c"]


def test_after_a_repeat_a_reply_only_plan_ends_the_replan_and_a_changed_call_runs():
    repeat = Plan(goal="g", tasks=[spec("task_1", "files.read", {"path": "/data/a.log "}), spec("task_2", "chat.reply")])
    says = Plan(goal="g", tasks=[spec("task_1", "chat.reply", {"answer": "it failed"})])
    planner, dag = SequencePlanner(repeat, says), Dag(completed_dag)
    results, completed, failed = state()
    assert run(make(planner, dag), old_plan(), results, completed, failed) is None
    assert len(planner.calls) == 2 and dag.runs == []
    changed = Plan(goal="g", tasks=[spec("task_1", "files.read", {"path": "/data/b.log"}), spec("task_2", "chat.reply")])
    planner, dag = SequencePlanner(repeat, changed), Dag(completed_dag)
    results, completed, failed = state()
    out = run(make(planner, dag), old_plan(), results, completed, failed)
    assert [t.id for t in out] == ["r1_task_1"] and len(planner.calls) == 2


def test_when_the_planner_fails_or_offers_nothing_to_run_the_failures_stand():
    for planner in (
        Planner(error=RuntimeError("model down")),
        Planner(Plan(goal="g", tasks=[spec("t", "chat.reply")])),
    ):
        dag = Dag(completed_dag)
        results, completed, failed = state()
        assert run(make(planner, dag), old_plan(), results, completed, failed) is None
        assert dag.runs == [] and failed == ["b", "c"] and len(results) == 3


def test_a_replacement_that_fails_again_is_merged_as_a_failure_and_the_run_still_ends_failed():
    def failing(tasks):
        return DagResult(
            status=DagStatus.FAILED,
            failed=[tasks[0].id],
            results=[
                TaskResult(
                    task_id="rt-n",
                    success=False,
                    error="invalid parameter 'x'",
                    capability=tasks[0].capability,
                    spec_id=tasks[0].id,
                )
            ],
        )

    new = Plan(goal="g", tasks=[spec("task_1", "files.read", {"path": "/data/other.log"})])
    results, completed, failed = state()
    out = run(make(Planner(new), Dag(failing)), old_plan(), results, completed, failed)
    assert [t.id for t in out] == ["r1_task_1"] and failed == ["r1_task_1"]
    assert [r.get("spec_id") for r in results if r.get("success") is False] == ["r1_task_1"]


def test_a_replacement_that_crashes_is_reported_as_failed_not_raised():
    new = Plan(goal="g", tasks=[spec("task_1", "files.read", {"path": "/data/other.log"})])
    results, completed, failed = state()
    out = run(make(Planner(new), Dag(raises=RuntimeError("dag down"))), old_plan(), results, completed, failed)
    assert [t.id for t in out] == ["r1_task_1"] and failed == ["r1_task_1"]
    assert any(r.get("status") == "failed" and "dag down" in str(r.get("error")) for r in results)


# ------------------------------------------------------------------ the whole plan body (tool-only plans)


def body_orchestrator(planner, dag, **flags):
    o = make(planner, dag, **flags)
    o.published = []

    async def publish(name, data=None, **kw):
        o.published.append(name)

    o._publish = publish
    return o


def first_run(failure_class="invalid_input", error="invalid parameter 'path'"):
    def run_first(tasks):
        a, b = tasks[0], tasks[1]
        return DagResult(
            status=DagStatus.FAILED,
            completed=[a.id],
            failed=[b.id],
            skipped=[tasks[2].id] if len(tasks) > 2 else [],
            results=[
                ok(a.id, a.capability, {"entries": ["/data/a.log"]}),
                TaskResult(
                    task_id="rt-b",
                    success=False,
                    error=error,
                    capability=b.capability,
                    spec_id=b.id,
                    failure_class=failure_class,
                ),
            ]
            + (
                [
                    SkippedTask(
                        task_id=tasks[2].id, error=f"dependency failed: ['{b.id}']", capability=tasks[2].capability
                    )
                ]
                if len(tasks) > 2
                else []
            ),
        )

    return run_first


class Sequence:
    """The first execute() is the plan, later ones are replacements."""

    def __init__(self, *outcomes):
        self.outcomes, self.runs = list(outcomes), []

    async def execute(self, tasks, context, **kw):
        self.runs.append((list(tasks), context))
        return self.outcomes.pop(0)(tasks)


def run_body(o, plan, stage=1):
    return asyncio.run(o._execute_plan_body(plan=plan, task_specs=plan.tasks, context=CTX, stage=stage))


def plan3():
    return Plan(goal="read and hash the log", tasks=ran(), context={})


def test_a_failed_plan_is_repaired_inside_its_own_run_and_ends_completed_with_one_event():
    new = Plan(goal="g", tasks=[spec("task_1", "files.read", {"path": "/data/a.log"})])
    o = body_orchestrator(Planner(new), Sequence(first_run(), completed_dag))
    result = run_body(o, plan3())
    assert result["status"] == "completed" and result["failed"] == [] and "r1_task_1" in result["completed"]
    assert o.published == ["plan.completed"]  # never a plan.failed in between
    caps = [r.get("capability") for r in result["results"]]
    assert caps == ["files.list", "plan.replan", "files.read"]


def test_with_the_flag_off_nothing_is_replanned_and_the_plan_ends_failed_as_before():
    planner = Planner(Plan(goal="g", tasks=[spec("task_1", "files.read", {"path": "/ok"})]))
    o = body_orchestrator(planner, Sequence(first_run()))
    o.replan_on_failure = False
    result = run_body(o, plan3())
    assert result["status"] == "failed" and set(result["failed"]) == {"b", "c"} and planner.calls == []
    assert o.published == ["plan.failed"]


def test_a_permission_failure_is_never_replanned_so_a_denial_cannot_be_worked_around():
    planner = Planner(Plan(goal="g", tasks=[spec("task_1", "files.read", {"path": "/other"})]))
    o = body_orchestrator(planner, Sequence(first_run("permission", "Authorization denied: policy")))
    result = run_body(o, plan3())
    assert result["status"] == "failed" and planner.calls == []


def test_timeouts_transient_errors_and_unclassified_failures_are_not_replanned_either():
    for cls, err in (("timeout", "Task timed out"), ("network", "connection reset"), ("unknown", "boom")):
        planner = Planner(Plan(goal="g", tasks=[spec("task_1", "files.read", {"path": "/other"})]))
        result = run_body(body_orchestrator(planner, Sequence(first_run(cls, err))), plan3())
        assert result["status"] == "failed" and planner.calls == [], cls


def test_the_budget_is_respected_and_each_attempt_sees_the_previous_failure():
    def failing(tasks):
        return DagResult(
            status=DagStatus.FAILED,
            failed=[tasks[0].id],
            results=[
                TaskResult(
                    task_id="rt-n",
                    success=False,
                    error="invalid parameter 'x'",
                    capability=tasks[0].capability,
                    spec_id=tasks[0].id,
                    failure_class="invalid_input",
                )
            ],
        )

    plans = iter(
        [
            Plan(goal="g", tasks=[spec("task_1", "files.read", {"path": "/one"})]),
            Plan(goal="g", tasks=[spec("task_1", "files.read", {"path": "/two"})]),
            Plan(goal="g", tasks=[spec("task_1", "files.read", {"path": "/three"})]),
        ]
    )

    class Many(Planner):
        async def create_plan(self, goal, context):
            self.calls.append((goal, context))
            return next(plans)

    planner = Many()
    dag = Sequence(first_run(), failing, failing, failing)
    result = run_body(body_orchestrator(planner, dag, max_attempts=2), plan3())
    assert len(planner.calls) == 2 and len(dag.runs) == 3  # the plan + exactly two replacements
    assert result["status"] == "failed" and "r2_task_1" in result["failed"]
    assert "r1_task_1 (files.read): did not succeed (invalid_input)" in planner.calls[1][1]["stage_results"]
    assert [c[1].stage for c in dag.runs[1:]] == [101, 201]  # each attempt its own key space


def test_when_the_chat_step_comes_last_the_pre_written_answer_is_not_used_after_a_replan():
    """The planner wrote the chat answer before anything ran; after a replan it may no longer be true."""
    new = Plan(goal="g", tasks=[spec("task_1", "files.read", {"path": "/data/a.log"})])
    o = body_orchestrator(Planner(new), Sequence(first_run(), completed_dag))
    said, composed = [], []

    async def say(**kw):
        said.append(kw)
        return "pre-written"

    async def compose(**kw):
        composed.append(kw)
        return "composed from the real results"

    o._say_directly, o._chat_reply = say, compose
    chat = spec("task_9", "chat.reply", {"answer": "All done, here is the hash."})
    plan = Plan(goal="read and hash the log", tasks=[*ran(), chat], context={})
    result = run_body(o, plan)
    assert said == [] and len(composed) == 1  # composed from the real, combined results
    assert result["status"] == "completed" and result["results"][-1]["reply"] == "composed from the real results"


def test_a_repaired_failure_leaves_a_closed_set_lesson_on_the_original_plan():
    new = Plan(goal="g", tasks=[spec("task_1", "files.read", {"path": "/data/a.log"})])
    results, completed, failed = state()
    original = old_plan()
    run(make(Planner(new), Dag(completed_dag)), original, results, completed, failed)
    assert original.metadata["corrections"] == ["step_bad_input"]  # a code, never the error text
    assert "invalid parameter" not in str(original.metadata)


def test_failures_that_are_not_about_the_plan_teach_nothing_and_existing_lessons_are_kept():
    new = Plan(goal="g", tasks=[spec("task_1", "files.read", {"path": "/data/a.log"})])
    results, completed, failed = state()
    results[1]["failure_class"] = "verification_failed"
    original = old_plan()
    original.metadata["corrections"] = ["wrong_device"]
    run(make(Planner(new), Dag(completed_dag)), original, results, completed, failed)
    assert original.metadata["corrections"] == ["wrong_device", "step_result_check"]


def test_a_replacement_keeps_the_earlier_stage_outputs_available_for_references():
    new = Plan(goal="g", tasks=[spec("task_1", "files.read", {"path": "/data/a.log"})])
    dag = Dag(completed_dag)
    results, completed, failed = state()
    prior = {"s1_task_1": {"output": {"entries": ["/data/a.log"]}, "capability": "files.list"}}
    asyncio.run(
        RecoveryFlow(make(Planner(new), dag)).replan(
            plan=old_plan(),
            ran_specs=ran(),
            failed=[results[1]],
            context=CTX,
            stage=2,
            attempt=1,
            all_results=results,
            all_completed=completed,
            all_failed=failed,
            context_outputs=prior,
        )
    )
    assert dag.kwargs["context_outputs"] is prior
