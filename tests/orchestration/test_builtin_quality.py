"""Every built-in capability meets one standard (description, schema, output shape, confirmation, family switch)."""

from unittest.mock import MagicMock

import pytest

from pai.orchestration.builtin_plugin_list import ALL_BUILTIN_PLUGINS
from pai.orchestration.builtin_plugins import BuiltinPluginSet


def _all():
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
            "plugin_manager",
            "capability_router",
            "memory_manager",
            "admin_test_task_manager",
            "generation",
            "transfer_service",
        )
    }
    deps["ocr"] = None
    caps = BuiltinPluginSet(ALL_BUILTIN_PLUGINS).build(deps)
    return [(pid, c) for pid, cs in caps.items() for c in cs]


CAPS = _all()
IDS = [c.id for _, c in CAPS]


@pytest.mark.parametrize("pid,cap", CAPS, ids=IDS)
def test_a_builtin_capability_meets_the_standard(pid, cap):
    assert len(cap.description.strip()) >= 20, "describe what it does (the planner reads this)"
    params = cap.parameters
    assert isinstance(params, dict) and params.get("type") == "object", "parameters is a JSON-Schema object"
    props = params.get("properties", {})
    assert isinstance(props, dict) and set(params.get("required", [])) <= set(props), (
        "required names must be declared properties"
    )
    assert all(isinstance(v, dict) for v in props.values())
    assert cap.output is not None, (
        "declare `output=` (later tasks may reference its fields) and run the handler in a test that validates it"
    )
    if cap.requires_confirmation:
        assert cap.confirmation_reason.strip(), "say why the user is asked"
    if cap.timeout_seconds is not None:
        assert cap.timeout_seconds > 0


def test_a_user_switched_family_is_stamped_and_the_others_are_not():
    for plugin in ALL_BUILTIN_PLUGINS:
        caps = BuiltinPluginSet([plugin]).build({k: MagicMock() for k in plugin.requires}).get(plugin.id, [])
        for c in caps:
            assert c.requires_user_enable == plugin.user_switched, c.id
            assert (c.plugin_id == plugin.info().id) if plugin.user_switched else True


def test_no_two_families_register_the_same_capability_id():
    assert len(IDS) == len(set(IDS))


_SNAKE = __import__("re").compile(r"^[a-z][a-z0-9]*(_[a-z0-9]+)*$")


def _names(properties, prefix=""):
    for name, spec in (properties or {}).items():
        yield prefix + name
        if isinstance(spec, dict):
            yield from _names(spec.get("properties"), prefix + name + ".")
            if isinstance(spec.get("items"), dict):
                yield from _names(spec["items"].get("properties"), prefix + name + "[].")


@pytest.mark.parametrize("pid,cap", CAPS, ids=IDS)
def test_a_builtin_capability_and_its_parameters_are_snake_case(pid, cap):
    """Capability ids (`maps.get_directions`) and parameter names (`max_bytes`) are snake_case segments."""
    assert all(_SNAKE.match(part) for part in cap.id.split(".")), cap.id
    bad = [n for n in _names(cap.parameters.get("properties")) if not all(_SNAKE.match(p.replace("[]", "")) for p in n.split("."))]
    assert not bad, f"{cap.id}: parameter names must be snake_case: {bad}"
