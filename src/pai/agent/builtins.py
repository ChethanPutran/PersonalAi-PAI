"""Deprecated import path (PAI-BIP-009): the family is declared in `pai.agent.plugin` and its handlers are in
`pai.agent.handlers`. Kept for one release for outside callers; removed in the next cleanup."""

from pai.agent.handlers import build_agent_capabilities
from pai.agent.plugin import PLUGIN, agent_plugin_info

__all__ = [
    "PLUGIN",
    "agent_plugin_info",
    "build_agent_capabilities",
]
