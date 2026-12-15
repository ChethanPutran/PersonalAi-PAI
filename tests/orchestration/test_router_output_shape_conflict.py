"""When plugins that offer one capability declare different result shapes, the planner is shown only the part they
all agree on (open where they differ), or nothing when they agree on nothing."""

import asyncio
from types import SimpleNamespace

from pai.orchestration.capability_router import CapabilityRouter

STR = {"type": "object", "properties": {"entries": {"type": "string"}}}
LIST = {"type": "object", "properties": {"entries": {"type": "array", "items": {"type": "string"}}}}


def manifest(output):
    schema = {"description": "list", "parameters": {"type": "object", "properties": {}}, "output": output}
    return SimpleNamespace(capability_schemas={"files.list": schema}, get_capability=lambda _id: None)


def describe(outputs):
    targets = [
        {
            "plugin_id": pid,
            "device_id": f"dev-{pid}",
            "executor_id": "device_executor",
            "device_type": "x",
            "plugin_version": "1.0.0",
        }
        for pid in outputs
    ]
    manifests = {pid: manifest(out) for pid, out in outputs.items()}
    router = CapabilityRouter.__new__(CapabilityRouter)
    router.builtin_registry = None
    router.plugin_manager = SimpleNamespace(
        get_catalog=lambda: [SimpleNamespace(id=pid, metadata={}) for pid in outputs],
        get_manifest=lambda pid, version=None: manifests.get(pid),
    )

    async def fake_targets(user_id):
        return {"files.list": targets}

    router.describe_capabilities = fake_targets
    return asyncio.run(router.describe_capabilities_with_schema("u"))["files.list"]


def test_plugins_that_disagree_on_the_result_shape_declare_none():
    assert describe({"files": STR, "files_server": LIST})["output"] is None


def test_plugins_that_agree_keep_the_shape():
    assert describe({"files": LIST, "files_server": LIST})["output"] == LIST
    assert describe({"files": STR})["output"] == STR


ITEMS = {
    "type": "array",
    "items": {"type": "object", "properties": {"name": {"type": "string"}, "size": {"type": "integer"}}},
}


def test_plugins_that_partly_agree_share_the_common_fields_and_stay_open():
    """files 1.2.6 (entries = text) and files_server 1.1.9 (entries = names) both declare `items`: the planner is shown
    `items` (so a data.select over it is checked), and `entries`, where they differ, is left open (not refused)."""
    native = {"type": "object", "properties": {"entries": {"type": "string"}, "items": ITEMS, "path": {"type": "string"}}}
    server = {
        "type": "object",
        "properties": {
            "entries": {"type": "array", "items": {"type": "string", "description": "a name"}},
            "items": {**ITEMS, "description": "other words"},
            "path": {"type": "string"},
            "details": {"type": "string"},
        },
    }
    out = describe({"files": native, "files_server": server})["output"]
    assert set(out["properties"]) == {"items", "path"} and out["additionalProperties"] is True
    assert out["properties"]["items"]["items"]["properties"]["size"] == {"type": "integer"}
