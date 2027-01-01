"""The times of ``@at(...)`` and ``@every(...)``: what a script may write, and what a schedule gets (PAI-ORCH-045, 5.1).

One place knows the forms, so the check that tells the model about a wrong one and the compiler cannot disagree.
"""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, JsonValue

from pai.planning.schedule_checks import PAST_GRACE, local_time_text
from pai.planning.script.language import SCHEDULES
from pai.planning.script.models import ScriptClock

AT, EVERY = SCHEDULES
TIME_EXAMPLES = {
    EVERY: '@every("weekday 08:00"), "day 09:00", "Monday 09:00" or "2 hours"',
    AT: '@at("15:00"), "2026-12-16 09:30" or "in 10 minutes"',
}

#: In the order of a cron expression, where Sunday is 0.
_DAYS = ("sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday")
_GROUPS = {"day": "*", "weekday": "1-5", "weekend": "0,6"}
_SECONDS = {"minute": 60, "hour": 3_600, "day": 86_400}
_DAY = f"(?:{'|'.join(_DAYS)})"
_CLOCK = r"(?P<hour>\d{1,2}):(?P<minute>\d\d)"
_SPAN = r"(?P<count>\d+) (?P<unit>minute|hour|day)s?"
_AT_DELAY = re.compile(rf"in {_SPAN}", re.IGNORECASE)
_AT_TIME = re.compile(rf"(?:(?P<day>\d{{4}}-\d\d-\d\d|today|tomorrow|{_DAY}) )?{_CLOCK}", re.IGNORECASE)
_EVERY_SPAN = re.compile(_SPAN, re.IGNORECASE)
_EVERY_TIME = re.compile(rf"(?P<day>day|weekday|weekend|{_DAY}(?:\s*,\s*{_DAY})*) {_CLOCK}", re.IGNORECASE)
_FORMS = {AT: (_AT_DELAY, _AT_TIME), EVERY: (_EVERY_SPAN, _EVERY_TIME)}
_MAX_DELAY = timedelta(days=366)  # what `schedule.create` takes


class TimeMistake(ValueError):
    """A time no schedule can be made of. The text is for the model."""


class ScheduleTime(BaseModel):
    """The time parameters of ``schedule.create``."""

    model_config = ConfigDict(frozen=True)

    repeat: str
    timezone: str
    when: str | None = None
    after_seconds: int | None = None
    cron: str | None = None
    interval_seconds: int | None = None

    def parameters(self) -> dict[str, JsonValue]:
        """Only what this kind of schedule has."""
        return self.model_dump(exclude_none=True)


def is_time(name: str, text: str) -> bool:
    """Whether ``text`` is a form ``@at`` or ``@every`` takes."""
    return any(form.fullmatch(text.strip()) for form in _FORMS[name])


def other_form(name: str, text: str) -> str | None:
    """What to write when ``text`` is no time for ``@name`` but one for the other of the two: once, or again and again."""
    text = text.strip()
    if name == EVERY and is_time(AT, text):
        clock = re.search(_CLOCK, text)
        again = f'@every("day {clock[0]}")' if clock else f'@every("{text.removeprefix("in ")}")'
        return f'once is @at("{text}"), again and again is {again}'
    if name == AT and is_time(EVERY, text):
        clock = re.search(_CLOCK, text)
        once = f'@at("{clock[0]}")' if clock else f'@at("in {text}")'
        return f'once is {once}, again and again is @every("{text}")'
    return None


def schedule_time(name: str, when: JsonValue, tz: JsonValue, clock: ScriptClock) -> ScheduleTime:
    """What ``@name(when, tz=tz)`` means at the start of the plan. Raises ``TimeMistake``."""
    zone_name = clock.timezone if tz is None else str(tz)
    try:
        zone = ZoneInfo(zone_name)
    except (ZoneInfoNotFoundError, ValueError, OSError) as err:
        raise TimeMistake(f'"{zone_name}" is no time zone: write its name, as in tz="Asia/Tokyo"') from err
    text = str(when).strip()
    if name == EVERY:
        return _every(text, zone_name)
    if delay := _AT_DELAY.fullmatch(text):
        span = _span_of(delay)
        if timedelta(seconds=span) > _MAX_DELAY:
            raise TimeMistake("a time more than a year away cannot be scheduled")
        return ScheduleTime(repeat="one_shot", timezone=zone_name, after_seconds=span)
    moment = _moment(text, clock.start.astimezone(zone))
    if clock.start - moment > PAST_GRACE:
        now = local_time_text(clock.start, zone_name)
        raise TimeMistake(f'"{text}" is already over, it is {now}: write the next time that is meant')
    return ScheduleTime(repeat="one_shot", timezone=zone_name, when=moment.isoformat())


def _every(text: str, zone: str) -> ScheduleTime:
    if span := _EVERY_SPAN.fullmatch(text):
        return ScheduleTime(repeat="interval", timezone=zone, interval_seconds=_span_of(span))
    found = _EVERY_TIME.fullmatch(text)
    if found is None:
        raise _no_form(EVERY)
    clock = _clock_of(found)
    days = found["day"].lower()
    on = _GROUPS.get(days) or ",".join(
        str(number) for number in sorted({_DAYS.index(day.strip()) for day in days.split(",")})
    )
    return ScheduleTime(repeat="cron", timezone=zone, cron=f"{clock.minute} {clock.hour} * * {on}")


def _moment(text: str, now: datetime) -> datetime:
    """The time in the zone of ``now``. One without a day is the next one."""
    found = _AT_TIME.fullmatch(text)
    if found is None:  # worked out from the clock in the script
        try:
            moment = datetime.fromisoformat(text)
        except ValueError as err:
            raise _no_form(AT) from err
        return moment if moment.tzinfo is not None else moment.replace(tzinfo=now.tzinfo)
    clock = _clock_of(found)
    day = (found["day"] or "").lower()
    if day and day[0].isdigit():
        try:
            return datetime.combine(date.fromisoformat(day), clock, now.tzinfo)
        except ValueError as err:
            raise TimeMistake(f'"{day}" is no date') from err
    moment = datetime.combine(now.date(), clock, now.tzinfo)
    if day in _DAYS:
        moment += timedelta(days=(_DAYS.index(day) - moment.isoweekday()) % 7)
        return moment if moment > now else moment + timedelta(days=7)
    if day == "tomorrow" or (not day and moment <= now):
        moment += timedelta(days=1)
    return moment


def _clock_of(found: re.Match[str]) -> time:
    try:
        return time(int(found["hour"]), int(found["minute"]))
    except ValueError as err:
        raise TimeMistake(f'"{found["hour"]}:{found["minute"]}" is no time of the day') from err


def _span_of(found: re.Match[str]) -> int:
    seconds = int(found["count"]) * _SECONDS[found["unit"].lower()]
    if not seconds:
        raise TimeMistake("the time has to be at least 1 minute")
    return seconds


def _no_form(name: str) -> TimeMistake:
    return TimeMistake(f"@{name} needs a fixed time: {TIME_EXAMPLES[name]}")
