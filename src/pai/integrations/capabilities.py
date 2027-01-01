"""A service's tools as PAI capabilities: what the planner, authorization and the approval dialog see of them.

Everything here follows from the connector file. Only the parameter types come from the server (``tools.offered_tools``).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pai.common.enums.integrations import MCP_EXECUTOR, SERVER_TARGET, AuthKind, ToolEffect
from pai.common.enums.permission import ConsentScope, RiskLevel
from pai.common.enums.task import TaskType
from pai.integrations.catalog import ConnectorSpec, ToolRule
from pai.plugins.manifest import PluginManifest
from pai.plugins.manifest_enums import PluginLanguage, RuntimeKind
from pai.security.risk.effects import CapabilityEffect
from pai.version import MANIFEST_SCHEMA_MAX, RUNTIME_VERSION

#: The task may take this much longer than the call itself, so the call's own, clearer timeout is the one reported.
DEADLINE_MARGIN_SECONDS = 5


@dataclass(frozen=True)
class EffectPolicy:
    """What an effect means for safety. The one place that says it."""

    risk: RiskLevel
    asks: bool
    side_effects: str  # the manifest's word for what running it again does
    effect: CapabilityEffect
    broadest_grant: ConsentScope | None = None  # None: whatever the risk level allows


EFFECT_POLICIES: Mapping[ToolEffect, EffectPolicy] = {
    ToolEffect.READ: EffectPolicy(RiskLevel.MEDIUM, asks=False, side_effects="none", effect=CapabilityEffect.READS),
    ToolEffect.WRITE: EffectPolicy(RiskLevel.MEDIUM, asks=True, side_effects="reversible", effect=CapabilityEffect.CHANGES),
    ToolEffect.OUTWARD: EffectPolicy(RiskLevel.HIGH, True, "irreversible", CapabilityEffect.HARD_TO_UNDO, ConsentScope.ONCE),
    ToolEffect.DESTRUCTIVE: EffectPolicy(RiskLevel.HIGH, True, "irreversible", CapabilityEffect.HARD_TO_UNDO, ConsentScope.ONCE),
    ToolEffect.UNKNOWN: EffectPolicy(RiskLevel.HIGH, True, "irreversible", CapabilityEffect.HARD_TO_UNDO, ConsentScope.SESSION),
}


def _confirmation_reason(spec: ConnectorSpec, effect: ToolEffect) -> str:
    if effect is ToolEffect.UNKNOWN:
        return f"You added {spec.name} yourself. PAI does not know what this action does there."
    return f"This changes something in your {spec.name} account." if EFFECT_POLICIES[effect].asks else ""


def _capability(spec: ConnectorSpec, tool: str, rule: ToolRule) -> dict[str, Any]:
    policy = EFFECT_POLICIES[rule.effect]
    return {
        "id": spec.capability_id(tool),
        "description": rule.description,
        "risk": policy.risk.value,
        "requireConfirmation": policy.asks,
        "confirmationReason": _confirmation_reason(spec, rule.effect) or None,
        "maxGrantScope": policy.broadest_grant,
        "retryable": rule.effect is ToolEffect.READ,  # anything else may have happened although the answer was lost
        "sideEffects": policy.side_effects,
        "timeoutSeconds": rule.timeout_seconds + DEADLINE_MARGIN_SECONDS,
        "sensitiveResult": spec.auth is not AuthKind.NONE,  # someone's own data: traces do not keep it
    }


def service_manifest(spec: ConnectorSpec) -> PluginManifest:
    """The service in the plugin manifest format, so authorization treats its tools like any plugin's.

    It carries no parameters: their types differ per connection and are checked against the entry (``tool_entry``).
    """
    return PluginManifest.model_validate(
        {
            "schemaVersion": MANIFEST_SCHEMA_MAX,
            "id": spec.id,
            "name": spec.name,
            "version": RUNTIME_VERSION,
            "description": spec.description,
            "author": "PAI",
            "license": "MIT",
            "type": PluginLanguage.PYTHON.value,
            "runtime": {"kind": RuntimeKind.SERVER.value, "nativeModule": __name__, "minPaiVersion": RUNTIME_VERSION},
            "deviceTypes": ["server"],
            "capabilities": [_capability(spec, tool, rule) for tool, rule in spec.tools.items()],
        }
    )


def tool_entry(spec: ConnectorSpec, tool: str, parameters: dict[str, Any]) -> dict[str, Any]:
    """One tool as the capability router describes it to the planner and to agents."""
    rule = spec.tools[tool]
    policy = EFFECT_POLICIES[rule.effect]
    capability = spec.capability_id(tool)
    return {
        "id": capability,
        "requires_confirmation": policy.asks,
        "confirmation_reason": _confirmation_reason(spec, rule.effect),
        "retryable": rule.effect is ToolEffect.READ,
        "task_type": TaskType.ONE_SHOT.value,
        "timeout_seconds": rule.timeout_seconds + DEADLINE_MARGIN_SECONDS,
        "precondition": None,
        "description": rule.description,
        "plugin_metadata": {},
        "parameters": parameters,
        "output": None,  # not promised by the service in words PAI checked
        "targets": [
            {
                "plugin_id": spec.id,
                "device_id": SERVER_TARGET,
                "executor_id": MCP_EXECUTOR,
                "device_type": "server",
                "plugin_version": None,
            }
        ],
    }
