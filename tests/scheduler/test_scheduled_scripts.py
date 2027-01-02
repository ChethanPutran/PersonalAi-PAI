"""Scripts that run on a schedule (PAI-ORCH-045, 5.2 and 5.3): from the script of the model to what the devices get.

Real are the compiler, the schedule step, the validator with the authorization and the newest manifests, the scheduler and
the DAG scheduler. Made up are only the devices (``World``) and the clock.
"""

from __future__ import annotations

import asyncio
import copy
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from support import USER, make_security
from test_api import api  # noqa: F401 - the REST fixture
from test_firing import audit, load

from pai.common.enums.permission import Origin
from pai.llm.cost import current_user
from pai.orchestration.builtins.schedule import build_schedule_capabilities
from pai.orchestration.execution_context import ExecutionContext
from pai.planning.dag_scheduler import DAGScheduler
from pai.planning.models import TaskSpec
from pai.planning.planner import Planner
from pai.planning.planning_inputs import PlanningInputs
from pai.planning.script.scheduled import SCHEDULED_SCRIPT_KEY, SCRIPT_RUN, STORED_KEY
from pai.scheduler import consent
from pai.scheduler.scripts import MAX_KEPT_CHARS, ScheduledScripts
from pai.security.audit.models import AuditEventType
from pai.tasks.manager import NEVER_ASKS_KEY
from pai.tasks.models import TaskResult, TaskStatus
from tests.planning.live import fleet
from tests.planning.script.fleet_kit import NoSpan
from tests.planning.script.test_script_compile import compiled
from tests.planning.script.world import LOGS, World

URL = "/api/v1/schedules"
CHECK = f"""
@every("weekday 07:00")
def check():
    errors = server.grep_count("ERROR", "{LOGS}/app.log")
    if errors > 0:
        phone.notify("Server", f"{{errors}} errors this {{datetime.now():%A}}")
"""
REPORT = f"""
@every("day 07:00")
def daily_report():
    day = f"{{datetime.now():%Y-%m-%d}}"
    texts = [server.cat(file.path) for file in server.ls("{LOGS}", pattern="*.log")]
    server.open(f"/data/pai/reports/{{day}}.md", "w").write(summarize("".join(texts)))
    print("written for", day)
"""


class Home(World):
    """The devices of the user, and the task manager as the scheduler sees it."""

    def __init__(self) -> None:
        super().__init__()
        self.contexts: list[ExecutionContext] = []
        self.ran: list[TaskSpec] = []
        self.reminders: list[tuple[str, str, str]] = []  # device, title, text
        self.hold: asyncio.Event | None = None
        self.users: set[str | None] = set()  # whose usage a model call would count for
        self.keys: set[str] = set()

    async def run(self, task_spec: TaskSpec, context: ExecutionContext, wait: bool = True) -> TaskResult:
        self.contexts.append(context)
        self.ran.append(task_spec)
        self.users.add(current_user.get())
        if self.hold is not None:
            await self.hold.wait()
        return await super().run(task_spec, context, wait)

    def notes_list(self, _device: None, limit: int = 20) -> dict[str, Any]:
        """The notes of the user."""
        return {"notes": [{"title": title} for title, _ in self.notes], "count": len(self.notes)}

    async def create_task(self, spec: TaskSpec, *, device_id: str, idempotency_key: str, **_: Any) -> Any:
        if idempotency_key in self.keys:
            return SimpleNamespace(id="the one before")
        self.keys.add(idempotency_key)
        self.reminders.append((device_id, spec.parameters["title"], spec.parameters["body"]))
        return SimpleNamespace(id=f"reminder-{len(self.reminders)}")

    async def submit(self, task_id: str, wait: bool = True) -> TaskResult:
        return TaskResult(task_id=task_id, success=True)

    async def find_by_idempotency_key(self, _key: str, **_: Any) -> None:
        return None


class Devices:
    """Three devices; which of them are connected can change."""

    def __init__(self) -> None:
        self.online = {fleet.SERVER, fleet.LAPTOP, fleet.PHONE}

    async def list_devices(self, _user_id: str) -> list[Any]:
        kinds = {fleet.SERVER: "server", fleet.LAPTOP: "laptop", fleet.PHONE: "phone"}
        return [SimpleNamespace(id=device, device_type=kind) for device, kind in kinds.items()]

    async def is_connected(self, device_id: str) -> bool:
        return device_id in self.online


