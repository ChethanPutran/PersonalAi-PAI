"""Every plugin capability tells the planner what it does, and every parameter says what it is (PAI-ORCH-034 4.7 item 4).

The planner chooses capabilities and fills parameters from the manifest text alone, so a capability described as "Take a
still photo." (19 characters) or a parameter with no description leaves it guessing. The floor, for the newest version
of each ``<plugin id>/<platform>``:

* a capability ``description`` has at least ``MIN_DESCRIPTION`` characters (what it does, what it returns, and when to
  use it instead of its nearest overlap where one exists);
* every top-level parameter has a non-empty ``description``.

Built-in capabilities are held to the same standard by ``tests/orchestration/test_builtin_quality.py``. The manifests
that were below the floor when the rule started are listed in ``description_floor_known_gaps.json``
(``<plugin id>/<platform>`` -> capability id -> ``description`` / ``parameter:<name>``); the list may only SHRINK.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from registry_kit import ENTRIES, Entry, version_key

KNOWN_GAPS = Path(__file__).with_name("description_floor_known_gaps.json")
#: Shortest capability description that can say what the capability does and returns.
MIN_DESCRIPTION = 60


def _newest_per_plugin_and_platform() -> list[Entry]:
    best: dict[tuple[str, str], Entry] = {}
    for e in ENTRIES:
        key = (e.plugin_id, e.platform)
        if key not in best or version_key(e.version) > version_key(best[key].version):
            best[key] = e
    return sorted(best.values(), key=lambda e: e.test_id)


def capability_gaps(cap: dict[str, Any]) -> list[str]:
    """``description`` when the capability's text is below the floor, ``parameter:<name>`` per undescribed one."""
    found = []
    if len(str(cap.get("description") or "").strip()) < MIN_DESCRIPTION:
        found.append("description")
    props = (cap.get("parameters") or {}).get("properties") or {}
    for name, spec in props.items():
        if not (isinstance(spec, dict) and str(spec.get("description") or "").strip()):
            found.append(f"parameter:{name}")
    return sorted(found)


def floor_gaps() -> dict[str, dict[str, list[str]]]:
    out: dict[str, dict[str, list[str]]] = {}
    for e in _newest_per_plugin_and_platform():
        for cap in e.raw["capabilities"]:
            found = capability_gaps(cap)
            if found:
                out.setdefault(f"{e.plugin_id}/{e.platform}", {})[cap["id"]] = found
    return out


def _known() -> dict[str, dict[str, list[str]]]:
    return json.loads(KNOWN_GAPS.read_text(encoding="utf-8"))


def test_no_new_capability_or_parameter_below_the_floor() -> None:
    known = _known()
    new: dict[str, list[str]] = {}
    for plugin, caps in floor_gaps().items():
        for cid, found in caps.items():
            extra = sorted(set(found) - set(known.get(plugin, {}).get(cid, [])))
            if extra:
                new[f"{plugin} {cid}"] = extra
    assert not new, (
        f"capability descriptions must have at least {MIN_DESCRIPTION} characters (what it does, what it returns, when "
        f"to use it instead of a similar one) and every parameter a description: {new}"
    )


def test_the_known_gaps_list_only_shrinks() -> None:
    current = floor_gaps()
    stale: dict[str, list[str]] = {}
    for plugin, caps in _known().items():
        for cid, items in caps.items():
            gone = sorted(set(items) - set(current.get(plugin, {}).get(cid, [])))
            if gone:
                stale[f"{plugin} {cid}"] = gone
    assert not stale, f"these are fixed: remove them from {KNOWN_GAPS.name}: {stale}"


def test_the_known_gaps_file_is_sorted_and_has_no_empty_entries() -> None:
    raw = _known()
    assert list(raw) == sorted(raw)
    for caps in raw.values():
        assert caps and list(caps) == sorted(caps)
        assert all(items and items == sorted(items) for items in caps.values())


def test_the_floor_counts_characters_and_undescribed_parameters() -> None:
    cap = {
        "description": "Take a still photo.",
        "parameters": {"type": "object", "properties": {"lens": {"type": "string"}, "path": {"description": "x"}}},
    }
    assert capability_gaps(cap) == ["description", "parameter:lens"]
    cap["description"] = "Take a still photo with the chosen camera and return the saved file's path and size."
    cap["parameters"]["properties"]["lens"]["description"] = "front or back"
    assert capability_gaps(cap) == []
