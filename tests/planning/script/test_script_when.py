"""The times of ``@at`` and ``@every``: what each form means at a given moment, and what is refused."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from pai.planning.script.models import ScriptClock
from pai.planning.script.when import AT, EVERY, TimeMistake, is_time, other_form, schedule_time

#: Friday 2027-01-01, 09:30 in Kolkata and 13:00 in Tokyo.
CLOCK = ScriptClock(start=datetime(2027, 1, 1, 4, 0, tzinfo=UTC), timezone="Asia/Kolkata")
#: Saturday 31 October 2026, 17:00 in New York, the evening before the clocks go back.
AUTUMN = ScriptClock(start=datetime(2026, 10, 31, 21, 0, tzinfo=UTC), timezone="America/New_York")


def _time(name: str, text: str, tz: str | None = None, clock: ScriptClock = CLOCK) -> dict[str, Any]:
    found = schedule_time(name, text, tz, clock).parameters()
    assert found.pop("timezone") == (tz or clock.timezone)
    return found


@pytest.mark.parametrize(
    ("text", "when"),
    [
        ("15:00", "2027-01-01T15:00:00+05:30"),
        ("09:30", "2027-01-02T09:30:00+05:30"),  # it is 09:30 now, so the next one is meant
        ("9:00", "2027-01-02T09:00:00+05:30"),
        ("today 15:00", "2027-01-01T15:00:00+05:30"),
        ("today 09:29", "2027-01-01T09:29:00+05:30"),  # planning took a minute: it runs at once
        ("tomorrow 15:00", "2027-01-02T15:00:00+05:30"),
        ("Tomorrow 08:00", "2027-01-02T08:00:00+05:30"),
        ("friday 15:00", "2027-01-01T15:00:00+05:30"),
        ("Friday 09:00", "2027-01-08T09:00:00+05:30"),
        ("sunday 09:00", "2027-01-03T09:00:00+05:30"),
        ("thursday 23:59", "2027-01-07T23:59:00+05:30"),
        ("2027-02-28 09:30", "2027-02-28T09:30:00+05:30"),
        ("2027-02-28T09:30:00+00:00", "2027-02-28T09:30:00+00:00"),  # worked out in the script
        ("2027-02-28T09:30:00", "2027-02-28T09:30:00+05:30"),
    ],
)
def test_one_time(text: str, when: str) -> None:
    assert _time(AT, text) == {"repeat": "one_shot", "when": when}


def test_another_place_has_its_own_day_and_clock() -> None:
    assert _time(AT, "15:00", "Asia/Tokyo") == {"repeat": "one_shot", "when": "2027-01-01T15:00:00+09:00"}
    assert _time(AT, "12:00", "Asia/Tokyo") == {"repeat": "one_shot", "when": "2027-01-02T12:00:00+09:00"}


def test_a_time_after_the_clocks_changed_is_the_time_on_the_wall() -> None:
    assert _time(AT, "tomorrow 09:00", clock=AUTUMN)["when"] == "2026-11-01T09:00:00-05:00"
    assert _time(AT, "20:00", clock=AUTUMN)["when"] == "2026-10-31T20:00:00-04:00"


@pytest.mark.parametrize(
    ("text", "seconds"), [("in 1 minute", 60), ("in 10 minutes", 600), ("In 2 hours", 7_200), ("in 3 days", 259_200)]
)
def test_a_delay_is_left_to_the_moment_it_is_made(text: str, seconds: int) -> None:
    assert _time(AT, text) == {"repeat": "one_shot", "after_seconds": seconds}


@pytest.mark.parametrize(
    ("text", "cron"),
    [
        ("day 09:00", "0 9 * * *"),
        ("weekday 08:05", "5 8 * * 1-5"),
        ("weekend 10:30", "30 10 * * 0,6"),
        ("Monday 09:00", "0 9 * * 1"),
        ("friday, Monday ,sunday 23:59", "59 23 * * 0,1,5"),
        ("monday,monday 00:00", "0 0 * * 1"),
    ],
)
def test_days_of_the_week(text: str, cron: str) -> None:
    assert _time(EVERY, text) == {"repeat": "cron", "cron": cron}


@pytest.mark.parametrize(("text", "seconds"), [("1 hour", 3_600), ("2 hours", 7_200), ("15 minutes", 900)])
def test_a_distance_between_runs(text: str, seconds: int) -> None:
    assert _time(EVERY, text, "Asia/Tokyo") == {"repeat": "interval", "interval_seconds": seconds}


@pytest.mark.parametrize(
    ("name", "text", "tz", "why"),
    [
        (AT, "today 09:00", None, "already over"),
        (AT, "2026-12-31 15:00", None, "already over"),
        (AT, "25:00", None, "no time of the day"),
        (AT, "10:60", None, "no time of the day"),
        (AT, "2027-02-30 10:00", None, "no date"),
        (AT, "in 0 minutes", None, "at least 1 minute"),
        (AT, "in 400 days", None, "more than a year"),
        (AT, "soon", None, "fixed time"),
        (AT, "15:00", "Mars", "no time zone"),
        (AT, "15:00", "../etc/passwd", "no time zone"),
        (EVERY, "day 24:00", None, "no time of the day"),
        (EVERY, "0 hours", None, "at least 1 minute"),
        (EVERY, "15:00", None, "fixed time"),
    ],
)
def test_what_is_no_time(name: str, text: str, tz: str | None, why: str) -> None:
    with pytest.raises(TimeMistake, match=why):
        schedule_time(name, text, tz, CLOCK)


def test_the_time_now_is_told_with_one_that_is_over() -> None:
    with pytest.raises(TimeMistake, match="Friday 2027-01-01 09:30"):
        schedule_time(AT, "today 08:00", None, CLOCK)


@pytest.mark.parametrize(
    ("name", "text", "instead"),
    [
        (EVERY, "22:10", 'once is @at("22:10"), again and again is @every("day 22:10")'),
        (EVERY, "tomorrow 9:00", 'once is @at("tomorrow 9:00"), again and again is @every("day 9:00")'),
        (EVERY, "in 2 hours", 'once is @at("in 2 hours"), again and again is @every("2 hours")'),
        (AT, "weekday 08:00", 'once is @at("08:00"), again and again is @every("weekday 08:00")'),
        (AT, "2 hours", 'once is @at("in 2 hours"), again and again is @every("2 hours")'),
        (AT, "soon", None),
        (EVERY, "0 9 * * 1", None),
    ],
)
def test_a_time_of_the_other_kind_is_told_with_both(name: str, text: str, instead: str | None) -> None:
    assert other_form(name, text) == instead


@pytest.mark.parametrize(
    ("name", "text", "fits"),
    [
        (AT, " 15:00 ", True),
        (AT, "monday 9:00", True),
        (AT, "day 09:00", False),
        (AT, "now", False),
        (AT, "0 9 * * 1", False),
        (EVERY, "day 09:00", True),
        (EVERY, "tomorrow 09:00", False),
        (EVERY, "in 10 minutes", False),
    ],
)
def test_the_forms_a_script_may_write(name: str, text: str, fits: bool) -> None:
    assert is_time(name, text) is fits
