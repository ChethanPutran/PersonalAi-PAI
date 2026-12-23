"""Every built-in plugin's capabilities are hidden from a user until THAT user enables the plugin, then offered everywhere."""

from types import SimpleNamespace

import pytest

from pai.agent.handlers import build_agent_capabilities as _raw_build_agent_capabilities
from pai.agent.plugin import PLUGIN as _P_agent
from pai.agent.plugin import agent_plugin_info
from pai.documents.handlers import build_document_capabilities as _raw_build_document_capabilities
from pai.documents.plugin import DOCUMENTS_CAPABILITIES, documents_plugin_info
from pai.documents.plugin import PLUGIN as _P_doc
from pai.maps.handlers import build_maps_capabilities as _raw_build_maps_capabilities
from pai.maps.plugin import PLUGIN as _P_maps
from pai.maps.plugin import maps_plugin_info
from pai.notes.handlers import build_notes_capabilities as _raw_build_notes_capabilities
from pai.notes.plugin import NOTES_CAPABILITIES, notes_plugin_info
from pai.notes.plugin import PLUGIN as _P_notes
from pai.orchestration.builtin_capabilities import BuiltinCapabilityRegistry
from pai.orchestration.capability_router import CapabilityRouter
from pai.todo.handlers import build_todo_capabilities
from pai.todo.plugin import PLUGIN as _P_todo
from pai.todo.plugin import todo_plugin_info
from pai.websearch.handlers import build_web_search_capabilities as _raw_build_web_search_capabilities
from pai.websearch.plugin import PLUGIN as _P_web
from pai.websearch.plugin import web_search_plugin_info


def build_document_capabilities(*a, **k):
    """The family's capabilities as the app registers them (user-switched families are stamped on install)."""
    return _P_doc.stamped(_raw_build_document_capabilities(*a, **k))


def build_maps_capabilities(*a, **k):
    """The family's capabilities as the app registers them (user-switched families are stamped on install)."""
    return _P_maps.stamped(_raw_build_maps_capabilities(*a, **k))


def build_notes_capabilities(*a, **k):
    """The family's capabilities as the app registers them (user-switched families are stamped on install)."""
    return _P_notes.stamped(_raw_build_notes_capabilities(*a, **k))


def build_web_search_capabilities(*a, **k):
    """The family's capabilities as the app registers them (user-switched families are stamped on install)."""
    return _P_web.stamped(_raw_build_web_search_capabilities(*a, **k))


def build_agent_capabilities(*a, **k):
    """The family's capabilities as the app registers them (user-switched families are stamped on install)."""
    return _P_agent.stamped(_raw_build_agent_capabilities(*a, **k))


CASES = {
    "agent": (lambda: build_agent_capabilities(SimpleNamespace()), agent_plugin_info),
    "web_search": (lambda: build_web_search_capabilities(object()), web_search_plugin_info),
    "maps": (lambda: build_maps_capabilities(object()), maps_plugin_info),
    "notes": (lambda: build_notes_capabilities(object()), notes_plugin_info),
    "todo": (lambda: _P_todo.stamped(build_todo_capabilities(object())), todo_plugin_info),
    "documents": (
        lambda: build_document_capabilities(SimpleNamespace(), llm=object(), generation=object()),
        documents_plugin_info,
    ),
}


def _router(plugin_id, enabled):
    caps, info = CASES[plugin_id]
    registry = BuiltinCapabilityRegistry()
    for c in caps():
        registry.register(c)
    pm = SimpleNamespace(get_catalog=lambda: [info()])
    router = CapabilityRouter(
        device_manager=SimpleNamespace(), plugin_manager=pm, session_factory=None, builtin_registry=registry
    )

    async def ids(user_id):
        return set(enabled)

    router._user_enabled_plugin_ids = ids
    return router, [c.id for c in caps()]


@pytest.mark.asyncio
@pytest.mark.parametrize("pid", CASES)
async def test_hidden_until_enabled_then_offered(pid):
    router, cap_ids = _router(pid, set())
    assert not set(cap_ids) & set(await router._build_index("u1"))
    router, cap_ids = _router(pid, {pid})
    index = await router._build_index("u1")
    assert set(cap_ids) <= set(index) and all(not t.requires_device for c in cap_ids for t in index[c])
    other, _ = _router(pid, {"some_other_plugin"})
    assert not set(cap_ids) & set(await other._build_index("u1"))


@pytest.mark.asyncio
@pytest.mark.parametrize("pid", CASES)
async def test_the_planner_is_not_shown_a_plugin_the_user_has_not_enabled(pid):
    """The planner's list (`describe_capabilities_with_schema`) follows the index: a switched-off built-in plugin is
    not shown and then refused as `builtin_missing_from_index` (ISS-0393)."""
    router, cap_ids = _router(pid, set())
    assert not set(cap_ids) & set(await router.describe_capabilities_with_schema("u1"))
    router, cap_ids = _router(pid, {pid})
    assert set(cap_ids) <= set(await router.describe_capabilities_with_schema("u1"))


def test_plugin_info_matches_capabilities():
    assert tuple(documents_plugin_info().capabilities) == DOCUMENTS_CAPABILITIES
    assert tuple(notes_plugin_info().capabilities) == NOTES_CAPABILITIES
    for _pid, (caps, info) in CASES.items():
        assert info().builtin and sorted(info().capabilities) == sorted(c.id for c in caps())
