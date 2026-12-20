"""Resuming an interrupted plan: what is reused, what is refused, and that nothing is carried over but stored outputs."""

import asyncio
from types import SimpleNamespace

import pytest

from pai.common.enums.permission import Origin
from pai.orchestration.orchestrator import TaskOrchestrator
from pai.planning.models import Plan, TaskSpec
from pai.plans.record import plan_row
from pai.plans.resume import PlanResumeError
from pai.storage.repositories.plan import PlanRepository
from pai.storage.repositories.task_attempt import TaskAttemptRepository
from pai.tasks.attempts import attempt_values
from pai.tasks.models import Task, TaskResult, TaskType


def spec(i, cap="files.read", deps=()):
    return TaskSpec(id=i, name=i, input="", type="one_shot", capability=cap, depends_on=list(deps), parameters={})


def plan3():
    return Plan(
        goal="read the biggest log",
        tasks=[
            spec("task_1", "files.list"),
            spec("task_2", "files.read", ["task_1"]),
            spec("task_3", "chat.reply", ["task_2"]),
        ],
    )


async def make(session_factory, *, status="interrupted", stage=1, user="u1"):
    plans, attempts = PlanRepository(session_factory), TaskAttemptRepository(session_factory)
    p = plan3()
    await plans.create(
        plan_row(p, goal_id="goal-1", user_id=user, session_id="sess-1", stage=stage, request_id="goal-1")
    )
    if status != "executing":
        await plans.set_status(p.id, status)
    return p, plans, attempts


def orchestrator(plans, attempts, calls):
    o = TaskOrchestrator.__new__(TaskOrchestrator)
    o.plan_repo = plans
    o.task_manager = SimpleNamespace(attempt_repo=attempts)

    async def run(**kw):
        calls.append(kw)
        return {"status": "completed", "completed": ["task_2", "task_3"], "failed": [], "results": []}

    o._execute_plan = run
    return o


async def done_attempt(attempts, key, output, user="u1", device="dev-1", retry=0):
    t = Task(
        name="x",
        type=TaskType.ONE_SHOT,
        capability="files.list",
        user_id=user,
        idempotency_key=key,
        device_id=device,
        retry_count=retry,
    )
    await attempts.record(attempt_values(t, TaskResult(task_id=t.id, success=True, output=output), "completed"))
    return t


@pytest.mark.asyncio
async def test_only_what_is_left_runs_and_the_old_plan_is_superseded(session_factory):
    p, plans, attempts = await make(session_factory)
    t1 = await done_attempt(attempts, "goal-1:task_1", {"entries": ["/data/pai/big.log"]})
    calls = []
    res = await orchestrator(plans, attempts, calls).resume_plan(plan_id=p.id, user_id="u1", source_device_id="phone")
    kw = calls[0]
    assert [s.id for s in kw["task_specs"]] == ["task_1", "task_2", "task_3"]
    assert set(kw["prior_outputs"]) == {"task_1"} and kw["prior_outputs"]["task_1"]["output"] == {
        "entries": ["/data/pai/big.log"]
    }
    assert kw["prior_outputs"]["task_1"]["task_id"] == t1.id and kw["prior_outputs"]["task_1"]["device_id"] == "dev-1"
    ctx, newplan = kw["context"], kw["plan"]
    assert (ctx.user_id, ctx.session_id, ctx.origin, ctx.source_device_id) == (
        "u1",
        "sess-1",
        Origin.USER_DIRECT,
        "phone",
    )
    assert ctx.pre_approved is False and ctx.request_id != "goal-1"  # no approval carried over; a fresh request id
    assert newplan.metadata == {"goal_id": "goal-1", "parent_plan_id": p.id, "kind": "resume", "version": 2}
    assert res["resumed_from"] == p.id and res["reused"] == ["task_1"] and res["status"] == "completed"
    assert (await plans.get(p.id))["status"] == "superseded"


@pytest.mark.asyncio
async def test_a_step_that_never_completed_or_has_no_stored_output_is_not_reused(session_factory):
    p, plans, attempts = await make(session_factory)
    t = Task(name="x", type=TaskType.ONE_SHOT, capability="files.read", user_id="u1", idempotency_key="goal-1:task_2")
    await attempts.record(attempt_values(t, TaskResult(task_id=t.id, success=False, error="boom"), "failed"))
    big = await done_attempt(attempts, "goal-1:task_1", {"blob": "x" * (300 * 1024)})  # too big to keep
    calls = []
    await orchestrator(plans, attempts, calls).resume_plan(plan_id=p.id, user_id="u1")
    assert calls[0]["prior_outputs"] == {} and big.id


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["executing", "completed", "failed", "superseded", "cancelled"])
async def test_only_an_interrupted_plan_can_be_resumed(session_factory, status):
    p, plans, attempts = await make(session_factory, status=status)
    with pytest.raises(PlanResumeError) as e:
        await orchestrator(plans, attempts, []).resume_plan(plan_id=p.id, user_id="u1")
    assert e.value.code == "not_interrupted" and e.value.status == 409


