"""Built-ins meet the device-plugin contract, read through their generated manifest (PAI-BIP-009 section 4.3).

`builtin_manifest` describes each family in the device-plugin manifest format. The checks the plugin registry runs over
device manifests (``plugin_registry/tests/registry``: description floor, every parameter described, output declared,
shared contracts) run here over built-ins too. They live under ``tests/`` because the registry tests must not import
``pai``. Built-in-only rules (confirmation reason, handler result validated against ``output=``) stay in
``test_builtin_quality.py``.

Gaps per capability (``builtin_contract_known_gaps.json``: family -> capability id -> items; the list may only SHRINK):

* ``description``: shorter than the registry floor (``MIN_DESCRIPTION`` characters);
* ``parameter:<name>``: a top-level parameter without a description;
* ``output``: no ``output=`` declared;
* ``risk``: no explicit entry in ``security/risk/registry.py`` (the manifest then shows the registry's default, never a
  level the family chose);
* ``manifest``: a parameter or result schema the device manifest format cannot express (a field without ``type``, an
  array without ``items`` ...), so the family's manifest does not validate yet.

A schema kept untyped ON PURPOSE is not a gap but a documented exception (``builtin_manifest_exceptions.json``,
ISS-0352 option B: the manifest format is not extended): each entry names every rejected place with its construct
(``untyped-value``, ``open-array``) and a reason. The family's manifest is then checked without those capabilities, and
an exception that no longer fails, or fails somewhere else, fails here.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import jsonschema
import pytest

from pai.common.enums.permission import RiskLevel
from pai.orchestration.builtin_capabilities import BuiltinCapability
from pai.orchestration.builtin_plugin_list import ALL_BUILTIN_PLUGINS
from pai.orchestration.builtin_plugins import (
    BuiltinManifestError,
    BuiltinPlugin,
    BuiltinPluginSet,
    builtin_manifest,
    builtin_manifest_data,
)
from pai.security.risk.registry import CAPABILITY_RISK_REGISTRY, DEFAULT_RISK

REPO = Path(__file__).resolve().parents[2]
KNOWN_GAPS = Path(__file__).with_name("builtin_contract_known_gaps.json")
MANIFEST_EXCEPTIONS_FILE = Path(__file__).with_name("builtin_manifest_exceptions.json")
#: construct -> the manifest-schema rejection that names it (a field without ``type`` / an array without ``items``)
CONSTRUCTS = {"untyped-value": "'type' is a required property", "open-array": "'items' is a required property"}
MANIFEST_SCHEMA = json.loads((REPO / "src/pai/plugins/manifest.schema.json").read_text(encoding="utf-8"))
CONTRACTS = REPO / "plugin_registry/contracts"
#: The registry's floor (plugin_registry/tests/registry/test_registry_description_floor.py MIN_DESCRIPTION).
MIN_DESCRIPTION = 60
DEPS = (
    "session_factory",
    "scheduler_service",
    "task_manager",
    "device_manager",
    "llm",
    "agent_runtime",
    "watch_service",
    "artifact_store",
    "document_service",
    "web_search",
    "maps",
    "note_store",
    "plugin_manager",
    "capability_router",
    "memory_manager",
    "admin_test_task_manager",
    "generation",
    "transfer_service",
)


def _built() -> dict[str, list[BuiltinCapability]]:
    deps: dict[str, Any] = {k: MagicMock() for k in DEPS}
    deps["ocr"] = None
    return BuiltinPluginSet(ALL_BUILTIN_PLUGINS).build(deps)


BUILT = _built()
PLUGINS = {p.id: p for p in ALL_BUILTIN_PLUGINS}


def _schema_errors(data: dict[str, Any]) -> list[str]:
    return [e.message for e in jsonschema.Draft202012Validator(MANIFEST_SCHEMA).iter_errors(data)]


def _rejections(plugin: BuiltinPlugin, cap: BuiltinCapability) -> dict[str, str]:
    """Where one capability's generated manifest entry breaks the format (path under the capability -> message)."""
    data = builtin_manifest_data(plugin, [cap])
    return {
        ".".join(str(p) for p in list(e.absolute_path)[2:]): e.message
        for e in jsonschema.Draft202012Validator(MANIFEST_SCHEMA).iter_errors(data)
    }


def _manifest_exceptions() -> dict[str, dict[str, Any]]:
    raw = json.loads(MANIFEST_EXCEPTIONS_FILE.read_text(encoding="utf-8"))
    return {k: v for k, v in raw.items() if not k.startswith("_")}


MANIFEST_EXCEPTIONS = _manifest_exceptions()


def _fits_the_manifest_format(plugin: BuiltinPlugin, cap: BuiltinCapability) -> bool:
    try:
        builtin_manifest(plugin, [cap])
    except BuiltinManifestError:
        return False
    return not _schema_errors(builtin_manifest_data(plugin, [cap]))


