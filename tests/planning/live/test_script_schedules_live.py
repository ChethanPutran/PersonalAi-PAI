"""A real model writes reminders and scheduled actions as scripts (PAI-ORCH-045, section 5.1). Simulated devices; nothing runs.

Deselected by default. Run: ``PAI_LIVE_LLM_URL=... PAI_LIVE_LLM_API_KEY=... .venv/bin/python -m pytest
tests/planning/live/test_script_schedules_live.py -m live_llm -q -o addopts=""``
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio

from pai.common.enums.planning import PlanLanguage
from pai.planning.models import Plan
from pai.planning.planner import Planner
from tests.planning.live import fleet, harness

pytestmark = pytest.mark.live_llm


@dataclass(frozen=True)
class Case:
    """A goal and the schedule it has to become."""

    name: str
    goal: str
    exactly: dict[str, Any] = field(default_factory=dict)
    clock: str = ""  # the time on the wall of a schedule that runs once
    tomorrow: bool = False


CASES = [
    Case("a_delay", "remind me in 20 minutes to take the bread out", {"repeat": "one_shot", "after_seconds": 1200}),
    Case("a_time", "remind me at 21:45 to lock the door", {"repeat": "one_shot"}, "21:45"),
    Case("tomorrow", "remind me tomorrow at 7:30 to call the dentist", {"repeat": "one_shot"}, "07:30", tomorrow=True),
    Case("every_weekday", "every weekday at 8 in the morning remind me to take my pills", {"cron": "0 8 * * 1-5"}),
    Case("two_days", "remind me every Tuesday and Friday at 18:00 to water the plants", {"cron": "0 18 * * 2,5"}),
    Case("another_zone", "remind me at 3pm Tokyo time to join the call", {"timezone": "Asia/Tokyo"}, "15:00"),
    Case(
        "an_action",
        "every night at 2 copy /data/pai/db.sqlite to /data/pai/backup/db.sqlite on my server",
        {"cron": "0 2 * * *", "capability": "files.copy", "target_device_id": fleet.SERVER},
    ),
    Case(
        "on_the_phone",
        "send a notification to my phone every 2 hours that says drink water",
        {"repeat": "interval", "interval_seconds": 7200, "target_device_id": fleet.PHONE},
    ),
]


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def fleet_planner(tmp_path_factory: pytest.TempPathFactory) -> Planner:
    made = await fleet.build_fleet_planner(tmp_path_factory.mktemp("fleet"), "keywords")
    made.plan_language = PlanLanguage.SCRIPT
    return made


def _fits(case: Case, plan: Plan) -> bool:
    made = [task.parameters for task in plan.tasks if task.capability == "schedule.create"]
    if plan.metadata.get("planner") != "script" or len(made) != 1:
        return False
    [schedule] = made
    if not case.exactly.items() <= schedule.items():
        return False
    if not case.clock:
        return True
    when = datetime.fromisoformat(schedule["when"])
    now = datetime.now(ZoneInfo(schedule["timezone"]))
    days = (when.date() - now.date()) / timedelta(days=1)
    return f"{when:%H:%M}" == case.clock and (days == 1 if case.tomorrow else when > now and days <= 1)


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.name)
@pytest.mark.asyncio(loop_scope="module")
async def test_a_goal_for_later_becomes_a_schedule(case: Case, fleet_planner: Planner) -> None:
    """Three tries: one answer of a model is a sample."""
    context = {"user_id": harness.USER_ID, "session_id": "s", "source_device_id": fleet.LAPTOP}
    plans = [await fleet_planner.create_plan(case.goal, dict(context)) for _ in range(3)]
    shown = [(plan.metadata.get("script", {}).get("text"), [task.to_dict() for task in plan.tasks]) for plan in plans]
    assert sum(_fits(case, plan) for plan in plans) >= 2, shown
