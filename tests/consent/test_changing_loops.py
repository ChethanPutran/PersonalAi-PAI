"""A script that changes something in a loop (PAI-ORCH-045, 4.3) with the real gate: each round is asked for by itself,
and a plan that is taken up again does not repeat what was changed already."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from pai.config.models.security import AuthorizationConfig
from pai.orchestration.resume_flow import MAX_ROUNDS, carried_state
from pai.tasks.models import Task
from tests.consent.test_reading_question import LOGS, Bench, bench, device

__all__ = ["bench"]

pytestmark = pytest.mark.asyncio

DELETE = f"""
for file in server.ls("{LOGS}", limit=3):
    server.rm(file.path)
"""


def _path(task: Task) -> str:
    return str((task.parameters or {})["path"])


def _deleted(bench: Bench) -> list[str]:
    return [f["parameters"]["path"] for f in bench.kit.invokes if f["capability"] == "files.delete"]


async def _listed(bench: Bench) -> None:
    """Start, and allow the listing."""
    task = await bench.question()
    assert task.capability == "files.list"
    await bench.confirm(task)


async def test_every_round_asks_and_one_that_is_declined_stops_no_other(bench: Bench) -> None:
    bench.start(DELETE, grouped=False, changing_loops=True)
    await _listed(bench)
    first = await bench.question()
    assert first.capability == "files.delete" and _path(first) == f"{LOGS}/00.log"
    assert first.confirmation is not None and [s.value for s in first.confirmation.allowed_scopes] == ["once"]
    assert not _deleted(bench), "nothing is deleted before the answer"
    await bench.confirm(first)
    second = await bench.question()
    await bench.deny(second)
    await bench.confirm(await bench.question())
    result = await bench.result()
    assert _deleted(bench) == [f"{LOGS}/00.log", f"{LOGS}/02.log"]
    rounds = result.outcomes["c2"].rounds
    assert rounds is not None and [one.ok for one in rounds.results] == [True, False, True]


async def test_no_allowed_round_is_forgotten() -> None:
    bound = AuthorizationConfig.model_fields["foreach_max_items"].metadata
    assert max(part.le for part in bound if hasattr(part, "le")) == MAX_ROUNDS


async def test_what_was_changed_is_not_changed_again_when_the_plan_goes_on(bench: Bench) -> None:
    bench.start(DELETE, grouped=False, changing_loops=True)
    await _listed(bench)
    await bench.confirm(await bench.question())
    await bench.question()
    await bench.stop()
    assert _deleted(bench) == [f"{LOGS}/00.log"]
    assert bench.context is not None

    async def nothing_stored(*_: Any, **__: Any) -> dict[str, Any]:
        return {}

    manager = SimpleNamespace(
        adoptable_tasks=bench.kit.tm.adoptable_tasks,
        attempt_repo=SimpleNamespace(latest_completed_outputs=nothing_stored),
    )
    row = {"goal_id": bench.context.request_id, "stage": 1, "session_id": "s1", "id": "p"}
    row |= {"request_id": bench.context.request_id, "context": {}, "metadata": {}}
    _, adopted = await carried_state(manager, row, [row], bench.tasks, user_id=bench.kit.user)
    assert "c2#0" in adopted

    again = f"{LOGS}/00.log"

    def deleted_first(frame: dict[str, Any]) -> dict[str, Any]:
        """The listing gives the last file first, so the rounds have other numbers than before."""
        answer = device(frame)
        if frame["capability"] == "files.list":
            answer["data"]["items"].reverse()
            answer["data"]["entries"].reverse()
        return answer

    bench.kit.reply = deleted_first
    bench.start(DELETE, grouped=False, changing_loops=True, adopted={k: v for k, v in adopted.items() if k != "c1"})
    await _listed(bench)
    for expected in ("02", "01"):
        task = await bench.question()
        assert _path(task) == f"{LOGS}/{expected}.log"
        await bench.confirm(task)
    result = await bench.result()
    assert _deleted(bench).count(again) == 1 and len(_deleted(bench)) == 3
    assert result.status == "completed"