def capability_gaps(plugin: BuiltinPlugin, cap: BuiltinCapability) -> list[str]:
    found = []
    if len(cap.description.strip()) < MIN_DESCRIPTION:
        found.append("description")
    for name, spec in (cap.parameters.get("properties") or {}).items():
        if not (isinstance(spec, dict) and str(spec.get("description") or "").strip()):
            found.append(f"parameter:{name}")
    if cap.output is None:
        found.append("output")
    if cap.id not in CAPABILITY_RISK_REGISTRY:
        found.append("risk")
    if cap.id not in MANIFEST_EXCEPTIONS and not _fits_the_manifest_format(plugin, cap):
        found.append("manifest")
    return sorted(found)


def contract_gaps() -> dict[str, dict[str, list[str]]]:
    out: dict[str, dict[str, list[str]]] = {}
    for pid, caps in BUILT.items():
        for cap in caps:
            found = capability_gaps(PLUGINS[pid], cap)
            if found:
                out.setdefault(pid, {})[cap.id] = found
    return out


def _known() -> dict[str, dict[str, list[str]]]:
    return json.loads(KNOWN_GAPS.read_text(encoding="utf-8"))


CURRENT = contract_gaps()


def test_no_built_in_capability_has_a_new_contract_gap() -> None:
    known = _known()
    new = {
        f"{pid} {cid}": extra
        for pid, caps in CURRENT.items()
        for cid, found in caps.items()
        if (extra := sorted(set(found) - set(known.get(pid, {}).get(cid, []))))
    }
    assert not new, (
        f"built-in capabilities must meet the plugin contract (description of at least {MIN_DESCRIPTION} characters, "
        "every parameter described, output= declared, an explicit risk in security/risk/registry.py, schemas the "
        f"manifest format can express): {new}"
    )


def test_the_known_gaps_list_only_shrinks() -> None:
    stale = {
        f"{pid} {cid}": gone
        for pid, caps in _known().items()
        for cid, items in caps.items()
        if (gone := sorted(set(items) - set(CURRENT.get(pid, {}).get(cid, []))))
    }
    assert not stale, f"these are fixed: remove them from {KNOWN_GAPS.name}: {stale}"


def test_the_known_gaps_file_is_sorted_and_has_no_empty_entries() -> None:
    raw = _known()
    assert list(raw) == sorted(raw)
    for caps in raw.values():
        assert caps and list(caps) == sorted(caps)
        assert all(items and items == sorted(items) for items in caps.values())


FITTING = sorted(
    pid
    for pid in BUILT
    if not any("manifest" in g for g in CURRENT.get(pid, {}).values())
    and any(c.id not in MANIFEST_EXCEPTIONS for c in BUILT[pid])
)


@pytest.mark.parametrize("pid", FITTING)
def test_a_family_whose_schemas_fit_has_a_valid_manifest(pid: str) -> None:
    """Checked without its documented exceptions: the rest of the family must fit the format."""
    plugin, caps = PLUGINS[pid], [c for c in BUILT[pid] if c.id not in MANIFEST_EXCEPTIONS]
    manifest = builtin_manifest(plugin, caps)
    assert not _schema_errors(builtin_manifest_data(plugin, caps))
    assert manifest.id == pid and manifest.capability_names == [c.id for c in caps]
    assert manifest.metadata["builtin"] is True
    assert manifest.metadata["userSwitch"] == (plugin.info().id if plugin.info is not None else None)


def test_the_core_families_and_a_service_family_fit_the_manifest_format() -> None:
    assert {"schedule", "task", "device", "text", "notes"} <= set(FITTING)


def test_every_manifest_exception_names_exactly_where_and_why_the_format_rejects_it() -> None:
    """An exception is a reasoned decision, not a parking place: exact places, a known construct, a real reason."""
    caps = {c.id: (PLUGINS[pid], c) for pid, cs in BUILT.items() for c in cs}
    for cid, entry in MANIFEST_EXCEPTIONS.items():
        assert set(entry) == {"at", "reason"}, cid
        assert cid in caps, f"{cid} is not a built-in capability: remove it from {MANIFEST_EXCEPTIONS_FILE.name}"
        assert len(str(entry["reason"]).strip()) >= MIN_DESCRIPTION, cid
        rejected = _rejections(*caps[cid])
        assert rejected, f"{cid} fits the manifest format now: remove it from {MANIFEST_EXCEPTIONS_FILE.name}"
        assert set(entry["at"]) == set(rejected), (cid, sorted(rejected))
        for path, construct in entry["at"].items():
            assert CONSTRUCTS.get(construct) == rejected[path], (cid, path, construct, rejected[path])


