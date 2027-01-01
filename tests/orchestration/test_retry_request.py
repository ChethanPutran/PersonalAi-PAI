""" "Try again" without replanning (PAI-ORCH-035 phase B): recognition, the decision table, and reruns through resume."""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

import pai.orchestration.builtin_plugin_list  # noqa: F401
from pai.observability.chain import FOLLOW_UP_SPAN, build_chain
from pai.orchestration.fast_route import FastRouter
from pai.orchestration.orchestrator import TaskOrchestrator
from pai.orchestration.retry_request import (
    RetryDecision,
    RetryReason,
    decide,
    find_target,
    is_retry_message,
    is_retry_yes,
    rerunnable,
    unsafe_timeouts,
)
from pai.planning.dag_scheduler import DAGScheduler
from pai.planning.models import Plan, TaskSpec
from pai.plans.record import plan_row
from pai.storage.repositories.plan import PlanRepository
from pai.storage.repositories.task_attempt import TaskAttemptRepository
from pai.tasks.attempts import attempt_values
from pai.tasks.models import Task, TaskResult, TaskType
from pai_trace.store import TraceStore
from pai_trace.tracer import Tracer, get_tracer, set_tracer

# ------------------------------------------------------------------ recognition


@pytest.mark.parametrize(
    "text",
    [
        "try again",
        "Try again!",
        "retry",
        "again please",
        "please try again",
        "Can you try again?",
        "do it again",
        "redo",
    ],
)
def test_a_bare_retry_is_recognised(text):
    assert is_retry_message(text)


@pytest.mark.parametrize(
    "text",
    [
        "try again with the other folder",
        "try again but send it to Ravi",
        "why did it fail",
        "again, but for /data/logs",
        "retry the upload of every file in my downloads folder please",
        "",
    ],
)
def test_anything_more_than_a_retry_is_a_new_request(text):
    assert not is_retry_message(text)


def test_only_an_explicit_yes_reruns_after_an_explanation():
    assert is_retry_yes("Yes") and is_retry_yes("yes, ask me again") and is_retry_yes("go ahead")
    assert not is_retry_yes("ok") and not is_retry_yes("sure") and not is_retry_yes("yes but use the other folder")


# ------------------------------------------------------------------ the decision table


def test_device_and_service_failures_rerun_the_same_plan():
    for cls in (
        "transient",
        "network",
        "rate_limit",
        "external_service",
        "executor_unavailable",
        "device_lost",
        "resource_exhausted",
    ):
        choice = decide({"task_2": cls})
        assert choice.decision is RetryDecision.RERUN and choice.reason is RetryReason.NOT_THE_PLAN, cls


def test_a_timeout_reruns_when_the_step_is_safe_to_repeat_and_asks_first_otherwise():
    assert decide({"task_2": "timeout"}).reason is RetryReason.TIMEOUT_SAFE
    choice = decide({"task_2": "timeout", "task_3": "network"}, unsafe_steps=["task_2"])
    assert choice.decision is RetryDecision.ASK_FIRST and choice.steps == ["task_2"]


def test_a_failure_the_plan_caused_plans_again():
    for cls in ("invalid_input", "missing_dependency", "verification_failed", "plan_error"):
        choice = decide({"task_2": cls, "task_3": "network"})
        assert choice.decision is RetryDecision.REPLAN and choice.reason is RetryReason.PLAN_FAILURE, cls
    assert decide({"task_2": "unknown"}).reason is RetryReason.UNKNOWN_FAILURE
    assert decide({"task_2": "not-a-class"}).decision is RetryDecision.REPLAN


def test_a_requirement_not_done_plans_again():
    choice = decide({}, not_done=["empty_effect"])
    assert choice.decision is RetryDecision.REPLAN and choice.reason is RetryReason.NOT_DONE
    assert decide({}, not_done=["failed"]) is None  # a failed step is decided by its class, not twice


def test_a_permission_denial_is_never_rerun_or_replanned_by_itself():
    choice = decide({"task_2": "permission", "task_3": "invalid_input", "task_4": "network"})
    assert choice.decision is RetryDecision.DENIED and choice.steps == ["task_2"]


def test_nothing_failed_means_nothing_to_retry():
    assert decide({}) is None


