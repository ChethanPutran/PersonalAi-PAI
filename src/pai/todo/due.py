"""Due dates: reading them, and what "today" and "overdue" mean in the user's time zone. No storage here."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from pai.todo.models import DueFilter, TodoError

#: When a reminder goes off for an item that has a day but no time.
REMINDER_TIME = time(9, 0)
_WEEK = timedelta(days=7)
_DAY_LENGTH = len("2026-12-24")


@dataclass(frozen=True)
class Due:
    """A day, or an exact time (then ``day`` is that time's local day)."""

    day: date
    at: datetime | None = None

    @classmethod
    def parse(cls, text: str, zone: ZoneInfo) -> Due:
        """Read "2026-12-24" or "2026-12-24T17:00"; a time without a zone is in ``zone``."""
        text = text.strip()
        try:
            if len(text) == _DAY_LENGTH:
                return cls(date.fromisoformat(text))
            at = datetime.fromisoformat(text)
            return cls.of(at if at.tzinfo else at.replace(tzinfo=zone), zone)
        except (ValueError, OverflowError) as exc:
            raise TodoError("Give the due date as a day (2026-12-24) or a time (2026-12-24T17:00).") from exc

    @classmethod
    def of(cls, at: datetime, zone: ZoneInfo) -> Due:
        """An exact moment as ``zone`` sees it."""
        local = at.astimezone(zone)
        return cls(local.date(), local)

    def text(self) -> str:
        """How the item shows it."""
        return self.at.isoformat(timespec="minutes") if self.at else self.day.isoformat()

    def overdue(self, now: datetime) -> bool:
        """A time that has passed, or a day before today. ``now`` is in the user's zone."""
        return self.at < now if self.at else self.day < now.date()

    def matches(self, wanted: DueFilter, now: datetime) -> bool:
        """Whether the item belongs to ``wanted`` at ``now`` (in the user's zone)."""
        if wanted is DueFilter.TODAY:
            return self.day == now.date()
        if wanted is DueFilter.OVERDUE:
            return self.overdue(now)
        if wanted is DueFilter.WEEK:
            return now.date() <= self.day < now.date() + _WEEK
        return True

    def reminder_time(self, zone: ZoneInfo) -> datetime:
        """When to remind, in UTC."""
        return (self.at or datetime.combine(self.day, REMINDER_TIME, tzinfo=zone)).astimezone(UTC)