def test_a_manifest_exception_is_not_also_a_known_gap() -> None:
    known = {cid for caps in _known().values() for cid, items in caps.items() if "manifest" in items}
    assert not known & set(MANIFEST_EXCEPTIONS)


def test_a_schema_the_format_cannot_express_is_a_typed_error() -> None:
    plugin = BuiltinPlugin(id="x", title="X", build=lambda d: [])
    cap = BuiltinCapability(
        id="x.y",
        description="A capability whose parameter has no type, which a device manifest cannot hold.",
        parameters={"type": "object", "properties": {"near": {"description": "a place"}}},
        handler=MagicMock(),
        output={"type": "object", "properties": {"ok": {"type": "boolean"}}},
    )
    with pytest.raises(BuiltinManifestError, match="x"):
        builtin_manifest(plugin, [cap])


def test_risk_is_read_from_the_security_registry_never_from_the_family(monkeypatch: pytest.MonkeyPatch) -> None:
    plugin, caps = PLUGINS["text"], BUILT["text"]
    assert not hasattr(caps[0], "risk") and "risk" not in BuiltinPlugin.__dataclass_fields__
    # text.summarize has an explicit entry now (ISS-0352); take it out to see the registry default come through.
    monkeypatch.delitem(CAPABILITY_RISK_REGISTRY, "text.summarize")
    assert builtin_manifest(plugin, caps).capabilities[0].risk == DEFAULT_RISK
    monkeypatch.setitem(CAPABILITY_RISK_REGISTRY, "text.summarize", RiskLevel.HIGH)
    assert builtin_manifest(plugin, caps).capabilities[0].risk == RiskLevel.HIGH


def test_the_manifest_carries_confirmation_and_the_registry_risk_of_a_built_in_that_asks() -> None:
    for pid, caps in BUILT.items():
        for spec in builtin_manifest_data(PLUGINS[pid], caps)["capabilities"]:
            cap = next(c for c in caps if c.id == spec["id"])
            assert spec["requireConfirmation"] == cap.requires_confirmation
            if cap.requires_confirmation:
                assert spec["risk"] == CAPABILITY_RISK_REGISTRY[cap.id].value
                assert spec["confirmationReason"] == cap.confirmation_reason


# --- shared contracts: a built-in that offers a capability id a device family also offers must match its contract ---


def _contracts() -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for path in sorted(CONTRACTS.glob("*.json")):
        out.update(json.loads(path.read_text(encoding="utf-8"))["capabilities"])
    return out


def _field_types(schema: Any, prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    if isinstance(schema, dict) and schema.get("type") == "object":
        for name, sub in (schema.get("properties") or {}).items():
            out[prefix + name] = sub.get("type") if isinstance(sub, dict) else None
            out.update(_field_types(sub, prefix + name + "."))
    elif isinstance(schema, dict) and schema.get("type") == "array":
        out.update(_field_types(schema.get("items"), prefix + "[]."))
    return out


def contract_differences(cap: BuiltinCapability, contract: dict[str, Any]) -> list[str]:
    """``parameter:<name>`` / ``output:<path>`` where the built-in differs from the shared contract of its id."""
    diffs = []
    params = {n: s.get("type") for n, s in (cap.parameters.get("properties") or {}).items() if isinstance(s, dict)}
    for name in sorted(set(params) | set(contract.get("parameters", {}))):
        if params.get(name) != contract.get("parameters", {}).get(name):
            diffs.append(f"parameter:{name}")
    outputs, allowed = _field_types(cap.output), contract.get("outputs", {})
    for path in sorted(outputs):
        if allowed.get(path) != outputs[path]:
            diffs.append(f"output:{path}")
    diffs += [f"output:{p}" for p in sorted(set(contract.get("always", [])) - set(outputs))]
    return diffs


def test_a_built_in_sharing_a_capability_id_with_device_plugins_follows_the_shared_contract() -> None:
    contracts = _contracts()
    differences = {
        cap.id: diff
        for caps in BUILT.values()
        for cap in caps
        if cap.id in contracts and (diff := contract_differences(cap, contracts[cap.id]))
    }
    assert not differences, f"follow plugin_registry/contracts for these ids: {differences}"


def test_the_shared_contract_comparison_finds_renamed_parameters_and_retyped_fields() -> None:
    cap = BuiltinCapability(
        id="files.read",
        description="d",
        parameters={"type": "object", "properties": {"file": {"type": "string"}}},
        handler=MagicMock(),
        output={"type": "object", "properties": {"size": {"type": "string"}}},
    )
    contract = {"parameters": {"path": "string"}, "outputs": {"size": "integer", "ok": "boolean"}, "always": ["ok"]}
    assert contract_differences(cap, contract) == ["parameter:file", "parameter:path", "output:size", "output:ok"]
