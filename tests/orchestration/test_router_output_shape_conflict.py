"""When plugins that offer one capability declare different result shapes, the planner is shown none."""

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
