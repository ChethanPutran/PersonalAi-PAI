"""One capability id, one contract: plugins that offer the same id declare the same parameters and result fields.

Several plugins offer one capability id (``files.read`` on the Linux desktop, Android and server devices; ``camera.*``,
``clipboard.*``, ``app.*`` on the desktop and the phone). The planner writes ONE plan for the id and the router may send
it to any of them, so a parameter named differently on one platform, or a result field of another type, makes a plan
that works on the laptop fail on the phone (PAI-ORCH-034 section 4.7, ISS-0323).

For every id offered by more than one plugin (the newest version of each ``<plugin id>/<platform>``), this compares:

* parameters: every name must be declared by every plugin, with the same JSON type;
* result (``outputSchema``): every field path (``items.[].name``) must be declared by every plugin, with the same type.

The differences that existed when the rule started are listed in ``shared_contract_known_gaps.json`` (capability id ->
``parameter:<name>`` / ``output:<path>``). The list may only SHRINK: a new difference fails, and a difference that is
fixed must be removed from the list (the test fails until it is). Fix the manifest (in a new plugin version), do not
extend the list. Native (C++) and Android changes that need a rebuild are recorded in the design doc as not verified.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from registry_kit import ENTRIES, Entry, version_key

KNOWN_GAPS = Path(__file__).with_name("shared_contract_known_gaps.json")


def _newest_per_plugin_and_platform() -> list[Entry]:
    best: dict[tuple[str, str], Entry] = {}
    for e in ENTRIES:
        key = (e.plugin_id, e.platform)
        if key not in best or version_key(e.version) > version_key(best[key].version):
            best[key] = e
    return sorted(best.values(), key=lambda e: e.test_id)


def _field_types(schema: Any, prefix: str = "") -> dict[str, str | None]:
    """``{"items.[].name": "string", ...}`` for every declared field path of a JSON Schema object."""
    out: dict[str, str | None] = {}
    if not isinstance(schema, dict):
        return out
    if schema.get("type") == "object":
        for name, sub in (schema.get("properties") or {}).items():
            out[prefix + name] = sub.get("type") if isinstance(sub, dict) else None
            out.update(_field_types(sub, prefix + name + "."))
    elif schema.get("type") == "array":
        out.update(_field_types(schema.get("items"), prefix + "[]."))
    return out


def _differences(declared: list[dict[str, str | None]]) -> set[str]:
    """Names that are missing from one declaration or typed differently in another."""
    names = set().union(*declared)
    return {n for n in names if len({d.get(n, "<absent>") for d in declared}) > 1}


def shared_capabilities() -> dict[str, list[tuple[str, dict[str, Any]]]]:
    """Capability id -> [(``<plugin id>/<platform>@<version>``, capability), ...] for ids offered by several plugins."""
    found: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for e in _newest_per_plugin_and_platform():
        for cap in e.raw["capabilities"]:
            found.setdefault(cap["id"], []).append((f"{e.plugin_id}/{e.platform}@{e.version}", cap))
    return {cid: offers for cid, offers in found.items() if len(offers) > 1}


def contract_gaps() -> dict[str, set[str]]:
    """Capability id -> the parameter names and result paths its plugins do not agree on."""
    gaps: dict[str, set[str]] = {}
    for cid, offers in shared_capabilities().items():
        params = [_field_types(cap.get("parameters") or {}) for _, cap in offers]
        # Only top-level parameter names are compared: a nested object parameter is one parameter to the planner.
        params = [{k: v for k, v in p.items() if "." not in k} for p in params]
        outputs = [_field_types(cap.get("outputSchema") or {}) for _, cap in offers]
        found = {f"parameter:{n}" for n in _differences(params)} | {f"output:{n}" for n in _differences(outputs)}
        if found:
            gaps[cid] = found
    return gaps


def _known() -> dict[str, set[str]]:
    return {cid: set(items) for cid, items in json.loads(KNOWN_GAPS.read_text(encoding="utf-8")).items()}


def test_there_are_shared_capabilities_to_compare() -> None:
    shared = shared_capabilities()
    assert {"files.read", "files.list", "camera.capture", "clipboard.write", "app.launch"} <= set(shared)


def test_no_new_difference_between_plugins_that_offer_one_capability() -> None:
    known = _known()
    new = {cid: sorted(found - known.get(cid, set())) for cid, found in contract_gaps().items()}
    new = {cid: items for cid, items in new.items() if items}
    assert not new, (
        "plugins that offer the same capability id must declare the same parameter names and result fields (same "
        f"types); make the new manifest agree with the others instead of extending the known gaps: {new}"
    )


def test_the_known_gaps_list_only_shrinks() -> None:
    current = contract_gaps()
    stale = {cid: sorted(items - current.get(cid, set())) for cid, items in _known().items()}
    stale = {cid: items for cid, items in stale.items() if items}
    assert not stale, f"these differences are gone: remove them from {KNOWN_GAPS.name}: {stale}"


def test_the_known_gaps_file_is_sorted_and_has_no_empty_entries() -> None:
    raw = json.loads(KNOWN_GAPS.read_text(encoding="utf-8"))
    assert list(raw) == sorted(raw)
    assert all(items and items == sorted(items) for items in raw.values())


@pytest.mark.parametrize(
    ("declared", "expected"),
    [
        ([{"path": "string"}, {"path": "string"}], set()),
        ([{"path": "string", "max_bytes": "integer"}, {"path": "string"}], {"max_bytes"}),
        ([{"entries": "string"}, {"entries": "array"}], {"entries"}),
    ],
)
def test_a_difference_is_a_missing_name_or_another_type(declared, expected) -> None:
    assert _differences(declared) == expected


def test_result_fields_are_compared_by_path_and_type() -> None:
    schema = {
        "type": "object",
        "properties": {
            "items": {"type": "array", "items": {"type": "object", "properties": {"size": {"type": "integer"}}}}
        },
    }
    assert _field_types(schema) == {"items": "array", "items.[].size": "integer"}
