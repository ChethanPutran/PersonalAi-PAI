"""Shared settings for families with several interchangeable providers (``provider: auto``, PAI-BIP-010).

Holds the validation of ``auto_order``, the JSON-schema hints the admin Settings page reads (an ordered multi-select
that lists only the family's providers, with readiness badges), the auto strategy and the per-provider quota settings
(phase E). Not here: the providers themselves, the chain or the usage counters (the standalone ``pai-providers``
package, ``pai_providers``). ``AutoStrategy``, ``QuotaPeriod`` and ``ProviderQuota`` live in ``pai_providers.settings``
(the chain reads them) and are re-exported here so the config schema keeps one import path.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from enum import StrEnum
from typing import Any

from pai_providers.settings import AutoStrategy, ProviderQuota, QuotaPeriod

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


def check_quotas[E: StrEnum](quotas: dict[E, ProviderQuota]) -> dict[E, ProviderQuota]:
    """``quotas`` keys are real providers (``auto`` is not one).

    Raises:
        ValueError: ``auto`` used as a key.
    """
    if any(str(p) == AUTO for p in quotas):
        raise ValueError("quotas are per provider; 'auto' cannot have one")
    return quotas


__all__ = [
    "AUTO",
    "DEFAULT_COOLDOWN_SECONDS",
    "MAX_COOLDOWN_SECONDS",
    "MIN_COOLDOWN_SECONDS",
    "SCHEMA_ORDERED",
    "SCHEMA_PROVIDER_FAMILY",
    "AutoStrategy",
    "ProviderQuota",
    "QuotaPeriod",
    "check_auto_order",
    "check_quotas",
    "order_field_schema",
    "provider_field_schema",
]
