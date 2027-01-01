"""The table of effects: complete, never softer than the risk levels, and used where PAI repeats a step by itself."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from pai.common.enums.integrations import ToolEffect
from pai.common.enums.permission import RiskLevel
from pai.integrations.capabilities import EFFECT_POLICIES
from pai.orchestration.builtin_plugin_list import ALL_BUILTIN_PLUGINS
from pai.planning.stage_first import PROBE_CAPABILITY_IDS
from pai.security.risk import effects
from pai.security.risk.effects import CAPABILITY_EFFECTS, CapabilityEffect, effect_of, register_effect, safe_to_repeat
from pai.security.risk.registry import CAPABILITY_RISK_REGISTRY, classify_risk

REGISTRY = Path(__file__).resolve().parents[2] / "plugin_registry" / "plugins"
#: Names of permissions and of a denied action in the risk registry. No capability has them.
NO_CAPABILITIES = {"device.control", "network.request", "system.execute"}


def _plugin_capabilities() -> set[str]:
    found: set[str] = set()
    for manifest in REGISTRY.rglob("manifest.json"):
        found |= {capability["id"] for capability in json.loads(manifest.read_text("utf-8"))["capabilities"]}
    return found


def test_every_capability_has_an_entry() -> None:
    plugins = _plugin_capabilities()
    assert len(plugins) > 70 and ALL_BUILTIN_PLUGINS
    # test_builtin_contract.py makes every built-in declare its risk, so the risk registry names them all
    known = plugins | (set(CAPABILITY_RISK_REGISTRY) - NO_CAPABILITIES)
    assert sorted(known - set(CAPABILITY_EFFECTS)) == [], "decide what these do in security/risk/effects.py"


def test_no_capability_is_listed_twice() -> None:
    listed = Counter([*effects._READS, *effects._CHANGES, *effects._HARD_TO_UNDO])
    assert [capability for capability, times in listed.items() if times > 1] == []


def test_what_only_reads_is_never_a_high_risk() -> None:
    reads = {capability for capability, effect in CAPABILITY_EFFECTS.items() if effect is CapabilityEffect.READS}
    assert [c for c in sorted(reads) if classify_risk(c) in (RiskLevel.HIGH, RiskLevel.CRITICAL)] == []
    assert reads >= PROBE_CAPABILITY_IDS


@pytest.mark.parametrize(
    ("capability", "parameters", "effect", "repeat"),
    [
        ("files.read", {}, CapabilityEffect.READS, True),
        ("files.write", {"content": "a"}, CapabilityEffect.CHANGES, True),
        ("files.write", {"content": "a", "append": True}, CapabilityEffect.CHANGES, False),
        ("files.copy", {"overwrite": False}, CapabilityEffect.CHANGES, True),
        ("files.copy", {"overwrite": True}, CapabilityEffect.HARD_TO_UNDO, False),
        ("files.copy", {"overwrite": {"$ref": {"task": "a"}}}, CapabilityEffect.HARD_TO_UNDO, False),
        ("files.delete", {}, CapabilityEffect.HARD_TO_UNDO, False),
        ("notifications.send", {}, CapabilityEffect.CHANGES, False),
        ("camera.capture", {}, CapabilityEffect.CHANGES, True),
        ("shell.exec", {"command": "ls"}, CapabilityEffect.HARD_TO_UNDO, False),
        ("somebody.elses", {}, CapabilityEffect.HARD_TO_UNDO, False),
    ],
)
def test_what_a_call_does(capability: str, parameters: dict[str, Any], effect: CapabilityEffect, repeat: bool) -> None:
    assert effect_of(capability, parameters) is effect
    assert safe_to_repeat(capability, parameters) is repeat


def test_a_connected_service_says_it_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(effects, "CAPABILITY_EFFECTS", dict(CAPABILITY_EFFECTS))
    register_effect("service.list", CapabilityEffect.READS)
    assert effect_of("service.list") is CapabilityEffect.READS
    with pytest.raises(ValueError, match="already has the effect"):
        register_effect("files.delete", CapabilityEffect.READS)


def test_only_a_reading_tool_of_a_service_reads() -> None:
    assert {tool: policy.effect for tool, policy in EFFECT_POLICIES.items()} == {
        ToolEffect.READ: CapabilityEffect.READS,
        ToolEffect.WRITE: CapabilityEffect.CHANGES,
        ToolEffect.OUTWARD: CapabilityEffect.HARD_TO_UNDO,
        ToolEffect.DESTRUCTIVE: CapabilityEffect.HARD_TO_UNDO,
        ToolEffect.UNKNOWN: CapabilityEffect.HARD_TO_UNDO,
    }