def test_unsafe_timeouts_are_steps_that_are_not_retryable_or_irreversible():
    tasks = [
        {"id": "a", "capability": "files.read", "retryable": True},
        {"id": "b", "capability": "files.read", "retryable": False},
        {"id": "c", "capability": "transfer.send", "retryable": True},
        {"id": "d", "capability": "files.delete", "retryable": True},  # nobody declares it: the table knows (ISS-0520)
    ]
    classes = {"a": "timeout", "b": "timeout", "c": "timeout", "d": "timeout"}
    assert unsafe_timeouts(classes, tasks, {"transfer.send"}) == ["b", "c", "d"]


# ------------------------------------------------------------------ what can be retried

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)


def row(pid, *, session="s1", status="failed", minutes_ago=5, caps=("files.read", "chat.reply"), **kw):
    return {
        "id": pid,
        "session_id": session,
        "status": status,
        "updated_at": NOW - timedelta(minutes=minutes_ago),
        "tasks": [{"id": f"task_{i}", "capability": c} for i, c in enumerate(caps, 1)],
        **kw,
    }


def test_the_newest_failed_acting_request_of_the_session_inside_the_window_is_the_target():
    rows = [row("chat", status="completed", caps=("chat.reply",)), row("p2"), row("p1", minutes_ago=30)]
    assert find_target(rows, session_id="s1", now=NOW, window_minutes=60)["id"] == "p2"


def test_another_session_an_old_request_or_a_newer_success_is_not_retried():
    assert find_target([row("p1", session="s2")], session_id="s1", now=NOW, window_minutes=60) is None
    assert find_target([row("p1", minutes_ago=61)], session_id="s1", now=NOW, window_minutes=60) is None
    newer_ok = [row("p2", status="completed"), row("p1")]
    assert find_target(newer_ok, session_id="s1", now=NOW, window_minutes=60) is None
    assert find_target([row("p1", status="executing")], session_id="s1", now=NOW, window_minutes=60) is None
    assert find_target([row("p1")], session_id=None, now=NOW, window_minutes=60) is None


def test_a_completed_request_whose_goal_was_not_met_is_a_target():
    rows = [row("p1", status="completed", outcome={"goal_met": "false"})]
    assert find_target(rows, session_id="s1", now=NOW, window_minutes=60)["id"] == "p1"


def test_only_single_stage_plans_can_be_rerun():
    one = {"stage": 1, "kind": "initial", "tasks": [{"id": "t"}], "extra": {}}
    assert rerunnable([one]) and rerunnable([one, {**one, "kind": "retry"}])
    assert not rerunnable([one, {**one, "stage": 2, "kind": "stage"}])
    assert not rerunnable([one, {**one, "stage": 101, "kind": "replan"}])
    assert not rerunnable([{**one, "extra": {"outline": [1]}}]) and not rerunnable([{**one, "tasks": []}])
    assert not rerunnable([{**one, "tasks": [{"id": "t"}, {"id": "c", "capability": "plan.continue"}]}])


# ------------------------------------------------------------------ the whole request (real plan + attempt stores, real DAG)


def spec(i, cap, deps=(), **kw):
    return TaskSpec(id=i, name=i, input="", type="one_shot", capability=cap, parameters={}, depends_on=list(deps), **kw)


def note_plan(**kw):
    return Plan(
        goal="read the log, save it as a note and tell my phone",
        tasks=[
            spec("task_1", "files.read"),
            spec("task_2", "notes.create", ["task_1"]),  # a side effect that already happened
            spec("task_3", "notifications.send", ["task_2"], **kw),
            spec("task_4", "chat.reply", ["task_3"]),
        ],
    )


class Bus:
    async def publish(self, *a, **k):
        pass


class TaskManagerStub:
    """What the DAG sends to devices: every step it runs, with the context it ran under."""

    def __init__(self, attempts):
        self.attempt_repo, self.ran = attempts, []

    def is_initialized(self):
        return True

    async def run(self, spec, context, wait=True):
        self.ran.append((spec.id, context.request_id, context.pre_approved))
        return TaskResult(task_id=str(uuid.uuid4()), success=True, output={"ok": True})


class PlannerStub:
    def __init__(self):
        self.goals = []

    async def create_plan(self, goal, context):
        self.goals.append(goal)
        return Plan(goal=goal, tasks=[spec("task_1", "chat.reply")])

    def chat_only_plan(self, goal, context=None):
        return Plan(goal=goal, tasks=[spec("task_1", "chat.reply")], metadata={"planner": "fast_chat"})


class ContextManagerStub:
    async def create_context(self, **kw):
        from pai.orchestration.execution_context import ExecutionContext

        return ExecutionContext(user_id=kw["user_id"], session_id=kw["session_id"], goal=kw.get("goal"))

    async def record_interaction(self, **kw):
        pass


