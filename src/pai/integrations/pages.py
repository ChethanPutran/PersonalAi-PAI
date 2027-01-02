"""Whether the answer of an outside service is only its first page (PAI-ORCH-047, step 4).

Each service says "there is more" in its own words: a token or an address for the next page, or a flag. PAI turns them
into the two fields its own tools use (``pai.common.extent``). A service that says nothing is taken at its word.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any

from pai.common.extent import TOTAL, TRUNCATED

#: Names of a token or an address of the next page, lower case without ``_``, ``-``, ``@`` and ``.``.
_NEXT_PAGE = frozenset(
    {
        "nextpagetoken",
        "nextpage",
        "nextcursor",
        "nextlink",
        "odatanextlink",
        "nextpageurl",
        "nextpagelink",
        "continuation",
    }
)
_MORE = frozenset({"hasmore", "hasnextpage", "hasnext", "incompleteresults", "moreavailable"})
_LAST = frozenset({"islast", "islastpage"})
_TOTAL = "totalcount"
_TOTALS = frozenset({_TOTAL, "totalresults", "totalsize"})
#: Objects in which some services put the facts about a page: {"pageInfo": {"hasNextPage": true}}.
_ABOUT_PAGES = frozenset({"pageinfo", "pagination", "paging", "meta", "metadata", "responsemetadata"})
_SIGNS = str.maketrans("", "", "_-@.")


def _plain(name: str) -> str:
    return name.lower().translate(_SIGNS)


def _facts(answer: Mapping[str, Any]) -> Iterator[tuple[str, Any]]:  # Any: JSON of a service
    for name, value in answer.items():
        if _plain(name) in _ABOUT_PAGES and isinstance(value, Mapping):
            # A plain "total" counts entries here. Beside the list it can be a sum of money.
            yield from ((_TOTAL if inner == TOTAL else _plain(inner), fact) for inner, fact in value.items())
        else:
            yield _plain(name), value


def with_extent(answer: dict[str, Any]) -> dict[str, Any]:  # Any: JSON of a service
    """``answer`` with ``truncated`` (and ``total`` when the service says it) in front, if it is only a page."""
    facts = dict(_facts(answer))
    longest = max((len(value) for value in answer.values() if isinstance(value, list)), default=0)
    totals = [facts[name] for name in sorted(_TOTALS & facts.keys()) if type(facts[name]) is int]
    more = (
        any(isinstance(facts[name], str | int) and bool(facts[name]) for name in _NEXT_PAGE & facts.keys())
        or any(facts[name] is True for name in _MORE & facts.keys())
        or any(facts[name] is False for name in _LAST & facts.keys())
        or (longest > 0 and any(total > longest for total in totals))
    )
    if not more:
        return answer
    said = {TRUNCATED: True, **({TOTAL: max(totals)} if totals and TOTAL not in answer else {})}
    return {**said, **{name: value for name, value in answer.items() if name != TRUNCATED}}