class Told:
    """What the user is told about a schedule."""

    def __init__(self) -> None:
        self.texts: list[str] = []

    async def notify(self, _user_id: str, title: str, body: str, _data: dict[str, Any]) -> None:
        self.texts.append(f"{title}: {body}")


class MovedClock(datetime):
    """``datetime`` with a clock that can be moved."""

    moment: datetime

    @classmethod
    def now(cls, tz: Any = None) -> datetime:  # type: ignore[override]
        return cls.moment.astimezone(tz) if tz else cls.moment.replace(tzinfo=None)


@pytest_asyncio.fixture
async def planner(tmp_path: Path) -> Planner:
    """The planner of the simulated fleet: its router offers what the newest manifests say."""
    return await fleet.build_fleet_planner(tmp_path, "off")


@pytest_asyncio.fixture
async def inputs(planner: Planner) -> PlanningInputs:
    """What a script is written with."""
    return await planner.goal_decomposer.collect_inputs("", {"user_id": USER, "session_id": "s"}, NoSpan())


@pytest.fixture
def router(planner: Planner) -> Any:
    return planner.goal_decomposer.capability_router


@pytest.fixture
def devices() -> Devices:
    return Devices()


@pytest.fixture
def security(monkeypatch: pytest.MonkeyPatch, router: Any) -> Any:
    """The real authorization, with the newest manifests."""
    manager = make_security(monkeypatch)
    manager.plugin_manager = router.plugin_manager
    return manager


@pytest.fixture
def tm() -> Home:
    return Home()


@pytest.fixture
def told(scheduler: Any) -> Told:
    scheduler.notifier = Told()
    return scheduler.notifier


@pytest.fixture
def switch(scheduler: Any, validator: Any, tm: Home) -> dict[str, bool]:
    """Scripts wired in as the app does it, and whether they may run on a schedule."""
    on = {"on": True}
    validator.scripts = scheduler.script_runner = ScheduledScripts(
        validator, DAGScheduler(event_bus=tm, task_manager=tm), tm, enabled=lambda: on["on"]
    )
    return on


class Automation:
    """One schedule, and the time that passes for it."""

    def __init__(self, id_: str, scheduler: Any, session_factory: Any, clock: type[MovedClock]) -> None:
        self.id, self._scheduler, self._sessions, self._clock = id_, scheduler, session_factory, clock

    async def row(self) -> Any:
        return await load(self._sessions, self.id)

    async def change(self, what: Any) -> None:
        async with self._sessions() as session:
            what(await session.get(type(await self.row()), self.id))
            await session.commit()

    async def approve(self) -> None:
        await self.change(lambda row: consent.grant(row, by_user_id=USER, days=90))

    async def next_run(self) -> datetime:
        """Move the clock to the next run, let it happen, and say when it was."""
        due = (await self.row()).next_fire_at.replace(tzinfo=UTC)
        self._clock.moment = due + timedelta(seconds=3)
        await self._scheduler._tick()
        await self.ended()
        return due

    async def ended(self) -> None:
        await asyncio.wait_for(asyncio.gather(*self._scheduler._bg), 20)


@pytest.fixture
def make(
    monkeypatch: pytest.MonkeyPatch,
    inputs: PlanningInputs,
    session_factory: Any,
    scheduler: Any,
    validator: Any,
    switch: dict[str, bool],
    told: Told,
) -> Any:
    """Make the schedule of a script the way a plan does."""
    [create] = [
        one for one in build_schedule_capabilities(session_factory, scheduler, validator) if one.id == "schedule.create"
    ]

    async def making(script: str, *, approved: bool = True) -> Automation:
        [task] = compiled(script, inputs, scheduled_scripts=True).tasks
        made = await create.handler(dict(task.parameters), user_id=USER, task=task)
        MovedClock.moment = datetime.now(UTC)
        for module in ("scheduler_service", "scripts"):
            monkeypatch.setattr(f"pai.scheduler.{module}.datetime", MovedClock)
        automation = Automation(made["id"], scheduler, session_factory, MovedClock)
        if approved and (await automation.row()).requires_consent:
            await automation.approve()
        return automation

    return making


