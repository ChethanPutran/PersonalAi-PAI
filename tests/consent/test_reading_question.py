"""One question for everything a script reads (PAI-ORCH-045, section 4.1).

The script, the scheduler, the task manager with its gate, the authorization and the routes are real; only the device
behind the socket is made up.
"""

from __future__ import annotations

import asyncio
import posixpath
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

from pai.api.dependencies import get_current_user
from pai.api.routes import approvals as approval_routes
from pai.api.routes import tasks as task_routes
from pai.app_context import get_app_context
from pai.common.enums.permission import Origin
from pai.orchestration.execution_context import ExecutionContext
from pai.planning.dag_models import DagResult
from pai.planning.dag_scheduler import DAGScheduler
from pai.planning.models import TaskSpec
from pai.planning.planning_inputs import PlanningInputs
from pai.planning.script.record import ScriptRecord
from pai.planning.script.runner import ScriptRunner
from pai.security.audit.models import AuditEvent, AuditEventType
from pai.tasks.models import Task, TaskStatus
from pai.tasks.reading import READING_KEY
from tests.planning.live import fleet
from tests.planning.script.fleet_kit import fleet_inputs
from tests.planning.script.test_script_compile import compiled

pytestmark = pytest.mark.asyncio

LOGS, NOTES = "/data/pai/logs", "/data/pai/notes.txt"
FILES = {f"{LOGS}/{number:02}.log": f"ERROR {number}\n" for number in range(12)} | {
    NOTES: "milk",
    "/data/pai/secret": "s",
}
READ_ALL = f"""
for file in server.ls("{LOGS}"):
    print(server.cat(file.path))
"""
TWO_PLACES = f"""
for file in server.ls("{LOGS}", limit=2):
    print(server.cat(file.path))
print(server.cat("{NOTES}"))
"""


def device(frame: dict[str, Any]) -> dict[str, Any]:
    """The plugins of the made-up server."""
    given = frame["parameters"]
    match frame["capability"]:
        case "files.list":
            names = sorted(posixpath.basename(path) for path in FILES if posixpath.dirname(path) == given["path"])
            names = names[: given.get("limit")]
            items = [{"name": name, "kind": "file", "size": 1, "modified": "2026-12-30T08:00:00Z"} for name in names]
            data: dict[str, Any] = {"path": given["path"], "entries": names, "items": items, "truncated": False}
        case "files.read":
            data = {"content": FILES[given["path"]], "truncated": False}
        case "files.grep":
            data = {"matches": 1, "text": "", "truncated": False}
        case "docker.ps":
            data = {"containers": [{"name": "web", "state": "running"}, {"name": "db", "state": "running"}]}
        case "docker.logs":
            data = {"text": "log", "truncated": False}
        case _:
            data = {}
    return {"ok": True, "data": data}