def orchestrator(plans, attempts, *, enabled=True):
    o = TaskOrchestrator.__new__(TaskOrchestrator)
    o._initialized = True
    o.command_registry = SimpleNamespace(is_command=lambda goal: False)
    o.context_manager, o.user_profiles, o.memory_manager = ContextManagerStub(), None, None

    async def no_devices(user_id):
        return []

    o.device_manager = SimpleNamespace(list_devices=no_devices, _connections={})

    async def publish(*a, **k):
        pass

    o._publish, o._emit = publish, lambda *a, **k: None
    o.fast_router = FastRouter(None, enabled=False)
    o.planner = PlannerStub()
    o.plugin_manager = o.capability_router = None
    o.plan_repo = plans
    o.task_manager = TaskManagerStub(attempts)
    o.dag_scheduler = DAGScheduler(event_bus=Bus(), task_manager=o.task_manager)
    o.replan_on_failure, o.staged_planning, o.staged_max_stages, o.plan_lessons = False, False, 2, False
    o.outcome_check_enabled = True
    o.retry_without_replan, o.retry_window_minutes = enabled, 60
    o._tracker = SimpleNamespace(spawn=lambda coro, name=None: coro.close())
    o.said, o.composed = [], []

    async def say(**kw):
        o.said.append(kw["answer"])
        return kw["answer"]

    async def compose(**kw):
        o.composed.append(kw)
        return "composed"

    o._say_directly, o._chat_reply = say, compose
    return o


async def done_attempt(attempts, key, output, user="u1"):
    t = Task(name="x", type=TaskType.ONE_SHOT, capability="files.read", user_id=user, idempotency_key=key)
    await attempts.record(attempt_values(t, TaskResult(task_id=t.id, success=True, output=output), "completed"))


async def failed_request(
    session_factory, classes, *, plan=None, user="u1", session="sess-1", status="failed", **outcome
):
    plans, attempts = PlanRepository(session_factory), TaskAttemptRepository(session_factory)
    p = plan or note_plan()
    await plans.create(plan_row(p, goal_id="req-0", user_id=user, session_id=session, request_id="req-0"))
    await done_attempt(attempts, "req-0:task_1", {"content": "log text"}, user=user)
    await done_attempt(attempts, "req-0:task_2", {"id": "note-1"}, user=user)
    await plans.set_status(
        p.id,
        status,
        {"completed": ["task_1", "task_2"], "failed": list(classes), "failure_classes": classes, **outcome},
    )
    return p, plans, attempts


@pytest.mark.asyncio
async def test_a_network_failure_reruns_only_what_failed_and_never_resends_the_saved_note(session_factory):
    p, plans, attempts = await failed_request(session_factory, {"task_3": "network"})
    o = orchestrator(plans, attempts)
    result = await o.run(user_id="u1", goal="try again", session_id="sess-1", request_id="req-retry")

    assert o.planner.goals == []  # no planner call
    assert o.task_manager.ran == [
        ("task_3", "req-retry", False)
    ]  # only the failed step; fresh id, nothing pre-approved
    assert result["retry_of"] == p.id and result["reused"] == ["task_1", "task_2"] and result["status"] == "completed"
    assert (await plans.get(p.id))["status"] == "superseded"
    new = [r for r in await plans.list_for_goal("req-0") if r["id"] != p.id]
    assert len(new) == 1 and new[0]["kind"] == "retry" and new[0]["version"] == 2
    assert new[0]["parent_plan_id"] == p.id and new[0]["extra"]["request_id"] == "req-retry"
    assert o.composed and o.composed[0]["goal"] == p.goal  # the reply speaks about the original request


@pytest.mark.asyncio
async def test_a_second_try_again_finds_nothing_left_to_rerun(session_factory):
    _, plans, attempts = await failed_request(session_factory, {"task_3": "network"})
    o = orchestrator(plans, attempts)
    await o.run(user_id="u1", goal="try again", session_id="sess-1", request_id="req-retry")
    await o.run(user_id="u1", goal="try again", session_id="sess-1", request_id="req-retry-2")
    assert o.planner.goals == ["try again"]  # the rerun succeeded: the next "try again" is an ordinary message
    assert [r[0] for r in o.task_manager.ran] == ["task_3"]


