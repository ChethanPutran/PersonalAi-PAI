"""Connects the integrations feature to the rest of PAI at startup. ``app_context`` calls it once."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from loguru import logger
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pai.common.enums.integrations import AuthKind, SignInClient, ToolEffect
from pai.config.app import SecretSettings
from pai.config.models.integrations import IntegrationsConfig
from pai.executors.manager import ExecutorManager
from pai.executors.mcp import AskAboutTask, McpExecutor
from pai.integrations.capabilities import EFFECT_POLICIES, service_manifest
from pai.integrations.catalog import ConnectorSpec, load_connectors
from pai.integrations.client import ServiceClient
from pai.integrations.custom import PublicOnlyTransport
from pai.integrations.file_text import file_text
from pai.integrations.oauth import BrowserSignIn, ClientKeys, build_oauth_app
from pai.integrations.servers import onedrive, outlook, teams, youtube
from pai.integrations.servers.local import LocalServers
from pai.integrations.service import IntegrationService
from pai.notifications.feed import NewNotification, NotificationFeed, NotificationKind, NotificationLevel, SubjectType
from pai.orchestration.builtin_metadata import (
    register_family_summary,
    register_keywords,
    register_literal,
    register_private,
    register_read_only,
)
from pai.orchestration.capability_router import CapabilityRouter
from pai.plugins.manager import PluginManager
from pai.security.manager import SecurityManager
from pai.security.risk.effects import register_effect
from pai.security.risk.registry import register_risk
from pai.storage.repositories.oauth_store import DatabaseOAuthStore
from pai_providers.quota import QuotaLedger


def register_connector(spec: ConnectorSpec, plugins: PluginManager) -> None:
    """Tell the safety and planning code what a service's tools are, from its connector file."""
    plugins.register_service(service_manifest(spec))
    register_keywords(spec.id, spec.keywords)
    register_family_summary(spec.id, f"{spec.name}: {spec.description}")
    for tool, rule in spec.tools.items():
        capability = spec.capability_id(tool)
        register_risk(capability, EFFECT_POLICIES[rule.effect].risk)
        register_effect(capability, EFFECT_POLICIES[rule.effect].effect)
        register_literal(capability, rule.literal)
        if spec.auth is not AuthKind.NONE:
            register_private(capability)
        if rule.effect is ToolEffect.READ:
            register_read_only(capability)


def _client_keys(secrets: SecretSettings) -> dict[SignInClient, ClientKeys]:
    """The companies where the owner registered PAI."""
    google = (secrets.integrations_google_client_id, secrets.integrations_google_client_secret)
    microsoft = (secrets.integrations_microsoft_client_id, secrets.integrations_microsoft_client_secret)
    found = {
        SignInClient.GOOGLE: google,
        SignInClient.MICROSOFT: microsoft,
        SignInClient.MICROSOFT_WORK: microsoft,
    }
    return {company: ClientKeys(name, secret) for company, (name, secret) in found.items() if name and secret}


def _own_servers() -> LocalServers:
    """PAI's own MCP servers, for the services that have none PAI could use."""
    mail = {host: outlook.build_app(account) for account, host in outlook.HOSTS.items()}
    files = {host: onedrive.build_app(account, file_text) for account, host in onedrive.HOSTS.items()}
    microsoft = {f"https://{host}": app for host, app in {**mail, **files, teams.HOST: teams.build_app()}.items()}
    return LocalServers({youtube.ORIGIN: youtube.build_app(), **microsoft})


def _usable(
    connectors: Mapping[str, ConnectorSpec], keys: Mapping[SignInClient, ClientKeys]
) -> dict[str, ConnectorSpec]:
    """Without the services nobody could sign in to: a Connect button that cannot work helps no user."""
    missing = [spec for spec in connectors.values() if spec.client and spec.client not in keys]
    for spec in missing:
        company = str(spec.client).removesuffix("_work").upper()
        name = f"INTEGRATIONS__{company}__CLIENT_ID"
        logger.info("Integrations: {} is not offered: {} and ..._SECRET are not set in .env", spec.name, name)
    return {spec.id: spec for spec in connectors.values() if spec not in missing}


def _address(config: IntegrationsConfig, api_prefix: str) -> str | None:
    """Where a browser reaches the API; None while the server has no address a service could send it back to."""
    return config.public_base_url + api_prefix if config.public_base_url else None


def build_sign_in(
    config: IntegrationsConfig, service: IntegrationService | None, api_prefix: str
) -> BrowserSignIn | None:
    """Browser sign-ins for the running service; None when it is off or has no public address."""
    address = _address(config, api_prefix)
    return BrowserSignIn(service, address) if service is not None and address else None


def build_integrations(
    config: IntegrationsConfig,
    secrets: SecretSettings,
    sessions: async_sessionmaker[AsyncSession],
    *,
    plugins: PluginManager,
    router: CapabilityRouter,
    security: SecurityManager,
    executors: ExecutorManager,
    feed: NotificationFeed,
    ask: AskAboutTask,
    api_prefix: str,
    data_directory: Path,
    client: ServiceClient | None = None,
) -> IntegrationService | None:
    """The running service, known to the router, authorization and the executors; None while switched off."""
    if not config.enabled:
        return None
    keys = _client_keys(secrets)
    connectors = _usable(load_connectors(Path(config.directory)), keys)
    address = _address(config, api_prefix)
    hosts = frozenset(host.lower() for host in config.custom_server_hosts)
    local = _own_servers()

    async def tell_the_user(user_id: str, connector_id: str) -> None:
        name = service.spec(connector_id).name
        entry = NewNotification(
            user_id=user_id,
            kind=NotificationKind.INTEGRATION,
            level=NotificationLevel.ATTENTION,
            title=f"Connect {name} again",
            body=f"{name} no longer accepts PAI, so PAI cannot use it. Open Integrations to connect it again.",
            subject_type=SubjectType.INTEGRATION,
            subject_id=connector_id,
        )
        try:
            await feed.record(entry)
        except SQLAlchemyError as err:  # the request that met the refusal has its own answer to give
            logger.warning("Integrations: no notification that {} needs connecting again: {}", connector_id, err)

    service = IntegrationService(
        connectors,
        sessions,
        client
        or ServiceClient(
            max_result_bytes=config.max_result_bytes, mounts=local.mounts, custom=lambda: PublicOnlyTransport(hosts)
        ),
        on_change=router.invalidate,
        audit=security.audit_logger,
        forget_approvals=lambda user_id, capability: security.consents.revoke_grants(user_id, capability=capability),
        on_refused=tell_the_user,
        oauth=build_oauth_app(connectors, DatabaseOAuthStore(sessions), address, keys, mounts=local.mounts)
        if address
        else None,
        usage=QuotaLedger(data_directory / "provider_usage" / "integrations.json"),
        local_servers=local,
        custom_servers=config.custom_servers,
        custom_hosts=hosts,
        on_new=lambda spec: register_connector(spec, plugins),
    )
    for spec in service.connectors.values():
        register_connector(spec, plugins)
    router.services = service
    security.services = service
    executors.register(McpExecutor(service, ask))
    return service
