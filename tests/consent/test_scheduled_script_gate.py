"""A scheduled script at the real gate (PAI-ORCH-045, 5.3): what was approved runs, and nothing waits for an answer."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from pai.common.enums.permission import Origin
from pai.orchestration.execution_context import ExecutionContext
from pai.planning.dag_scheduler import DAGScheduler
from pai.planning.script.scheduled import SCHEDULED_SCRIPT_KEY, ScheduledScript
from pai.scheduler.scripts import ScheduledScripts, ScriptEnded
from pai.scheduler.validation import ScriptRun
from tests.consent.test_reading_question import LOGS, Bench, bench
from tests.planning.live import fleet
from tests.planning.script.test_script_compile import CLOCK, compiled

__all__ = ["bench"]
pytestmark = pytest.mark.asyncio

COPY = f"""
@every("day 07:00")
def job():
    text = server.cat("{LOGS}/01.log")
    server.open("/data/pai/copy.txt", "w").write(text)
"""


async def _run(bench: Bench, *, approved: bool) -> ScriptEnded:
    """One run on the kit's device, as the scheduler starts it."""
    [task] = compiled(COPY, bench._inputs, scheduled_scripts=True).tasks
    stored = ScheduledScript.model_validate(task.metadata[SCHEDULED_SCRIPT_KEY]).model_dump_json()
    script = ScheduledScript.model_validate_json(stored.replace(fleet.SERVER, bench.kit.device))
    plans = DAGScheduler(event_bus=bench.kit.rig.bus, task_manager=bench.kit.tm)
    runs = ScheduledScripts(SimpleNamespace(), plans, bench.kit.tm, enabled=lambda: True)
    context = ExecutionContext(
        user_id=bench.kit.user,
        session_id="schedule:1",
        origin=Origin.SCHEDULED,
        pre_approved=approved,
        metadata=bench.rights,
    )

    async def show(*_: Any) -> Any:
        raise AssertionError("it tells nothing")

    run = ScriptRun(script=script, at=CLOCK.start, devices=[bench.kit.device])
    going = runs.run(run, replace(context, request_id="schedule:1:now"), show, {"schedule_id": "1"})
    return await asyncio.wait_for(going, 20)  # a run that waits for an answer waits for ever


async def test_what_was_approved_runs_without_a_question_also_with_text_from_a_result(bench: Bench) -> None:
    ended = await _run(bench, approved=True)
    assert ended.error is None
    [written] = [frame["parameters"] for frame in bench.kit.invokes if frame["capability"] == "files.write"]
    assert written == {"path": "/data/pai/copy.txt", "content": "ERROR 1\n"}
    assert await bench.waiting() == []


async def test_what_was_not_approved_fails_and_does_not_wait(bench: Bench) -> None:
    ended = await _run(bench, approved=False)
    assert ended.error is not None and "nobody is there to give it" in ended.error
    assert bench.kit.invokes == []
    assert await bench.waiting() == []
