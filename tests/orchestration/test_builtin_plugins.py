"""Built-in capability families are declared as BuiltinPlugin and registered in one place."""

import pytest

from pai.orchestration.builtin_capabilities import BuiltinCapability, BuiltinCapabilityRegistry
from pai.orchestration.builtin_plugins import BuiltinPlugin, BuiltinPluginError, BuiltinPluginSet
from pai.orchestration.builtins.devices import PLUGIN as DEVICE
from pai.orchestration.builtins.schedule import PLUGIN as SCHEDULE
from pai.orchestration.builtins.tasks import PLUGIN as TASK
from pai.text.builtins import PLUGIN as TEXT

DEPS = {
    "session_factory": object(),
    "scheduler_service": object(),
    "schedule_validator": None,
    "task_manager": object(),
    "device_manager": object(),
    "llm": object(),
    "prompt_guard": None,
}


def _cap(cid):
    async def h(params, **_):
        return {}

    return BuiltinCapability(id=cid, description="d", parameters={"type": "object"}, handler=h)


def test_the_core_families_register_exactly_these_capabilities():
    """Snapshot: a change here must be deliberate (a capability dropped or renamed breaks saved plans)."""
    reg = BuiltinCapabilityRegistry()
    report = BuiltinPluginSet([SCHEDULE, TASK, DEVICE, TEXT]).install(DEPS, reg)
    assert report == {
        "schedule": ["schedule.create", "schedule.list", "schedule.delete"],
        "task": ["task.list", "task.get"],
        "device": ["device.list"],
        "text": ["text.summarize"],
    }
    assert sorted(c.id for c in reg.list_all()) == sorted(i for ids in report.values() for i in ids)


def test_a_plugin_whose_services_are_missing_is_skipped_not_half_registered():
    reg = BuiltinCapabilityRegistry()
    report = BuiltinPluginSet([TEXT, DEVICE]).install({"device_manager": object(), "llm": None}, reg)
    assert list(report) == ["device"] and not reg.has("text.summarize")


def test_every_capability_id_starts_with_its_plugins_prefix():
    bad = BuiltinPlugin(id="demo", title="Demo", build=lambda deps: [_cap("demo.one"), _cap("other.two")])
    with pytest.raises(BuiltinPluginError, match=r"other\.two"):
        BuiltinPluginSet([bad]).build({})
    ok = BuiltinPlugin(
        id="assist",
        title="Assist",
        prefixes=("calc.", "time."),
        build=lambda deps: [_cap("calc.eval"), _cap("time.now")],
    )
    assert [c.id for c in BuiltinPluginSet([ok]).build({})["assist"]] == ["calc.eval", "time.now"]


def test_a_plugin_id_cannot_be_declared_twice():
    p = BuiltinPlugin(id="x", title="X", build=lambda d: [])
    with pytest.raises(BuiltinPluginError):
        BuiltinPluginSet([p, p])


def test_every_family_is_declared_and_registers_the_known_capabilities():
    """Snapshot of ALL families."""
    from unittest.mock import MagicMock

    from pai.orchestration.builtin_plugin_list import ALL_BUILTIN_PLUGINS

    deps = {
        k: MagicMock()
        for k in (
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
            "todo_store",
            "plugin_manager",
            "capability_router",
            "memory_manager",
            "admin_test_task_manager",
            "generation",
            "transfer_service",
        )
    }
    deps["ocr"] = None
    reg = BuiltinCapabilityRegistry()
    report = BuiltinPluginSet(ALL_BUILTIN_PLUGINS).install(deps, reg)
    assert list(report) == [
        "schedule",
        "task",
        "device",
        "text",
        "text_render",
        "data_ops",
        "assist",
        "agent",
        "watch",
        "transfer",
        "artifact",
        "vision",
        "document",
        "web_search",
        "maps",
        "notes",
        "todo",
        "admin_test",
    ]
    ids = {c for caps in report.values() for c in caps}
    assert {
        "schedule.create",
        "task.get",
        "device.list",
        "text.summarize",
        "text.render_list",
        "data.select",
        "text.format",
        "calc.eval",
        "time.convert",
        "agent.start",
        "watch.create",
        "image.describe",
        "document.search",
        "document.ask",
        "document.generate_video",
        "web.search",
        "research.search_papers",
        "maps.geocode",
        "notes.create",
        "todo.add",
        "admin.test.echo",
        "transfer.send",
        "transfer.cancel",
        "artifact.create",
        "artifact.inspect",
    } <= ids
    for pid, caps in report.items():
        plugin = next(p for p in ALL_BUILTIN_PLUGINS if p.id == pid)
        assert caps and all(plugin.owns(c) for c in caps)


def test_metadata_is_declared_on_the_family_and_read_by_the_planner_side_code():
    import pai.orchestration.builtin_plugin_list  # noqa: F401
    from pai.orchestration.builtin_metadata import family_keywords, output_trusted

    assert all(
        output_trusted(c)
        for c in ("calc.eval", "time.now", "task.list", "schedule.list", "device.list", "usage.get")
    )
    assert not any(
        output_trusted(c) for c in ("web.search", "notes.get", "todo.list", "document.read", "text.summarize", "text.render_list", "artifact.create", "watch.status")
    )
    assert {"transfer", "watch", "agent", "artifact"} <= set(family_keywords())
