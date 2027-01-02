"""Every capability that returns a list or a text says whether that is everything (PAI-ORCH-047, step 4).

A list that ends early and does not say so gives an answer that is wrong and looks right. So the newest manifest of a
plugin declares ``truncated`` in the result, or ``extent.json`` says why nothing is ever left out. Built-in capabilities
are held to the same by ``tests/orchestration/test_builtin_extent.py``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from registry_kit import ENTRIES, Entry, version_key

LISTED: dict[str, Any] = json.loads(Path(__file__).with_name("extent.json").read_text(encoding="utf-8"))
ALWAYS_WHOLE: dict[str, str] = LISTED["always_whole"]
#: ``diff_truncated`` is the older name of ``files.diff``, which also counts lines.
SAYS_SO = frozenset({"truncated", "diff_truncated"})
TEXTS = frozenset({"text", "content", "markdown"})
LIMITS = frozenset({"limit", "max_results", "max_items", "max_chars", "max_bytes"})


def _newest() -> list[Entry]:
    best: dict[tuple[str, str], Entry] = {}
    for entry in ENTRIES:
        key = (entry.plugin_id, entry.platform)
        if key not in best or version_key(entry.version) > version_key(best[key].version):
            best[key] = entry
    return list(best.values())


def returns_many(output: dict[str, Any] | None) -> bool:
    """Whether a result is a list of things, or the text that was asked for. Labels of one thing are neither."""
    properties = (output or {}).get("properties") or {}
    lists = [spec for spec in properties.values() if spec.get("type") == "array"]
    return bool(TEXTS & properties.keys()) or any((spec.get("items") or {}).get("type") != "string" for spec in lists)


CAPABILITIES = {
    f"{entry.plugin_id}/{entry.platform} {cap['id']}": cap for entry in _newest() for cap in entry.raw["capabilities"]
}
SILENT = {
    name
    for name, cap in CAPABILITIES.items()
    if returns_many(cap.get("outputSchema")) and not SAYS_SO & cap["outputSchema"]["properties"].keys()
}


def test_a_capability_that_returns_many_says_whether_it_is_all() -> None:
    new = SILENT - ALWAYS_WHOLE.keys() - set(LISTED["known_gaps"])
    assert not new, (
        f"declare and return `truncated` (and `total` when it is known) for {sorted(new)}, or say in extent.json why "
        "the result is always everything"
    )


def test_the_lists_hold_only_what_is_needed() -> None:
    listed = set(LISTED["known_gaps"]) | ALWAYS_WHOLE.keys()
    assert not listed - SILENT, f"fixed or gone, remove: {sorted(listed - SILENT)}"
    assert not ALWAYS_WHOLE.keys() & set(LISTED["known_gaps"])
    assert list(ALWAYS_WHOLE) == sorted(ALWAYS_WHOLE) and LISTED["known_gaps"] == sorted(LISTED["known_gaps"])


def test_what_is_always_whole_takes_no_limit() -> None:
    for name, reason in ALWAYS_WHOLE.items():
        assert len(reason) > 20, name
        assert not LIMITS & (CAPABILITIES[name].get("parameters") or {}).get("properties", {}).keys(), name
