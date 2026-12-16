"""Shared settings for families with several interchangeable providers (``provider: auto``, PAI-BIP-010).

Holds the validation of ``auto_order``, the JSON-schema hints the admin Settings page reads (an ordered multi-select
that lists only the family's providers, with readiness badges), the auto strategy and the per-provider quota settings
(phase E). Not here: the providers themselves, the chain or the usage counters (`pai.common.provider_quota`).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import date
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

AUTO = "auto"  # the provider value that means "use auto_order"
DEFAULT_COOLDOWN_SECONDS = 120.0
MIN_COOLDOWN_SECONDS = 5.0
MAX_COOLDOWN_SECONDS = 3600.0
#: JSON-schema keys the Settings page reads (`settings_model.js`)
SCHEMA_PROVIDER_FAMILY = "x-provider-family"
SCHEMA_ORDERED = "x-ordered"


def provider_field_schema(family: str) -> dict[str, Any]:
    """Schema hints for a family's ``provider`` setting: Settings shows each provider's readiness under it."""
    return {SCHEMA_PROVIDER_FAMILY: family}


def order_field_schema(family: str, names: Sequence[str]) -> Callable[[dict[str, Any]], None]:
    """Schema hook for ``auto_order``: its items list only real providers (never ``auto``) and it is an ordered list."""

    def extra(schema: dict[str, Any]) -> None:
        for alt in schema.get("anyOf", [schema]):
            if alt.get("type") == "array":
                alt["items"] = {"type": "string", "enum": list(names)}
        schema[SCHEMA_ORDERED] = True
        schema[SCHEMA_PROVIDER_FAMILY] = family

    return extra


def check_auto_order[E: StrEnum](order: list[E] | None) -> list[E] | None:
    """``auto_order``: real providers only, no duplicates, at least one entry (None = the family's free default).

    Raises:
        ValueError: ``auto`` listed, a provider listed twice, or an empty list.
    """
    if order is None:
        return None
    if not order:
        raise ValueError("auto_order needs at least one provider (leave it unset for the free default order)")
    if any(str(p) == AUTO for p in order):
        raise ValueError("auto_order lists providers; 'auto' cannot be one of them")
    names = [str(p) for p in order]
    dupes = {n for n in names if names.count(n) > 1}
    if dupes:
        raise ValueError(f"auto_order lists {', '.join(sorted(set(dupes)))} more than once")
    return order


class AutoStrategy(StrEnum):
    """How ``provider: auto`` orders the providers it tries."""

    ORDERED = "ordered"  # exactly ``auto_order`` (PAI-BIP-010 phase B)
    WEIGHTED = "weighted"  # providers with a quota are drawn by their pace each request; the rest keep their place


class QuotaPeriod(StrEnum):
    """When a provider's free allowance renews (UTC)."""

    DAY = "day"
    MONTH = "month"
    ONCE = "once"  # one-time credits that never renew (optionally until ``expires``)


class ProviderQuota(BaseModel):
    """One provider's allowance, as the admin knows it from the provider's plan (PAI-BIP-010 phase E).

    PAI counts its OWN calls against ``limit``; use of the same key elsewhere is not seen (set ``reserve`` for it).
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


def check_quotas[E: StrEnum](quotas: dict[E, ProviderQuota]) -> dict[E, ProviderQuota]:
    """``quotas`` keys are real providers (``auto`` is not one).

    Raises:
        ValueError: ``auto`` used as a key.
    """
    if any(str(p) == AUTO for p in quotas):
        raise ValueError("quotas are per provider; 'auto' cannot have one")
    return quotas
