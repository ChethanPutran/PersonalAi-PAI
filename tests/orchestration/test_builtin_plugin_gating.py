"""Every built-in plugin's capabilities are hidden from a user until THAT user enables the plugin, then offered everywhere."""
from types import SimpleNamespace

import pytest

from pai.agent.builtins import build_agent_capabilities
from pai.agent.plugin import agent_plugin_info
from pai.documents.builtins import DOCUMENTS_CAPABILITIES, build_document_capabilities, documents_plugin_info
from pai.maps.plugin import build_maps_capabilities, maps_plugin_info
from pai.notes.plugin import NOTES_CAPABILITIES, build_notes_capabilities, notes_plugin_info
from pai.orchestration.builtin_capabilities import BuiltinCapabilityRegistry
from pai.orchestration.capability_router import CapabilityRouter
from pai.websearch.plugin import build_web_search_capabilities, web_search_plugin_info

CASES = {
    "agent": (lambda: build_agent_capabilities(SimpleNamespace()), agent_plugin_info),
    "web_search": (lambda: build_web_search_capabilities(object()), web_search_plugin_info),
    "maps": (lambda: build_maps_capabilities(object()), maps_plugin_info),
    "notes": (lambda: build_notes_capabilities(object()), notes_plugin_info),
    "documents": (lambda: build_document_capabilities(SimpleNamespace(), llm=object(), generation=object()), documents_plugin_info),
}


def _router(plugin_id, enabled):
    caps, info = CASES[plugin_id]
    registry = BuiltinCapabilityRegistry()
    for c in caps():
        registry.register(c)
    pm = SimpleNamespace(get_catalog=lambda: [info()])
    router = CapabilityRouter(device_manager=SimpleNamespace(), plugin_manager=pm, session_factory=None, builtin_registry=registry)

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


def test_plugin_info_matches_capabilities():
    assert tuple(documents_plugin_info().capabilities) == DOCUMENTS_CAPABILITIES
    assert tuple(notes_plugin_info().capabilities) == NOTES_CAPABILITIES
    for pid, (caps, info) in CASES.items():
        assert info().builtin and sorted(info().capabilities) == sorted(c.id for c in caps())
