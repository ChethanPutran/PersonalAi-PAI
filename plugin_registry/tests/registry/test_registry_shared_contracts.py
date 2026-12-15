"""One capability id, one contract: plugins that offer the same id declare the same parameters and result fields.

Several plugins offer one capability id (``files.read`` on the Linux desktop, Android and server devices; ``camera.*``,
``clipboard.*``, ``app.*`` on the desktop and the phone). The planner writes ONE plan for the id and the router may send
it to any of them, so a parameter named differently on one platform, or a result field of another type, makes a plan
that works on the laptop fail on the phone (PAI-ORCH-034 section 4.7, ISS-0323).

The contract of every shared id is written once, per family, in ``plugin_registry/contracts/<family>.json``:
``parameters`` (name -> JSON type), ``outputs`` (result field path ``items.[].name`` -> JSON type) and ``always`` (the
result fields every platform declares). Each plugin offering the id (newest version of each ``<plugin id>/<platform>``)
must then:

* declare every contract parameter with the contract's type, or list it in its capability's ``unsupported`` list
  (the device refuses it with ``unsupported_parameter``), and declare no parameter outside the contract;
* declare only result fields of the contract, with the contract's type, and every field in ``always``. A field a
  platform cannot fill is left out of its manifest (it is optional in the contract), never declared with another type.

Differences that remain are listed in ``shared_contract_known_gaps.json`` (capability id -> ``parameter:<name>`` /
``output:<path>``). The list may only SHRINK: a new difference fails, and a difference that is fixed must be removed
from the list (the test fails until it is). Fix the manifest (in a new plugin version), do not extend the list.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from registry_kit import ENTRIES, Entry, version_key

KNOWN_GAPS = Path(__file__).with_name("shared_contract_known_gaps.json")
CONTRACTS = Path(__file__).resolve().parents[2] / "contracts"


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


def load_contracts() -> dict[str, dict[str, Any]]:
    """Capability id -> its contract (``parameters``, ``outputs``, ``always``) from every family file."""
    out: dict[str, dict[str, Any]] = {}
    for path in sorted(CONTRACTS.glob("*.json")):
        family = json.loads(path.read_text(encoding="utf-8"))
        for cid, contract in family["capabilities"].items():
            assert cid not in out, f"{cid} has a contract in two family files"
            out[cid] = contract
    return out


def _top_level_parameters(cap: dict[str, Any]) -> dict[str, str | None]:
    # Only top-level parameter names are compared: a nested object parameter is one parameter to the planner.
    return {k: v for k, v in _field_types(cap.get("parameters") or {}).items() if "." not in k}


def gaps_against_contract(contract: dict[str, Any], cap: dict[str, Any]) -> set[str]:
    """What one plugin's capability does not do as its contract says (``parameter:<name>`` / ``output:<path>``)."""
    found: set[str] = set()
    params = _top_level_parameters(cap)
    unsupported = set(cap.get("unsupported") or [])
    for name, typ in contract["parameters"].items():
        if (name not in params and name not in unsupported) or (name in params and params[name] != typ):
            found.add(f"parameter:{name}")
    found |= {f"parameter:{n}" for n in params if n not in contract["parameters"]}
    outputs = _field_types(cap.get("outputSchema") or {})
    found |= {f"output:{p}" for p, t in outputs.items() if contract["outputs"].get(p, "<absent>") != t}
    found |= {f"output:{p}" for p in contract["always"] if p not in outputs}
    return found


def contract_gaps() -> dict[str, set[str]]:
    """Capability id -> the parameter names and result paths its plugins do not agree on.

    An id with a contract is compared with it, plugin by plugin; a shared id without one (there should be none) is
    compared plugin against plugin.
    """
    contracts = load_contracts()
    gaps: dict[str, set[str]] = {}
    for cid, offers in shared_capabilities().items():
        if cid in contracts:
            found = set().union(*(gaps_against_contract(contracts[cid], cap) for _, cap in offers))
        else:
            params = [_top_level_parameters(cap) for _, cap in offers]
            outputs = [_field_types(cap.get("outputSchema") or {}) for _, cap in offers]
            found = {f"parameter:{n}" for n in _differences(params)} | {f"output:{n}" for n in _differences(outputs)}
        if found:
            gaps[cid] = found
    return gaps


def pairwise_gaps() -> dict[str, set[str]]:
    """The plugin-against-plugin differences, ignoring contracts and ``unsupported`` (reported, never asserted)."""
    gaps: dict[str, set[str]] = {}
    for cid, offers in shared_capabilities().items():
        params = [_top_level_parameters(cap) for _, cap in offers]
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


def test_every_shared_capability_has_a_contract_and_every_contract_is_offered() -> None:
    contracts = load_contracts()
    shared = set(shared_capabilities())
    assert not sorted(shared - set(contracts)), "write a contract (plugin_registry/contracts/<family>.json) for these"
    offered = {cap["id"] for e in _newest_per_plugin_and_platform() for cap in e.raw["capabilities"]}
    assert not sorted(set(contracts) - offered), "a contract names a capability no plugin offers"


def test_contracts_are_well_formed() -> None:
    types = {"string", "integer", "number", "boolean", "array", "object"}
    for cid, contract in load_contracts().items():
        assert set(contract) == {"parameters", "outputs", "always"}, cid
        assert set(contract["parameters"].values()) <= types, cid
        assert set(contract["outputs"].values()) <= types, cid
        assert {"ok", "error", "message"} <= set(contract["always"]) <= set(contract["outputs"]), cid
        assert contract["always"] == sorted(contract["always"]), cid


def test_unsupported_names_a_contract_parameter_the_plugin_does_not_declare() -> None:
    contracts = load_contracts()
    for e in _newest_per_plugin_and_platform():
        for cap in e.raw["capabilities"]:
            unsupported = cap.get("unsupported") or []
            if not unsupported:
                continue
            assert cap["id"] in contracts, f"{e.test_id} {cap['id']}: unsupported needs a contract to refer to"
            unknown = sorted(set(unsupported) - set(contracts[cap["id"]]["parameters"]))
            assert not unknown, f"{e.test_id} {cap['id']}: {unknown} are not parameters of the contract"
            assert e.raw.get("schemaVersion", 1) >= 4, f"{e.test_id}: unsupported needs schemaVersion 4"


def test_a_plugin_is_compared_with_its_contract() -> None:
    contract = {
        "parameters": {"path": "string", "tail": "integer"},
        "outputs": {"ok": "boolean", "error": "string", "message": "string", "content": "string", "blob": "object"},
        "always": ["content", "error", "message", "ok"],
    }
    outputs = {"type": "object", "properties": {k: {"type": "string"} for k in ("error", "message", "content")}}
    outputs["properties"]["ok"] = {"type": "boolean"}
    good = {
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
        "unsupported": ["tail"],
        "outputSchema": outputs,
    }
    assert gaps_against_contract(contract, good) == set()
    renamed = {
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "tailLines": {"type": "integer"}}}
    }
    assert gaps_against_contract(contract, renamed | {"outputSchema": outputs}) == {
        "parameter:tail",
        "parameter:tailLines",
    }
    wrong_type = {"type": "object", "properties": {**outputs["properties"], "blob": {"type": "string"}}}
    assert gaps_against_contract(contract, good | {"outputSchema": wrong_type}) == {"output:blob"}
    no_content = {"type": "object", "properties": {k: v for k, v in outputs["properties"].items() if k != "content"}}
    assert gaps_against_contract(contract, good | {"outputSchema": no_content}) == {"output:content"}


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
