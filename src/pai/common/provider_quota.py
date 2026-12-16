"""Per-provider usage counters for quota-aware auto mode (PAI-BIP-010 phase E).

`QuotaLedger` counts the units PAI itself spent on each metered provider in the current period (UTC day, UTC month, or
"once" for one-time credits), keeps the counts in one small JSON file so they survive a restart and a settings reload,
and turns what is left into a pacing weight (units left / time left in the period) for the weighted strategy.

Not here: the allowances themselves (`ProviderQuota`, configuration) or which provider is tried (`ProviderChain`).
PAI cannot see use of the same key from elsewhere; the admin's ``reserve`` is the headroom for that.
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

from loguru import logger
from pydantic import BaseModel, ConfigDict, ValidationError

from pai.config.models.provider_order import ProviderQuota, QuotaPeriod

#: a "once" allowance with no expiry date is paced as if it had to last this long from now (weights stay proportional
#: to what is left, so it is neither burned first nor kept forever)
ONCE_PACING_HORIZON = timedelta(days=30)
#: the shortest time left a weight divides by, so the last seconds of a period do not give an infinite weight
MIN_PACING_SECONDS = 60.0
DECEMBER = 12


class QuotaStatus(BaseModel):
    """One metered provider's allowance in the current period, safe to show the admin."""

    model_config = ConfigDict(frozen=True)

    limit: int
    reserve: int
    used: int
    remaining: int  # usable by auto mode: limit - reserve - used, never below 0
    period: QuotaPeriod
    resets_at: datetime | None  # None: one-time credits (``expires`` is shown instead when set)
    expires: date | None = None

    @property
    def exhausted(self) -> bool:
        """True when auto mode must not spend any more of it this period."""
        return self.remaining <= 0


class _Count(BaseModel):
    """One provider's stored counter: the period it belongs to and the units spent in it."""

    period_key: str
    used: int = 0


def _period_key(period: QuotaPeriod, now: datetime) -> str:
    if period is QuotaPeriod.DAY:
        return now.date().isoformat()
    if period is QuotaPeriod.MONTH:
        return f"{now.year:04d}-{now.month:02d}"
    return "once"


def _period_end(quota: ProviderQuota, now: datetime) -> datetime | None:
    if quota.period is QuotaPeriod.DAY:
        return datetime.combine(now.date() + timedelta(days=1), time.min, tzinfo=UTC)
    if quota.period is QuotaPeriod.MONTH:
        year, month = (now.year + 1, 1) if now.month == DECEMBER else (now.year, now.month + 1)
        return datetime(year, month, 1, tzinfo=UTC)
    if quota.expires is not None:
        return datetime.combine(quota.expires + timedelta(days=1), time.min, tzinfo=UTC)
    return None


def _utc_now() -> datetime:
    return datetime.now(UTC)


class QuotaLedger:
    """Units spent per provider in its current period; optionally persisted to ``path`` (one JSON object).

    One ledger lives for the whole process of a family's service: a settings reload builds a new chain, never a new
    ledger, so a reload cannot hand a provider a fresh allowance.
    """

    def __init__(self, path: Path | None = None, *, wall_clock: Callable[[], datetime] = _utc_now) -> None:
        self.path = path
        self._wall = wall_clock
        self._counts: dict[str, _Count] = self._load()
        self._lock = asyncio.Lock()

    def _load(self) -> dict[str, _Count]:
        # Read once when the service is built (startup), not on a request path.
        if self.path is None or not self.path.exists():
            return {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            return {str(name): _Count.model_validate(v) for name, v in dict(raw).items()}
        except (OSError, ValueError, TypeError, ValidationError) as err:
            # Unreadable counts must not stop web search; starting from zero can only overspend, which the
            # provider's own 429 then stops (the circuit opens), so log it loudly.
            logger.warning("provider usage file {} unreadable, counting from zero: {}", self.path, err)
            return {}

    def _save(self, snapshot: dict[str, dict[str, object]]) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".usage-", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(snapshot, fh, indent=1, sort_keys=True)
            os.replace(tmp, self.path)  # atomic: a crash leaves the old file, never half a file
        except OSError:
            Path(tmp).unlink(missing_ok=True)
            raise

    def used(self, name: str, quota: ProviderQuota) -> int:
        """Units spent on ``name`` in its current period (0 when its period has rolled over)."""
        count = self._counts.get(name)
        if count is None or count.period_key != _period_key(quota.period, self._wall()):
            return 0
        return count.used

    def status(self, name: str, quota: ProviderQuota) -> QuotaStatus:
        """The allowance left for auto mode in the current period."""
        used = self.used(name, quota)
        end = _period_end(quota, self._wall())
        if quota.expires is not None and self._wall().date() > quota.expires:
            used = max(used, quota.limit)  # lapsed one-time credits: nothing left whatever was spent
        return QuotaStatus(
            limit=quota.limit,
            reserve=quota.reserve,
            used=used,
            remaining=max(0, quota.limit - quota.reserve - used),
            period=quota.period,
            resets_at=end if quota.period is not QuotaPeriod.ONCE else None,
            expires=quota.expires,
        )

    def can_spend(self, name: str, quota: ProviderQuota) -> bool:
        """True when one more call (``cost_per_call`` units) fits in what is left."""
        return self.status(name, quota).remaining >= quota.cost_per_call

    def weight(self, name: str, quota: ProviderQuota) -> float:
        """Pacing weight: CALLS left per second left in the period (0 when one more call does not fit).

        Calls, not units: a provider whose search costs 2 credits has half the searches of one with the same credits,
        so weighting by units would spend it twice as fast as its pace.
        """
        if not self.can_spend(name, quota):
            return 0.0
        now = self._wall()
        end = _period_end(quota, now) or now + ONCE_PACING_HORIZON
        seconds = max((end - now).total_seconds(), MIN_PACING_SECONDS)
        return (self.status(name, quota).remaining // quota.cost_per_call) / seconds

    async def record(self, name: str, quota: ProviderQuota) -> bool:
        """Spend one call's units on ``name`` if they fit, and persist the counts (file IO off the event loop).

        The check and the count are one step under the lock, so concurrent requests cannot both take the last units.
        A failed write is logged, not raised: a search must not fail because the counter file could not be written.

        Returns:
            False (nothing spent) when one more call does not fit in what is left.
        """
        async with self._lock:
            if not self.can_spend(name, quota):
                return False
            key = _period_key(quota.period, self._wall())
            count = self._counts.get(name)
            if count is None or count.period_key != key:
                count = _Count(period_key=key)
            self._counts[name] = _Count(period_key=key, used=count.used + quota.cost_per_call)
            snapshot = {n: c.model_dump() for n, c in self._counts.items()}
            try:
                await asyncio.to_thread(self._save, snapshot)
            except OSError as err:
                logger.warning("could not save provider usage to {}: {}", self.path, err)
            return True


__all__ = ["ONCE_PACING_HORIZON", "QuotaLedger", "QuotaStatus"]
