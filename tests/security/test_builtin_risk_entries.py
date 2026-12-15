"""Explicit risk entries for built-ins never lower a level (ISS-0352).

Built-ins that had no entry in ``security/risk/registry.py`` read ``DEFAULT_RISK``. They were given explicit entries at
exactly the level ``classify_risk`` derived for them at that point. ``DERIVED_BEFORE`` is that snapshot, taken on the
code before the entries were added, for EVERY built-in capability (the ones that already had an entry included), so:

* an explicit entry for a built-in equals the level it had before (no silent downgrade, and no silent change at all:
  raising one is a deliberate edit of this snapshot too);
* ``classify_risk`` is unchanged for every built-in, whether it has an entry yet or not.

A NEW built-in is not in the snapshot; ``test_builtin_contract.py`` makes it declare an explicit entry instead.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from pai.common.enums.permission import RiskLevel
from pai.orchestration.builtin_plugin_list import ALL_BUILTIN_PLUGINS
from pai.orchestration.builtin_plugins import BuiltinPluginSet
from pai.security.risk.registry import CAPABILITY_RISK_REGISTRY, classify_risk

#: classify_risk(id) for every built-in, recorded before the explicit entries of ISS-0352 were added.
DERIVED_BEFORE: dict[str, RiskLevel] = {
    "account.activity": RiskLevel.LOW,
    "admin.test.echo": RiskLevel.MEDIUM,
    "admin.test.fail": RiskLevel.MEDIUM,
    "admin.test.sleep": RiskLevel.MEDIUM,
    "admin.test.stream": RiskLevel.MEDIUM,
    "agent.cancel": RiskLevel.MEDIUM,
    "agent.list": RiskLevel.MEDIUM,
    "agent.message": RiskLevel.MEDIUM,
    "agent.start": RiskLevel.MEDIUM,
    "agent.status": RiskLevel.MEDIUM,
    "artifact.create": RiskLevel.MEDIUM,
    "artifact.inspect": RiskLevel.MEDIUM,
    "calc.eval": RiskLevel.LOW,
    "capability.list": RiskLevel.LOW,
    "data.select": RiskLevel.LOW,
    "device.list": RiskLevel.LOW,
    "document.ask": RiskLevel.MEDIUM,
    "document.create": RiskLevel.MEDIUM,
    "document.extract_tables": RiskLevel.MEDIUM,
    "document.generate_audio": RiskLevel.HIGH,
    "document.generate_image": RiskLevel.HIGH,
    "document.generate_video": RiskLevel.HIGH,
    "document.index": RiskLevel.MEDIUM,
    "document.list": RiskLevel.MEDIUM,
    "document.ocr": RiskLevel.MEDIUM,
    "document.parse": RiskLevel.MEDIUM,
    "document.query_table": RiskLevel.MEDIUM,
    "document.read": RiskLevel.MEDIUM,
    "document.search": RiskLevel.MEDIUM,
    "document.summarize": RiskLevel.MEDIUM,
    "document.unindex": RiskLevel.MEDIUM,
    "document.write": RiskLevel.MEDIUM,
    "image.describe": RiskLevel.MEDIUM,
    "maps.calculate_distance": RiskLevel.MEDIUM,
    "maps.calculate_eta": RiskLevel.MEDIUM,
    "maps.geocode": RiskLevel.MEDIUM,
    "maps.get_directions": RiskLevel.MEDIUM,
    "maps.get_place_details": RiskLevel.MEDIUM,
    "maps.get_route_options": RiskLevel.MEDIUM,
    "maps.get_static_map": RiskLevel.MEDIUM,
    "maps.reverse_geocode": RiskLevel.MEDIUM,
    "maps.search_nearby": RiskLevel.MEDIUM,
    "maps.search_places": RiskLevel.MEDIUM,
    "memory.search": RiskLevel.LOW,
    "notes.create": RiskLevel.MEDIUM,
    "notes.delete": RiskLevel.MEDIUM,
    "notes.export": RiskLevel.MEDIUM,
    "notes.get": RiskLevel.MEDIUM,
    "notes.link": RiskLevel.MEDIUM,
    "notes.list": RiskLevel.MEDIUM,
    "notes.organize": RiskLevel.MEDIUM,
    "notes.search": RiskLevel.MEDIUM,
    "notes.tag": RiskLevel.MEDIUM,
    "notes.update": RiskLevel.MEDIUM,
    "plan.continue": RiskLevel.LOW,
    "plugin.list": RiskLevel.LOW,
    "request.diagnose": RiskLevel.MEDIUM,
    "research.search_papers": RiskLevel.MEDIUM,
    "research.search_scholar": RiskLevel.MEDIUM,
    "schedule.create": RiskLevel.LOW,
    "schedule.delete": RiskLevel.LOW,
    "schedule.list": RiskLevel.LOW,
    "task.get": RiskLevel.MEDIUM,
    "task.list": RiskLevel.LOW,
    "text.format": RiskLevel.LOW,
    "text.render_list": RiskLevel.LOW,
    "text.summarize": RiskLevel.MEDIUM,
    "time.convert": RiskLevel.LOW,
    "time.now": RiskLevel.LOW,
    "transfer.cancel": RiskLevel.MEDIUM,
    "transfer.send": RiskLevel.HIGH,
    "transfer.stage": RiskLevel.HIGH,
    "transfer.status": RiskLevel.MEDIUM,
    "usage.get": RiskLevel.LOW,
    "watch.create": RiskLevel.MEDIUM,
    "watch.list": RiskLevel.MEDIUM,
    "watch.status": RiskLevel.MEDIUM,
    "watch.stop": RiskLevel.MEDIUM,
    "web.get_page_metadata": RiskLevel.MEDIUM,
    "web.resolve_url": RiskLevel.MEDIUM,
    "web.search": RiskLevel.MEDIUM,
    "web.search_images": RiskLevel.MEDIUM,
    "web.search_news": RiskLevel.MEDIUM,
    "web.search_places": RiskLevel.MEDIUM,
    "web.search_videos": RiskLevel.MEDIUM,
}


#: The services the families take (the same list tests/orchestration/test_builtin_contract.py builds them with).
_SERVICES = (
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


def _built_ids() -> list[str]:
    """Every capability id the built-in families register (services mocked: only the ids matter; OCR off)."""
    deps: dict[str, Any] = {name: MagicMock() for name in _SERVICES}
    deps["ocr"] = None
    return sorted(cap.id for caps in BuiltinPluginSet(ALL_BUILTIN_PLUGINS).build(deps).values() for cap in caps)


BUILT_IDS = _built_ids()


@pytest.mark.parametrize("cid", sorted(DERIVED_BEFORE))
def test_classify_risk_of_a_built_in_is_the_level_derived_before(cid: str) -> None:
    assert classify_risk(cid) == DERIVED_BEFORE[cid]


def test_every_explicit_entry_of_a_built_in_equals_its_derived_level() -> None:
    changed = {
        cid: (CAPABILITY_RISK_REGISTRY[cid].value, level.value)
        for cid, level in DERIVED_BEFORE.items()
        if cid in CAPABILITY_RISK_REGISTRY and CAPABILITY_RISK_REGISTRY[cid] != level
    }
    assert not changed, f"(entry, derived before) differ: {changed}"


def test_the_snapshot_covers_every_built_in_known_when_it_was_taken() -> None:
    """A built-in dropped from the snapshot would lose its guard; a new one is covered by the contract test."""
    assert set(DERIVED_BEFORE) <= set(BUILT_IDS)
