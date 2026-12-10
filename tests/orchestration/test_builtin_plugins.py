"""Built-in capability families are declared as BuiltinPlugin and registered in one place."""
from types import SimpleNamespace

import pytest

from pai.orchestration.builtin_capabilities import BuiltinCapability, BuiltinCapabilityRegistry
from pai.orchestration.builtin_plugins import BuiltinPlugin, BuiltinPluginError, BuiltinPluginSet
from pai.orchestration.builtins.devices import PLUGIN as DEVICE
from pai.orchestration.builtins.schedule import PLUGIN as SCHEDULE
from pai.orchestration.builtins.tasks import PLUGIN as TASK
from pai.orchestration.builtins.text import PLUGIN as TEXT

DEPS = {"session_factory": object(), "scheduler_service": object(), "schedule_validator": None,
        "task_manager": object(), "device_manager": object(), "llm": object(), "prompt_guard": None}


def _cap(cid):
    async def h(params, **_): return {}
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
    with pytest.raises(BuiltinPluginError, match="other.two"):
        BuiltinPluginSet([bad]).build({})
    ok = BuiltinPlugin(id="assist", title="Assist", prefixes=("calc.", "time."), build=lambda deps: [_cap("calc.eval"), _cap("time.now")])
    assert [c.id for c in BuiltinPluginSet([ok]).build({})["assist"]] == ["calc.eval", "time.now"]


def test_a_plugin_id_cannot_be_declared_twice():
    p = BuiltinPlugin(id="x", title="X", build=lambda d: [])
    with pytest.raises(BuiltinPluginError):
        BuiltinPluginSet([p, p])
