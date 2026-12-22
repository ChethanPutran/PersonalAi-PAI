"""Per-account usage limit.

An admin sets a monthly limit in USD for an account (``users.usage_limit_usd``; ``null`` = use the server default
``llm_cost.default_user_limit_usd``; no default = unlimited). Usage is the user's known LLM cost since the first of
the month (UTC), from :class:`pai.llm.cost.CostTracker`. When it reaches the limit, new LLM calls for that user are
refused (:class:`UsageLimitExceeded`) until the month rolls over or an admin raises the limit.

* Enforced in ``LLMRouter`` (every chat, voice and agent LLM call passes it), and checked up front by the chat route
  so the user gets a plain message instead of a failed plan.
* Slash commands call no model, so they keep working over the limit (``/usage`` shows why).
* Calls with an unknown price add no cost (see ``llm_pricing``), so they cannot be limited; they are reported as
  ``unpriced_calls``.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from sqlalchemy import select

from pai.llm.cost import CostTracker

_EPSILON_USD = 1e-12  # a reserve this small counts as fully released


class UsageLimitExceeded(Exception):
    def __init__(self, user_id: str, used_usd: float, limit_usd: float) -> None:
        self.user_id, self.used_usd, self.limit_usd = user_id, used_usd, limit_usd
        super().__init__(
            f"You have reached your usage limit (${used_usd:.2f} of ${limit_usd:.2f} this month). "
            "It resets at the start of next month, or an admin can raise it."
        )


class UsageGuard:
    def __init__(
        self,
        tracker: CostTracker | None,
        session_factory: Any,
        *,
        default_limit_usd: float | None = None,
        ttl_seconds: float = 30.0,
        reserve_usd: float = 0.05,
    ) -> None:
        self._tracker = tracker
        self._sf = session_factory
        self._default = default_limit_usd
        self._ttl = ttl_seconds
        self._cache: dict[str, tuple[float, float | None]] = {}
        # Reservations: a call in flight holds its worst-case cost (``reserve(amount_usd=...)``; ``reserve_usd`` when
        # that is unknown) until its real cost is recorded, so concurrent calls cannot all pass the same pre-check.
        # A call is admitted while used + held < limit, so the overshoot is at most one call's worst case.
        self._reserve = max(0.0, float(reserve_usd))
        self._pending: dict[str, float] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def invalidate(self, user_id: str | None = None) -> None:
        """Forget cached limits (an admin just changed one) so it applies on the very next call."""
        if user_id is None:
            self._cache.clear()
        else:
            self._cache.pop(user_id, None)

    async def account_limit(self, user_id: str) -> float | None:
        """The limit set on the account itself (``None`` = not set; the default applies)."""
        hit = self._cache.get(user_id)
        if hit is not None and time.monotonic() - hit[0] < self._ttl:
            return hit[1]
        from pai.storage.models import UserModel

        async with self._sf() as session:
            value: float | None = (
                await session.execute(select(UserModel.usage_limit_usd).where(UserModel.id == user_id))
            ).scalar_one_or_none()
        self._cache[user_id] = (time.monotonic(), value)
        return value

    async def limit_for(self, user_id: str) -> tuple[float | None, str]:
        own = await self.account_limit(user_id)
        if own is not None:
            return own, "account"
        if self._default is not None:
            return self._default, "default"
        return None, "none"

    async def status(self, user_id: str, *, now: float | None = None) -> dict[str, Any]:
        limit, source = await self.limit_for(user_id)
        u: dict[str, Any] = (
            self._tracker.user_usage(user_id, now=now)
            if self._tracker is not None
            else {
                "period_start": None,
                "period_end": None,
                "calls": 0,
                "tokens": 0,
                "cost_usd": 0.0,
                "unpriced_calls": 0,
            }
        )
        used = float(u["cost_usd"])
        exceeded = limit is not None and used >= limit
        return {
            "tracked": self._tracker is not None,
            "used_usd": round(used, 6),
            "limit_usd": limit,
            "limit_source": source,
            "remaining_usd": None if limit is None else round(max(0.0, limit - used), 6),
            "percent": None if not limit else min(100.0, round(used / limit * 100, 1)),
            "exceeded": exceeded,
            "unlimited": limit is None,
            "calls": u["calls"],
            "tokens": u["tokens"],
            "unpriced_calls": u["unpriced_calls"],
            "period_start": u["period_start"],
            "period_end": u["period_end"],
        }

    async def check(self, user_id: str) -> None:
        """Raise :class:`UsageLimitExceeded` if the user may not make another LLM call."""
        if self._tracker is None:
            return
        limit, _ = await self.limit_for(user_id)
        if limit is None:
            return
        used = float(self._tracker.user_usage(user_id)["cost_usd"])
        if used + self._pending.get(user_id, 0.0) >= limit:
            raise UsageLimitExceeded(user_id, used, limit)

    async def reserve(self, user_id: str, amount_usd: float | None = None) -> float:
        """Check the limit and hold a reserve until :meth:`release`, atomically per user.

        ``amount_usd`` is the call's own worst-case cost when the caller can compute it (``LLMRouter``: prompt size
        x input price + ``max_tokens`` x output price; generation: its configured price); ``None`` holds the fixed
        per-call estimate.

        Returns the amount held (0.0 when nothing is held: no tracker, no limit). Unlimited users and unpriced
        spend are never blocked, exactly as in :meth:`check`."""
        if self._tracker is None:
            return 0.0
        limit, _ = await self.limit_for(user_id)
        if limit is None:
            return 0.0
        lock = self._locks.setdefault(user_id, asyncio.Lock())
        async with lock:
            await self.check(user_id)  # used + already reserved vs the limit
            held = self._reserve if amount_usd is None else max(0.0, float(amount_usd))
            self._pending[user_id] = self._pending.get(user_id, 0.0) + held
        return held

    def release(self, user_id: str, held: float) -> None:
        """Give the reserve back (the call finished: its real cost is in the tracker, or it failed and cost nothing)."""
        if not held:
            return
        left = self._pending.get(user_id, 0.0) - held
        if left <= _EPSILON_USD:
            self._pending.pop(user_id, None)
        else:
            self._pending[user_id] = left
