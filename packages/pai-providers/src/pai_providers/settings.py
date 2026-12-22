"""The settings a chain reads: its strategy and each metered provider's allowance.

Plain Pydantic models so an application can embed them in its own configuration schema (PAI re-exports them from
``pai.config.models.provider_order``). Which providers exist, their order and how the order is validated stay with the
application.
"""

from __future__ import annotations

from datetime import date
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator


class AutoStrategy(StrEnum):
    """How a `ProviderChain` orders the providers it tries."""

    ORDERED = "ordered"  # exactly the order given
    WEIGHTED = "weighted"  # providers with a quota are drawn by their pace each request; the rest keep their place


class QuotaPeriod(StrEnum):
    """When a provider's free allowance renews (UTC)."""

    DAY = "day"
    MONTH = "month"
    ONCE = "once"  # one-time credits that never renew (optionally until ``expires``)


class ProviderQuota(BaseModel):
    """One provider's allowance, as the operator knows it from the provider's plan.

    The ledger counts this process's OWN calls against ``limit``; use of the same key elsewhere is not seen (set
    ``reserve`` for it).
    """

    model_config = ConfigDict(extra="forbid")

    limit: int = Field(ge=1, description="Units (requests or credits) the plan allows per period")
    period: QuotaPeriod = QuotaPeriod.MONTH
    cost_per_call: int = Field(default=1, ge=1, description="Units one call spends (e.g. 2 for Firecrawl)")
    reserve: int = Field(default=0, ge=0, description="Units never used by auto mode (headroom for other use)")
    expires: date | None = Field(default=None, description="period 'once' only: the day the credits lapse (UTC)")

    @model_validator(mode="after")
    def _check(self) -> ProviderQuota:
        if self.expires is not None and self.period is not QuotaPeriod.ONCE:
            raise ValueError("expires is only for period 'once'")
        if self.reserve >= self.limit:
            raise ValueError("reserve must be smaller than limit")
        return self


__all__ = ["AutoStrategy", "ProviderQuota", "QuotaPeriod"]
