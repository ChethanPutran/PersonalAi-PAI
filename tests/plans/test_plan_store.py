"""Persisted plans: the record, the repository and the rules about status."""

from dataclasses import fields

import pytest

from pai.planning.models import ForeachSpec, Plan, ScriptCall, ScriptCallForm, TaskSpec
from pai.plans.record import plan_row, spec_from_record, spec_record
from pai.storage.repositories.plan import PlanRepository


def spec(i, cap="files.read", deps=(), **kw):
    return TaskSpec(
        id=i,
        name=i,
        input="",
        type="one_shot",
        capability=cap,
        depends_on=list(deps),
        parameters=kw.pop("parameters", {"path": "/data/pai/a.log"}),
        **kw,
    )


def plan(**kw):
    return Plan(
        goal="read the log",
        tasks=[spec("task_1"), spec("task_2", "chat.reply", ["task_1"], parameters={})],
        context={"history": ["private conversation"]},
        **kw,
    )


def row(p=None, **kw):
    return plan_row(p or plan(), goal_id="req-1", user_id="u1", session_id="s1", **kw)


def test_a_step_survives_the_round_trip_and_never_stores_a_confirmation_flag():
    s = spec("task_1", retry_count=2, retryable=False, preferred_device="d1", metadata={"k": {1, 2}})
    s.requires_confirmation = True
    rec = spec_record(s)
    assert "requires_confirmation" not in rec and rec["metadata"] == {"k": "{1, 2}"}  # sets become text
    back = spec_from_record(rec)
    assert (back.id, back.capability, back.retry_count, back.retryable, back.preferred_device, back.depends_on) == (
        "task_1",
        "files.read",
        2,
        False,
        "d1",
        [],
    )
    assert back.requires_confirmation is False  # decided at run time, never from storage


def test_every_field_of_a_step_is_kept_or_left_out_on_purpose() -> None:
    """A field added to ``TaskSpec`` and forgotten in the record would be lost when a plan is resumed (ISS-0519)."""
    left_out = {"status", "requires_confirmation", "confirmation_reason"}  # decided when the step runs
    full = TaskSpec(
        name="Read each log",
        input="in",
        type="long_running",
        parameters={"path": {"$item": "/path"}},
        id="task_2",
        capability="files.read",
        preferred_executor="device",
        preferred_device="d1",
        depends_on=["task_1"],
        timeout=33,
        retry_count=1,
        metadata={"k": "v"},
        retryable=False,
        foreach=ForeachSpec(task="task_1", path="/items", max_items=5),
        script=ScriptCall(line=3, form=ScriptCallForm.MAYBE, computed={"path": "top.path"}, reads=("c1",)),
        after=["task_0"],
    )
    plain = TaskSpec(id="other")
    back = spec_from_record(spec_record(full))
    for field in fields(TaskSpec):
        if field.name not in left_out:
            value = getattr(full, field.name)
            assert value != getattr(plain, field.name), f"give `{field.name}` a value of its own in this test"
            assert getattr(back, field.name) == value, f"`{field.name}` is lost in the stored plan"


def test_a_step_without_fan_out_keeps_its_stored_shape() -> None:
    for field in ("foreach", "script", "after"):
        assert field not in spec_record(spec("task_1"))
        assert field not in spec("task_1").to_dict()
    assert spec_from_record(spec_record(spec("task_1"))).foreach is None


def test_the_planning_context_is_not_stored():
    r = row()
    assert "private conversation" not in str(r) and "context" not in r
    assert r["goal"] == "read the log" and [t["id"] for t in r["tasks"]] == ["task_1", "task_2"]


def test_an_oversized_plan_keeps_no_steps_and_says_so():
    big = Plan(goal="g", tasks=[spec("a", parameters={"blob": "x" * (600 * 1024)})])
    r = row(big)
    assert r["tasks"] == [] and r["extra"]["tasks_truncated"] is True


@pytest.mark.asyncio
async def test_create_get_and_ownership(session_factory):
    repo = PlanRepository(session_factory)
    p = plan()
    await repo.create(row(p, stage=1))
    got = await repo.get(p.id, user_id="u1")
    assert got["status"] == "executing" and got["goal_id"] == "req-1" and got["stage"] == 1 and len(got["tasks"]) == 2
    assert await repo.get(p.id, user_id="someone-else") is None  # someone else's = not found
    assert await repo.get("plan_nope") is None


@pytest.mark.asyncio
async def test_a_plan_that_ended_is_never_moved_again(session_factory):
    repo = PlanRepository(session_factory)
    p = plan()
    await repo.create(row(p))
    assert await repo.set_status(p.id, "completed", {"completed": ["task_1"], "failed": []}) is True
    assert await repo.set_status(p.id, "interrupted") is False  # a late sweep must not undo it
    got = await repo.get(p.id)
    assert got["status"] == "completed" and got["outcome"] == {"completed": ["task_1"], "failed": []}
    assert await repo.set_status("plan_nope", "failed") is False


@pytest.mark.asyncio
async def test_startup_marks_only_live_plans_interrupted(session_factory):
    repo = PlanRepository(session_factory)
    live, done = plan(), plan()
    await repo.create(row(live))
    await repo.create(row(done))
    await repo.set_status(done.id, "failed")
    assert await repo.mark_live_interrupted() == 1
    assert (await repo.get(live.id))["status"] == "interrupted" and (await repo.get(done.id))["status"] == "failed"
    assert await repo.mark_live_interrupted() == 0


@pytest.mark.asyncio
async def test_stages_of_one_goal_are_listed_in_order_with_their_parent(session_factory):
    repo = PlanRepository(session_factory)
    first, second = plan(), plan()
    await repo.create(row(first, stage=1))
    await repo.create(row(second, stage=2, parent_plan_id=first.id, kind="stage"))
    other = plan_row(plan(), goal_id="req-2", user_id="u1", session_id="s1")
    await repo.create(other)
    got = await repo.list_for_goal("req-1", user_id="u1")
    assert (
        [g["id"] for g in got] == [first.id, second.id]
        and got[1]["parent_plan_id"] == first.id
        and got[1]["kind"] == "stage"
    )
    assert len(await repo.list_recent("u1")) == 3 and await repo.list_recent("u2") == []
