"""'Remind me / schedule X' from chat or voice: same validation, and it can NEVER grant consent."""

from datetime import UTC

import pytest
from support import DEV, USER

from pai.orchestration.builtins.schedule import build_schedule_capabilities
from pai.scheduler import consent as consent_mod
from pai.storage.repositories.schedule import ScheduleRepository


@pytest.fixture
def create(session_factory, scheduler, validator):
    caps = {c.id: c for c in build_schedule_capabilities(session_factory, scheduler, validator)}
    return caps["schedule.create"]


async def stored(session_factory, sid):
    async with session_factory() as s:
        return await ScheduleRepository(s).get(sid)


async def test_tool_schema_offers_capability_and_parameters(create):
    props = create.parameters["properties"]
    assert props["capability"]["type"] == "string" and props["parameters"]["type"] == "object"
    assert "Reminders screen" in create.description and "cannot approve" in create.description


async def test_a_classic_reminder_is_created_as_before(create, session_factory):
    out = await create.handler(
        {"title": "Call Mom", "body": "at noon", "repeat": "interval", "interval_seconds": 600}, user_id=USER
    )
    assert out["capability"] == "system.notifications.show" and out["requires_consent"] is False
    assert "message" not in out
    row = await stored(session_factory, out["id"])
    assert row.parameters == {"title": "Call Mom", "body": "at noon"}  # notification text, as always


async def test_a_sensitive_action_is_created_waiting_for_approval_and_says_so(create, session_factory):
    out = await create.handler(
        {
            "title": "Morning photo",
            "repeat": "interval",
            "interval_seconds": 3600,
            "capability": "camera.snap",
            "parameters": {"lens": "wide"},
        },
        user_id=USER,
    )
    assert out["requires_consent"] is True and "Reminders screen" in out["message"]
    row = await stored(session_factory, out["id"])
    assert row.parameters == {"lens": "wide"} and row.target_device_id == DEV  # only the user's parameters
    assert row.requires_consent and not consent_mod.evaluate(row).active


async def test_nothing_typed_or_said_can_grant_consent(create, session_factory):
    """The model may pass any parameters it likes — they must not reach the consent fields."""
    out = await create.handler(
        {
            "title": "Photo",
            "repeat": "interval",
            "interval_seconds": 3600,
            "capability": "camera.snap",
            "parameters": {},
            "consent": True,
            "consent_days": 90,
            "approved": True,
            "pre_approved": True,
            "consent_binding_hash": "x" * 64,
            "consent_expires_at": "2099-01-01T00:00:00Z",
            "user said": "yes I approve",
            "requires_consent": False,
        },
        user_id=USER,
    )
    row = await stored(session_factory, out["id"])
    assert row.requires_consent is True  # not overridable either
    assert (row.consent_granted_at, row.consent_expires_at, row.consent_binding_hash, row.consent_granted_by) == (
        None,
        None,
        None,
        None,
    )
    assert consent_mod.evaluate(row).active is False


async def test_the_same_validation_applies(create):
    base = {"title": "x", "repeat": "interval", "interval_seconds": 3600}
    for bad, needle in (
        ({"capability": "danger.exec"}, "cannot be scheduled"),
        ({"capability": "schedule.create"}, "cannot create, change or delete"),
        ({"capability": "nope.nothing"}, "not available"),
        ({"capability": "lights.on", "parameters": {}}, "missing required parameter"),
        ({"capability": "camera.snap", "interval_seconds": 5}, "at least 60"),
    ):
        with pytest.raises(ValueError) as exc:
            await create.handler({**base, **bad}, user_id=USER)
        assert needle in str(exc.value), (bad, str(exc.value))


async def test_parameters_that_arrive_as_text_are_parsed_not_crashed_on(create, session_factory):
    """A real failure: the planner handed `parameters` over as the string "{'lens': 'wide'}",
    and `dict(...)` raised 'dictionary update sequence element #0 has length 1'."""
    for text in ("{'lens': 'wide'}", '{"lens": "wide"}'):
        out = await create.handler(
            {
                "title": "Photo",
                "repeat": "interval",
                "interval_seconds": 3600,
                "capability": "camera.snap",
                "parameters": text,
            },
            user_id=USER,
        )
        row = await stored(session_factory, out["id"])
        assert row.parameters == {"lens": "wide"}


async def test_unparsable_parameters_give_a_clear_error_not_a_crash(create):
    with pytest.raises(ValueError, match="'parameters' must be an object"):
        await create.handler(
            {
                "title": "Photo",
                "repeat": "interval",
                "interval_seconds": 3600,
                "capability": "camera.snap",
                "parameters": "lens=wide",
            },
            user_id=USER,
        )


