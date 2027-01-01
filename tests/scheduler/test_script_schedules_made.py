"""What a script schedules is a schedule the real service takes, and it runs when the script says."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from support import USER, FakeDevices

from pai.orchestration.builtins.schedule import build_schedule_capabilities
from pai.planning.script.catalogue import ScriptCatalogue
from pai.planning.script.check import parse_script
from pai.planning.script.compile import compile_script
from pai.planning.script.models import ScriptClock
from pai.planning.script.program import Program
from pai.storage.repositories.schedule import ScheduleRepository
from tests.planning.live import fleet
from tests.planning.script.fleet_kit import fleet_inputs

ZONE = "Asia/Kolkata"


@pytest.mark.parametrize(
    ("line", "due"),
    [
        ("@at('in 10 minutes')", timedelta(minutes=10)),
        ("@at('in 2 days')", timedelta(days=2)),
        ("@every('3 hours')", timedelta(hours=3)),
        ("@at(datetime.now() + timedelta(hours=5))", timedelta(hours=5)),
        ("@at('tomorrow 08:30')", "08:30"),
        ("@at('08:30', tz='Asia/Tokyo')", "08:30"),
        ("@every('day 08:30')", "08:30"),
        ("@every('Monday 08:30', tz='America/New_York')", "08:30"),
    ],
)
async def test_a_reminder_of_a_script_is_due_when_the_script_says(
    line: str,
    due: timedelta | str,
    tmp_path: Path,
    session_factory: Any,
    scheduler: Any,
    validator: Any,
    devices: FakeDevices,
) -> None:
    inputs = await fleet_inputs(tmp_path)
    catalogue = ScriptCatalogue(inputs, fleet.LAPTOP)
    program = parse_script(f"{line}\ndef job():\n    notify('Pills', 'Take them')", catalogue)
    assert isinstance(program, Program)
    now = datetime.now(UTC)
    [task] = compile_script(program, catalogue, inputs, ScriptClock(start=now, timezone=ZONE), "").tasks
    create = next(
        one for one in build_schedule_capabilities(session_factory, scheduler, validator) if one.id == task.capability
    )
    made = await create.handler(dict(task.parameters), user_id=USER)
    assert made["requires_consent"] is False
    async with session_factory() as session:
        row = await ScheduleRepository(session).get(made["id"])
    assert (row.title, row.body) == ("Pills", "Take them")
    next_run = datetime.fromisoformat(made["next_fire_at"]).astimezone(UTC)
    if isinstance(due, timedelta):
        assert abs(next_run - now - due) < timedelta(seconds=10)
    else:
        local = next_run.astimezone(ScriptClock(start=now, timezone=task.parameters["timezone"]).zone)
        assert f"{local:%H:%M}" == due
        assert now < next_run <= now + timedelta(days=7)
