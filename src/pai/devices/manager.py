"""Device manager."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from loguru import logger
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from pai.common.enums.device import DeviceArchitecture
from pai.common.manager import Manager
from pai.config.models.devices import DeviceConfig
from pai.devices.connection import DeviceConnection
from pai.devices.models import (
    DeviceFilter,
    DeviceInfo,
    DeviceMessage,
    DevicePlatform,
    DeviceRegistration,
    DeviceRegistrationInfo,
    DeviceStatus,
    DeviceType,
)
from pai.devices.registry import DeviceRegistry
from pai.devices.utils import _device_summary, _normalize_status
from pai.event_bus.events import EventType
from pai.observability import frames as frame_trace
from pai.security.tokens.device_revocation import DeviceTokenGuard
from pai.storage.models import DeviceModel, DeviceRevocationModel
from pai.storage.repositories.device import DeviceRepository
from pai_bus import EventBus
from pai_trace.tracer import NoOpSpan, Span, get_tracer, set_attribute_once

# ============================================================================
# Helpers
# ============================================================================


# ============================================================================
# DeviceManager
# ============================================================================


class DeviceManager(Manager):
    """
    High-level device management facade.

    The registry (in-memory) is the runtime view; the DB is the durable
    view. On `initialize()` the DB is loaded into the registry. Every
    state change is mirrored to both.
    """

    name = "device_manager"

    def __init__(
        self,
        session_factory: Callable[[], AsyncSession] | None,
        event_bus: EventBus,
        config: DeviceConfig | None = None,
    ) -> None:
        super().__init__(session_factory=session_factory, event_bus=event_bus)
        self.registry = DeviceRegistry()
        self._connections: dict[str, DeviceConnection] = {}
        self._capability_router: Any = None
        self._activity_hooks: list[Callable[[str], None]] = []
        self._disconnect_hooks: list[Callable[[str], None]] = []
        self._invoke_revoked_hooks: list[Callable[[str], None]] = []
        self._plugin_revoked_hooks: list[Callable[..., None]] = []
        self._connect_hooks: list[Callable[[str], None]] = []
        self._config = config
        self._prune_task: asyncio.Task[Any] | None = None
        self.resource_service: Any = None  # DeviceResourceService (set by app_context): told when a device is deleted
        # A device credential is valid only while its device exists and is its user's, and was issued after the
        # device's last deletion (ISS-0015).
        self.token_guard = DeviceTokenGuard(self._token_state)

    def on_activity(self, hook: Callable[[str], None]) -> None:
        """Call ``hook(device_id)`` whenever work is sent to a device (the managed-server idle timer listens)."""
        self._activity_hooks.append(hook)

    def on_connect(self, hook: Callable[[str], None]) -> None:
        """Call ``hook(device_id)`` (synchronously, it must not block) once a device's connection is registered and the
        device is online (the task manager uses it to send work that was waiting for the device)."""
        self._connect_hooks.append(hook)

    def on_disconnect(self, hook: Callable[[str], None]) -> None:
        """Call ``hook(device_id)`` (synchronously, it must not block) when a device's connection is dropped."""
        self._disconnect_hooks.append(hook)

    def on_plugin_access_revoked(self, hook: Callable[..., None]) -> None:
        """Call ``hook(user_id=, plugin_id=, device_id=, capabilities=)`` (synchronously, it must not block) when a plugin
        is disabled for a user, disabled on one device, or a permission it needs is no longer granted there. ``None`` for
        user_id / device_id / capabilities means "any" (every user, every device, every capability of the plugin)."""
        self._plugin_revoked_hooks.append(hook)

    def plugin_access_revoked(
        self,
        *,
        plugin_id: str,
        user_id: str | None = None,
        device_id: str | None = None,
        capabilities: list[str] | None = None,
    ) -> None:
        for hook in list(self._plugin_revoked_hooks):
            try:
                hook(user_id=user_id, plugin_id=plugin_id, device_id=device_id, capabilities=capabilities)
            except Exception as exc:  # noqa: BLE001
                logger.warning("plugin-revoked hook failed: {}", exc)

    def on_remote_invoke_revoked(self, hook: Callable[[str], None]) -> None:
        """Call ``hook(device_id)`` (synchronously, it must not block) when the owner turns "remote plugin use" OFF on a device."""
        self._invoke_revoked_hooks.append(hook)

    def note_activity(self, device_id: str) -> None:
        for hook in self._activity_hooks:
            try:
                hook(device_id)
            except Exception as exc:  # noqa: BLE001 - a listener must never break an invocation
                logger.debug("activity hook failed: {}", exc)

    # ------------------------------------------------------------------
    # Router wiring
    # ------------------------------------------------------------------

    def set_capability_router(self, router: Any) -> None:
        self._capability_router = router

    def _invalidate_router(self, user_id: str | None = None) -> None:
        if self._capability_router is None:
            logger.warning(
                "Capability router not set — cannot invalidate for user {}",
                user_id,
            )
            return
        try:
            self._capability_router.invalidate(user_id)
        except Exception as exc:  # noqa: BLE001 - failure is logged or falls back; never fatal here
            logger.warning("Router invalidation failed: {}", exc)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def _on_initialize(self) -> None:
        tracer = get_tracer()
        async with tracer.span("device_manager.initialize") as span:
            await self.registry.initialize()

            if self._session_factory is not None:
                try:
                    await self._load_from_db()
                    await self._reset_stored_presence()
                except Exception as exc:  # noqa: BLE001 - failure is logged or falls back; never fatal here
                    logger.warning("Failed to load devices from DB: {}", exc)
                    span.set_error(str(exc))

            devices = await self.registry.all()
            span.set_attribute("device_count", len(devices))
            span.set_attribute(
                "devices",
                [_device_summary(d, connected=d.id in self._connections) for d in devices],
            )

            status_breakdown: dict[str, int] = {}
            for d in devices:
                key = _normalize_status(getattr(d, "status", None))
                status_breakdown[key] = status_breakdown.get(key, 0) + 1
            span.set_attribute("status_breakdown", status_breakdown)

            logger.info(
                "Device manager initialized ({} devices: {})",
                len(devices),
                status_breakdown,
            )

            if self._session_factory is not None:
                await self.prune_presence()
                self._prune_task = asyncio.create_task(self._prune_loop(), name="device-presence-prune")

    #: How often old presence events are deleted (the retention is in days, so hourly is plenty).
    PRUNE_EVERY_SECONDS = 3600.0

    @property
    def presence_retention_days(self) -> float:
        return float(getattr(self._config, "presence_retention_days", 90.0) or 90.0)

    async def prune_presence(self) -> int:
        """Delete online/offline events older than ``devices.presence_retention_days`` (one anchor event per device stays)."""
        cutoff = datetime.now(UTC) - timedelta(days=self.presence_retention_days)
        try:

            async def _do(session: AsyncSession) -> int:
                return await DeviceRepository(session).prune_presence_events(cutoff)

            removed = await self._with_session(_do) or 0
            if removed:
                logger.info(
                    "Pruned {} device presence events older than {} days", removed, self.presence_retention_days
                )
            return removed
        except Exception as exc:  # noqa: BLE001 - failure is logged or falls back; never fatal here
            logger.warning("Presence pruning failed: {}", exc)
            return 0

    async def _prune_loop(self) -> None:
        while True:
            await asyncio.sleep(self.PRUNE_EVERY_SECONDS)
            await self.prune_presence()

    async def _load_from_db(self, *, only_missing: bool = False) -> None:
        """
        Load every DeviceModel row into the registry. ``only_missing``: leave the devices it already holds alone, since
        what is stored says nothing about who is online now.

        Per-row try/except — one bad row is skipped with a warning, the
        rest load normally. The span records both loaded and failed rows
        so the trace shows exactly what happened at startup.
        """
        tracer = get_tracer()
        async with tracer.span("device_manager.load_from_db") as span:

            async def _do(session: AsyncSession) -> list[DeviceModel]:
                repo = DeviceRepository(session)
                return await repo.list_all()

            records = await self._with_session(_do) or []
            span.set_attribute("row_count", len(records))

            loaded: list[dict[str, Any]] = []
            failed: list[dict[str, str]] = []

            if not records:
                logger.info("No devices found in DB")
                return

            for r in records:
                if only_missing and await self.registry.get(r.id) is not None:
                    continue
                try:
                    if r.user_id is None:
                        raise ValueError(f"Device {r.id} not owned by user {r.user_id}")
                    info = DeviceInfo(
                        id=r.id,
                        name=r.name or "",
                        user_id=r.user_id,
                        device_type=DeviceType(r.device_type) if r.device_type else DeviceType.UNKNOWN,
                        # Presence is about NOW: the stored status survives a backend restart or a
                        # crashed agent, so trust it only for a device that is really connected.
                        status=(_normalize_status(r.status) if r.id in self._connections else DeviceStatus.OFFLINE),
                        app_version=r.app_version or "",
                        runtime_version=r.runtime_version or "",
                        platform=DevicePlatform(r.platform) if r.platform else DevicePlatform.UNKNOWN,
                        platform_version=r.platform_version or "",
                        os_version=r.os_version or "",
                        architecture=DeviceArchitecture(r.architecture)
                        if r.architecture
                        else DeviceArchitecture.UNKNOWN,
                        hostname=r.hostname or "",
                        capabilities=r.capabilities or [],
                        metadata=dict(r.metadata_json or {}),  # holds `name_locked`: the owner's name must outlive a restart
                        allow_remote_install=bool(r.allow_remote_install),
                        allow_remote_invoke=bool(r.allow_remote_invoke),
                        allow_log_streaming=bool(r.allow_log_streaming),
                        allow_terminal=bool(r.allow_terminal),
                        allow_resource_reporting=bool(r.allow_resource_reporting),
                    )
                    await self.registry.register(info)
                    loaded.append(
                        {
                            "id": r.id,
                            "name": info.name,
                            "status": info.status,
                            "user_id": r.user_id,
                            "raw_status_in_db": str(r.status),
                        }
                    )
                except Exception as exc:  # noqa: BLE001 - failure is logged or falls back; never fatal here
                    logger.warning(
                        "Skipping bad device row {}: {}",
                        r.id,
                        exc,
                    )
                    failed.append(
                        {
                            "device_id": str(r.id),
                            "error": str(exc)[:200],
                        }
                    )

            span.set_attribute("loaded", loaded)
            span.set_attribute("failed", failed)

            logger.info(
                "Loaded {} of {} devices from DB ({} skipped)",
                len(loaded),
                len(records),
                len(failed),
            )

    async def _reset_stored_presence(self) -> None:
        """At startup nothing is online until it connects: say so in the database too, for everything that reads it."""
        try:
            connected = list(self._connections)

            async def _offline(session: AsyncSession) -> None:
                await DeviceRepository(session).mark_offline_except(connected)

            await self._with_session(_offline)
        except Exception as exc:  # noqa: BLE001 - failure is logged or falls back; never fatal here
            logger.warning("Could not reset stored device presence: {}", exc)

    async def mark_seen(self, device_id: str) -> None:
        """Persist last_seen without touching status or metadata."""
        await self._touch_device(device_id)

    async def get_status(self, *, user_id: str | None = None) -> dict[str, Any]:
        """
        Return a compact status summary for a user.

        Uses `registry.all()` (unfiltered) plus a Python filter so a
        registry bug in `all(user_id)` can't hide devices from callers
        that rely on this method for health checks.
        """
        try:
            all_devices = await self.registry.all()
            registered = [d for d in all_devices if getattr(d, "user_id", None) == user_id]
        except Exception:  # noqa: BLE001 - failure is logged or falls back; never fatal here
            registered = []

        return {
            "initialized": self._initialized,
            "registered_devices": len(registered),
            "connected_devices": len(self._connections),
        }

    # ------------------------------------------------------------------
    # Registration
    # ------------------------------------------------------------------

    async def register(
        self,
        registration: DeviceRegistration,
        user_id: str,
    ) -> DeviceInfo:
        """
        Register a device. Does NOT establish a network connection —
        the WebSocket endpoint does that later via `attach_connection`.
        """

        # ---------- A device id that belongs to someone else is never reused ----------
        # An app keeps its device id across logins. If a DIFFERENT account signs in on the same install
        # it sends the old id: reusing it would hand this user another user's device (and used to move
        # its ownership in the database while the registry kept the old owner, so every call then said
        # "Not your device"). Each user gets their own device record; the response carries the new id.
        if registration.device_id:
            other = await self.get(registration.device_id)
            if other is not None and getattr(other, "user_id", None) != user_id:
                logger.warning(
                    "Device id {} belongs to another user; registering a new device for user {}",
                    registration.device_id,
                    user_id,
                )
                registration = registration.model_copy(update={"device_id": None})

        # ---------- Reinstall: the app lost its id, adopt the stale record of the same device ----------
        # Uninstalling wipes the app's stored device id, so it registers as "new" and used to leave the old
        # record behind (two devices with the same name). If exactly ONE of this user's OFFLINE devices has the
        # same identity (name, platform, type, architecture, hostname) it is that device: reuse it. A device the
        # user renamed no longer has the app's own name, so it is recognised without it (ISS-0497). Online or
        # ambiguous matches are never merged (two real phones can share a generic hostname like "localhost").
        if not registration.device_id:
            stale = await self._find_stale_twin(registration, user_id)
            if stale is not None:
                logger.info("Registration without id matches offline device {}; reusing it", stale.id)
                registration = registration.model_copy(update={"device_id": stale.id})

        # ---------- Reuse existing (in-memory) device ----------
        if registration.device_id:
            existing = await self.get(registration.device_id)

            if existing is not None:
                try:
                    await self.refresh_metadata(
                        registration.device_id,
                        registration.device,
                        user_id=user_id,
                    )
                except AttributeError:
                    logger.debug("device_manager.refresh_metadata not available; skipping refresh")

                # The app is alive right now: refresh presence (it may have been expired while it was away).
                await self.registry.heartbeat(registration.device_id)
                await self.update_status(registration.device_id, DeviceStatus.ONLINE)

                logger.info(
                    "Device re-registered: %s (%s)",
                    registration.device_id,
                    existing.name,
                )
                return existing

            # ---------- Not in memory — restore into memory with the caller's id ----------
            logger.info(
                "Existing device id %s not in memory — restoring with caller's id",
                registration.device_id,
            )

            device = await self._register_new_device(registration, user_id=user_id)

            logger.info("Device restored: %s (%s)", device.id, device.name)

            return device

        # ---------- Mint a new device ----------
        device = await self._register_new_device(registration, user_id=user_id)

        logger.info("Device registered: %s (%s)", device.id, device.name)

        # Best-effort ownership attach (in case register() didn't persist it).
        await self.assign_user(device.id, user_id)

        return device

    async def _find_stale_twin(self, registration: DeviceRegistration, user_id: str) -> DeviceInfo | None:
        """The one offline device of this user that a registration without an id must be, or None when unsure."""
        new = registration.device

        def key(d: DeviceInfo | DeviceRegistrationInfo) -> tuple[str, str, str, str]:
            return (str(d.platform), str(d.device_type), str(d.architecture), d.hostname or "")

        alike = [d for d in await self.registry.all(user_id) if d.status != DeviceStatus.ONLINE and key(d) == key(new)]
        matches = [d for d in alike if d.name == new.name]
        if not matches and new.platform_version:
            # The user's own name for it cannot be compared. Every Android phone calls itself "localhost", so the exact
            # system build must match too: another phone must not get this one's record (its name and its switches).
            matches = [
                d
                for d in alike
                if (d.metadata or {}).get("name_locked") and d.platform_version == new.platform_version
            ]
        return matches[0] if len(matches) == 1 else None

    async def _register_new_device(
        self,
        registration: DeviceRegistration,
        user_id: str,
    ) -> DeviceInfo:

        connection_type = registration.connection_type
        connection_config = registration.connection_config
        tracer = get_tracer()
        async with tracer.span(
            "device_manager.register",
            user_id=user_id,
            connection_type=connection_type,
            connection_config=connection_config,
        ) as span:
            data = registration.device.model_dump()
            device = DeviceInfo(
                # keep the caller's id when restoring (it was validated as not someone else's above)
                id=registration.device_id or str(uuid4()),
                user_id=user_id,
                **data,
            )

            device.status = DeviceStatus.ONLINE
            device.last_seen = datetime.now(UTC)  # registering is a sign of life (the app connects next)

            span.set_attribute("device_id", device.id)
            span.set_attribute("device_type", device.device_type)
            span.set_attribute("platform", device.platform)
            span.set_attribute("status", device.status)

            # 1. Persist first
            try:
                await self._persist_upsert(device)
            except Exception as exc:  # noqa: BLE001 - failure is logged or falls back; never fatal here
                logger.warning(
                    "Failed to persist device {} to DB: {}",
                    device.id,
                    exc,
                )
                span.set_attribute("persist_failed", True)

            # 2. Mirror in memory
            await self.registry.register(device)

            await self._publish(
                EventType.DEVICE_REGISTERED,
                {
                    "device_id": device.id,
                    "user_id": user_id,
                    "platform": str(device.platform),
                    "architecture": device.architecture,
                    "device_type": str(device.device_type),
                    "status": device.status,
                },
            )

            self._invalidate_router(user_id)

            logger.info("Device registered: {} ({})", device.id, device.name)
            return device

    async def _persist_upsert(self, device: DeviceInfo) -> None:
        async def _do(session: AsyncSession) -> None:
            repo = DeviceRepository(session)
            await repo.upsert(
                device_id=device.id,
                name=getattr(device, "name", "") or "",
                user_id=getattr(device, "user_id", None),
                device_type=getattr(device, "device_type", "unknown") or "unknown",
                platform=getattr(device, "platform", "unknown") or "unknown",
                platform_version=getattr(device, "platform_version", "") or "",
                os_version=getattr(device, "os_version", "") or "",
                architecture=getattr(device, "architecture", "") or "",
                hostname=getattr(device, "hostname", "") or "",
                app_version=getattr(device, "app_version", "") or "",
                runtime_version=getattr(device, "runtime_version", "") or "",
                status=_normalize_status(getattr(device, "status", None)),
                capabilities=getattr(device, "capabilities", []) or [],
            )

        await self._with_session(_do)

    async def rename(self, device_id: str, name: str) -> DeviceInfo | None:
        """Give a device the name its owner chose (the route checked ownership). The name is then locked
        against the automatic default the app sends on every launch."""
        device = await self.registry.get(device_id)
        if device is None:
            return None
        device.name = name
        device.metadata = {**(device.metadata or {}), "name_locked": True}

        async def _do(session: AsyncSession) -> None:
            await DeviceRepository(session).upsert(
                device_id=device_id,
                name=name,
                metadata=dict(device.metadata),
                user_id=device.user_id,
                status=_normalize_status(device.status),
            )  # upsert()'s default would mark it offline

        await self._with_session(_do)
        self._invalidate_router(device.user_id)
        return device

    async def set_remote_access(
        self,
        device_id: str,
        *,
        install: bool | None = None,
        invoke: bool | None = None,
    ) -> DeviceInfo | None:
        """Change what other devices may do to ``device_id``. The caller (the API route) has
        already checked that the user owns it. Persisted first, then mirrored in memory; the
        router cache is dropped so the change takes effect on the next request."""

        async def _do(session: AsyncSession) -> DeviceModel | None:
            return await DeviceRepository(session).set_remote_access(device_id, install=install, invoke=invoke)

        record = await self._with_session(_do)
        if record is None:
            return None
        device = await self.registry.get(device_id)
        if device is not None:
            device.allow_remote_install = bool(record.allow_remote_install)
            device.allow_remote_invoke = bool(record.allow_remote_invoke)
        await self._publish(
            EventType.DEVICE_REMOTE_ACCESS_CHANGED,
            {
                "device_id": device_id,
                "user_id": record.user_id,
                "allow_remote_install": bool(record.allow_remote_install),
                "allow_remote_invoke": bool(record.allow_remote_invoke),
            },
        )
        self._invalidate_router(record.user_id)
        if invoke is False:
            for hook in self._invoke_revoked_hooks:
                try:
                    hook(device_id)
                except Exception as exc:  # noqa: BLE001 - a listener must never undo the owner's switch
                    logger.warning("remote-invoke revoked hook failed: {}", exc)
        # Tell the device itself right away, so its own enforcement never lags behind the owner.
        try:
            if await self.is_connected(device_id):
                await self.send(
                    device_id,
                    {
                        "type": "device.remote_access",
                        "remote_access": {
                            "install": bool(record.allow_remote_install),
                            "invoke": bool(record.allow_remote_invoke),
                        },
                    },
                )
        except Exception as exc:  # noqa: BLE001 - failure is logged or falls back; never fatal here
            logger.debug("remote-access push to {} failed: {}", device_id, exc)
        return device

    @staticmethod
    def device_switches(device: Any) -> dict[str, bool]:
        """The per-device switches the device itself enforces (``connected`` / ``device.switches`` frames)."""
        return {
            "allow_log_streaming": bool(getattr(device, "allow_log_streaming", False)),
            "allow_terminal": bool(getattr(device, "allow_terminal", False)),
            "allow_resource_reporting": bool(getattr(device, "allow_resource_reporting", True)),
        }

    async def set_log_streaming(self, device_id: str, allow: bool) -> DeviceInfo | None:
        """Gate B for live log channels. Persisted first, mirrored in memory, pushed to the device right away.
        The caller (the API route) has already checked ownership."""

        async def _do(session: AsyncSession) -> DeviceModel | None:
            return await DeviceRepository(session).set_log_streaming(device_id, allow)

        record = await self._with_session(_do)
        if record is None:
            return None
        device = await self.registry.get(device_id)
        if device is not None:
            device.allow_log_streaming = bool(record.allow_log_streaming)
        await self._publish(
            EventType.DEVICE_LOG_STREAMING_CHANGED,
            {
                "device_id": device_id,
                "user_id": record.user_id,
                "allow_log_streaming": bool(record.allow_log_streaming),
            },
        )
        try:
            if await self.is_connected(device_id):
                await self.send(
                    device_id,
                    {
                        "type": "device.switches",
                        "device_switches": {"allow_log_streaming": bool(record.allow_log_streaming)},
                    },
                )
        except Exception as exc:  # noqa: BLE001 - failure is logged or falls back; never fatal here
            logger.debug("switch push to {} failed: {}", device_id, exc)
        return device

    async def set_resource_reporting(self, device_id: str, allow: bool) -> DeviceInfo | None:
        """The owner's switch for resource reporting (ON by default). Persisted first, mirrored in memory and pushed to
        the device right away so it stops (or starts) sending. The caller (the API route) has checked ownership."""

        async def _do(session: AsyncSession) -> DeviceModel | None:
            return await DeviceRepository(session).set_resource_reporting(device_id, allow)

        record = await self._with_session(_do)
        if record is None:
            return None
        device = await self.registry.get(device_id)
        if device is not None:
            device.allow_resource_reporting = bool(record.allow_resource_reporting)
        try:
            if await self.is_connected(device_id):
                await self.send(
                    device_id,
                    {
                        "type": "device.switches",
                        "device_switches": {"allow_resource_reporting": bool(record.allow_resource_reporting)},
                    },
                )
        except Exception as exc:  # noqa: BLE001 - failure is logged or falls back; never fatal here
            logger.debug("switch push to {} failed: {}", device_id, exc)
        return device

    async def set_terminal_access(self, device_id: str, allow: bool) -> DeviceInfo | None:
        """The owner's switch for the live terminal. Persisted first, mirrored in memory, pushed to the device right
        away (it fails closed until told). The caller (the API route) has already checked ownership."""

        async def _do(session: AsyncSession) -> DeviceModel | None:
            return await DeviceRepository(session).set_terminal_access(device_id, allow)

        record = await self._with_session(_do)
        if record is None:
            return None
        device = await self.registry.get(device_id)
        if device is not None:
            device.allow_terminal = bool(record.allow_terminal)
        await self._publish(
            EventType.DEVICE_TERMINAL_CHANGED,
            {"device_id": device_id, "user_id": record.user_id, "allow_terminal": bool(record.allow_terminal)},
        )
        try:
            if await self.is_connected(device_id):
                await self.send(
                    device_id,
                    {"type": "device.switches", "device_switches": {"allow_terminal": bool(record.allow_terminal)}},
                )
        except Exception as exc:  # noqa: BLE001 - failure is logged or falls back; never fatal here
            logger.debug("switch push to {} failed: {}", device_id, exc)
        return device

    async def unregister(self, device_id: str) -> bool:
        tracer = get_tracer()
        async with tracer.span(
            "device_manager.unregister",
            device_id=device_id,
        ) as span:
            existing = await self.registry.get(device_id)
            user_id = getattr(existing, "user_id", None) if existing else None

            await self.disconnect(device_id)

            try:

                async def _do(session: AsyncSession) -> None:
                    repo = DeviceRepository(session)
                    await repo.delete(device_id)

                await self._with_session(_do)
            except Exception as exc:  # noqa: BLE001 - failure is logged or falls back; never fatal here
                logger.warning(
                    "Failed to delete device {} from DB: {}",
                    device_id,
                    exc,
                )
                span.set_attribute("db_delete_failed", True)

            if self.resource_service is not None:
                await self.resource_service.forget(device_id)  # the rows went with the device row
            removed = await self.registry.unregister(device_id)
            await self._publish(
                EventType.DEVICE_UNREGISTERED,
                {
                    "device_id": device_id,
                    "user_id": user_id,
                },
            )
            span.set_attribute("removed", removed)
            self._invalidate_router(user_id)
            await self._revoke_tokens(device_id)  # tokens issued up to now stop working, also on a re-registration
            return removed

    async def _revoke_tokens(self, device_id: str) -> None:
        """Record the deletion time of ``device_id`` (every device token issued before it is dead) and drop what the
        guard remembers. Rows older than the longest token lifetime are pruned here too."""
        if self._session_factory is not None:
            try:

                async def _do(session: AsyncSession) -> None:
                    now = datetime.now(UTC)
                    await session.merge(DeviceRevocationModel(device_id=device_id, revoked_at=now))
                    await session.execute(
                        delete(DeviceRevocationModel).where(DeviceRevocationModel.revoked_at < now - timedelta(days=8))
                    )

                await self._with_session(_do)
            except Exception as exc:  # noqa: BLE001 - the device is gone either way; say so loudly
                logger.error("Could not record the revocation of device {}: {}", device_id, exc)
        self.token_guard.forget(device_id)

    # ------------------------------------------------------------------
    # Lookup
    # ------------------------------------------------------------------

    async def get(self, device_id: str) -> DeviceInfo | None:
        return await self.registry.get(device_id)

    async def _token_state(self, device_id: str) -> tuple[str | None, int]:
        """``(owner or None, revoked-at epoch seconds or 0)`` for the token guard. The registry first for the owner,
        then the database (the registry is filled lazily after a restart). Raises when the database cannot be asked."""
        info = await self.registry.get(device_id)
        owner = (getattr(info, "user_id", None) or None) if info is not None else None
        if self._session_factory is None:
            return owner, 0

        async def _do(session: AsyncSession) -> tuple[DeviceModel | None, DeviceRevocationModel | None]:
            row = None if owner is not None else await DeviceRepository(session).get(device_id)
            revoked = await session.get(DeviceRevocationModel, device_id)
            return row, revoked

        row, revoked = await self._with_session(_do)
        if owner is None and row is not None:
            owner = getattr(row, "user_id", None) or None
        at = revoked.revoked_at if revoked is not None else None
        if at is not None and at.tzinfo is None:  # SQLite returns naive datetimes: they are UTC
            at = at.replace(tzinfo=UTC)
        return owner, int(at.timestamp()) if at is not None else 0

    async def token_is_current(
        self, user_id: str, device_id: str, issued_at: int, *, allow_unregistered: bool = False
    ) -> bool:
        return await self.token_guard.is_current(user_id, device_id, issued_at, allow_unregistered=allow_unregistered)

    async def require(self, device_id: str) -> DeviceInfo:
        return await self.registry.require(device_id)

    async def list_devices(self, user_id: str) -> list[DeviceInfo]:
        """
        Return the devices owned by `user_id`.

        If the registry has no devices for this user but the DB might,
        reload once. Defense against registry drift — if a device was
        persisted to DB but the registry lost it (e.g. process restarted
        after a failed `_load_from_db`), we still return correct data.
        """
        tracer = get_tracer()
        async with tracer.span(
            "device_manager.list_devices",
            user_id=user_id,
        ) as span:
            devices = await self.registry.all(user_id)

            if not devices and self._session_factory is not None:
                logger.info(
                    "Registry empty for user {} — reloading from DB",
                    user_id,
                )
                try:
                    await self._load_from_db(only_missing=True)
                    devices = await self.registry.all(user_id)
                    span.set_attribute("reloaded_from_db", True)
                except Exception as exc:  # noqa: BLE001 - failure is logged or falls back; never fatal here
                    logger.warning("Fallback reload failed: {}", exc)
                    span.set_attribute("reload_failed", str(exc)[:200])

            await self._expire_stale_presence(devices)

            span.set_attribute("count", len(devices))
            set_attribute_once(
                span,
                "devices",
                [_device_summary(d, connected=d.id in self._connections) for d in devices],
            )
            return devices

    #: A device with no live connection is "online" only while it keeps sending heartbeats (every ~20 s,
    #: over the WebSocket or plain HTTP); after this long without one it is offline.
    STALE_PRESENCE_SECONDS = 90.0

    async def _expire_stale_presence(self, devices: list[DeviceInfo]) -> None:
        now = datetime.now(UTC)
        for d in devices:
            if d.status != DeviceStatus.ONLINE or d.id in self._connections:
                continue
            seen = d.last_seen
            if seen is not None and seen.tzinfo is None:
                seen = seen.replace(tzinfo=UTC)
            if seen is None or (now - seen).total_seconds() > self.STALE_PRESENCE_SECONDS:
                logger.info("Device {} ({}) has no connection and no recent heartbeat: marking offline", d.id, d.name)
                await self.update_status(d.id, DeviceStatus.OFFLINE, "heartbeat_timeout")

    async def find(self, device_filter: DeviceFilter) -> list[DeviceInfo]:
        return await self.registry.find(device_filter)

    # ------------------------------------------------------------------
    # State
    # ------------------------------------------------------------------

    async def update_status(self, device_id: str, status: DeviceStatus | str | None, reason: str = "") -> bool:
        tracer = get_tracer()
        status_value = _normalize_status(status)

        async with tracer.span(
            "device_manager.update_status",
            device_id=device_id,
            status=status_value,
        ) as span:
            try:
                await self.registry.update_status(device_id, status_value)

                try:

                    async def _do(session: AsyncSession) -> None:
                        repo = DeviceRepository(session)
                        await repo.update_status(device_id, status_value, reason)

                    await self._with_session(_do)
                except Exception as exc:  # noqa: BLE001 - failure is logged or falls back; never fatal here
                    logger.warning(
                        "Failed to persist status for device {}: {}",
                        device_id,
                        exc,
                    )
                    span.set_attribute("persist_failed", True)

                if status_value in (
                    DeviceStatus.ONLINE.value,
                    DeviceStatus.OFFLINE.value,
                ):
                    self._invalidate_router()

                return True

            except Exception as exc:  # noqa: BLE001 - failure is logged or falls back; never fatal here
                logger.error(
                    "Failed to update status for device {}: {}",
                    device_id,
                    exc,
                )
                span.set_error(str(exc))
                return False

    async def _touch_device(self, device_id: str) -> None:
        if self._session_factory is None:
            return
        try:

            async def _do(session: AsyncSession) -> None:
                repo = DeviceRepository(session)
                await repo.touch(device_id)

            await self._with_session(_do)
        except Exception as exc:  # noqa: BLE001 - failure is logged or falls back; never fatal here
            logger.debug("Failed to touch device {}: {}", device_id, exc)

    # ------------------------------------------------------------------
    # Live connections
    # ------------------------------------------------------------------

    async def attach_connection(
        self,
        device_id: str,
        connection: DeviceConnection,
    ) -> None:
        tracer = get_tracer()
        async with tracer.span(
            "device_manager.attach_connection",
            device_id=device_id,
        ) as span:
            device = await self._resolve_device_or_reload(device_id, span)
            span.set_attribute("user_id", getattr(device, "user_id", None))
            span.set_attribute(
                "device_type",
                getattr(device, "device_type", None),
            )

            existing = self._connections.get(device_id)
            if existing is not None:
                try:
                    await existing.close_replaced()
                except Exception as exc:  # noqa: BLE001 - failure is logged or falls back; never fatal here
                    logger.warning(
                        "Failed to close existing connection for {}: {}",
                        device_id,
                        exc,
                    )

            self._connections[device_id] = connection

            status_value = DeviceStatus.ONLINE.value

            await self.registry.update_status(device_id, status_value)
            await self.registry.heartbeat(device_id)

            await self._publish(
                EventType.DEVICE_STATUS,
                {
                    "device_id": device_id,
                    "status": "online",
                    "user_id": getattr(device, "user_id", None),
                },
            )
            for hook in self._connect_hooks:
                try:
                    hook(device_id)
                except Exception as exc:  # noqa: BLE001 - a listener must never break a connection
                    logger.debug("connect hook failed: {}", exc)
            await self._publish(
                EventType.DEVICE_CONNECTED,
                {
                    "device_id": device_id,
                    "user_id": getattr(device, "user_id", None),
                    "device_type": getattr(device, "device_type", None),
                },
            )

            try:

                async def _do(session: AsyncSession) -> None:
                    repo = DeviceRepository(session)
                    await repo.update_status(device_id, status_value)

                await self._with_session(_do)
            except Exception as exc:  # noqa: BLE001 - failure is logged or falls back; never fatal here
                logger.warning(
                    "Failed to persist ONLINE status for {}: {}",
                    device_id,
                    exc,
                )
                span.set_attribute("persist_failed", True)

            self._invalidate_router(getattr(device, "user_id", None))
            logger.info("Connection attached to device {}", device_id)
            await self._push_presence(getattr(device, "user_id", None), device_id, True)

    async def _push_presence(
        self,
        user_id: str | None,
        device_id: str,
        connected: bool,
    ) -> None:
        """Tell the owner's other connected devices that `device_id` went online/offline,
        so their device lists update live. Best effort: never breaks a connect/disconnect."""
        if not user_id:
            return
        frame = {"type": "device.presence", "device_id": device_id, "connected": connected}
        try:
            devices = await self.list_devices(user_id)
        except Exception as exc:  # noqa: BLE001 - failure is logged or falls back; never fatal here
            logger.debug("presence push: cannot list devices: {}", exc)
            return
        for d in devices:
            if d.id == device_id:
                continue
            conn = self._connections.get(d.id)
            if conn is None or not conn.connected:
                continue
            try:
                await conn.send(frame)
            except Exception as exc:  # noqa: BLE001 - one dead socket must not stop the rest
                logger.debug("presence push to {} failed: {}", d.id, exc)

    async def _resolve_device_or_reload(self, device_id: str, span: Span | NoOpSpan) -> DeviceInfo:
        """
        Return the DeviceInfo for `device_id`.

        Tries the registry first. On miss, reloads from DB. If both fail,
        raises KeyError so the WebSocket can close cleanly.
        """
        try:
            return await self.require(device_id)
        except KeyError:
            pass

        logger.info("Registry miss for {} — reloading from DB", device_id)
        if self._session_factory is None:
            span.set_error("device_not_found")
            raise KeyError(f"Device not found: {device_id}")

        async def _do(session: AsyncSession) -> DeviceModel | None:
            repo = DeviceRepository(session)
            return await repo.get(device_id)

        row = await self._with_session(_do)
        if row is None:
            span.set_error("device_not_found")
            raise KeyError(f"Device not found: {device_id}")

        if row.user_id is None:
            span.set_error("device_not_owned")
            raise KeyError(f"Device {device_id} not owned by any user")

        info = DeviceInfo(
            id=row.id,
            name=row.name or "",
            user_id=row.user_id,
            device_type=DeviceType(row.device_type) if row.device_type else DeviceType.UNKNOWN,
            status=DeviceStatus(row.status) if row.status else DeviceStatus.UNKNOWN,
            platform=DevicePlatform(row.platform) if row.platform else DevicePlatform.UNKNOWN,
            platform_version=row.platform_version or "",
            os_version=row.os_version or "",
            architecture=DeviceArchitecture(row.architecture) if row.architecture else DeviceArchitecture.UNKNOWN,
            hostname=row.hostname or "",
            app_version=row.app_version or "",
            runtime_version=row.runtime_version or "",
            capabilities=row.capabilities or [],
            metadata=dict(row.metadata_json or {}),
        )
        await self.registry.register(info)
        logger.info("Restored device {} from DB", device_id)
        span.set_attribute("restored_from_db", True)
        return info

    async def detach_connection(
        self,
        device_id: str,
        connection: DeviceConnection | None = None,
    ) -> None:
        """Drop a device's connection and mark it offline.

        Pass the `connection` that just closed: when the device has meanwhile reconnected (the
        stored connection is a newer one) this is a stale cleanup and must change nothing,
        otherwise the old socket's `finally` would evict the live one and show the device offline.
        """
        current = self._connections.get(device_id)
        if connection is not None and current is not None and current is not connection:
            logger.info("Ignoring stale detach for device {}: it has reconnected", device_id)
            return
        tracer = get_tracer()
        async with tracer.span(
            "device_manager.detach_connection",
            device_id=device_id,
        ) as span:
            device = await self.registry.get(device_id)
            user_id = getattr(device, "user_id", None) if device else None

            connection = self._connections.pop(device_id, None)
            span.set_attribute("had_connection", connection is not None)

            if connection is not None:
                try:
                    await connection.disconnect()
                except Exception as exc:  # noqa: BLE001 - failure is logged or falls back; never fatal here
                    logger.warning(
                        "Failed to disconnect {}: {}",
                        device_id,
                        exc,
                    )

            status_value = DeviceStatus.OFFLINE.value

            for hook in self._disconnect_hooks:
                try:
                    hook(device_id)
                except Exception as exc:  # noqa: BLE001 - a listener must never break the disconnect
                    logger.debug("disconnect hook failed: {}", exc)

            try:
                await self.registry.update_status(device_id, status_value)
                await self._publish(
                    EventType.DEVICE_DISCONNECTED,
                    {
                        "device_id": device_id,
                        "user_id": user_id,
                    },
                )
                await self._publish(
                    EventType.DEVICE_STATUS,
                    {
                        "device_id": device_id,
                        "status": "offline",
                        "user_id": getattr(device, "user_id", None),
                    },
                )
            except Exception as exc:  # noqa: BLE001 - failure is logged or falls back; never fatal here
                logger.warning(
                    "Failed to update offline status for {}: {}",
                    device_id,
                    exc,
                )

            try:

                async def _do(session: AsyncSession) -> None:
                    repo = DeviceRepository(session)
                    await repo.update_status(device_id, status_value)

                await self._with_session(_do)
            except Exception as exc:  # noqa: BLE001 - failure is logged or falls back; never fatal here
                logger.warning(
                    "Failed to persist OFFLINE status for {}: {}",
                    device_id,
                    exc,
                )

            await self._push_presence(user_id, device_id, False)

            self._invalidate_router(user_id)
            logger.info("Connection detached from device {}", device_id)

    async def connect(self, device_id: str) -> None:
        tracer = get_tracer()
        async with tracer.span(
            "device_manager.connect",
            device_id=device_id,
        ):
            await self.require(device_id)
            connection = self._connections.get(device_id)
            if connection is None:
                raise RuntimeError(f"No connection configured for device {device_id}")

            await self.update_status(device_id, DeviceStatus.CONNECTING)
            try:
                await connection.connect()
                await self.update_status(device_id, DeviceStatus.ONLINE)
                await self.registry.heartbeat(device_id)
            except Exception:
                await self.update_status(device_id, DeviceStatus.ERROR)
                raise

    async def disconnect(self, device_id: str) -> None:
        tracer = get_tracer()
        async with tracer.span(
            "device_manager.disconnect",
            device_id=device_id,
        ):
            connection = self._connections.get(device_id)
            if connection is None:
                await self.update_status(device_id, DeviceStatus.OFFLINE)
                return
            try:
                await connection.disconnect()
            finally:
                self._connections.pop(device_id, None)
                await self.update_status(device_id, DeviceStatus.OFFLINE)

    async def is_connected(self, device_id: str) -> bool:
        connection = self._connections.get(device_id)
        return connection is not None and connection.connected

    # ------------------------------------------------------------------
    # Messaging
    # ------------------------------------------------------------------

    async def send(
        self,
        device_id: str,
        payload: DeviceMessage | dict[str, Any],
        *,
        plugin: str | None = None,
    ) -> dict[str, Any]:
        tracer = get_tracer()

        connection = self._connections.get(device_id)
        if connection is None or not connection.connected:
            raise RuntimeError(f"Device {device_id} is not connected")

        # Callers pass DeviceMessage models; the transport and tracing want plain JSON.
        data: dict[str, Any] = payload if isinstance(payload, dict) else payload.model_dump(mode="json")

        capability = data.get("capability") or "unknown"
        # The invoke frame does not carry the plugin id (the device finds it from the capability); the caller that knows it
        # passes it, for the trace only.
        plugin = data.get("plugin") or data.get("plugin_id") or plugin or "unknown"

        tracer.log_tool_call(
            capability=capability,
            plugin=plugin,
            device_id=device_id,
            parameters=data.get("parameters") or data.get("payload"),
            frame={
                k: data.get(k)
                for k in ("type", "request_id", "task_id", "idempotency_key", "attempt", "source_device_id")
                if data.get(k) is not None
            },
        )

        if data.get("type") != "invoke":  # the invoke itself is the tool call above
            frame_trace.record("out", device_id, data)

        t0 = time.perf_counter()
        try:
            result = await connection.send(data)
            duration_ms = (time.perf_counter() - t0) * 1000

            if data.get("type") != "invoke":
                # `result` here is only the WebSocket send acknowledgement. An invoke's real output is recorded by
                # DeviceExecutor when the device's result frame arrives (tracing.tool_results decides how much).
                tracer.log_tool_call(
                    capability=capability,
                    plugin=plugin,
                    device_id=device_id,
                    result=result,
                    duration_ms=duration_ms,
                )

            await self.registry.heartbeat(device_id)
            await self._touch_device(device_id)
            return result

        except Exception as exc:
            duration_ms = (time.perf_counter() - t0) * 1000
            tracer.log_tool_call(
                capability=capability,
                plugin=plugin,
                device_id=device_id,
                error=str(exc),
                duration_ms=duration_ms,
            )
            raise

    async def ping(self, device_id: str) -> bool:
        connection = self._connections.get(device_id)
        if connection is None:
            return False
        return await connection.ping()

    # ------------------------------------------------------------------
    # Shutdown
    # ------------------------------------------------------------------

    async def _on_shutdown(self) -> None:
        if self._prune_task is not None:
            self._prune_task.cancel()
            try:
                await self._prune_task
            except (asyncio.CancelledError, Exception) as exc:  # noqa: BLE001 - shutdown: the task's end state is irrelevant
                logger.debug("presence prune task ended with {!r}", exc)
            self._prune_task = None
        tracer = get_tracer()
        async with tracer.span(
            "device_manager.shutdown",
            connected_count=len(self._connections),
        ):
            for device_id in list(self._connections.keys()):
                try:
                    await self.disconnect(device_id)
                except Exception as exc:  # noqa: BLE001 - failure is logged or falls back; never fatal here
                    logger.warning(
                        "Failed to disconnect {}: {}",
                        device_id,
                        exc,
                    )
            self._connections.clear()
            await self.registry.shutdown()
            logger.info("Device manager stopped")

    async def refresh_metadata(
        self,
        device_id: str,
        update: DeviceRegistrationInfo,
        user_id: str | None = None,
    ) -> None:
        tracer = get_tracer()

        async with tracer.span(
            "device_manager.refresh_metadata",
            device_id=device_id,
            updated_keys=list(update.model_fields_set),
        ):
            device = await self.registry.get(device_id)
            if device is None:
                return

            updates = update.model_dump(exclude_none=True)
            # A name the user chose is theirs: the app re-sends its default name ("PAI <hostname>") on
            # every launch and must not undo it. Metadata is merged for the same reason (it carries the flag).
            if (device.metadata or {}).get("name_locked"):
                updates.pop("name", None)
            if "metadata" in updates:
                updates["metadata"] = {**(device.metadata or {}), **(updates["metadata"] or {})}

            changed = {key: value for key, value in updates.items() if getattr(device, key, None) != value}

            if not changed and user_id is None:
                return

            for key, value in changed.items():
                if hasattr(device, key):
                    setattr(device, key, value)

            if self._session_factory is not None:

                async def _do(session: AsyncSession) -> None:
                    repo = DeviceRepository(session)

                    kwargs = {field: getattr(device, field) for field in DeviceRegistrationInfo.model_fields}

                    kwargs["device_id"] = device_id

                    # Metadata refresh never changes WHO owns the device (assign_user does that,
                    # deliberately): keep the owner the registry already has.
                    kwargs["user_id"] = device.user_id
                    kwargs["status"] = _normalize_status(device.status)  # upsert()'s default is "offline"

                    await repo.upsert(**kwargs)

                await self._with_session(_do)

            self._emit(
                EventType.DEVICE_METADATA_REFRESHED,
                {
                    "device_id": device_id,
                    "user_id": user_id,
                    "updated_keys": list(changed.keys()),
                },
            )

            self._invalidate_router(user_id)

    async def assign_user(self, device_id: str, user_id: str) -> None:
        """Attach the owning user to a device in both DB and registry."""
        tracer = get_tracer()
        async with tracer.span(
            "device_manager.assign_user",
            device_id=device_id,
            user_id=user_id,
        ) as span:
            # ---- DB first ----
            if self._session_factory is not None:

                async def _do(session: AsyncSession) -> bool:
                    repo = DeviceRepository(session)
                    record = await repo.get(device_id)
                    if record is not None:
                        record.user_id = user_id
                        await session.flush()
                        return True
                    return False

                updated = await self._with_session(_do)
                span.set_attribute("db_updated", bool(updated))

            # ---- Registry second (was missing before — caused registry
            #      to hold stale ownership after a user reassignment) ----
            device = await self.registry.get(device_id)
            if device is not None:
                device.user_id = user_id
                span.set_attribute("registry_updated", True)
                logger.info(
                    "Reassigned device {} → user {}",
                    device_id,
                    user_id,
                )
            else:
                span.set_attribute("registry_updated", False)
                logger.warning(
                    "assign_user: device {} not in registry — DB only",
                    device_id,
                )
            self._emit(EventType.DEVICE_OWNERSHIP_ASSIGNED, {"device_id": device_id, "user_id": user_id})
            self._invalidate_router(user_id)