@pytest.mark.asyncio
async def test_a_denied_step_is_explained_and_rerun_only_after_an_explicit_yes(session_factory):
    p, plans, attempts = await failed_request(session_factory, {"task_3": "permission"})
    o = orchestrator(plans, attempts)
    await o.run(user_id="u1", goal="try again", session_id="sess-1", request_id="req-a")
    assert o.task_manager.ran == [] and o.planner.goals == []
    assert "notifications.send" in o.said[-1] and "ask you again" in o.said[-1] and '"yes"' in o.said[-1]
    assert (await plans.get(p.id))["status"] == "failed"  # nothing claimed, nothing run

    await o.run(user_id="u1", goal="yes", session_id="sess-1", request_id="req-b")
    assert o.task_manager.ran == [("task_3", "req-b", False)]  # asked again like a new request (not pre-approved)


@pytest.mark.asyncio
async def test_any_other_answer_drops_the_offer(session_factory):
    _, plans, attempts = await failed_request(session_factory, {"task_3": "permission"})
    o = orchestrator(plans, attempts)
    await o.run(user_id="u1", goal="try again", session_id="sess-1", request_id="req-a")
    await o.run(user_id="u1", goal="never mind, what time is it", session_id="sess-1", request_id="req-b")
    await o.run(user_id="u1", goal="yes", session_id="sess-1", request_id="req-c")
    assert o.task_manager.ran == [] and o.planner.goals == ["never mind, what time is it", "yes"]


@pytest.mark.asyncio
async def test_a_timed_out_step_that_is_not_safe_to_repeat_is_asked_about_first(session_factory):
    _, plans, attempts = await failed_request(session_factory, {"task_3": "timeout"}, plan=note_plan(retryable=False))
    o = orchestrator(plans, attempts)
    await o.run(user_id="u1", goal="try again", session_id="sess-1", request_id="req-a")
    assert o.task_manager.ran == [] and "timed out" in o.said[-1]
    await o.run(user_id="u1", goal="yes please", session_id="sess-1", request_id="req-b")
    assert o.task_manager.ran == [("task_3", "req-b", False)]


@pytest.mark.asyncio
async def test_a_plan_failure_is_planned_again_told_what_happened(session_factory):
    p, plans, attempts = await failed_request(session_factory, {"task_3": "invalid_input"})
    o = orchestrator(plans, attempts)
    await o.run(user_id="u1", goal="try again", session_id="sess-1", request_id="req-a")
    assert o.task_manager.ran == [] and len(o.planner.goals) == 1
    assert o.planner.goals[0].startswith(p.goal) and "notifications.send failed (invalid_input)" in o.planner.goals[0]
    assert (await plans.get(p.id))["status"] == "failed"  # a new plan, the old one is not claimed


@pytest.mark.asyncio
async def test_a_goal_not_met_is_planned_again(session_factory):
    _, plans, attempts = await failed_request(
        session_factory, {}, status="completed", goal_met="false", not_done=["empty_effect"]
    )
    o = orchestrator(plans, attempts)
    await o.run(user_id="u1", goal="try again", session_id="sess-1", request_id="req-a")
    assert o.task_manager.ran == [] and "a step was not done (empty_effect)" in o.planner.goals[0]


@pytest.mark.asyncio
async def test_try_again_with_a_change_is_a_new_request(session_factory):
    _, plans, attempts = await failed_request(session_factory, {"task_3": "network"})
    o = orchestrator(plans, attempts)
    await o.run(user_id="u1", goal="try again with my laptop", session_id="sess-1", request_id="req-a")
    assert o.planner.goals == ["try again with my laptop"] and o.task_manager.ran == []


@pytest.mark.asyncio
async def test_someone_elses_request_or_another_session_is_never_retried(session_factory):
    p, plans, attempts = await failed_request(session_factory, {"task_3": "network"}, user="u2")
    o = orchestrator(plans, attempts)
    await o.run(user_id="u1", goal="try again", session_id="sess-1", request_id="req-a")
    await o.run(user_id="u2", goal="try again", session_id="sess-other", request_id="req-b")
    assert o.task_manager.ran == [] and o.planner.goals == ["try again", "try again"]
    assert (await plans.get(p.id))["status"] == "failed"


@pytest.mark.asyncio
async def test_with_the_switch_off_try_again_is_planned_as_before(session_factory):
    _, plans, attempts = await failed_request(session_factory, {"task_3": "network"})
    o = orchestrator(plans, attempts, enabled=False)
    await o.run(user_id="u1", goal="try again", session_id="sess-1", request_id="req-a")
    assert o.planner.goals == ["try again"] and o.task_manager.ran == []


