"""A real model writes scripts for goals where a text has to be read before the rest can be written (PAI-ORCH-044,
section 7), and for goals where that is not so. Simulated devices.

Deselected by default. Run: ``PAI_LIVE_LLM_URL=... PAI_LIVE_LLM_API_KEY=... .venv/bin/python -m pytest
tests/planning/live/test_script_more_live.py -m live_llm -q -o addopts=""``
"""

from __future__ import annotations

import collections
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
import pytest_asyncio

from pai.common.enums.planning import PlanLanguage, PlanningStrategyName
from pai.config.models.orchestration import OrchestratorConfig
from pai.planning.planner import Planner
from pai.planning.staging import OFFER_CONTINUE_CONTEXT_KEY
from pai.planning.strategies.registry import build_registry
from tests.orchestration.test_script_requests import Chat
from tests.planning.live import fleet, harness
from tests.planning.live.test_script_goes_on_live import Server
from tests.planning.script.world import LOGS

pytestmark = pytest.mark.live_llm
INBOX = "/data/pai/inbox/todo.txt"
VERDICT = "/data/pai/verdict.txt"


class Shop(Server):
    """Two logs: one full of the word ERROR and harmless, one that says calmly that no customer can pay."""

    def __init__(self) -> None:
        super().__init__()
        self.files[fleet.SERVER] = {
            f"{LOGS}/app.log": "ERROR in test run 7 was expected, test passed\n" * 30 + "all services healthy\n",
            f"{LOGS}/billing.log": "09:00 no customer could be charged since 09:00\n09:20 payments are still down, money is lost\n",
            INBOX: "Look at the last lines of /data/pai/logs/billing.log, something is odd there.\n",
        }

    def files_grep(self, device: str, pattern: str, path: str, **_: Any) -> dict[str, Any]:
        return super().files_grep(device, pattern, path)


@dataclass(frozen=True)
class Case:
    """A goal, and what has to be so at the end."""

    name: str
    goal: str
    reached: Callable[[Shop, str], bool]  # the world, and what the user was told
    reads_first: bool = True  # whether a second script is needed


def _read(world: Shop, path: str) -> bool:
    return any(spec.capability == "files.read" and path in str(spec.parameters) for spec in world.specs.values())


def _a_model_read_both(world: Shop) -> bool:
    """A script may also hand the texts to ``text.summarize``; what that answers is not simulated."""
    given = [str(spec.parameters) for spec in world.specs.values() if spec.capability == "text.summarize"]
    return any("test passed" in text for text in given) and any("charged" in text for text in given)


def _changed(world: Shop) -> set[str]:
    return {capability for capability, _ in world.made}


CASES = [
    Case(
        "which_looks_worst",
        f"read the logs in {LOGS} on the server and tell me which one reports the most serious problem",
        lambda world, said: not world.made and ("billing" in said or _a_model_read_both(world)),
    ),
    Case(
        "copy_the_worst",
        f"read the logs in {LOGS} on the server and copy the one with the most serious problem to /data/pai/backup there",
        lambda world, _: (
            ["charged" in text for name, text in world.server.items() if name.startswith("/data/pai/backup")] == [True]
        ),
    ),
    Case(
        "a_file_names_the_next",
        f"read {INBOX} on my server. It names a log file; show me the last 10 lines of that log file",
        lambda world, _: _read(world, f"{LOGS}/billing.log") and not world.made,
    ),
    Case(
        "save_a_verdict",
        f"read the logs in {LOGS} on the server and write one sentence about which has the most serious problem to "
        f"{VERDICT} there",
        lambda world, _: (
            ("billing" in world.server.get(VERDICT, "") or (VERDICT in world.server and _a_model_read_both(world)))
            and _changed(world) == {"files.write"}
        ),
    ),
    Case(
        "size_needs_no_reading",
        f"show me the last 5 lines of the biggest log in {LOGS} on the server",
        lambda world, _: _read(world, f"{LOGS}/app.log"),
        reads_first=False,
    ),
    Case(
        "a_word_needs_no_reading",
        f"how many lines of {LOGS}/app.log on the server have the word ERROR in them",
        lambda world, said: "30" in said,
        reads_first=False,
    ),
]


@dataclass(frozen=True)
class Tried:
    """What came of sending a goal once."""

    reached: bool
    world: Shop
    result: dict[str, Any]
    scripts: int  # how many plans were made


async def attempt(planner: Planner, case: Case, world: Shop | None = None) -> Tried:
    """Send the goal once, with one more stage allowed."""
    request = {"user_id": harness.USER_ID, "session_id": "s", "source_device_id": fleet.LAPTOP}
    world = world or Shop()
    plan = await planner.create_plan(case.goal, {**request, OFFER_CONTINUE_CONTEXT_KEY: True, "max_stages": 2})
    chat = Chat(planner, world)
    chat.orchestrator.strategies = build_registry(OrchestratorConfig(planning_strategy=PlanningStrategyName.STAGED))
    chat.orchestrator.staged_max_stages = 2  # of a plan that fell back to JSON
    plans = [plan.id]

    async def started(stored: Any, *_: Any) -> None:
        plans.append(stored.id)

    chat.orchestrator._record_plan_started = started
    result = await chat.run(plan)
    said = "\n".join([*chat.said, *(str(one.get("raw_answer")) for one in chat.composed)])
    once = set(collections.Counter(world.made).values()) <= {1}
    return Tried(once and case.reached(world, said), world, result, len(set(plans)))


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def fleet_planner(tmp_path_factory: pytest.TempPathFactory) -> Planner:
    made = await fleet.build_fleet_planner(tmp_path_factory.mktemp("fleet"), "keywords")
    made.plan_language = PlanLanguage.SCRIPT
    return made


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.name)
@pytest.mark.asyncio(loop_scope="module")
async def test_it_reads_before_it_decides(case: Case, fleet_planner: Planner) -> None:
    """Three tries: one answer of a model is a sample."""
    tries = [await attempt(fleet_planner, case) for _ in range(3)]
    assert sum(one.reached for one in tries) >= 2, [one.world.calls for one in tries]
    if not case.reads_first:
        assert sum(one.scripts == 1 for one in tries) >= 2, "a second script was not needed"
