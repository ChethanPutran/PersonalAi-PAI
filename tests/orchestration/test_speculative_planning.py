"""Speculative planning (PAI-ORCH-036): when the fast router needs its classifier call, the plan is made at the same
time instead of after it. ACT keeps the plan and publishes its held events in order; CHAT throws it away and none of
its events reach the user."""

import asyncio
import contextlib
import time
from types import SimpleNamespace
from typing import Any

import pytest

from pai.orchestration.fast_route import FastRouter, TurnRoute
from pai.orchestration.orchestrator import TaskOrchestrator
from pai.planning.held_events import HeldEvents
from pai.planning.planner import Planner


class FakeBus:
    """Records what reached the event bus."""

    def __init__(self) -> None:
        self.events: list[str] = []

    async def publish(self, event_type: str, data: dict[str, Any], **_kw: Any) -> None:
        self.events.append(event_type)


class FakeLLM:
    """The classifier's model: answers ``answer`` after ``delay`` seconds."""

    def __init__(self, answer: str, delay: float) -> None:
        self.answer, self.delay = answer, delay

    async def generate_request(self, request: Any, *, route: Any = None) -> Any:
        await asyncio.sleep(self.delay)
        return SimpleNamespace(content=self.answer)


def _planner(bus: FakeBus) -> Planner:
    """A Planner with only what publishing needs (its real ``_publish`` and ``release_held_events``)."""
    planner = Planner.__new__(Planner)
    vars(planner)["_event_bus"] = bus  # the bus double only needs publish()
    return planner


def _strategy(delay: float, events: tuple[str, ...] = ("chat.status", "plan.created"), fail: bool = False) -> Any:
    """A planning strategy whose first plan publishes ``events`` and takes ``delay`` seconds."""

    async def plan_first(planner: Planner, goal: str, context: dict[str, Any]) -> Any:
        await planner._publish(events[0], {})
        await asyncio.sleep(delay)
        if fail:
            raise ValueError("invalid plan")
        for event in events[1:]:
            await planner._publish(event, {})
        return SimpleNamespace(goal=goal, planned=True)

    return SimpleNamespace(plan_first=plan_first)


def _orchestrator(planner: Planner, answer: str, classify_delay: float) -> Any:
    """Just the parts `_plan_while_classifying` uses."""
    orch = SimpleNamespace(planner=planner, fast_router=FastRouter(FakeLLM(answer, classify_delay), timeout_seconds=5))
    orch._until_superseded = TaskOrchestrator._until_superseded.__get__(orch)
    return orch


async def _run(orch: Any, strategy: Any) -> tuple[Any, TurnRoute, str]:
    return await TaskOrchestrator._plan_while_classifying(orch, strategy, "why is the sky blue", {"session_id": "s"})


@pytest.mark.asyncio
async def test_the_classifier_no_longer_delays_the_plan():
    bus = FakeBus()
    t0 = time.perf_counter()
    plan, route, how = await _run(_orchestrator(_planner(bus), "ACT", 0.3), _strategy(0.3))
    elapsed = time.perf_counter() - t0
    assert (route, how) == (TurnRoute.ACT, "llm") and plan.planned
    assert elapsed < 0.5, f"classifier and planner ran one after the other ({elapsed:.2f}s)"


@pytest.mark.asyncio
async def test_on_act_held_events_are_published_in_order_and_later_ones_go_out_directly():
    bus = FakeBus()
    # The classifier answers while the plan is still being made: chat.status was held, plan.created goes out live.
    plan, route, _ = await _run(_orchestrator(_planner(bus), "ACT", 0.05), _strategy(0.2))
    assert route is TurnRoute.ACT and plan.planned
    assert bus.events == ["chat.status", "plan.created"]
    # The plan is ready before the classifier answers: both events were held, then published in order.
    bus2 = FakeBus()
    await _run(_orchestrator(_planner(bus2), "ACT", 0.2), _strategy(0.0))
    assert bus2.events == ["chat.status", "plan.created"]


@pytest.mark.asyncio
@pytest.mark.parametrize("plan_delay", [0.0, 0.3])  # plan finished first / still running when CHAT arrives
async def test_on_chat_the_plan_is_thrown_away_and_none_of_its_events_reach_the_user(plan_delay):
    bus = FakeBus()
    plan, route, how = await _run(_orchestrator(_planner(bus), "CHAT", 0.1), _strategy(plan_delay))
    assert (route, how) == (TurnRoute.CHAT, "llm")
    assert [t.capability for t in plan.tasks] == ["chat.reply"] and plan.metadata["planner"] == "fast_chat"
    await asyncio.sleep(0.35)  # a cancelled run must not publish anything later either
    assert bus.events == []


@pytest.mark.asyncio
async def test_a_failed_plan_that_is_not_needed_is_not_an_error():
    plan, route, _ = await _run(_orchestrator(_planner(FakeBus()), "CHAT", 0.1), _strategy(0.0, fail=True))
    assert route is TurnRoute.CHAT and plan.tasks[0].capability == "chat.reply"


@pytest.mark.asyncio
async def test_a_failed_plan_that_is_needed_fails_as_before():
    with pytest.raises(ValueError, match="invalid plan"):
        await _run(_orchestrator(_planner(FakeBus()), "ACT", 0.05), _strategy(0.1, fail=True))


@pytest.mark.asyncio
async def test_events_outside_a_speculative_run_are_never_held():
    bus = FakeBus()
    await _planner(bus)._publish("plan.created", {})
    assert bus.events == ["plan.created"]


@pytest.mark.asyncio
async def test_quick_is_the_no_model_part_of_decide():
    llm = FakeLLM("CHAT", 0.0)
    router = FastRouter(llm)
    assert router.quick("Hi, how are you?") == (TurnRoute.CHAT, "rule")
    assert router.quick("take a photo") == (TurnRoute.ACT, "rule")
    assert router.quick("why is the sky blue") is None
    assert FastRouter(llm, enabled=False).quick("why is the sky blue") == (TurnRoute.ACT, "disabled")
    assert await router.classify("why is the sky blue") == (TurnRoute.CHAT, "llm")


@pytest.mark.asyncio
async def test_held_events_released_while_more_arrive_keep_their_order():
    held, published = HeldEvents(), []

    async def publish(event_type: str, data: Any = None, *, distributed: bool = False) -> None:
        published.append(event_type)
        if event_type == "a":
            held.hold("c", {}, False)  # arrives while the queue drains: queued behind b, not published first
        await asyncio.sleep(0)

    held.hold("a", {}, False)
    held.hold("b", {}, False)
    assert await held.release(publish) == 3
    assert published == ["a", "b", "c"] and held.hold("d", {}, False) is False


async def test_a_cancelled_plan_does_not_leave_its_checklist_call_running():
    """A speculative plan cancelled on CHAT (or a superseded one) stops the requirement checklist call it started."""
    started = asyncio.Event()

    class SlowWriter:
        async def write(self, goal, context):
            started.set()
            await asyncio.sleep(30)

    planner = Planner.__new__(Planner)
    planner.requirement_checklist = True
    planner.checklist_writer = SlowWriter()
    planner._checklist_jobs = set()
    span = SimpleNamespace(set_attribute=lambda *a: None)
    jobs = []

    async def plan():
        _, job = planner._start_checklist("list my files and then email them to Ana", {}, False, span)
        jobs.append(job)
        await asyncio.sleep(30)  # still planning when the request turns out to be chat

    task = asyncio.create_task(plan())
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    await asyncio.sleep(0)
    assert jobs and jobs[0] is not None
    assert jobs[0].cancelled() or jobs[0].cancelling()
