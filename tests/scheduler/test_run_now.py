""" "Run now": one run of an automation outside its timetable, with the same safety as a timed run."""

import asyncio
from datetime import UTC, datetime, timedelta

from support import DEV, OTHER_USER
from test_api import api  # noqa: F401 - the REST fixture
from test_firing import audit, load, make_row

from pai.common.enums.permission import Origin
from pai.security.audit.models import AuditEventType


def later() -> datetime:
    return datetime.now(UTC) + timedelta(hours=3)


async def drain(scheduler) -> None:
    if scheduler._bg:
        await asyncio.gather(*scheduler._bg)


async def test_a_free_action_runs_now_as_a_scheduled_run_and_keeps_its_timetable(
    api,
    scheduler,
    tm,
    session_factory,
    security,
):
    sid = await make_row(session_factory, capability="lights.on", parameters={"level": 7}, next_fire_at=later())
    before = (await load(session_factory, sid)).next_fire_at

    r = await api.post(f"/api/v1/schedules/{sid}/run")
    assert r.status_code == 202 and r.json()["outcome"] == "started"
    assert r.json()["request_id"].startswith(f"schedule:{sid}:manual:")
    await drain(scheduler)

    ((spec, ctx),) = tm.runs
    assert spec.capability == "lights.on" and spec.parameters == {"level": 7}
    assert spec.metadata["schedule_id"] == sid and spec.metadata["manual"] is True
    assert ctx.origin == Origin.SCHEDULED and ctx.pre_approved is False
    assert ctx.metadata == {"allowed_devices": [DEV]}
    row = await load(session_factory, sid)
    assert row.next_fire_at == before  # the timetable is untouched
    assert (row.last_run_status, row.last_task_id) == ("ok", "task-123")
    (event,) = audit(security, AuditEventType.SCHEDULE_RUN, sid)
    assert event.metadata["manual"] is True


async def test_an_action_that_needs_approval_runs_now_only_under_its_standing_consent(
    api,
    scheduler,
    tm,
    session_factory,
):
    no_consent = await make_row(session_factory, next_fire_at=later())  # camera.snap needs consent
    r = await api.post(f"/api/v1/schedules/{no_consent}/run")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "needs_approval"
    await drain(scheduler)
    assert tm.runs == []  # nothing ran, nothing was approved on the user's behalf
    assert (await load(session_factory, no_consent)).last_run_status is None

    approved = await make_row(session_factory, consent=True, next_fire_at=later())
    r = await api.post(f"/api/v1/schedules/{approved}/run")
    assert r.status_code == 202
    await drain(scheduler)
    ((_, ctx),) = tm.runs
    assert ctx.pre_approved is True and ctx.origin == Origin.SCHEDULED


async def test_an_offline_device_is_not_queued_and_a_second_run_waits_for_the_first(
    api,
    scheduler,
    tm,
    devices,
    session_factory,
):
    sid = await make_row(session_factory, capability="lights.on", parameters={"level": 1}, next_fire_at=later())
    devices.online.clear()
    r = await api.post(f"/api/v1/schedules/{sid}/run")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "device_offline"
    assert tm.runs == []

    devices.online.add(DEV)
    gate = asyncio.Event()
    original = tm.run

    async def slow_run(spec, context, wait=True):
        await gate.wait()
        return await original(spec, context, wait)

    tm.run = slow_run
    assert (await api.post(f"/api/v1/schedules/{sid}/run")).status_code == 202
    second = await api.post(f"/api/v1/schedules/{sid}/run")
    assert second.status_code == 409 and second.json()["detail"]["code"] == "already_running"
    gate.set()
    await drain(scheduler)
    assert (await api.post(f"/api/v1/schedules/{sid}/run")).status_code == 202  # free again once it ended
    await drain(scheduler)
    assert len(tm.runs) == 2


async def test_a_blocked_action_is_denied_and_recorded(api, scheduler, tm, session_factory):
    sid = await make_row(session_factory, capability="danger.exec", next_fire_at=later())
    r = await api.post(f"/api/v1/schedules/{sid}/run")
    assert r.status_code == 403 and r.json()["detail"]["code"] == "denied"
    assert tm.runs == []
    assert (await load(session_factory, sid)).last_run_status == "denied"


async def test_a_reminder_is_shown_now_on_its_connected_device(api, scheduler, tm, session_factory):
    sid = await make_row(
        session_factory, capability="system.notifications.show", title="Call Mom", body="at noon", next_fire_at=later()
    )
    r = await api.post(f"/api/v1/schedules/{sid}/run")
    assert r.status_code == 202 and r.json()["task_id"] == "notice-1"
    ((spec, kw),) = tm.created
    assert spec.parameters["title"] == "Call Mom" and kw["metadata"]["manual"] is True
    assert kw["device_id"] == DEV and tm.submitted == ["notice-1"]
    assert (await load(session_factory, sid)).last_run_status == "ok"


async def test_only_the_owner_can_run_it(api, tm, session_factory):
    sid = await make_row(session_factory, capability="lights.on", parameters={"level": 1}, next_fire_at=later())
    api.as_user(OTHER_USER)
    assert (await api.post(f"/api/v1/schedules/{sid}/run")).status_code == 403
    assert (await api.post("/api/v1/schedules/missing/run")).status_code == 404
    assert tm.runs == []
