"""What the planner-side code needs to know about built-in families and connected services, declared there and read here.

`taint.output_untrusted` asks `output_trusted`, and `capability_select` asks `family_keywords`. A `BuiltinPlugin` registers
its entries when it is created, so importing the family's module is enough; a service's come from its connector file
(`pai.integrations.wiring`). Dependency free on purpose (planning imports it).
"""

from __future__ import annotations

from collections.abc import Iterable

_TRUSTED_IDS: set[str] = set()
_TRUSTED_PREFIXES: set[str] = set()
_KEYWORDS: dict[str, str] = {}
_SUMMARIES: dict[str, str] = {}
_READ_ONLY_IDS: set[str] = set()
_PRIVATE_IDS: set[str] = set()
_LITERAL: dict[str, frozenset[str]] = {}


def register_trusted_output(patterns: Iterable[str]) -> None:
    """An exact capability id, or a prefix ending in '.', whose output describes the user's own system (not outsider text)."""
    for p in patterns:
        (_TRUSTED_PREFIXES if p.endswith(".") else _TRUSTED_IDS).add(p)


def register_keywords(family: str, words: str) -> None:
    known = _KEYWORDS.get(family, "")
    if words not in known:  # registering again changes nothing
        _KEYWORDS[family] = f"{known} {words}".strip()


def output_trusted(capability: str) -> bool:
    return capability in _TRUSTED_IDS or capability.startswith(tuple(_TRUSTED_PREFIXES))


def family_keywords() -> dict[str, str]:
    return dict(_KEYWORDS)


def register_family_summary(family: str, summary: str) -> None:
    """One line on what the whole family is for: what the model that chooses families is shown."""
    _SUMMARIES[family] = summary


def family_summary(family: str) -> str:
    """The line registered with `register_family_summary`; "" for a family without one (a device plugin's)."""
    return _SUMMARIES.get(family, "")


def register_read_only(capability: str) -> None:
    """A capability that only looks: it may be a probe step and run once per item (`stage_first`, `foreach`)."""
    _READ_ONLY_IDS.add(capability)


def is_read_only(capability: str) -> bool:
    """Was the capability registered as one that only looks?"""
    return capability in _READ_ONLY_IDS


def register_private(capability: str) -> None:
    """A capability that returns data from the user's account at a service (`pai.tasks.private_data`)."""
    _PRIVATE_IDS.add(capability)


def is_private(capability: str) -> bool:
    """Was the capability registered as one that returns account data?"""
    return capability in _PRIVATE_IDS


def register_literal(capability: str, parameters: Iterable[str]) -> None:
    """Parameters that say who receives something: never filled from another step's result."""
    _LITERAL[capability] = frozenset(parameters)


def literal_parameters(capability: str) -> frozenset[str]:
    """The parameters registered with `register_literal`."""
    return _LITERAL.get(capability, frozenset())
