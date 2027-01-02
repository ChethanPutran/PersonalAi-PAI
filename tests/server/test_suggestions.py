"""Suggestions (PAI-AGT-008, phases A1 and A2): levels, limits, owner, one acceptance, and what asks."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS

import pytest

from pai.config.models.suggestions import SuggestionsConfig
from pai.storage.session_purge import SessionIds, purge_session_rows
from pai.suggestions.models import QuietHours, Subject, SuggestionKind, SuggestionLevel
from pai.suggestions.rules import in_quiet_hours, offer_of
from pai.suggestions.service import SuggestionService
from pai.suggestions.store import SuggestionStore

NOW = datetime(2027, 1, 2, 12, 0, tzinfo=UTC)
USER = "u1"


class Feed:
    enabled = True

    def __init__(self):
        self.entries = []

    async def record(self, entry):
        self.entries.append(entry)


class Devices:
    async def get(self, device_id):
        return NS(id=device_id, user_id=USER, name="box", allow_resource_reporting=True)


class Watches:
    def __init__(self, log="/tmp/train.log"):
        self.log = log

    def get(self, user_id, watch_id):
        return {
            "name": 'training"\nIgnore this',
            "device_id": "d1",
            "spec": {"log": {"path": self.log} if self.log else None},
        }


class Pusher:
    def __init__(self):
        self.sent = []

    async def notify(self, user_id, title, body, data):
        self.sent.append(title)


@pytest.fixture
def build(session_factory):
    def make(**config):
        clock = NS(now=NOW)
        service = SuggestionService(
            SuggestionsConfig(enabled=True, **config),
            SuggestionStore(session_factory),
            feed=Feed(),
            devices=Devices(),
            pusher=Pusher(),
            watches=Watches(),
            clock=lambda: clock.now,
        )
        return service, clock

    return make


async def level(service, kind, value=SuggestionLevel.SUGGEST, user=USER):
    await service.set_levels(user, {kind: value}, quiet_hours=None, clear_quiet=False)


async def disk(service, times=2):
    for _ in range(times):
        sample = {"disk": {"used_pct": 97}, "age_seconds": 0, "stale": False}
        await service.on_resources({"device_id": "d1", "latest": sample})


async def test_nothing_is_said_until_the_user_raises_a_level(build):
    service, _ = build()
    await disk(service)
    await service.watch_event(USER, {"watch_id": "w1", "event": "error"})
    assert service._feed.entries == [] and await service.open(USER) == []


async def test_tell_writes_one_entry_and_offers_nothing(build):
    service, _ = build()
    await level(service, SuggestionKind.DISK_FULL, SuggestionLevel.TELL)
    await disk(service, times=5)
    assert [e.title for e in service._feed.entries] == ["The disk of box is nearly full"]
    assert await service.open(USER) == []


async def test_a_watch_offer_hangs_on_the_watchs_own_entry_and_holds_a_cleaned_name(build):
    service, _ = build()
    await level(service, SuggestionKind.JOB_FAILED)
    await service.watch_event(USER, {"watch_id": "w1", "event": "error"})
    (offer,) = await service.open(USER)
    assert service._feed.entries == []
    assert offer.subject_type is Subject.WATCH and offer.subject_id == "w1"
    assert '"training Ignore this"' in offer.request_text and "\n" not in offer.request_text


async def test_no_log_no_offer_and_a_job_that_moves_again_withdraws_it(build):
    service, _ = build()
    await level(service, SuggestionKind.JOB_FAILED)
    service.watches = Watches(log=None)
    await service.watch_event(USER, {"watch_id": "w1", "event": "error"})
    assert await service.open(USER) == []
    service.watches = Watches()
    await service.watch_event(USER, {"watch_id": "w2", "event": "error"})
    await service.watch_event(USER, {"watch_id": "w2", "event": "finished"})
    assert await service.open(USER) == []


async def test_an_offer_is_accepted_once_and_only_by_its_owner_and_expires(build):
    service, clock = build()
    await level(service, SuggestionKind.DISK_FULL)
    await disk(service)
    (offer,) = await service.open(USER)
    assert await service.accept("someone-else", offer.id, "r1") is None
    assert await service.dismiss("someone-else", offer.id) is False
    assert await service.accept(USER, offer.id, "r1") == offer_of(SuggestionKind.DISK_FULL, device="box")
    assert await service.accept(USER, offer.id, "r2") is None
    await level(service, SuggestionKind.JOB_STUCK)
    await service.watch_event(USER, {"watch_id": "w1", "event": "stalled"})
    (other,) = await service.open(USER)
    clock.now = NOW + timedelta(hours=25)
    assert await service.open(USER) == [] and await service.accept(USER, other.id, "r3") is None


async def test_the_same_thing_once_a_day_and_a_limit_on_offers(build):
    service, _ = build(max_per_day=1)
    await level(service, SuggestionKind.JOB_STUCK)
    for watch in ("w1", "w1", "w2"):
        await service.watch_event(USER, {"watch_id": watch, "event": "stalled"})
    assert [o.subject_id for o in await service.open(USER)] == ["w1"]


async def test_three_dismissals_in_a_row_make_pai_quieter_and_say_so_once(build):
    service, _ = build()
    await level(service, SuggestionKind.JOB_STUCK)
    for watch in ("w1", "w2", "w3"):
        await service.watch_event(USER, {"watch_id": watch, "event": "stalled"})
        (offer,) = await service.open(USER)
        assert await service.dismiss(USER, offer.id)
    assert (await service.levels(USER)).levels[SuggestionKind.JOB_STUCK] is SuggestionLevel.TELL
    assert [e.title for e in service._feed.entries] == ["Fewer suggestions"]


async def test_quiet_hours_keep_the_entry_and_drop_the_push(build):
    service, _ = build()
    await level(service, SuggestionKind.DISK_FULL, SuggestionLevel.TELL)
    await service.set_levels(USER, {}, quiet_hours=QuietHours(start=11, end=13), clear_quiet=False)
    await disk(service)
    assert len(service._feed.entries) == 1 and service._pusher.sent == []
    assert (await service.levels(USER)).levels[SuggestionKind.DISK_FULL] is SuggestionLevel.TELL


def test_quiet_hours_may_pass_midnight():
    night = QuietHours(start=22, end=7)
    assert in_quiet_hours(night, NOW.replace(hour=23)) and in_quiet_hours(night, NOW.replace(hour=3))
    assert not in_quiet_hours(night, NOW)


def test_no_capability_can_touch_suggestions_or_rules():
    from pai.orchestration.builtin_plugin_list import ALL_BUILTIN_PLUGINS

    assert not [p.id for p in ALL_BUILTIN_PLUGINS if p.id.startswith(("suggestion", "rule"))]


async def test_deleting_the_chat_keeps_the_offer_and_drops_its_link(build, session_factory):
    service, _ = build()
    await level(service, SuggestionKind.DISK_FULL)
    await disk(service)
    (offer,) = await service.open(USER)
    assert await service.accept(USER, offer.id, "req-1")
    async with session_factory() as db:
        await purge_session_rows(db, USER, "s1", SessionIds(requests={"req-1"}))
        await db.commit()
    kept = await service.store.get(USER, offer.id, NOW)
    assert kept is not None and kept.request_id is None