class Bench:
    """Runs a script the way a plan runs, and answers its questions over HTTP."""

    def __init__(self, kit: Any, inputs: PlanningInputs, http: httpx.AsyncClient) -> None:
        self.kit, self.http, self._inputs = kit, http, inputs
        self.asked: list[Task] = []
        self.audited: list[AuditEvent] = []
        kit.sec.audit_logger.add_listener(self.audited.append)
        self._run: asyncio.Task[DagResult] | None = None
        kit.reply = device
        self.tasks: list[TaskSpec] = []
        self.context: ExecutionContext | None = None
        self.rights = {"allowed_devices": [kit.device], "filesystem_roots": ["/data/pai"]}

    def start(
        self,
        script: str,
        *,
        grouped: bool = True,
        changing_loops: bool = False,
        adopted: dict[str, str] | None = None,
    ) -> None:
        """Start the script; it goes on until it asks. ``adopted``: what an earlier run of it has done already."""
        plan = compiled(script, self._inputs, changing_loops=changing_loops)
        stored = plan.record.model_dump_json().replace(fleet.SERVER, self.kit.device)
        for task in plan.tasks:
            task.preferred_device, task.retry_count = task.preferred_device and self.kit.device, 0
        context = ExecutionContext(
            user_id=self.kit.user,
            session_id="s1",
            origin=Origin.USER_DIRECT,
            metadata=self.rights,
            adopted_tasks=dict(adopted or {}),
        )
        self.tasks, self.context = plan.tasks, context
        scheduler = DAGScheduler(event_bus=self.kit.rig.bus, task_manager=self.kit.tm)
        scheduler.task_references = True
        runner = ScriptRunner.from_record(ScriptRecord.model_validate_json(stored))

        async def go() -> DagResult:
            if not grouped:
                return await scheduler.execute(plan.tasks, context, script=runner)
            with (
                self.kit.tm.reading.of_script(self.kit.user, plan.tasks),
                self.kit.tm.groups.of_plan(self.kit.user, context.request_id, plan.tasks) as steps,
            ):
                return await scheduler.execute(plan.tasks, context, script=runner, approvals=steps)

        self._run = asyncio.ensure_future(go())

    async def waiting(self) -> list[Task]:
        """The steps that wait for the user, once nothing else moves."""
        quiet, before = 0, None
        while quiet < 4:
            await asyncio.sleep(0.05)
            now = (len(self.kit.invokes), [t.id for t in await self._paused()], self._run is None or self._run.done())
            quiet, before = (quiet + 1 if now == before else 0), now
        return await self._paused()

    async def _paused(self) -> list[Task]:
        every = await self.kit.tm.list(user_id=self.kit.user)
        return [task for task in every if task.status is TaskStatus.PAUSED and task.confirmation is not None]

    async def question(self) -> Task:
        """The one question that is open."""
        (task,) = await self.waiting()
        self.asked.append(task)
        return task

    async def confirm(self, task: Task, **body: Any) -> httpx.Response:
        """Press Allow."""
        return await self.http.post(f"/tasks/{task.id}/confirm", json=body)

    async def deny(self, task: Task) -> httpx.Response:
        """Press No."""
        return await self.http.post(f"/tasks/{task.id}/deny")

    async def result(self) -> DagResult:
        """The end of the run."""
        assert self._run is not None
        return await asyncio.wait_for(self._run, 20)

    async def stop(self) -> None:
        """End what still waits."""
        if self._run is not None and not self._run.done():
            self._run.cancel()
            await asyncio.gather(self._run, return_exceptions=True)

    def reads(self) -> list[str]:
        """The paths the device was asked to read."""
        return [f["parameters"]["path"] for f in self.kit.invokes if f["capability"] == "files.read"]


@pytest_asyncio.fixture
async def bench(kit: Any, tmp_path: Path) -> AsyncIterator[Bench]:
    """A bench with the real routes."""
    app = FastAPI()
    app.include_router(task_routes.router)
    app.include_router(approval_routes.router)
    app.dependency_overrides[get_current_user] = lambda: kit.user
    app.dependency_overrides[get_app_context] = lambda: SimpleNamespace(
        orchestrator=SimpleNamespace(task_manager=kit.tm, security_manager=kit.sec)
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as http:
        made = Bench(kit, await fleet_inputs(tmp_path), http)
        yield made
        await made.stop()


def _places(task: Task) -> dict[str, str]:
    assert task.confirmation is not None
    return {place.text: place.id for place in task.confirmation.places}


async def test_twelve_logs_are_one_question(bench: Bench) -> None:
    bench.start(READ_ALL)
    task = await bench.question()
    assert task.capability == "files.list" and list(_places(task)) == [LOGS]
    assert not bench.kit.invokes, "nothing ran before the answer"
    assert (await bench.confirm(task, places=list(_places(task).values()))).status_code == 200
    result = await bench.result()
    assert result.status == "completed" and len(bench.reads()) == 12
    assert len([e for e in bench.audited if e.event_type is AuditEventType.CONSENT_AUTO_APPROVED]) == 12


async def test_without_the_setting_each_step_asks(bench: Bench) -> None:
    bench.start(READ_ALL, grouped=False)
    task = await bench.question()
    assert not _places(task)
    await bench.confirm(task)
    assert len(await bench.waiting()) == 4, "one question per round, as many as run at once"


async def test_some_places_can_be_declined(bench: Bench) -> None:
    bench.start(TWO_PLACES)
    places = _places(task := await bench.question())
    assert set(places) == {LOGS, NOTES}
    await bench.confirm(task, places=[places[LOGS]])
    result = await bench.result()
    assert sorted(bench.reads()) == [f"{LOGS}/00.log", f"{LOGS}/01.log"]
    (said,) = [event for event in bench.audited if event.metadata.get("declined")]
    device = bench.kit.device
    assert said.metadata == {"allowed": [f"{device}: {LOGS}"], "declined": [f"{device}: {NOTES}"]}
    assert result.failed == ["c3"]


async def test_the_step_that_asks_can_be_the_one_that_is_declined(bench: Bench) -> None:
    bench.start(TWO_PLACES)
    places = _places(task := await bench.question())
    own = LOGS if task.capability == "files.list" else NOTES
    other = ({LOGS, NOTES} - {own}).pop()
    answer = (await bench.confirm(task, places=[places[other]])).json()
    assert answer["status"] == "denied" and answer["confirmed"] is False
    await bench.result()
    assert all(path.startswith(other) for path in bench.reads())
    assert (await bench.kit.tm.get(task.id)).status is TaskStatus.CANCELLED


async def test_no_is_the_answer_for_everything_that_was_asked(bench: Bench) -> None:
    bench.start(TWO_PLACES)
    await bench.deny(await bench.question())
    result = await bench.result()
    assert not bench.kit.invokes and result.status != "completed"


async def test_a_client_that_does_not_know_places_approves_one_step(bench: Bench) -> None:
    bench.start(READ_ALL)
    await bench.confirm(await bench.question())  # the plain approval
    second = await bench.question()
    assert second.capability == "files.read" and not bench.reads()
    await bench.confirm(second, places=list(_places(second).values()))
    assert (await bench.result()).status == "completed" and len(bench.reads()) == 12


async def test_an_answer_ends_with_its_script(bench: Bench) -> None:
    for _ in range(2):
        bench.start(READ_ALL)
        task = await bench.question()
        await bench.confirm(task, places=list(_places(task).values()))
        await bench.result()


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"places": ["7"]}, "unknown_place"),
        ({"places": ["1"], "scope": "session"}, "scope_not_allowed"),
        ({"scope": "session"}, "scope_not_allowed"),
    ],
)
async def test_wrong_answers_change_nothing(body: dict[str, Any], code: str, bench: Bench) -> None:
    bench.start(READ_ALL)
    task = await bench.question()
    answer = await bench.confirm(task, **body)
    assert (answer.status_code, answer.json()["detail"]["code"]) == (422, code)
    assert (await bench.question()).id == task.id and not bench.kit.invokes