async def test_a_health_check_runs_every_weekday_and_speaks_up_only_when_it_has_to(
    make: Any, tm: Home, told: Told, security: Any
) -> None:
    check = await make(CHECK)
    row = await check.row()
    assert (row.title, row.capability, row.target_device_id) == ("Check", SCRIPT_RUN, fleet.SERVER)
    zone = compiled_zone()
    seen = [await check.next_run() for _ in range(6)]
    local = [moment.astimezone(zone) for moment in seen]
    assert {f"{moment:%H:%M}" for moment in local} == {"07:00"}
    assert all(moment.weekday() < 5 for moment in local)
    assert len(set(seen)) == 6
    assert tm.reminders == [(fleet.PHONE, "Server", f"2 errors this {moment:%A}") for moment in local]
    tm.files[fleet.SERVER][f"{LOGS}/app.log"] = "ok\n"
    await check.next_run()
    assert len(tm.reminders) == 6
    assert told.texts == []  # nobody wants to hear "finished" every morning
    row = await check.row()
    assert (row.last_run_status, row.last_run_error, row.last_run_said) == ("ok", None, "")
    assert len(audit(security, AuditEventType.SCHEDULE_RUN, check.id)) == 7
    for spec, context in zip(tm.ran, tm.contexts, strict=True):
        assert (spec.capability, context.origin, context.pre_approved) == ("files.grep", Origin.SCHEDULED, True)
        assert context.metadata == {"allowed_devices": [fleet.SERVER]}
        assert spec.metadata["schedule_id"] == check.id and spec.metadata[NEVER_ASKS_KEY]


def compiled_zone() -> Any:
    """The time zone the fixture scripts are written for."""
    from tests.planning.script.test_script_compile import CLOCK

    return CLOCK.zone


async def test_a_script_that_works_on_no_device_needs_no_approval(make: Any, tm: Home) -> None:
    job = await make("@every('day 07:00')\ndef job():\n    notify('Notes', f'{len(notes.list())}')\n", approved=False)
    assert not (await job.row()).requires_consent
    await job.next_run()
    assert (await job.row()).last_run_error is None
    assert [device for device, _, _ in tm.reminders] == [fleet.PHONE]
    assert not tm.contexts[0].pre_approved


async def test_what_it_saves_depends_on_what_it_finds_so_it_needs_approval(make: Any) -> None:
    job = await make("@every('day 07:00')\ndef job():\n    notes.create('N', f'{len(notes.list())}')\n", approved=False)
    assert (await job.row()).requires_consent


async def test_a_script_that_writes_what_it_finds_runs_only_after_it_was_approved(
    make: Any, tm: Home, told: Told
) -> None:
    report = await make(REPORT, approved=False)
    assert (await report.row()).requires_consent
    await report.next_run()
    assert tm.ran == []
    assert (await report.row()).last_run_status == "skipped_no_consent"
    await report.approve()
    days = [await report.next_run() for _ in range(2)]
    written = [name for name in tm.files[fleet.SERVER] if "/reports/" in name]
    assert written == [f"/data/pai/reports/{day.astimezone(compiled_zone()):%Y-%m-%d}.md" for day in days]
    assert tm.files[fleet.SERVER][written[0]].startswith("<ok\nERROR one")
    assert all(context.pre_approved for context in tm.contexts)
    assert all("tainted_inputs" not in spec.metadata for spec in tm.ran)  # or the task manager would ask again
    runs = [spec.metadata["schedule_run"] for spec in tm.ran]
    assert [runs.count(run) for run in dict.fromkeys(runs)] == [len(runs) // 2] * 2  # the history can tell them apart
    row = await report.row()
    assert row.last_run_said == f"written for {written[1][-13:-3]}"
    assert told.texts == ["Daily report: Finished. The results are in its history."] * 2


async def test_an_approval_ends_when_the_script_is_another(make: Any, tm: Home) -> None:
    report = await make(REPORT)

    def change(row: Any) -> None:
        stored = row.parameters[STORED_KEY]
        tasks = [{**task, "name": task["name"] + "!"} for task in stored["tasks"]]
        row.parameters = {STORED_KEY: {**stored, "tasks": tasks}}

    await report.change(change)
    await report.next_run()
    assert tm.ran == []
    assert "binding_changed" in (await report.row()).last_run_error


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (lambda record: {**record, "text": record["text"].replace("> 0", "> 1")}, "was changed"),
        (lambda record: {**record, "language_version": 0}, "another version of PAI"),
        (lambda record: {"text": record["text"]}, "cannot be read"),
    ],
)
async def test_a_stored_script_that_is_not_what_it_was_does_not_run(change: Any, why: str, make: Any, tm: Home) -> None:
    check = await make(CHECK)

    def write(row: Any) -> None:
        stored = row.parameters[STORED_KEY]
        row.parameters = {STORED_KEY: {**stored, "record": change(stored["record"])}}

    await check.change(write)
    await check.next_run()
    row = await check.row()
    assert row.last_run_status == "failed"
    assert why in row.last_run_error and "ask for it again" in row.last_run_error
    assert tm.ran == tm.reminders == []


