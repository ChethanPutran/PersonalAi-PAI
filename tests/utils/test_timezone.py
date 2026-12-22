"""A cron expression is evaluated in the schedule's own timezone, then converted to UTC (ISS-0072: this file held a script)."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from croniter import croniter

KOLKATA = ZoneInfo("Asia/Kolkata")


def test_cron_next_run_is_computed_in_local_time_and_converted_to_utc() -> None:
    now = datetime(2026, 12, 22, 0, 0, tzinfo=UTC)  # 05:30 in Kolkata
    nxt_local = croniter("19 13 * * *", now.astimezone(KOLKATA)).get_next(datetime)
    assert (nxt_local.hour, nxt_local.minute, nxt_local.day) == (13, 19, 22)
    nxt_utc = nxt_local.astimezone(UTC)
    assert (nxt_utc.hour, nxt_utc.minute) == (7, 49)  # +05:30
    assert nxt_utc.astimezone(KOLKATA) == nxt_local
