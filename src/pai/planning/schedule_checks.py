"""Checks a planned schedule against the clock and the request: a one-time reminder must lie ahead, and a request that
names no repetition gets a one-time schedule (ISS-0474).

Both are correction notes for ONE more planner call, not verdicts: `schedule.create` still refuses a time in the past,
and a repeating schedule the planner insists on is kept (the wording rule only knows English).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pai.planning.models import TaskSpec

SCHEDULE_CAPABILITY_ID = "schedule.create"
#: A time this little in the past only shows that planning was slow; `schedule.create` runs it at once.
PAST_GRACE = timedelta(seconds=120)


class ScheduleNote(StrEnum):
    """The words each note is recognised by in the next call's feedback, so it is given once."""

    IN_THE_PAST = "is already in the past"
    NOT_TOMORROW = "is not tomorrow"
    NOT_ASKED_TO_REPEAT = "repeats, but the request names no repetition"


# Doubtful wording counts as repeating ("in 3 days"): a missed note costs nothing new, a wrong one a planner call.
_REPEATS = re.compile(
    r"\b(?:every|everyday|each|daily|nightly|hourly|weekly|biweekly|fortnightly|monthly|quarterly|yearly|annual(?:ly)?"
    r"|\w*days|mornings|afternoons|evenings|nights|weekends|repeat\w*|recur\w*|regular(?:ly)?|routine|always|whenever"
    r"|periodic(?:ally)?|cron|interval|keep|twice|times|(?:once|\w+)\s+(?:a|an|per)\s+(?:minute|hour|day|week|month|year))\b",
    re.IGNORECASE,
)
# "tomorrow" as the time of the schedule, not as part of what it is about ("today about tomorrow's exam").
_TOMORROW = re.compile(r"\btomorrow\b(?!['\u2019]s)", re.IGNORECASE)
_OTHER_DAY = re.compile(
    r"\b(?:day after tomorrow|today|tonight|(?:mon|tues|wednes|thurs|fri|satur|sun)day)\b", re.IGNORECASE
)


def local_time_text(now: datetime, tz_name: str) -> str:
    """``now`` as the user's clock and calendar show it, with tomorrow's date (models miscount at the end of a month):
    "Wednesday 2026-12-30 00:25 (UTC+05:30), tomorrow is Thursday 2026-12-31"; "" for an unknown zone."""
    try:
        local = now.astimezone(ZoneInfo(tz_name))
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return ""
    offset = "UTC" if tz_name == "UTC" else f"UTC{local:%:z}"
    return f"{local:%A %Y-%m-%d %H:%M} ({offset}), tomorrow is {local + timedelta(days=1):%A %Y-%m-%d}"


SCHEDULE_CAPABILITY = "schedule.create"
#: what a model writes as ``repeat`` instead of one of its three values
_REPEAT_WORD = re.compile(r"daily|weekly|monthly|yearly|hourly|weekdays|every[ _]?\w+", re.IGNORECASE)
#: time parameter of schedule.create -> the ``repeat`` it belongs to
_REPEAT_OF_TIME = {"when": "one_shot", "after_seconds": "one_shot", "cron": "cron", "interval_seconds": "interval"}


def _planned_time(parameters: dict[str, Any], tz_name: str) -> datetime | None:
    """The clock time of a one-time schedule, or None when it has none that can be read here."""
    when = parameters.get("when")
    if parameters.get("repeat") != "one_shot" or parameters.get("after_seconds") is not None:
        return None
    if not isinstance(when, str):
        return None  # a reference to an earlier result: only known at run time
    try:
        planned = datetime.fromisoformat(when.replace("Z", "+00:00"))
        zone = ZoneInfo(str(parameters.get("timezone") or tz_name))
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None
    return planned if planned.tzinfo else planned.replace(tzinfo=zone)


def _next_same_time(planned: datetime, now: datetime, tz_name: str) -> datetime:
    """The next moment the user's clock shows the planned time of day."""
    zone = ZoneInfo(tz_name)
    clock = planned.astimezone(zone)
    today = now.astimezone(zone)
    candidate = clock.replace(year=today.year, month=today.month, day=today.day)
    return candidate if candidate > now else candidate + timedelta(days=1)


def _off_tomorrow(planned: datetime, now: datetime, tz_name: str) -> str:
    """Which date tomorrow is for the user, when ``planned`` falls on another day; else ""."""
    try:
        zone = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return ""
    tomorrow = now.astimezone(zone).date() + timedelta(days=1)
    clock = planned.astimezone(zone)
    if clock.date() == tomorrow:
        return ""
    right = clock.replace(year=tomorrow.year, month=tomorrow.month, day=tomorrow.day)
    return f"for the user tomorrow is {tomorrow:%A %Y-%m-%d}, so use {right.isoformat(timespec='seconds')}"


def with_repeat(capability: str, parameters: dict[str, Any]) -> dict[str, Any]:
    """The parameters of a ``schedule.create`` with the ``repeat`` its own time says, when the plan left it out.

    A delay or a clock time fires once, a cron expression is ``cron``: asking the user "one_shot, interval or cron?" about
    "remind me in 10 minutes" is a question about the tool, not about the request. Two kinds of time stay a question,
    except a word for repeating ("daily") next to a cron expression: both say the same."""
    repeat = parameters.get("repeat")
    if capability != SCHEDULE_CAPABILITY:
        return parameters
    if isinstance(repeat, str) and _REPEAT_WORD.fullmatch(repeat.strip()) and parameters.get("cron"):
        return {**parameters, "repeat": "cron"}
    if repeat:
        return parameters
    said = {kind for name, kind in _REPEAT_OF_TIME.items() if parameters.get(name) not in (None, "")}
    return {**parameters, "repeat": said.pop()} if len(said) == 1 else parameters


def schedule_note(
    tasks: Sequence[TaskSpec], *, goal: str, history: str, now: datetime, tz_name: str, told: Iterable[str] = ()
) -> str | None:
    """The correction for the first planned schedule that is off, or None. ``told``: the notes already given."""
    given = " ".join(told)
    wording = f"{goal}\n{history}"
    for task in tasks:
        if task.capability != SCHEDULE_CAPABILITY_ID:
            continue
        planned = _planned_time(task.parameters, tz_name)
        if planned and now - planned > PAST_GRACE and ScheduleNote.IN_THE_PAST not in given:
            clock = local_time_text(now, tz_name)
            if not clock:
                continue
            upcoming = _next_same_time(planned, now, tz_name).isoformat(timespec="seconds")
            return (
                f"Task {task.id}: 'when' {planned.isoformat(timespec='seconds')} {ScheduleNote.IN_THE_PAST}: for the user "
                f"it is {clock}. If the goal names no date, use {upcoming}."
            )
        if (
            planned
            and ScheduleNote.NOT_TOMORROW not in given
            and _TOMORROW.search(goal)
            and not _OTHER_DAY.search(goal)
            and (wrong := _off_tomorrow(planned, now, tz_name))
        ):
            return (
                f"Task {task.id}: 'when' {planned.isoformat(timespec='seconds')} {ScheduleNote.NOT_TOMORROW}: {wrong}."
            )
        if (
            task.parameters.get("repeat") in ("cron", "interval")
            and ScheduleNote.NOT_ASKED_TO_REPEAT not in given
            and wording.isascii()
            and not _REPEATS.search(wording)
        ):
            return (
                f"Task {task.id}: the schedule {ScheduleNote.NOT_ASKED_TO_REPEAT}. Use repeat 'one_shot' with 'when' "
                f"(the next time the user's clock shows it) or 'after_seconds'."
            )
    return None
