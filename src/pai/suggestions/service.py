"""Turns what the server already knows into a notice or an offer (PAI-AGT-008 5.1).

Code picks the kind and the words from a fixed list. No model reads an event, and no text of a log, error or result
is ever part of a title or an offer.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from loguru import logger

from pai.config.models.suggestions import SuggestionsConfig
from pai.devices.resource_summary import summarize_resources
from pai.event_bus.events import EventType
from pai.notifications.feed import NewNotification, NotificationKind, NotificationLevel, SubjectType
from pai.suggestions.models import (
    ChangedBy,
    LevelSettings,
    QuietHours,
    Subject,
    Suggestion,
    SuggestionKind,
    SuggestionLevel,
    SuggestionState,
)
from pai.suggestions.rules import clean, in_quiet_hours, offer_of, title_of
from pai.suggestions.store import SuggestionStore
from pai_bus import Event

_WATCH_KINDS = {"error": SuggestionKind.JOB_FAILED, "stalled": SuggestionKind.JOB_STUCK}
_STOPPED_PLANS = ("interrupted", "failed")
_RECENT_PLAN = timedelta(hours=24)
_DISK_REPORTS = 2  # above the limit this many times in a row
_FEED_BODY_CHARS = 400  # the column
_QUIETED = "PAI will only tell you about this from now on. You can change it in Settings."


class Feed(Protocol):
    @property
    def enabled(self) -> bool: ...

    async def record(self, entry: NewNotification) -> Any: ...


class Pusher(Protocol):
    async def notify(self, user_id: str, title: str, body: str, data: dict[str, Any]) -> None: ...


class Subscriber(Protocol):
    async def subscribe(self, event_type: Any, handler: Callable[[Event], Awaitable[None]]) -> str: ...

    async def unsubscribe(self, subscription_id: str) -> bool: ...


class SuggestionService:
    def __init__(
        self,
        config: SuggestionsConfig,
        store: SuggestionStore,
        *,
        feed: Feed,
        devices: Any,  # DeviceManager: get(id) and list_devices(user)
        pusher: Pusher | None = None,
        watches: Any = None,  # WatchService
        plans: Any = None,  # PlanRepository
        timezone_of: Callable[[str], Awaitable[str | None]] | None = None,
        default_timezone: str = "UTC",
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.config = config
        self.store = store
        self._feed, self._devices, self._pusher = feed, devices, pusher
        self.watches, self.plans = watches, plans
        self._timezone_of, self._default_timezone = timezone_of, default_timezone
        self._clock = clock
        self._disk_high: dict[str, int] = {}
        self._subs: list[str] = []
        self._bus: Subscriber | None = None

    @property
    def enabled(self) -> bool:
        return self.config.enabled and self._feed.enabled

    def use_timezones(self, timezone_of: Callable[[str], Awaitable[str | None]]) -> None:
        """Where a user's time zone is read, for quiet hours."""
        self._timezone_of = timezone_of

    def apply_config(self, config: SuggestionsConfig) -> None:
        self.config = config

    async def start(self, bus: Subscriber) -> None:
        self._bus = bus
        for event in (EventType.DEVICE_RESOURCES, EventType.DEVICE_CONNECTED):
            self._subs.append(await bus.subscribe(event.value, self._on_event))

    async def stop(self) -> None:
        if self._bus is not None:
            for sub in self._subs:
                await self._bus.unsubscribe(sub)
        self._subs.clear()

    # ------------------------------------------------------------------ sources
    async def _on_event(self, event: Event) -> None:
        if not self.enabled:
            return
        name = getattr(event.event_type, "value", str(event.event_type))
        try:
            if name == EventType.DEVICE_RESOURCES.value:
                await self.on_resources(event.data or {})
            else:
                await self.on_connected(event.data or {})
        except Exception as exc:  # noqa: BLE001 - a notice must never break the bus
            logger.warning("suggestions: {} failed: {}", name, exc)

    async def on_resources(self, data: Mapping[str, Any]) -> None:
        device_id = str(data.get("device_id") or "")
        device = await self._devices.get(device_id) if device_id else None
        if device is None:
            return
        seen = summarize_resources(device_id, bool(device.allow_resource_reporting), data.get("latest"))
        if seen.disk_used_pct is None or seen.disk_used_pct < self.config.disk_pct:
            self._disk_high.pop(device_id, None)
            return
        self._disk_high[device_id] = self._disk_high.get(device_id, 0) + 1
        if self._disk_high[device_id] == _DISK_REPORTS:
            await self.happened(
                str(device.user_id),
                SuggestionKind.DISK_FULL,
                Subject.DEVICE,
                device_id,
                device=str(device.name),
            )

    async def on_connected(self, data: Mapping[str, Any]) -> None:
        user_id, device_id = str(data.get("user_id") or ""), str(data.get("device_id") or "")
        if not user_id or not device_id or self.plans is None:
            return
        if not await self._stopped_work(user_id, device_id):
            return
        device = await self._devices.get(device_id)
        name = str(device.name) if device is not None else ""
        await self.happened(user_id, SuggestionKind.WORK_WAITING, Subject.DEVICE, device_id, device=name)

    async def _stopped_work(self, user_id: str, device_id: str) -> bool:
        since = self._clock() - _RECENT_PLAN
        for status in _STOPPED_PLANS:
            for plan in await self.plans.list_recent(user_id, status=status, limit=20):
                when = plan.get("updated_at") or plan.get("created_at")
                if when is None or (when if when.tzinfo else when.replace(tzinfo=UTC)) < since:
                    continue
                if any(step.get("preferred_device") == device_id for step in plan.get("tasks") or []):
                    return True
        return False

    async def watch_event(self, user_id: str, data: Mapping[str, Any]) -> None:
        """A push about a watch is going out. Never raises: the push matters more than the offer."""
        watch_id = str(data.get("watch_id") or "")
        if not self.enabled or not watch_id or self.watches is None:
            return
        try:
            kind = _WATCH_KINDS.get(str(data.get("event") or ""))
            if kind is None:
                await self.store.withdraw(user_id, watch_id)  # it moves again, or it ended well
                return
            watch = self.watches.get(user_id, watch_id)
            device = await self._devices.get(watch["device_id"])
            spec = watch.get("spec") or {}
            await self.happened(
                user_id,
                kind,
                Subject.WATCH,
                watch_id,
                name=str(watch["name"]),
                device=str(device.name) if device is not None else "",
                # "look at the log" needs a log; without one the watch's own notice is all there is
                offer=kind is not SuggestionKind.JOB_FAILED or bool(spec.get("log")),
                already_in_feed=True,
            )
        except Exception as exc:  # noqa: BLE001 - see the docstring
            logger.warning("suggestions: watch {} failed: {}", watch_id, exc)

    # ------------------------------------------------------------------ one event
    async def happened(
        self,
        user_id: str,
        kind: SuggestionKind,
        subject_type: Subject,
        subject_id: str,
        *,
        name: str = "",
        device: str = "",
        offer: bool = True,
        already_in_feed: bool = False,
    ) -> Suggestion | None:
        """Apply the user's level and the limits; None when PAI stays quiet.

        ``already_in_feed``: the server recorded an entry about this; an offer hangs on that one, never a second."""
        level = (await self.store.settings(user_id)).levels[kind]
        if level is SuggestionLevel.OFF:
            return None
        now = self._clock()
        if await self.store.told_since(user_id, kind, subject_id, now - timedelta(hours=self.config.repeat_hours)):
            return None
        text = offer_of(kind, name=name, device=device) if offer and level is SuggestionLevel.SUGGEST else ""
        if text and await self.store.offers_since(user_id, now - timedelta(days=1)) >= self.config.max_per_day:
            text = ""
        if already_in_feed and not text:
            return None
        title = title_of(kind, name=name, device=device)
        stored = await self.store.add(
            user_id,
            kind=kind,
            subject_type=subject_type,
            subject_id=subject_id,
            title=title,
            request_text=text,
            now=now,
            expires=timedelta(hours=self.config.expire_hours),
            keep=timedelta(days=self.config.keep_days),
        )
        if not already_in_feed:
            await self._tell(user_id, title, text, subject_type, subject_id)
        return stored

    async def _tell(self, user_id: str, title: str, offer: str, subject_type: Subject, subject_id: str) -> None:
        body = offer or "Nothing has been done about it"
        await self._feed.record(
            NewNotification(
                user_id=user_id,
                kind=NotificationKind.SUGGESTION,
                level=NotificationLevel.ATTENTION,
                title=title,
                body=clean_body(body),
                subject_type=SubjectType(subject_type.value),
                subject_id=subject_id,
            )
        )
        if self._pusher is not None and not await self._quiet(user_id):
            await self._pusher.notify(user_id, title, clean_body(body), {"type": "suggestion"})

    async def _quiet(self, user_id: str) -> bool:
        quiet = (await self.store.settings(user_id)).quiet_hours
        if quiet is None:
            return False
        name = (await self._timezone_of(user_id) if self._timezone_of else None) or self._default_timezone
        try:
            zone = ZoneInfo(name)
        except (KeyError, ValueError):
            zone = ZoneInfo("UTC")
        return in_quiet_hours(quiet, self._clock().astimezone(zone))

    # ------------------------------------------------------------------ the user's answers
    async def open(self, user_id: str) -> list[Suggestion]:
        return await self.store.open(user_id, self._clock())

    async def dismiss(self, user_id: str, suggestion_id: str) -> bool:
        now = self._clock()
        found = await self.store.get(user_id, suggestion_id, now)
        if found is None or not await self.store.close(user_id, suggestion_id, SuggestionState.DISMISSED, now):
            return False
        wanted = self.config.dismissals_to_quiet
        answers = await self.store.last_answers(user_id, found.kind, wanted)
        level = (await self.store.settings(user_id)).levels[found.kind]
        if level is SuggestionLevel.SUGGEST and answers == [SuggestionState.DISMISSED] * wanted:
            await self.store.save(user_id, {found.kind: SuggestionLevel.TELL}, changed_by=ChangedBy.PAI, now=now)
            await self._tell(user_id, "Fewer suggestions", _QUIETED, found.subject_type, found.subject_id)
        return True

    async def accept(self, user_id: str, suggestion_id: str, request_id: str) -> str | None:
        """The text to run, once: None when it is not the user's open offer."""
        now = self._clock()
        found = await self.store.get(user_id, suggestion_id, now)
        if found is None or not found.request_text:
            return None
        if not await self.store.close(user_id, suggestion_id, SuggestionState.ACCEPTED, now, request_id=request_id):
            return None
        return found.request_text

    async def levels(self, user_id: str) -> LevelSettings:
        return await self.store.settings(user_id)

    async def set_levels(
        self,
        user_id: str,
        levels: dict[SuggestionKind, SuggestionLevel],
        *,
        quiet_hours: QuietHours | None,
        clear_quiet: bool,
    ) -> LevelSettings:
        await self.store.save(
            user_id,
            levels,
            quiet_hours=quiet_hours,
            clear_quiet=clear_quiet,
            changed_by=ChangedBy.USER,
            now=self._clock(),
        )
        return await self.store.settings(user_id)


def clean_body(text: str) -> str:
    """A feed body within the column."""
    return text if len(text) <= _FEED_BODY_CHARS else clean(text)
