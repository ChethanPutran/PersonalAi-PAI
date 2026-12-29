"""A goal that needs files, and no device with the Files plugin: say which device lacks what, not a checker's message."""

import asyncio
from types import SimpleNamespace

import pytest

from pai.api.routes import chat as chat_routes
from pai.devices.models import DeviceStatus
from pai.planning.coverage import SAVE_TO_FILE_ISSUE
from pai.planning.goal_decomposer import PlanValidationError
from pai.planning.missing_tools import (
    DeviceFiles,
    FilesState,
    MissingToolsError,
    files_by_device,
    missing_files_message,
    needs_files,
)
from pai.planning.models import TaskSpec
from pai.planning.plan_verifier import PlanVerifier
from pai.planning.planner import Planner

GOAL = (
    "On my server, find the 3 largest log files under /data/pai, summarize the errors in each, "
    "write the summary to a file called error_report.txt"
)
UNKNOWN = "Task 0 (task_1) requested capability 'files.list', which is not available for this user. Available: []"
CATANZARO = SimpleNamespace(
    id="srv", name="catanzaro", device_type="server", platform="linux", status=DeviceStatus.ONLINE
)
DESKTOP = SimpleNamespace(
    id="desk", name="Desktop", device_type="desktop", platform="linux", status=DeviceStatus.ONLINE
)
PHONE = SimpleNamespace(
    id="ph", name="Smartphone", device_type="phone", platform="android", status=DeviceStatus.OFFLINE
)
TAB = SimpleNamespace(id="tab", name="Chrome", device_type="desktop", platform="web", status=DeviceStatus.ONLINE)


def row(plugin_id: str, installed: bool = True, enabled: bool = True) -> dict[str, object]:
    return {"plugin_id": plugin_id, "is_installed": installed, "enabled_on_device": enabled}


ROWS = {
    "srv": [],
    "desk": [row("camera_linux"), row("files", installed=False, enabled=False)],
    "ph": [row("files_android")],
}


class _World:
    """Device manager, plugin manager and router in one."""

    def __init__(self, offered: set[str], rows: dict[str, list[dict[str, object]]] | None = None) -> None:
        self.offered, self.rows = offered, ROWS if rows is None else rows
        self.device_manager = self.plugin_manager = self

    async def list_devices(self, user_id: str) -> list[SimpleNamespace]:
        return [CATANZARO, DESKTOP, PHONE, TAB]

    async def list_device_plugins(self, device_id: str) -> list[dict[str, object]]:
        return self.rows.get(device_id, [])

    async def describe_capabilities_with_schema(self, user_id: str) -> dict[str, dict[str, object]]:
        return {c: {} for c in self.offered}


class _Decomposer:
    """Answers every planning call with the same outcome."""

    def __init__(self, world: _World, answer: str | Exception) -> None:
        self.capability_router, self.answer = world, answer

    async def decompose(self, goal: str, context: object = None, *, _show_all: bool = False) -> list[TaskSpec]:
        if isinstance(self.answer, Exception):
            raise self.answer
        return [TaskSpec(id="task_1", capability=self.answer, parameters={})]

    async def _online_devices(self, user_id: str) -> list[dict[str, str]]:
        return [
            {"id": d.id, "name": d.name, "type": d.device_type}
            for d in (CATANZARO, DESKTOP)  # the phone is offline
        ]


def _planner(answer: str | Exception, offered: set[str]) -> Planner:
    p = Planner.__new__(Planner)
    p._event_bus = None
    p.goal_decomposer = _Decomposer(_World(offered), answer)
    p.verifier = PlanVerifier(None)
    return p


@pytest.mark.parametrize("answer", ["chat.reply", PlanValidationError(UNKNOWN)])
def test_the_user_is_told_which_device_lacks_the_plugin(answer):
    with pytest.raises(MissingToolsError) as err:
        asyncio.run(_planner(answer, {"web.search", "artifact.create"}).create_plan(GOAL, {"user_id": "u"}))
    text = str(err.value)
    assert "- catanzaro: the Files plugin is not installed" in text
    assert "- Desktop: the Files plugin is not installed" in text
    assert "- Smartphone: it has the Files plugin but is offline" in text
    assert "Chrome" not in text and "Invalid plan" not in text and "files.write" not in text
    assert text.endswith("Install the Files plugin on catanzaro and turn it on, then ask again.")


def test_a_bad_plan_keeps_its_own_error_when_files_are_offered():
    with pytest.raises(ValueError, match="writes a file") as err:
        asyncio.run(_planner("chat.reply", {"files.write"}).create_plan(GOAL, {"user_id": "u"}))
    assert not isinstance(err.value, MissingToolsError)


def test_only_file_problems_with_no_file_capability_count():
    assert needs_files([SAVE_TO_FILE_ISSUE, UNKNOWN], {"web.search"})
    assert not needs_files([SAVE_TO_FILE_ISSUE], {"files.read"})
    assert not needs_files([SAVE_TO_FILE_ISSUE], None)  # unknown: claim nothing
    assert not needs_files([SAVE_TO_FILE_ISSUE, "Task a: another problem"], set())
    assert not needs_files([UNKNOWN.replace("files.list", "maps.find")], set())
    assert not needs_files([], set())


def test_every_state_of_the_plugin_is_told_apart():
    rows = {"srv": [row("files_server", enabled=False)], "desk": [row("files")], "ph": [row("files_android")]}
    world = _World(set(), rows)
    found = asyncio.run(files_by_device(world, world, "u", {"srv", "desk"}))
    assert {d.id: d.state for d in found} == {
        "srv": FilesState.TURNED_OFF,
        "desk": FilesState.BLOCKED,
        "ph": FilesState.OFFLINE,
    }


def test_advice_is_general_when_the_goal_names_no_device_or_none_is_known():
    devices = [DeviceFiles("a", "A box", "server", FilesState.NOT_INSTALLED)]
    assert "on the device you want to use" in missing_files_message("save it to a file", devices)
    assert "Install the Files plugin on a connected device" in missing_files_message("save it to a file", [])


async def test_chat_answers_with_the_explanation_as_it_is(monkeypatch):
    saved = []

    class Repo:
        def __init__(self, _session: object) -> None: ...

        def __getattr__(self, _name: str):
            async def call(*args: object, **kwargs: object) -> str:
                saved.append((args, kwargs))
                return "s1"

            return call

    class Orchestrator:
        usage_guard = None

        async def run(self, **_kwargs: object) -> None:
            raise MissingToolsError("Files are missing on catanzaro.")

    class Session:
        async def commit(self) -> None: ...

    monkeypatch.setattr(chat_routes, "ChatRepository", Repo)
    body = chat_routes.ChatRequest(device_id="d", message="save it to a file", session_id="s1")
    out = await chat_routes._run_chat_turn(body, "u", Orchestrator(), Session(), request_id="r")
    assert (out.status, out.message) == ("failed", "Files are missing on catanzaro.")
    assert saved[-1][1] == {"status": "failed", "metadata": {"error": "missing_tools"}}