async def test_an_ordinary_question_has_no_places(bench: Bench) -> None:
    bench.start(f'print(server.cat("{NOTES}"))')
    task = await bench.question()
    assert task.confirmation is not None and len(task.confirmation.allowed_scopes) > 1, "one step asks as it always did"
    answer = await bench.confirm(task, places=["1"])
    assert answer.json()["detail"]["code"] == "no_places"


async def test_a_folder_says_nothing_about_changing(bench: Bench) -> None:
    bench.start(f'{READ_ALL}\nserver.open("{LOGS}/sum.txt", "w").write("x")')
    both = await bench.waiting()
    assert len(both) == 2, "the change does not need what is read, so it is asked about at the same time"
    for task in both:
        if task.capability == "files.write":
            assert not _places(task)
            await bench.confirm(task)
        else:
            await bench.confirm(task, places=list(_places(task).values()))
    assert (await bench.result()).status == "completed"


async def test_a_value_out_of_a_text_still_asks(bench: Bench) -> None:
    """The names of containers come from ``docker.ps``, which is no path in an allowed folder."""
    bench.start("for c in server.docker.ps():\n    print(server.docker.logs(c.name))")
    while True:
        open_now = await bench.waiting()
        if not open_now:
            break
        for task in open_now:
            if task.capability == "docker.logs":
                assert not _places(task) and task.confirmation is not None and task.confirmation.untrusted_inputs
            bench.asked.append(task)
            await bench.confirm(task)
    assert [task.capability for task in bench.asked].count("docker.logs") == 2


async def test_the_admin_policy_still_asks_each_time(bench: Bench) -> None:
    class Policies:
        async def asks_each_use(self, _plugin: str | None, _capability: str) -> bool:
            return True

    bench.kit.tm.plugin_policies = Policies()
    bench.start(READ_ALL)
    task = await bench.question()
    assert not _places(task)
    await bench.confirm(task)
    assert len(await bench.waiting()) == 4


async def test_a_made_up_mark_opens_nothing(bench: Bench) -> None:
    """Only the running script's own steps are covered, not another step that names a run."""
    bench.start(READ_ALL)
    task = await bench.question()
    await bench.confirm(task, places=list(_places(task).values()))
    await bench.result()
    stale = (await bench.kit.tm.get(task.id)).metadata[READING_KEY]
    context = ExecutionContext(
        user_id=bench.kit.user, session_id="s1", origin=Origin.USER_DIRECT, metadata=bench.rights
    )
    (spec,) = [
        one for one in compiled(f'print(server.cat("{NOTES}"))', bench._inputs).tasks if one.capability == "files.read"
    ]
    spec.preferred_device, spec.metadata = bench.kit.device, {READING_KEY: stale}
    await bench.kit.tm.run(spec, context, wait=False)
    await bench.question()


async def test_stopping_the_run_leaves_nobody_waiting(bench: Bench) -> None:
    bench.start(TWO_PLACES)
    await bench.question()
    await bench.stop()
    assert not bench.kit.tm.reading._runs
