"""What a plan's file transfer lacks is asked about before any step runs, all of it at once (ISS-0495)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from pai.common.enums.permission import Origin
from pai.orchestration.execution_context import ExecutionContext
from pai.orchestration.orchestrator import PlannedRun, TaskOrchestrator
from pai.planning.models import Plan, TaskSpec
from pai.transfer.preflight import transfer_question
from pai.transfer.service import TransferError, TransferService
from tests.transfer.test_transfer_service import Devices

pytestmark = pytest.mark.asyncio
GOAL = "find the largest logs on my server, summarize them and send the report to my phone"


class World:
    """A transfer service over a fake fleet; ``files`` are the devices that have the Files plugin."""

    def __init__(self, tmp_path: Any) -> None:
        self.devices = Devices()
        self.files = {"srv", "phone"}
        self.service = TransferService(directory=tmp_path, devices=self.devices, has_files_plugin=self.has)

    async def has(self, device_id: str) -> bool:
        return device_id in self.files

    async def ask(self, *sends: dict[str, Any], origin: Origin = Origin.USER_DIRECT) -> str | None:
        question = await transfer_question(self.service, plan(*sends), context(origin))
        if question is None:
            return None
        assert [t.capability for t in question.tasks] == ["chat.ask"] and question.goal == GOAL
        return str(question.tasks[0].parameters["question"])


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


SEND = {"path": "/data/r.txt", "from_device": "GPU server", "to_device": "Phone"}


def context(origin: Origin = Origin.USER_DIRECT) -> ExecutionContext:
    return ExecutionContext(user_id="u1", session_id="s1", request_id="r1", goal=GOAL, origin=origin)


def plan(*sends: dict[str, Any]) -> Plan:
    steps = [TaskSpec(id=f"send_{i}", capability="transfer.send", parameters=p) for i, p in enumerate(sends)]
    return Plan(goal=GOAL, tasks=[TaskSpec(id="find", capability="files.grep"), *steps])


async def test_a_transfer_that_can_run_is_left_alone(world):
    assert await world.ask(SEND) is None
    assert await world.ask() is None


async def test_everything_missing_is_named_in_one_question(world):
    world.devices.table["phone"].allow_remote_invoke = False
    world.devices.online["phone"] = False
    world.files.clear()
    text = await world.ask(SEND)
    assert "Allow remote plugin use" in text and "Phone is offline" in text
    assert "GPU server does not have the Files plugin" in text and "Phone does not have the Files plugin" in text
    assert "Nothing has been run" in text and '"done"' in text
    assert not world.devices.sent


async def test_two_files_to_one_phone_name_its_problem_once(world):
    world.files.remove("phone")
    assert (await world.ask(SEND, {**SEND, "path": "/data/b.txt"})).count("Files plugin") == 1


async def test_a_file_the_server_holds_needs_only_the_destination(world):
    world.files.clear()
    text = await world.ask({**SEND, "from_device": "server"})
    assert text.count("Files plugin") == 1 and "Phone" in text


async def test_an_unknown_or_foreign_device_is_left_to_the_step(world):
    world.files.clear()
    assert await world.ask({**SEND, "to_device": "Theirs"}) is None


@pytest.mark.parametrize("origin", [Origin.SCHEDULED, Origin.AGENT_AUTONOMOUS])
async def test_nobody_is_asked_when_nobody_is_there(world, origin):
    world.files.clear()
    assert await world.ask(SEND, origin=origin) is None


async def test_a_check_that_breaks_never_stops_the_request(world):
    async def broken(_: str) -> bool:
        raise RuntimeError("database")

    world.devices.is_connected = broken
    assert await world.ask(SEND) is None


async def test_the_transfer_itself_still_refuses(world):
    world.files.remove("phone")
    with pytest.raises(TransferError, match="Phone does not have the Files plugin"):
        await world.service.create("u1", from_device="srv", to_device="phone", path="/data/r.txt")


@pytest.mark.parametrize(
    "change,asked",
    [
        ({}, True),
        ({"own_steps": True}, False),
        ({"retry": SimpleNamespace(plan=object())}, False),
        ({"hier": 1}, False),
    ],
)
async def test_the_orchestrator_swaps_the_plan_only_when_nothing_has_run(world, change, asked):
    world.files.clear()
    host = TaskOrchestrator.__new__(TaskOrchestrator)
    host.transfer_check = lambda p, c: transfer_question(world.service, p, c)
    planned = PlannedRun(plan=plan(SEND), hier=change.get("hier"))
    turn = SimpleNamespace(retry=change.get("retry"), own_steps=change.get("own_steps", False), context=context())
    await host._check_transfers(turn, planned)
    assert (planned.plan.tasks[0].capability == "chat.ask") is asked
