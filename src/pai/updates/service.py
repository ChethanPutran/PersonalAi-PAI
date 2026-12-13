"""``UpdateService``: runs the shared ``UpdateManager`` inside the backend.

What it manages on a server:

* ``plugin:<id>``  installed plugin versions in the registry folder (``PluginRegistryInstaller``)
* ``backend``      itself, but ONLY when started under ``pai-update-launcher`` (so a restart really starts the new
                   version and a bad one is rolled back). In Docker the ``pai-updater`` sidecar owns this; the app
                   inside the container only reports.
* the signed manifest is also relayed (``GET /updates/manifest``) so devices that cannot reach GitHub still get it;
  devices verify the signature themselves, so the relay is not trusted.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import platform as _platform
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from loguru import logger

from pai.config.models.update import UpdateConfig
from pai.event_bus.bus import EventBus
from pai.security.audit.models import AuditEventType
from pai.updates.plugin_installer import PluginRegistryInstaller, installed_plugin_versions
from pai.version import RUNTIME_VERSION
from pai_update.errors import UpdateError

if TYPE_CHECKING:
    from pai.plugins.registry import PluginRegistry
    from pai.security.audit.logger import AuditLogger
from pai_update.installers.slot import VenvInstaller
from pai_update.manager import EX_RESTART, LAUNCHER_ENV, UpdateManager
from pai_update.policy import Candidate
from pai_update.source import HttpSource
from pai_update.state import StateStore
from pai_update.versioning import Channel

_AUDIT = {
    "update.installed": AuditEventType.UPDATE_INSTALLED,
    "update.failed": AuditEventType.UPDATE_FAILED,
    "update.rolled_back": AuditEventType.UPDATE_ROLLED_BACK,
}


def _arch() -> str:
    m = _platform.machine().lower()
    return {"amd64": "x86_64", "aarch64": "arm64"}.get(m, m)


class UpdateService:
    def __init__(
        self,
        config: UpdateConfig,
        *,
        plugin_registry: PluginRegistry,
        event_bus: EventBus,
        audit_logger: AuditLogger | None,
        plugins_dir: Path,
        source: HttpSource | None = None,
    ) -> None:
        self.config = config
        self._registry, self._bus, self._audit = plugin_registry, event_bus, audit_logger
        self._plugins_dir = Path(plugins_dir)
        self._source = source
        self.manager: UpdateManager | None = None
        self._stop = asyncio.Event()
        self._tasks: list[asyncio.Task[Any]] = []
        self._relay_at: dict[str, float] = {}
        self._initialized = False
        self.under_launcher = os.environ.get(LAUNCHER_ENV) == "1"

    # ---- lifecycle -------------------------------------------------------------------------------
    def is_initialized(self) -> bool:
        return self._initialized

    @property
    def enabled(self) -> bool:
        return self.config.enabled and self.manager is not None

    async def initialize(self) -> None:
        if self._initialized:
            return
        self._initialized = True
        if not self.config.enabled:
            logger.info("Updates are disabled (update.enabled: false)")
            return
        root = Path(self.config.state_dir)
        trust = self.config.trust_store()
        if trust.is_empty():
            logger.warning(
                "Updates: no trusted signing key is configured (trusted_keys.json / update.trusted_keys); "
                "nothing will be installed until one is added"
            )
        self.manager = UpdateManager(
            settings=self.config,
            state=StateStore(root / "state.json"),
            source=self._source
            or HttpSource(
                self.config.base_url,
                allowed_hosts=self.config.allowed_hosts,
                rate_limit_kbps=self.config.download_rate_limit_kbps,
            ),
            installers=self._base_installers(root),
            platform="linux",
            arch=_arch(),
            staging_dir=root / "staging",
            trust=trust,
            reported=lambda: {"backend": RUNTIME_VERSION},
            context_versions=lambda: {"backend": RUNTIME_VERSION},
            restart=self._restart,
            emit=self._emit,
            before_check=self._refresh_plugin_installers,
        )
        report = await self.manager.startup()
        if report.rolled_back:
            logger.error("Updates: rolled back {} after a failed start", report.rolled_back)
        self._tasks = [
            asyncio.create_task(self.manager.watch_pending(self._stop), name="update-watch"),
            asyncio.create_task(self.manager.run_forever(self._stop), name="update-loop"),
        ]

    async def shutdown(self) -> None:
        self._stop.set()
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        self._tasks = []

    # ---- wiring helpers ---------------------------------------------------------------------------
    def _base_installers(self, root: Path) -> dict[str, Any]:
        installers: dict[str, Any] = {}
        if self.config.backend_mode == "auto" and self.under_launcher:
            installers["backend"] = VenvInstaller(
                root / "installs", "backend", package="ai_personal_agent", import_name="pai"
            )
        return installers

    async def _refresh_plugin_installers(self) -> None:
        """One installer per plugin that is installed in the registry (a plugin nobody installed is never added)."""
        assert self.manager is not None
        wanted = {f"plugin:{pid}" for pid in installed_plugin_versions(self._plugins_dir)}
        if not self.config.auto_update_plugins:
            wanted = set()
        for cid in [c for c in self.manager.installers if c.startswith("plugin:") and c not in wanted]:
            del self.manager.installers[cid]
        for cid in wanted - set(self.manager.installers):
            self.manager.installers[cid] = PluginRegistryInstaller(self._plugins_dir, cid, self._registry.discover)

    async def _restart(self, component_id: str, argv: list[str]) -> None:
        logger.warning(
            "Updates: {} was updated; exiting with code {} so the launcher starts the new version",
            component_id,
            EX_RESTART,
        )
        loop = asyncio.get_running_loop()

        def _go() -> None:  # after the HTTP response and the event went out
            logger.warning("Updates: exiting now")
            os._exit(EX_RESTART)

        loop.call_later(2.0, _go)

    async def _emit(self, event: str, payload: dict[str, Any]) -> None:
        await self._bus.publish(event, dict(payload), source="update")  # unknown event names pass through
        kind = _AUDIT.get(event)
        if kind is not None and self._audit is not None:
            self._audit.record(
                kind,
                plugin_id=payload.get("component"),
                capability=event,
                allowed=event == "update.installed",
                reason=str(payload.get("error") or payload.get("reason") or "") or None,
                metadata={k: v for k, v in payload.items() if k in ("version", "previous", "channel")},
            )

    # ---- admin operations --------------------------------------------------------------------------
    def _need(self) -> UpdateManager:
        if self.manager is None:
            raise UpdateError("updates are disabled on this server")
        return self.manager

    def _audit_request(self, admin_id: str, action: str, component: str | None) -> None:
        if self._audit is not None:
            self._audit.record(
                AuditEventType.UPDATE_REQUESTED,
                user_id=admin_id,
                plugin_id=component,
                capability=f"update.{action}",
                allowed=True,
            )

    async def status(self) -> dict[str, Any]:
        if self.manager is None:
            return {"enabled": False, "under_launcher": self.under_launcher}
        out = await self.manager.status()
        out.update(under_launcher=self.under_launcher, backend_mode=self.config.backend_mode)
        return out

    async def check(self, admin_id: str) -> dict[str, Any]:
        self._audit_request(admin_id, "check", None)
        await self._need().check()
        return await self.status()

    async def install(self, admin_id: str, component_id: str) -> dict[str, Any]:
        mgr = self._need()
        self._audit_request(admin_id, "install", component_id)
        cand: Candidate | None = next((c for c in mgr.last_result.candidates if c.component_id == component_id), None)
        if cand is None:
            raise UpdateError(f"no update is available for {component_id}; run a check first")
        await mgr.download(cand)
        res = await mgr.install(cand)
        return {"component": component_id, "version": res.version, "status": res.status, "detail": res.detail}

    async def rollback(self, admin_id: str, component_id: str) -> bool:
        self._audit_request(admin_id, "rollback", component_id)
        return await self._need().rollback(component_id, f"requested by admin {admin_id}")

    # ---- manifest relay ------------------------------------------------------------------------------
    async def relay(self, channel: Channel) -> bytes:
        """The latest verified signed envelope for a channel (clients verify it again themselves)."""
        mgr = self._need()
        cache = mgr.staging / f"manifest-{channel.value}.json"
        fresh = (
            cache.exists() and time.monotonic() - self._relay_at.get(channel.value, 0) < self.config.relay_cache_seconds
        )
        if not fresh:
            raw = await mgr.verified_raw(channel)
            self._relay_at[channel.value] = time.monotonic()
            return raw
        return cache.read_bytes()