async def test_a_phone_that_is_no_longer_the_users_is_not_told(make: Any, tm: Home) -> None:
    check = await make(CHECK)

    def give_away(row: Any) -> None:
        row.parameters = json.loads(json.dumps(row.parameters).replace(fleet.PHONE, "another-phone"))

    await check.change(give_away)
    await check.next_run()
    assert "unknown device" in (await check.row()).last_run_error
    assert tm.ran == tm.reminders == []


async def test_it_waits_for_each_device_it_works_on(make: Any, tm: Home, devices: Devices) -> None:
    job = await make(
        "@every('day 07:00')\ndef job():\n"
        f"    server.cat('{LOGS}/app.log')\n    laptop.clipboard.read()\n    notify('Both', 'are read')\n"
    )
    devices.online = {fleet.SERVER, fleet.PHONE}
    await job.next_run()
    assert (await job.row()).last_run_status == "device_offline"
    assert tm.ran == []


async def test_a_tool_that_takes_something_else_by_now_is_not_called(
    make: Any, tm: Home, router: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    check = await make(CHECK)
    offered = copy.deepcopy(await router.describe_capabilities_with_schema(USER))
    offered["files.grep"]["parameters"]["required"] = ["path", "pattern", "encoding"]

    async def describe(_user: str) -> dict[str, Any]:
        return offered

    monkeypatch.setattr(router, "describe_capabilities_with_schema", describe)
    await check.next_run()
    assert "encoding" in (await check.row()).last_run_error
    assert tm.ran == []


async def test_what_one_run_says_and_uses(make: Any, tm: Home) -> None:
    job = await make(
        "@every('day 07:00')\ndef job():\n"
        f"    notify('One', server.cat('{LOGS}/app.log'))\n    notify('Two', 'the same')\n    print('x' * 9000)\n"
    )
    await job.next_run()
    assert [title for _, title, _ in tm.reminders] == ["One", "Two"]
    assert (await job.row()).last_run_said == "x" * MAX_KEPT_CHARS
    assert tm.users == {USER}


async def test_turned_off_nothing_runs(make: Any, tm: Home, switch: dict[str, bool]) -> None:
    check = await make(CHECK)
    switch["on"] = False
    await check.next_run()
    assert "turned off" in (await check.row()).last_run_error
    assert tm.ran == []


@pytest.mark.parametrize(
    ("script", "why"),
    [
        (f"    if server.grep_count('a', '{LOGS}/app.log') > 3:\n        server.cat('/etc/shadow')", "outside"),
        (f"    for path in ['{LOGS}/app.log', '/etc/hosts']:\n        server.cat(path)", "outside"),
        ("    for file in server.ls('/etc'):\n        server.cat(file.path)", "outside"),
        (
            f"    if server.grep_count('a', '{LOGS}/app.log') > 3:\n"
            "        server.cp('/etc/shadow', f'/data/pai/{datetime.now():%Y}')",
            "outside",
        ),
        (f"    server.cp('{LOGS}/app.log', '/etc/app.log')", "outside"),
    ],
)
async def test_what_a_schedule_may_not_do_is_refused_when_it_is_made(script: str, why: str, make: Any) -> None:
    with pytest.raises(ValueError, match=why):
        await make(f"@every('day 07:00')\ndef job():\n{script}\n")


async def test_a_plugin_that_has_to_ask_each_time_is_refused(make: Any, security: Any) -> None:
    async def asks_each_use(_plugin: str, capability: str) -> bool:
        return capability == "files.write"

    security.plugin_policies = SimpleNamespace(asks_each_use=asks_each_use)
    with pytest.raises(ValueError, match="cannot be scheduled: Writing"):
        await make(REPORT)


async def test_a_dated_file_behind_a_condition_is_checked_when_it_runs(make: Any, tm: Home) -> None:
    job = await make(
        "@every('day 07:00')\ndef job():\n"
        f"    errors = server.grep_count('ERROR', '{LOGS}/app.log')\n"
        "    if errors > 0:\n"
        "        server.open(f'/data/pai/reports/{datetime.now():%Y-%m-%d}.md', 'w').write(f'{errors}')\n",
        approved=False,
    )
    assert (await job.row()).requires_consent
    await job.approve()
    day = await job.next_run()
    name = f"/data/pai/reports/{day.astimezone(compiled_zone()):%Y-%m-%d}.md"
    assert tm.files[fleet.SERVER][name] == "2"


async def test_only_the_compiler_can_schedule_a_script(
    inputs: PlanningInputs, session_factory: Any, scheduler: Any, validator: Any, switch: dict[str, bool], api: Any
) -> None:
    [task] = compiled(CHECK, inputs, scheduled_scripts=True).tasks
    create = build_schedule_capabilities(session_factory, scheduler, validator)[0]
    script = task.metadata[SCHEDULED_SCRIPT_KEY]
    given = dict(task.parameters)
    for parameters, step in (
        (given, None),  # a model, an agent: they only have parameters
        (given, TaskSpec(capability="schedule.create")),
        ({**given, "parameters": {STORED_KEY: script}}, None),
        ({**given, "parameters": {"script": "0" * 64}}, task),
    ):
        with pytest.raises(ValueError, match="by asking for it"):
            await create.handler(parameters, user_id=USER, task=step)
    body = {"title": "x", "kind": "interval", "interval_seconds": 3600, "capability": SCRIPT_RUN}
    refused = await api.post(URL, json={**body, "parameters": {STORED_KEY: script}})
    assert refused.status_code == 422
    assert (await api.get(URL)).json() == []


async def test_the_owner_sees_the_script_approves_it_and_can_change_only_when_it_runs(
    make: Any, tm: Home, api: Any
) -> None:
    report = await make(REPORT, approved=False)
    url = f"{URL}/{report.id}"
    [shown] = (await api.get(URL)).json()
    assert shown["parameters"]["steps"][0]["title"] == f"Listing {LOGS}"
    assert shown["parameters"]["steps"][0]["device"] == fleet.SERVER
    assert shown["parameters"]["script"].startswith("def daily_report():")
    assert set(shown["parameters"]) == {"steps", "script"}
    for change in ({"parameters": {}}, {"capability": "files.list"}, {"target_device_id": fleet.LAPTOP}):
        refused = await api.patch(url, json=change)
        assert refused.status_code == 422 and "asking for a new one" in refused.text
    approved = await api.post(f"{url}/consent", json={"days": 30})
    assert approved.json()["consent"]["active"]
    moved = await api.patch(url, json={"cron": "30 8 * * *", "title": "Report"})
    assert moved.status_code == 200 and moved.json()["consent"]["active"]
    assert (await api.post(f"{url}/run")).status_code == 202
    await report.ended()
    [shown] = (await api.get(URL)).json()
    assert shown["last_run_status"] == "ok" and shown["last_run_said"].startswith("written for")


async def test_other_schedules_cannot_be_made_to_run_a_script(api: Any, switch: dict[str, bool]) -> None:
    body = {"title": "x", "kind": "interval", "interval_seconds": 3600, "capability": "files.list"}
    made = await api.post(URL, json={**body, "parameters": {"path": LOGS}, "target_device_id": fleet.SERVER})
    assert made.status_code == 201, made.text
    refused = await api.patch(f"{URL}/{made.json()['id']}", json={"capability": SCRIPT_RUN})
    assert refused.status_code == 422


async def test_it_waits_for_the_device_it_works_on_and_not_for_the_one_it_tells(
    make: Any, tm: Home, devices: Devices, told: Told
) -> None:
    check = await make(CHECK)
    devices.online = {fleet.PHONE}
    await check.next_run()
    assert (await check.row()).last_run_status == "device_offline"
    assert tm.ran == []
    devices.online = {fleet.SERVER}
    await check.next_run()
    row = await check.row()
    assert row.last_run_status == "failed"
    assert row.last_run_error == "Only if errors > 0: Notifying: Server: no device to show it on"
    assert told.texts == ["Check: It did not finish. Its history says why."]


async def test_a_phone_that_is_away_gets_it_pushed(
    make: Any, scheduler: Any, tm: Home, devices: Devices, monkeypatch: pytest.MonkeyPatch
) -> None:
    check = await make(CHECK)
    devices.online = {fleet.SERVER}
    pushed: list[str] = []

    async def has_push(device: str) -> bool:
        return device == fleet.PHONE

    async def deliver(note: Any, _task: Any, device: str) -> None:
        pushed.append(f"{note.title} on {device}")

    async def get(_task_id: str) -> Any:
        return SimpleNamespace(status=TaskStatus.COMPLETED)

    monkeypatch.setattr(scheduler, "_has_push", has_push)
    monkeypatch.setattr(scheduler, "_deliver_push", deliver)
    tm.get = get  # type: ignore[attr-defined]
    await check.next_run()
    assert pushed == [f"Server on {fleet.PHONE}"]
    assert (await check.row()).last_run_status == "ok"


async def test_notify_without_a_device_reaches_the_user_where_they_are(make: Any, tm: Home, devices: Devices) -> None:
    job = await make(f"@every('day 07:00')\ndef job():\n    notify('Disk', server.cat('{LOGS}/app.log'))\n")
    devices.online = {fleet.SERVER, fleet.LAPTOP}
    await job.next_run()
    assert [device for device, _, _ in tm.reminders] == [fleet.LAPTOP]


async def test_a_run_that_is_still_going_is_not_started_again(make: Any, scheduler: Any, tm: Home, api: Any) -> None:
    check = await make(CHECK)
    tm.hold = asyncio.Event()
    due = (await check.row()).next_fire_at.replace(tzinfo=UTC)
    for days in (0, 3):  # the next weekday is over by then, also on a Friday
        MovedClock.moment = due + timedelta(days=days, seconds=3)
        await scheduler._tick()
        await asyncio.sleep(0.05)
    assert len(tm.ran) == 1
    assert (await api.post(f"{URL}/{check.id}/run")).status_code == 409
    tm.hold.set()
    await check.ended()
    await check.next_run()
    assert len(tm.ran) == 2


async def test_a_failure_says_which_step_and_the_rest_still_runs(make: Any, tm: Home, told: Told) -> None:
    script = (
        "@every('day 07:00')\ndef job():\n"
        f"    server.cat('{LOGS}/gone.log')\n"
        "    notes.create('Night', 'over')\n"
        f"    try:\n        server.cat('{LOGS}/also-gone.log')\n"
        "    except ToolError:\n        print('no second log')\n"
    )
    job = await make(script)
    await job.next_run()
    row = await job.row()
    assert row.last_run_status == "failed"
    assert row.last_run_error == f"Reading {LOGS}/gone.log: file_not_found"
    assert tm.notes == [("Night", "over")]
    assert told.texts == ["Job: It did not finish. Its history says why."]  # never what a file says


async def test_a_run_that_takes_too_long_ends(make: Any, tm: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("pai.scheduler.scheduler_service.MAX_SCRIPT_SECONDS", 0.05)
    check = await make(CHECK)
    tm.hold = asyncio.Event()
    await check.next_run()
    assert (await check.row()).last_run_error == "timed out"
    tm.hold = None
    await check.next_run()
    assert (await check.row()).last_run_status == "ok"
