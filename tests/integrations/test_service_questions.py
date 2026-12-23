"""A service that asks the user something in the middle of its call: shown as a second approval, answered by nobody else."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from pai.common.enums.permission import Origin
from pai.integrations.catalog import ConnectorSpec
from pai.integrations.client import CallProblem, ServiceCallError, ServiceClient
from pai.orchestration.execution_context import ExecutionContext
from pai.planning.models import TaskSpec
from pai.security.consent.models import ConsentScope
from pai.tasks.failure import FailureClass
from pai.tasks.models import Task, TaskStatus
from tests.integrations.fake_service import GOOD_TOKEN, published
from tests.integrations.test_integration_actions import SETTLE_SECONDS, World, world

__all__ = ["world"]  # the running app, as a fixture


@pytest.fixture(autouse=True)
def nothing_published() -> None:
    published.clear()


async def second_question(world: World, first: Task) -> Task:
    """Approve PAI's own question and wait for the service's."""
    await world.approve(first, "once")
    end = asyncio.get_running_loop().time() + SETTLE_SECONDS
    while True:
        task = await world.ctx.orchestrator.task_manager.get(first.id)
        if task.status == TaskStatus.PAUSED and task.confirmation and len(task.confirmation.facts) > 1:
            return task
        assert not task.terminal and asyncio.get_running_loop().time() < end, f"it did not ask: {task}"
        await asyncio.sleep(0.02)


async def test_the_question_is_shown_and_only_a_second_yes_lets_the_service_act(world: World) -> None:
    asked = await second_question(world, await world.run("demo.publish", text="news"))
    assert (asked.confirmation.facts[-1].name, asked.confirmation.facts[-1].value_preview) == (
        "Demo says",
        "Publish **news**?",
    )
    assert asked.confirmation.allowed_scopes == [ConsentScope.ONCE] and "Demo asks" in asked.confirmation.reason
    assert published == []
    await world.approve(asked, "once")
    done = await world.waiting_or_done("demo.publish", until=TaskStatus.COMPLETED)
    assert done.result.output == {"approval_choice": "ALLOW_ONCE"}, "never one of the 'always' choices"
    assert published == ["news"]


async def test_a_no_ends_it_and_nothing_was_done(world: World) -> None:
    asked = await second_question(world, await world.run("demo.publish", text="news"))
    await world.ctx.orchestrator.task_manager.cancel(asked.id, reason="User denied confirmation")
    done = await world.waiting_or_done("demo.publish", until=TaskStatus.CANCELLED)
    assert done.cancel_outcome == "not_started" and published == []


async def test_the_users_no_is_stored_also_when_the_database_is_slow(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stopping step must not write its own, poorer version of the end over it (ISS-0425)."""
    manager = world.ctx.orchestrator.task_manager
    asked = await world.run("demo.note", text="milk")
    step, save = manager._running_tasks[asked.id], manager.store.save

    async def slow_save(task: Task) -> Task:
        if task.cancel_outcome is not None:
            await asyncio.wait({step}, timeout=1)  # the step has ended before the user's no is stored
        return await save(task)

    published_events: list[str] = []
    publish = manager._publish

    async def noted(name: str, data: dict[str, object]) -> None:
        published_events.append(name)
        await publish(name, data)

    monkeypatch.setattr(manager.store, "save", slow_save)
    monkeypatch.setattr(manager, "_publish", noted)
    await manager.cancel(asked.id, reason="User denied confirmation")
    done = await manager.get(asked.id)
    assert (done.status, done.cancel_outcome) == (TaskStatus.CANCELLED, "not_started")
    assert "User denied confirmation" in str(done.error)
    assert published_events.count("task.cancelled") == 1


async def test_the_users_no_is_kept_when_it_is_stored_while_the_step_reads(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stopping step reads the task just before the no is stored and gets that copy just after (ISS-0429)."""
    manager = world.ctx.orchestrator.task_manager
    asked = await world.run("demo.note", text="milk")
    step, get = manager._running_tasks[asked.id], manager.store.get
    stored = asyncio.Event()

    async def slow_get(task_id: str) -> Task | None:
        task = await get(task_id)
        if asyncio.current_task() is step:
            await stored.wait()
        return task

    save = manager.store.save

    async def save_after_the_read(task: Task) -> Task:
        if task.cancel_outcome is not None:
            await asyncio.sleep(0.2)  # the step has its copy by now
        return await save(task)

    monkeypatch.setattr(manager.store, "get", slow_get)
    monkeypatch.setattr(manager.store, "save", save_after_the_read)
    await manager.cancel(asked.id, reason="User denied confirmation")
    stored.set()
    await asyncio.wait({step}, timeout=5)
    done = await manager.get(asked.id)
    assert done.cancel_outcome == "not_started" and "User denied confirmation" in str(done.error)


async def test_a_question_that_is_more_than_yes_or_no_is_declined_and_not_planned_around(world: World) -> None:
    first = await world.run("demo.publish", text="name")
    await world.approve(first, "once")
    done = await world.waiting_or_done("demo.publish", until=TaskStatus.FAILED)
    assert "could not ask you" in str(done.error) and done.failure_class == FailureClass.PERMISSION
    assert published == []


async def test_a_schedule_answers_no_question(world: World) -> None:
    spec = TaskSpec(name="p", capability="demo.publish", parameters={"text": "news"}, retry_count=0)
    context = ExecutionContext(user_id="ana", session_id="s1", origin=Origin.SCHEDULED, pre_approved=True)
    try:
        await world.ctx.orchestrator.task_manager.run(spec, context)
    except (PermissionError, ServiceCallError):
        pass
    assert published == []


async def test_a_person_may_take_longer_than_the_call(full_spec: ConnectorSpec, client: ServiceClient) -> None:
    tools = dict(full_spec.tools)
    tools["publish"] = tools["publish"].model_copy(update={"timeout_seconds": 1})
    quick = full_spec.model_copy(update={"tools": tools})

    async def slow_yes(question: str) -> None:
        await asyncio.sleep(1.3)

    assert await client.call(quick, "publish", {"text": "news"}, GOOD_TOKEN, slow_yes)
    assert published == ["news"]
    with pytest.raises(ServiceCallError) as refused:
        await client.call(quick, "publish", {"text": "again"}, GOOD_TOKEN)
    assert refused.value.problem is CallProblem.NEEDS_USER and published == ["news"]


async def test_a_no_of_the_services_administrator_is_a_refusal(full_spec: ConnectorSpec, client: ServiceClient) -> None:
    with pytest.raises(ServiceCallError) as refused:
        await client.call(full_spec, "fail", {"why": "AdminPolicyBlock: not here"}, GOOD_TOKEN)
    assert refused.value.failure is FailureClass.PERMISSION


async def test_an_approved_step_is_not_stored_as_paused_while_it_runs(world: World) -> None:
    """ISS-0423: the copy from before the approval was saved over the resumed task."""
    manager = world.ctx.orchestrator.task_manager
    asked = await world.run("demo.send", to="dana", text="hi")
    seen: list[TaskStatus] = []
    call = world.integrations.call

    async def look(user_id: str, connector: str, tool: str, *rest: Any) -> dict[str, Any]:
        if tool == "send":  # not the lookup for the approval
            seen.append((await manager.get(asked.id)).status)
        return await call(user_id, connector, tool, *rest)

    world.integrations.call = look
    await world.approve(asked, "once")
    await world.waiting_or_done("demo.send", until=TaskStatus.COMPLETED)
    assert seen == [TaskStatus.RUNNING]
