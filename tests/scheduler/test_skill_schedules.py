"""Skills on a schedule (PAI-ORCH-023 5.3): which ones may run alone, what an approval covers, and how the steps run."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from support import DEV, USER, _entry
from test_api import api  # noqa: F401 - the REST fixture
from test_firing import load, make_row, tick

from pai.common.enums.permission import Origin
from pai.config.models.skills import SkillsConfig
from pai.planning.strategies.hierarchical import HierarchicalLimits
from pai.skills.models import SkillDraft
from pai.skills.scheduled import STEPS_KEY, ScheduledSkills
from pai.skills.service import SkillService
from pai.tasks.models import TaskResult

URL = "/api/v1/schedules"
LIGHTS = {"id": "lights", "do": "lights.on", "with": {"level": 7}}
PHOTO = {"id": "photo", "say": "Take a picture", "do": "camera.snap"}


@pytest_asyncio.fixture
async def skills(
    session_factory: Any, router: Any, validator: Any, scheduler: Any, security: Any, tmp_path: Any
) -> Any:
    """The skill service, wired into the scheduler as the app does it."""

    async def publish(*_a: Any, **_k: Any) -> None: ...

    service = SkillService(
        SkillsConfig(enabled=True, directory=str(tmp_path)),
        session_factory,
        router,
        is_known_capability=lambda _c: True,
        event_bus=SimpleNamespace(publish=publish),  # type: ignore[arg-type]
        audit=security.audit_logger,
        limits=HierarchicalLimits,
        references_enabled=True,
    )
    await service.initialize()
    scheduler.skill_runner = validator.skills = ScheduledSkills(service, validator)
    return service


async def store(service: SkillService, *steps: dict[str, Any], **fields: Any) -> str:
    draft = SkillDraft.model_validate({"name": "Evening", "description": "Gets it ready", "steps": steps, **fields})
    skill, _ = await service.create(USER, draft)
    return skill.id


def body(skill_id: str, **fields: Any) -> dict[str, Any]:
    return {
        "title": "Evening",
        "kind": "interval",
        "interval_seconds": 3600,
        "capability": f"skill.{skill_id}",
        **fields,
    }


async def due(session_factory: Any, schedule_id: str) -> None:
    async with session_factory() as s:
        row = await s.get(type(await load(session_factory, schedule_id)), schedule_id)
        row.next_fire_at = datetime.now(UTC) - timedelta(seconds=1)
        await s.commit()


async def test_a_skill_is_listed_as_an_action_with_a_form_for_its_values(api, skills) -> None:
    skill_id = await store(
        skills,
        {**LIGHTS, "with": {"level": 7, "mode": "{{ mode }}"}},
        PHOTO,
        parameters=[{"name": "mode", "description": "warm or cool", "required": True}],
    )
    listed = {c["id"]: c for c in (await api.get(f"{URL}/capabilities")).json()["capabilities"]}
    entry = listed[f"skill.{skill_id}"]
    assert (entry["name"], entry["plugin_id"], entry["device_ids"]) == ("Evening", "skills", [DEV])
    assert entry["schedulable"] and entry["requires_consent"] and entry["risk"] == "high", "as strict as its photo step"
    assert entry["parameters_schema"]["required"] == ["mode"]

    missing = await api.post(URL, json=body(skill_id))
    assert missing.status_code == 422 and missing.json()["detail"]["errors"][0]["field"] == "parameters"
    wrong = await api.post(URL, json=body(skill_id, parameters={"mode": "purple"}))
    assert wrong.status_code == 422 and "step 1" in wrong.json()["detail"]["errors"][0]["message"]
    assert (await api.post(URL, json=body(skill_id, parameters={"mode": "warm"}))).status_code == 201


@pytest.mark.parametrize(
    ("steps", "reason"),
    [
        ([LIGHTS, {"id": "tidy", "say": "Tidy up"}], "Step 2 (Tidy up) is written in words"),
        ([{**LIGHTS, "checkpoint": "Bright enough?"}, PHOTO], "stops to ask you"),
        (
            [LIGHTS, {**PHOTO, "with": {"lens": {"$ref": {"task": "lights", "path": "/x"}}}}],
            "Step 2 (Take a picture) uses the result of an earlier step",
        ),
        ([{"id": "bad", "do": "danger.exec"}], "danger.exec"),
    ],
)
async def test_a_skill_that_cannot_be_checked_in_advance_is_refused_with_the_step(api, skills, steps, reason) -> None:
    skill_id = await store(skills, *steps)
    listed = {c["id"]: c for c in (await api.get(f"{URL}/capabilities")).json()["capabilities"]}
    entry = listed[f"skill.{skill_id}"]
    assert not entry["schedulable"] and reason in entry["blocked_reason"]
    refused = await api.post(URL, json=body(skill_id))
    assert refused.status_code == 422 and refused.json()["detail"]["errors"][0]["field"] == "capability"


async def test_the_steps_run_one_after_another_as_scheduled_tasks(api, skills, scheduler, tm, session_factory) -> None:
    skill_id = await store(skills, {**LIGHTS, "after": ["job"]}, {"id": "job", "do": "server.job", "after": []})
    made = await api.post(URL, json=body(skill_id))
    assert made.status_code == 201 and not made.json()["requires_consent"]
    await due(session_factory, made.json()["id"])
    await tick(scheduler)
    assert [spec.capability for spec, _ in tm.runs] == ["server.job", "lights.on"], "in the order they wait for"
    assert len({spec.id for spec, _ in tm.runs}) == 2
    for (spec, ctx), device in zip(tm.runs, ["server", DEV], strict=True):
        assert ctx.origin is Origin.SCHEDULED and not ctx.pre_approved
        assert spec.preferred_device == device and ctx.metadata == {"allowed_devices": [device]}
        assert spec.metadata["schedule_id"] == made.json()["id"]
    assert (await load(session_factory, made.json()["id"])).last_run_status == "ok"
    (run,) = await skills.runs(USER)
    assert (run.status, run.skill_id, run.current_step) == ("completed", skill_id, 2)


async def test_a_failure_ends_the_run_unless_the_step_lets_it_go_on(
    api, skills, scheduler, tm, session_factory
) -> None:
    async def run(spec: Any, context: Any, wait: bool = True) -> TaskResult:
        tm.runs.append((spec, context))
        bad = spec.capability == "server.job"
        return TaskResult(task_id="t", success=not bad, error="no disk" if bad else None)

    tm.run = run
    job = {"id": "job", "do": "server.job"}
    for name, step, ran in (("Stops", job, 1), ("Goes on", {**job, "on_failure": "continue"}, 2)):
        tm.runs.clear()
        made = await api.post(URL, json=body(await store(skills, step, LIGHTS, name=name)))
        await due(session_factory, made.json()["id"])
        await tick(scheduler)
        assert len(tm.runs) == ran, name
        row = await load(session_factory, made.json()["id"])
        assert (row.last_run_status, row.last_run_error) == ("failed", "Step 1 (server.job): no disk")
    assert {r.status for r in await skills.runs(USER)} == {"failed"}


async def test_an_approval_covers_the_steps_and_ends_when_they_change(
    api, skills, scheduler, tm, session_factory
) -> None:
    skill_id = await store(skills, PHOTO)
    made = (await api.post(URL, json=body(skill_id))).json()
    assert made["requires_consent"] and made["parameters"][STEPS_KEY] == [{"do": "camera.snap"}]
    await due(session_factory, made["id"])
    await tick(scheduler)
    assert tm.runs == [] and (await load(session_factory, made["id"])).last_run_status == "skipped_no_consent"

    assert (await api.post(f"{URL}/{made['id']}/consent")).json()["consent"]["active"]
    draft = {"name": "Evening", "description": "Gets it ready"}
    await skills.update(USER, skill_id, SkillDraft.model_validate({**draft, "steps": [{**PHOTO, "say": "Photo"}]}))
    await due(session_factory, made["id"])
    await tick(scheduler)
    assert [ctx.pre_approved for _, ctx in tm.runs] == [True], "another label is not another action"

    changed = {**PHOTO, "with": {"lens": "wide"}}
    await skills.update(USER, skill_id, SkillDraft.model_validate({**draft, "steps": [changed]}))
    await due(session_factory, made["id"])
    await tick(scheduler)
    assert len(tm.runs) == 1, "the new step was never approved"
    row = await load(session_factory, made["id"])
    assert row.last_run_status == "skipped_no_consent"
    assert row.parameters[STEPS_KEY] == [{"do": "camera.snap", "with": {"lens": "wide"}}], "what is approved next"
    assert (await api.post(f"{URL}/{made['id']}/consent")).status_code == 200
    await due(session_factory, made["id"])
    await tick(scheduler)
    assert tm.runs[-1][0].parameters == {"lens": "wide"}


async def test_a_deleted_or_switched_off_skill_runs_nothing(api, skills, scheduler, tm, session_factory) -> None:
    skill_id = await store(skills, LIGHTS)
    made = (await api.post(URL, json=body(skill_id))).json()
    await skills.set_enabled(USER, skill_id, False)
    assert (await api.post(f"{URL}/{made['id']}/run")).status_code == 503
    await skills.delete(USER, skill_id)
    await due(session_factory, made["id"])
    await tick(scheduler)
    row = await load(session_factory, made["id"])
    assert tm.runs == [] and row.last_run_status == "failed" and "not found" in row.last_run_error


async def test_two_devices_are_never_mixed(api, skills, router, devices) -> None:
    router.index["camera.snap"] = _entry("camera.snap", device="dev-2")
    devices.online.add("dev-2")
    skill_id = await store(skills, LIGHTS, PHOTO)
    refused = await api.post(URL, json=body(skill_id))
    assert refused.status_code == 422 and refused.json()["detail"]["errors"][0]["field"] == "target_device_id"


@pytest.mark.parametrize("capability", ["lights.on", "skill"])
async def test_an_action_whose_device_is_away_waits_for_it(
    api, skills, scheduler, tm, router, devices, session_factory, capability
) -> None:
    """The real index lists only connected devices, so an absent one used to read as "no longer available": lost."""
    if capability == "skill":
        made = await api.post(URL, json=body(await store(skills, LIGHTS)))
        schedule_id = made.json()["id"]
    else:
        schedule_id = await make_row(
            session_factory, capability=capability, parameters={"level": 1}, executor="device_executor"
        )
    entry = router.index.pop("lights.on")
    devices.online.clear()
    await due(session_factory, schedule_id)
    await tick(scheduler)
    row = await load(session_factory, schedule_id)
    assert tm.runs == [] and row.last_run_status == "device_offline" and row.next_fire_at is not None

    router.index["lights.on"] = entry
    devices.online.add(DEV)
    await tick(scheduler)
    assert [spec.capability for spec, _ in tm.runs] == ["lights.on"], "it ran when the device came back"


async def test_the_user_is_told_how_a_scheduled_skill_ended(api, skills, scheduler, tm, session_factory) -> None:
    told: list[tuple[str, str, str, dict[str, Any]]] = []
    failing = False

    class Notifier:
        async def notify(self, user_id: str, title: str, text: str, data: dict[str, Any]) -> None:
            told.append((user_id, title, text, data))

    async def run(spec: Any, context: Any, wait: bool = True) -> TaskResult:
        return TaskResult(task_id="t", success=not failing, error="secret page text" if failing else None)

    scheduler.notifier, tm.run = Notifier(), run
    schedule_id = (await api.post(URL, json=body(await store(skills, LIGHTS)))).json()["id"]

    async def fire() -> None:
        await due(session_factory, schedule_id)
        await tick(scheduler)

    await fire()
    await fire()
    assert [(user, title, data["event"]) for user, title, _, data in told] == [(USER, "Evening", "finished")], (
        "the same end again within minutes is not announced"
    )
    failing = True
    await fire()
    assert told[-1][3] == {"type": "schedule", "schedule_id": schedule_id, "event": "failed"}
    assert "secret" not in told[-1][2], "a step's own error stays in the history"
    async with session_factory() as s:
        row = await s.get(type(await load(session_factory, schedule_id)), schedule_id)
        row.last_run_at = datetime.now(UTC) - timedelta(hours=1)
        await s.commit()
    await fire()
    assert len(told) == 3, "an hour later it is news again"


async def test_a_plain_action_is_not_announced_and_a_broken_notifier_changes_nothing(
    api, skills, scheduler, session_factory
) -> None:
    calls: list[str] = []

    class Broken:
        async def notify(self, user_id: str, title: str, text: str, data: dict[str, Any]) -> None:
            calls.append(title)
            raise RuntimeError("push is down")

    scheduler.notifier = Broken()
    plain = await make_row(session_factory, capability="lights.on", parameters={"level": 7}, title="Plain")
    await tick(scheduler)
    assert (await load(session_factory, plain)).last_run_status == "ok" and calls == []
    skill = (await api.post(URL, json=body(await store(skills, LIGHTS)))).json()["id"]
    await due(session_factory, skill)
    await tick(scheduler)
    assert (await load(session_factory, skill)).last_run_status == "ok" and calls == ["Evening"]
