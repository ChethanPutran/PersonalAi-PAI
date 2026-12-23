"""Connects the integrations feature to the rest of PAI at startup. ``app_context`` calls it once."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pai.common.enums.integrations import ToolEffect
from pai.config.models.integrations import IntegrationsConfig
from pai.executors.manager import ExecutorManager
from pai.executors.mcp import McpExecutor
from pai.integrations.capabilities import EFFECT_POLICIES, service_manifest
from pai.integrations.catalog import ConnectorSpec, load_connectors
from pai.integrations.client import ServiceClient
from pai.integrations.service import IntegrationService
from pai.orchestration.builtin_metadata import register_keywords, register_literal, register_read_only
from pai.orchestration.capability_router import CapabilityRouter
from pai.plugins.manager import PluginManager
from pai.security.manager import SecurityManager
from pai.security.risk.registry import register_risk


def register_connector(spec: ConnectorSpec, plugins: PluginManager) -> None:
    """Tell the safety and planning code what a service's tools are, from its connector file."""
    plugins.register_service(service_manifest(spec))
    register_keywords(spec.id, spec.keywords)
    for tool, rule in spec.tools.items():
        capability = spec.capability_id(tool)
        register_risk(capability, EFFECT_POLICIES[rule.effect].risk)
        register_literal(capability, rule.literal)
        if rule.effect is ToolEffect.READ:
            register_read_only(capability)


def build_integrations(
    config: IntegrationsConfig,
    sessions: async_sessionmaker[AsyncSession],
    *,
    plugins: PluginManager,
    router: CapabilityRouter,
    security: SecurityManager,
    executors: ExecutorManager,
    client: ServiceClient | None = None,
) -> IntegrationService | None:
    """The running service, known to the router, authorization and the executors; None while switched off."""
    if not config.enabled:
        return None
    service = IntegrationService(
        load_connectors(Path(config.directory)),
        sessions,
        client or ServiceClient(max_result_bytes=config.max_result_bytes),
        on_change=router.invalidate,
        audit=security.audit_logger,
    )
    for spec in service.connectors.values():
        register_connector(spec, plugins)
    router.services = service
    security.services = service
    executors.register(McpExecutor(service))
    return service
