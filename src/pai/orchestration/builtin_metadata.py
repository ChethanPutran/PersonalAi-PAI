"""What the planner-side code needs to know about built-in families, declared on the family (BuiltinPlugin) and read here.

`taint.output_untrusted` asks `output_trusted`, and `capability_select` asks `family_keywords`. A `BuiltinPlugin` registers
its entries when it is created, so importing the family's module is enough. Dependency free on purpose (planning imports it).
"""

from __future__ import annotations

from collections.abc import Iterable

_TRUSTED_IDS: set[str] = set()
_TRUSTED_PREFIXES: set[str] = set()
_KEYWORDS: dict[str, str] = {}


def register_trusted_output(patterns: Iterable[str]) -> None:
    """An exact capability id, or a prefix ending in '.', whose output describes the user's own system (not outsider text)."""
    for p in patterns:
        (_TRUSTED_PREFIXES if p.endswith(".") else _TRUSTED_IDS).add(p)


def register_keywords(family: str, words: str) -> None:
    _KEYWORDS[family] = f"{_KEYWORDS[family]} {words}" if family in _KEYWORDS else words


def output_trusted(capability: str) -> bool:
    return capability in _TRUSTED_IDS or capability.startswith(tuple(_TRUSTED_PREFIXES))


def family_keywords() -> dict[str, str]:
    return dict(_KEYWORDS)