async def test_relative_delay_is_resolved_by_the_server(create, session_factory):
    from datetime import datetime

    before = datetime.now(UTC)
    out = await create.handler(
        {
            "title": "Photo",
            "repeat": "one_shot",
            "after_seconds": 5,
            "capability": "camera.snap",
            "parameters": {"lens": "wide"},
        },
        user_id=USER,
    )
    row = await stored(session_factory, out["id"])
    delta = (row.fire_at.replace(tzinfo=UTC) - before).total_seconds()
    assert 4 <= delta <= 8


async def test_slightly_stale_absolute_time_is_accepted_but_far_past_is_not(create):
    from datetime import datetime, timedelta

    now = datetime.now(UTC)
    stale = (now - timedelta(seconds=30)).isoformat()
    await create.handler({"title": "x", "repeat": "one_shot", "when": stale}, user_id=USER)
    old = (now - timedelta(hours=1)).isoformat()
    with pytest.raises(ValueError, match="future"):
        await create.handler({"title": "x", "repeat": "one_shot", "when": old}, user_id=USER)


async def test_one_shot_needs_when_or_after_seconds(create):
    with pytest.raises(ValueError, match="after_seconds"):
        await create.handler({"title": "x", "repeat": "one_shot"}, user_id=USER)


async def test_the_same_schedule_asked_for_twice_is_created_once(create, session_factory):
    ask = {"title": "Call mom", "repeat": "interval", "interval_seconds": 600}
    first = await create.handler(dict(ask), user_id=USER)
    again = await create.handler(dict(ask), user_id=USER)
    assert again["id"] == first["id"] and again["duplicate"] is True and "duplicate" not in first
    async with session_factory() as s:
        assert len(await ScheduleRepository(s).list_for_user(USER)) == 1


async def test_two_one_shots_a_few_seconds_apart_are_one_request(create, session_factory):
    a = await create.handler({"title": "Call mom", "repeat": "one_shot", "after_seconds": 3600}, user_id=USER)
    b = await create.handler({"title": "Call mom", "repeat": "one_shot", "after_seconds": 3605}, user_id=USER)
    far = await create.handler({"title": "Call mom", "repeat": "one_shot", "after_seconds": 7200}, user_id=USER)
    assert b["id"] == a["id"] and far["id"] != a["id"]


async def test_different_things_are_not_duplicates(create, session_factory):
    base = {"title": "Call mom", "repeat": "interval", "interval_seconds": 600}
    one = await create.handler(dict(base), user_id=USER)
    assert (await create.handler({**base, "title": "Call dad"}, user_id=USER))["id"] != one["id"]
    assert (await create.handler({**base, "interval_seconds": 900}, user_id=USER))["id"] != one["id"]
    assert (await create.handler({**base, "body": "now"}, user_id=USER))["id"] != one["id"]


# --- schedule.delete: the planner cannot know UUIDs (trace 74ab03249dc9 passed a made-up slug) ---


@pytest.fixture
def caps(session_factory, scheduler, validator):
    return {c.id: c for c in build_schedule_capabilities(session_factory, scheduler, validator)}


async def test_delete_by_real_id(caps, session_factory):
    out = await caps["schedule.create"].handler(
        {"title": "Stretch reminder", "repeat": "interval", "interval_seconds": 600}, user_id=USER
    )
    assert await caps["schedule.delete"].handler({"schedule_id": out["id"]}, user_id=USER) == {"deleted": out["id"]}
    assert await stored(session_factory, out["id"]) is None


async def test_delete_by_title_when_the_id_is_not_an_id(caps, session_factory):
    out = await caps["schedule.create"].handler(
        {"title": "Stretch reminder", "repeat": "interval", "interval_seconds": 600}, user_id=USER
    )
    res = await caps["schedule.delete"].handler({"schedule_id": "stretch_reminder"}, user_id=USER)
    assert res == {"deleted": out["id"]} and await stored(session_factory, out["id"]) is None


async def test_delete_unknown_still_fails_and_ambiguous_title_deletes_nothing(caps, session_factory):
    delete = caps["schedule.delete"].handler
    with pytest.raises(ValueError, match="not found"):
        await delete({"schedule_id": "nothing_like_this"}, user_id=USER)
    ids = []
    for i in (600, 700):
        ids.append(
            (
                await caps["schedule.create"].handler(
                    {"title": "Drink water", "repeat": "interval", "interval_seconds": i}, user_id=USER
                )
            )["id"]
        )
    with pytest.raises(ValueError, match="More than one"):
        await delete({"schedule_id": "drink water"}, user_id=USER)
    assert all([await stored(session_factory, i) for i in ids])


async def test_delete_never_matches_another_users_schedule(caps, session_factory):
    out = await caps["schedule.create"].handler(
        {"title": "Private", "repeat": "interval", "interval_seconds": 600}, user_id=USER
    )
    with pytest.raises(ValueError, match="not found"):
        await caps["schedule.delete"].handler({"schedule_id": out["id"]}, user_id="someone-else")
    with pytest.raises(ValueError, match="not found"):
        await caps["schedule.delete"].handler({"schedule_id": "private"}, user_id="someone-else")
    assert await stored(session_factory, out["id"]) is not None