@pytest.mark.asyncio
async def test_someone_elses_or_unknown_or_unkept_plans_are_refused(session_factory):
    p, plans, attempts = await make(session_factory)
    o = orchestrator(plans, attempts, [])
    for pid, user, code, status in [(p.id, "intruder", "not_found", 404), ("plan_nope", "u1", "not_found", 404)]:
        with pytest.raises(PlanResumeError) as e:
            await o.resume_plan(plan_id=pid, user_id=user)
        assert (e.value.code, e.value.status) == (code, status)
    big = Plan(
        goal="g",
        tasks=[TaskSpec(id="a", name="a", input="", type="one_shot", capability="x", parameters={"b": "x" * 600000})],
    )
    await plans.create(plan_row(big, goal_id="g2", user_id="u1", session_id="s"))
    await plans.set_status(big.id, "interrupted")
    with pytest.raises(PlanResumeError) as e:
        await o.resume_plan(plan_id=big.id, user_id="u1")
    assert e.value.code == "not_resumable"
    o.plan_repo = None
    with pytest.raises(PlanResumeError) as e:
        await o.resume_plan(plan_id=p.id, user_id="u1")
    assert (e.value.code, e.value.status) == ("not_recorded", 503)


@pytest.mark.asyncio
async def test_two_resumes_at_once_run_the_plan_only_once(tmp_path):
    """Needs REAL separate connections: the shared StaticPool fixture puts every session on one connection, where a
    closing session rolls back the other's uncommitted claim, so it cannot show atomicity."""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from pai.storage import models  # noqa: F401
    from pai.storage.database import Base

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'plans.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        p, plans, attempts = await make(maker)
        calls = []
        o = orchestrator(plans, attempts, calls)
        results = await asyncio.gather(
            o.resume_plan(plan_id=p.id, user_id="u1"), o.resume_plan(plan_id=p.id, user_id="u1"), return_exceptions=True
        )
        assert len(calls) == 1
        errors = [r for r in results if isinstance(r, PlanResumeError)]
        assert len(errors) == 1 and errors[0].code in ("already_taken", "not_interrupted")
        assert (await plans.get(p.id))["status"] == "superseded"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_outputs_from_the_original_run_and_from_an_earlier_resume_are_both_found(session_factory):
    p, plans, attempts = await make(session_factory)
    await done_attempt(attempts, "goal-1:task_1", {"v": "original"})
    # an earlier resume of the same goal ran under its own request id and finished task_2 before being interrupted
    earlier = Plan(goal=p.goal, tasks=p.tasks, metadata={"goal_id": "goal-1", "kind": "resume", "version": 2})
    await plans.create(
        plan_row(
            earlier,
            goal_id="goal-1",
            user_id="u1",
            session_id="sess-1",
            version=2,
            kind="resume",
            request_id="req-resume-1",
            status="interrupted",
        )
    )
    await plans.set_status(p.id, "superseded")
    await done_attempt(attempts, "req-resume-1:task_2", {"v": "from the first resume"})
    calls = []
    await orchestrator(plans, attempts, calls).resume_plan(plan_id=earlier.id, user_id="u1")
    prior = calls[0]["prior_outputs"]
    assert prior["task_1"]["output"] == {"v": "original"} and prior["task_2"]["output"] == {
        "v": "from the first resume"
    }
    assert calls[0]["plan"].metadata["version"] == 3


@pytest.mark.asyncio
async def test_the_resumed_run_is_recorded_as_a_new_version_of_the_same_goal(session_factory):
    p, plans, attempts = await make(session_factory)
    o = TaskOrchestrator.__new__(TaskOrchestrator)
    o.plan_repo, o.staged_planning, o.staged_max_stages = plans, False, 2
    o.task_manager = SimpleNamespace(attempt_repo=attempts)

    async def body(**kw):
        return {"status": "completed", "completed": ["task_2"], "failed": []}

    o._execute_plan_body = body
    res = await o.resume_plan(plan_id=p.id, user_id="u1")
    rows = await plans.list_for_goal("goal-1", user_id="u1")
    assert [(r["version"], r["kind"], r["status"]) for r in rows] == [
        (1, "initial", "superseded"),
        (2, "resume", "completed"),
    ]
    assert rows[1]["parent_plan_id"] == p.id and rows[1]["goal_id"] == "goal-1"
    assert rows[1]["extra"]["request_id"] != "goal-1" and res["resumed_from"] == p.id


@pytest.mark.asyncio
async def test_a_resume_is_traced_under_its_own_request_and_linked_to_the_interrupted_request(session_factory):
    from pai.observability.chain import FOLLOW_UP_SPAN, ChainRelation, build_chain
    from pai.observability.store import TraceStore
    from pai.observability.tracer import Tracer, get_tracer, set_tracer

    previous = get_tracer()
    tracer = Tracer(TraceStore(persist_dir=None))
    set_tracer(tracer)
    try:
        with tracer.start_trace("orchestrator.run", trace_id="goal-1", attributes={"user_id": "u1"}):
            pass
        p, plans, attempts = await make(session_factory)
        calls = []
        o = orchestrator(plans, attempts, calls)
        job = await o.prepare_resume(plan_id=p.id, user_id="u1")
        await o.run_resume(job)
        request_id = job.context.request_id
        events = tracer.store.get_trace(request_id)
        assert events[0].name == "orchestrator.resume" and events[0].attributes["resumed_from"] == p.id
        link = next(e for e in events if e.name == FOLLOW_UP_SPAN and e.kind == "span.end")
        assert link.attributes == {"follow_up": "resume", "earlier_request_id": "goal-1", "plan_id": p.id}
        assert tracer.store.get_summary(request_id).status == "completed"
        assert [(x.trace_id, x.relation) for x in build_chain(tracer.store, "goal-1").linked] == [
            (request_id, ChainRelation.FOLLOWED_UP_BY)
        ]
    finally:
        set_tracer(previous)
