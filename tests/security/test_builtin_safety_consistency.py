"""Safety facts about built-ins stay in the security package (risk registry, bound parameters); these tests keep them
consistent with the built-ins themselves, so a new capability cannot quietly default its way past a decision."""

from unittest.mock import MagicMock

from pai.orchestration.builtin_plugin_list import ALL_BUILTIN_PLUGINS
from pai.orchestration.builtin_plugins import BuiltinPluginSet
from pai.security.consent.binding import BOUND_PARAMETERS
from pai.security.risk.registry import CAPABILITY_RISK_REGISTRY


def _caps():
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
    return {c.id: c for cs in BuiltinPluginSet(ALL_BUILTIN_PLUGINS).build(deps).values() for c in cs}


CAPS = _caps()


def test_every_built_in_that_asks_first_has_an_explicit_risk_level():
    missing = sorted(i for i, c in CAPS.items() if c.requires_confirmation and i not in CAPABILITY_RISK_REGISTRY)
    assert not missing, f"classify these in security/risk/registry.py: {missing}"


def test_bound_parameters_of_a_built_in_are_declared_parameters_of_it():
    for cap_id, names in BOUND_PARAMETERS.items():
        if cap_id in CAPS:
            assert set(names) <= set(CAPS[cap_id].parameters.get("properties", {})), cap_id


def test_a_built_in_with_bound_parameters_asks_first():
    for cap_id in BOUND_PARAMETERS:
        if cap_id in CAPS:
            assert CAPS[cap_id].requires_confirmation, f"{cap_id} pins parameters, so it must ask"


def test_the_generation_capabilities_spend_money_so_they_are_high_risk():
    from pai.common.enums.permission import RiskLevel

    for cap_id in ("document.generate_image", "document.generate_audio", "document.generate_video"):
        assert CAPABILITY_RISK_REGISTRY[cap_id] == RiskLevel.HIGH