@pytest.mark.asyncio
async def test_a_staged_request_is_planned_again_not_rerun(session_factory):
    p, plans, attempts = await failed_request(session_factory, {}, status="completed")
    stage2 = Plan(goal=p.goal, tasks=[spec("task_1", "notifications.send")])
    await plans.create(plan_row(stage2, goal_id="req-0", user_id="u1", session_id="sess-1", stage=2, kind="stage"))
    await plans.set_status(
        stage2.id, "failed", {"completed": [], "failed": ["task_1"], "failure_classes": {"task_1": "network"}}
    )
    o = orchestrator(plans, attempts)
    await o.run(user_id="u1", goal="try again", session_id="sess-1", request_id="req-a")
    assert o.task_manager.ran == [] and len(o.planner.goals) == 1 and o.planner.goals[0].startswith(p.goal)
    assert (await plans.get(stage2.id))["status"] == "failed"


# ------------------------------------------------------------------ trace links (PAI-OBS-009: the admin trace chain)


@pytest.fixture
def tracer():
    previous = get_tracer()
    t = Tracer(TraceStore(persist_dir=None))
    set_tracer(t)
    yield t
    set_tracer(previous)


def follow_ups(tracer, request_id):
    """(kind, earlier request id) of every follow-up link the request's trace recorded."""
    return [
        (e.attributes["follow_up"], e.attributes["earlier_request_id"])
        for e in tracer.store.get_trace(request_id)
        if e.name == FOLLOW_UP_SPAN and e.kind == "span.end"
    ]


@pytest.mark.asyncio
async def test_a_rerun_a_replan_and_an_explanation_each_link_to_the_failed_request(session_factory, tracer):
    _, plans, attempts = await failed_request(session_factory, {"task_3": "network"})
    await orchestrator(plans, attempts).run(user_id="u1", goal="try again", session_id="sess-1", request_id="req-rerun")
    assert follow_ups(tracer, "req-rerun") == [("retry", "req-0")]


@pytest.mark.asyncio
async def test_a_denied_retry_links_both_the_explanation_and_the_yes(session_factory, tracer):
    _, plans, attempts = await failed_request(session_factory, {"task_3": "permission"})
    o = orchestrator(plans, attempts)
    await o.run(user_id="u1", goal="try again", session_id="sess-1", request_id="req-a")
    await o.run(user_id="u1", goal="yes", session_id="sess-1", request_id="req-b")
    assert follow_ups(tracer, "req-a") == [("retry", "req-0")] and follow_ups(tracer, "req-b") == [("retry", "req-0")]
    chain = build_chain(tracer.store, "req-b")
    assert chain.linked == []  # req-0 has no trace in this store: a link to a missing trace is skipped


@pytest.mark.asyncio
async def test_a_replanned_retry_links_to_the_failed_request(session_factory, tracer):
    _, plans, attempts = await failed_request(session_factory, {"task_3": "invalid_input"})
    await orchestrator(plans, attempts).run(user_id="u1", goal="try again", session_id="sess-1", request_id="req-r")
    assert follow_ups(tracer, "req-r") == [("retry", "req-0")]


@pytest.mark.asyncio
async def test_an_answer_and_a_correction_link_to_the_request_that_asked_or_failed(tracer):
    o = orchestrator(None, None, enabled=False)
    with tracer.start_trace("orchestrator.run", trace_id="req-asked", attributes={"user_id": "u1"}):
        pass
    o._pending().remember("u1", "sess-1", "delete the old report", "Which file?", request_id="req-asked")
    await o.run(user_id="u1", goal="the front one", session_id="sess-1", request_id="req-answer")
    assert follow_ups(tracer, "req-answer") == [("answer", "req-asked")]
    assert [link.trace_id for link in build_chain(tracer.store, "req-asked").linked] == ["req-answer"]

    o._pending().remember_failed_run(
        {"failed": ["t"], "results": [{"capability": "files.write", "status": "failed"}]}, "u1", "sess-1", "save it", "req-f"
    )
    await o.run(user_id="u1", goal="the folder is received", session_id="sess-1", request_id="req-fix")
    assert follow_ups(tracer, "req-fix") == [("correction", "req-f")]

    o._pending().remember_failed_run(
        {"failed": ["t"], "results": [{"capability": "files.write", "status": "failed"}]}, "u1", "sess-1", "save it", "req-f"
    )
    long_message = " ".join(["something"] * 40)  # a long message after a failure is a new request: no link
    await o.run(user_id="u1", goal=long_message, session_id="sess-1", request_id="req-new")
    assert follow_ups(tracer, "req-new") == []
