"""One parameter contract per capability id offered by several plugins (PAI-ORCH-034 4.7, ISS-0323): the planner sees
what every plugin accepts as is, and what only some accept marked with the plugins that do."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from pai.orchestration.capability_router import CapabilityRouter
from pai.planning.parameter_contract import ONLY_WITH, TYPE_DIFFERS, contract_parameters

REGISTRY = Path(__file__).resolve().parents[2] / "plugin_registry" / "plugins"


def obj(props, required=None):
    out = {"type": "object", "properties": props}
    if required:
        out["required"] = required
    return out


PATH = {"type": "string", "description": "file path"}
MAX = {"type": "integer"}


def test_identical_declarations_are_returned_unchanged():
    schema = obj({"path": PATH}, ["path"])
    assert contract_parameters([("files", schema), ("files_server", json.loads(json.dumps(schema)))]) == schema
    assert contract_parameters([("files", schema)]) == schema
    assert contract_parameters([]) == {}


def test_a_parameter_only_some_plugins_take_is_shown_and_marked_with_them():
    out = contract_parameters(
        [
            ("files", obj({"path": PATH, "max_bytes": MAX}, ["path"])),
            ("files_android", obj({"path": PATH}, ["path"])),
            ("files_server", obj({"path": PATH, "max_bytes": MAX, "binary": {"type": "boolean"}}, ["path"])),
        ]
    )
    assert list(out["properties"]) == ["path", "max_bytes", "binary"]
    assert out["properties"]["path"] == PATH
    assert out["properties"]["max_bytes"]["description"] == f"{ONLY_WITH} files, files_server"
    assert out["properties"]["binary"]["description"] == f"{ONLY_WITH} files_server"
    assert out["required"] == ["path"]


def test_a_required_parameter_some_plugins_lack_is_not_required():
    out = contract_parameters([("a", obj({"x": PATH}, ["x"])), ("b", obj({"y": PATH}))])
    assert "required" not in out
    assert out["properties"]["x"]["description"].endswith(f"({ONLY_WITH} a)")


def test_a_parameter_required_by_one_plugin_and_declared_by_all_is_required():
    out = contract_parameters([("a", obj({"x": PATH}, ["x"])), ("b", obj({"x": PATH, "z": MAX}))])
    assert out["required"] == ["x"]


def test_a_parameter_with_different_types_says_so():
    out = contract_parameters([("a", obj({"x": MAX})), ("b", obj({"x": PATH}))])
    assert out["properties"]["x"]["type"] == "integer"
    assert out["properties"]["x"]["description"] == f"{TYPE_DIFFERS} a"


def test_the_input_schemas_are_not_modified():
    a, b = obj({"x": PATH}), obj({"y": PATH})
    before = json.dumps([a, b], sort_keys=True)
    contract_parameters([("a", a), ("b", b)])
    assert json.dumps([a, b], sort_keys=True) == before


def _newest(folder: str, platform: str) -> dict:
    versions = [d for d in (REGISTRY / folder).iterdir() if (d / platform / "manifest.json").is_file()]
    best = max(versions, key=lambda d: tuple(int(x) for x in d.name.split(".")))
    return json.loads((best / platform / "manifest.json").read_text())


def _params(manifest: dict, cap_id: str) -> dict:
    return next(c["parameters"] for c in manifest["capabilities"] if c["id"] == cap_id)


def test_files_read_on_the_desktop_phone_and_server_agree_on_max_bytes():
    """files 1.2.7 renamed maxBytes to max_bytes (the library already read both), so the planner sees ONE name."""
    offers = [
        (m["id"], _params(m, "files.read"))
        for m in (_newest("files", "linux"), _newest("files", "android"), _newest("files_server", "linux"))
    ]
    out = contract_parameters(offers)
    assert "maxBytes" not in out["properties"]
    assert out["properties"]["path"].get("description", "").find(ONLY_WITH) == -1
    assert ONLY_WITH not in out["properties"]["max_bytes"].get("description", "")
    # files 1.2.8 declares binary too (its library already returned a binary file as a blob); Android lists it as
    # unsupported (files 1.2.8 android, PAI-ORCH-034 4.7).
    assert out["properties"]["binary"]["description"].endswith(f"{ONLY_WITH} files, files_server)")
    assert out["required"] == ["path"]


def test_app_launch_on_the_desktop_and_phone_agree_on_app():
    """phone 1.0.3 declares app (the shipped code already read it) instead of name / id."""
    offers = [(m["id"], _params(m, "app.launch")) for m in (_newest("desktop", "linux"), _newest("phone", "android"))]
    out = contract_parameters(offers)
    assert set(out["properties"]) == {"app", "url"}
    assert ONLY_WITH not in out["properties"]["app"]["description"]
    assert out["properties"]["url"]["description"].endswith(f"({ONLY_WITH} desktop)")


def _router(schemas: dict[str, dict]) -> dict:
    """describe_capabilities_with_schema for files.read offered by the given plugins (plugin id -> parameters)."""
    targets = [
        {"plugin_id": pid, "device_id": f"dev-{pid}", "executor_id": "device_executor", "device_type": "x"}
        for pid in schemas
    ]
    manifests = {
        pid: SimpleNamespace(
            capability_schemas={"files.read": {"description": "read", "parameters": params}},
            get_capability=lambda _id: None,
        )
        for pid, params in schemas.items()
    }
    router = CapabilityRouter.__new__(CapabilityRouter)
    router.builtin_registry = None
    router.plugin_manager = SimpleNamespace(
        get_catalog=lambda: [SimpleNamespace(id=pid, metadata={}) for pid in schemas],
        get_manifest=lambda pid, version=None: manifests.get(pid),
    )

    async def fake_targets(user_id):
        return {"files.read": targets}

    router.describe_capabilities = fake_targets
    return asyncio.run(router.describe_capabilities_with_schema("u"))["files.read"]


def test_the_router_shows_the_contract_not_the_first_targets_parameters():
    entry = _router(
        {"files": obj({"path": PATH, "maxBytes": MAX}, ["path"]), "files_server": obj({"path": PATH, "max_bytes": MAX})}
    )
    props = entry["parameters"]["properties"]
    assert set(props) == {"path", "maxBytes", "max_bytes"}
    assert props["maxBytes"]["description"] == f"{ONLY_WITH} files"
    assert props["max_bytes"]["description"] == f"{ONLY_WITH} files_server"


def test_the_router_keeps_a_single_plugins_parameters_as_declared():
    schema = obj({"path": PATH}, ["path"])
    assert _router({"files": schema})["parameters"] == schema
