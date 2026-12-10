"""Every built-in capability meets one standard (description, schema, output shape, confirmation, family switch)."""
from unittest.mock import MagicMock

import pytest

from pai.orchestration.builtin_capabilities import BuiltinCapabilityRegistry
from pai.orchestration.builtin_plugin_list import ALL_BUILTIN_PLUGINS
from pai.orchestration.builtin_plugins import BuiltinPluginSet


def _all():
    deps = {k: MagicMock() for k in (
        "session_factory", "scheduler_service", "task_manager", "device_manager", "llm", "agent_runtime", "watch_service",
        "artifact_store", "document_service", "web_search", "maps", "note_store", "plugin_manager", "capability_router",
        "memory_manager", "admin_test_task_manager", "generation", "transfer_service")}
    deps["ocr"] = None
    caps = BuiltinPluginSet(ALL_BUILTIN_PLUGINS).build(deps)
    return [(pid, c) for pid, cs in caps.items() for c in cs]


CAPS = _all()
IDS = [c.id for _, c in CAPS]

#: Capabilities that do not describe their result yet (a plan cannot pass a field of their result to a later task).
#: This list only shrinks: a NEW capability must declare `output=`, and one that gains it must be removed here.
NO_OUTPUT_SHAPE = frozenset({
    "admin.test.echo",
    "admin.test.fail",
    "admin.test.sleep",
    "admin.test.stream",
    "artifact.inspect",
    "document.ask",
    "document.create",
    "document.extract_tables",
    "document.generate_audio",
    "document.generate_image",
    "document.generate_video",
    "document.index",
    "document.list",
    "document.ocr",
    "document.parse",
    "document.query_table",
    "document.read",
    "document.search",
    "document.summarize",
    "document.unindex",
    "document.write",
    "maps.calculate_distance",
    "maps.get_place_details",
    "maps.get_route_options",
    "maps.get_static_map",
    "maps.reverse_geocode",
    "notes.create",
    "notes.delete",
    "notes.export",
    "notes.get",
    "notes.link",
    "notes.list",
    "notes.organize",
    "notes.search",
    "notes.tag",
    "notes.update",
    "research.search_papers",
    "research.search_scholar",
    "web.get_page_metadata",
    "web.resolve_url",
})


@pytest.mark.parametrize("pid,cap", CAPS, ids=IDS)
def test_a_builtin_capability_meets_the_standard(pid, cap):
    assert len(cap.description.strip()) >= 20, "describe what it does (the planner reads this)"
    params = cap.parameters
    assert isinstance(params, dict) and params.get("type") == "object", "parameters is a JSON-Schema object"
    props = params.get("properties", {})
    assert isinstance(props, dict) and set(params.get("required", [])) <= set(props), "required names must be declared properties"
    assert all(isinstance(v, dict) for v in props.values())
    assert cap.output is not None or cap.id in NO_OUTPUT_SHAPE, "declare `output=` (later tasks may reference its fields)"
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


def test_the_list_of_capabilities_without_an_output_shape_only_shrinks():
    declared = {c.id for _, c in CAPS if c.output is not None}
    assert not (declared & NO_OUTPUT_SHAPE), f"now declare an output: remove from NO_OUTPUT_SHAPE: {sorted(declared & NO_OUTPUT_SHAPE)}"
