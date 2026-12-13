"""Lifecycle of the user's PAI-managed cloud server.

States: creating -> starting -> running -> stopping -> stopped (volume kept) -> starting ...; failed; destroying.
One server per user (``managed_servers.user_id`` is UNIQUE). Heavy steps (container start, waiting for the device to
connect, stop, destroy) run in background tasks so a request never waits on Docker; every change is saved, published
and pushed to the owner's connected devices.

The container holds no password: it gets a single-use enrollment secret (``pai.devices.enrollment``) and trades it
for a device-scoped token. The device's switches (remote install / invoke, terminal, log streaming) live on the
device record; ``create`` only sets them once, from what the user picked.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from loguru import logger
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from pai.common.enums.device import DeviceArchitecture, DevicePlatform, DeviceType
from pai.common.manager import Manager
from pai.config.models.managed_servers import ManagedServersConfig
from pai.devices.enrollment import mint_enrollment, revoke_enrollments
from pai.devices.models import DeviceRegistration, DeviceRegistrationInfo, DeviceStatus
from pai.event_bus.events import EventType
from pai.observability.tracer import get_tracer, lifecycle_trace_id
from pai.storage.models import ManagedServerModel

from .provider import ContainerSpec, ContainerState, ServerProvider

CREATING, STARTING, RUNNING, STOPPING, STOPPED, FAILED, DESTROYING = (
    "creating",
    "starting",
    "running",
    "stopping",
    "stopped",
    "failed",
    "destroying",
)
PUSH_FRAME_TYPE = "managed_server.update"
MAX_HOURS_LIMIT = 744  # hours in the longest month (31 days)
MIN_IDLE_TIMEOUT_MINUTES = 5
_NAME_OK = re.compile(r"^[^\x00-\x1f]{1,80}$")

Busy = Callable[[str, str], Awaitable[bool]]  # (user_id, device_id) -> is something running there?


class ManagedServerError(Exception):
    """Carries a stable ``code`` and an HTTP-ish ``status`` for the API layer."""

    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


@dataclass(frozen=True)
class ServerSwitches:
    """What the owner lets happen on the new server (applied to its device record once, at creation)."""

    allow_remote_install: bool = True
    allow_remote_invoke: bool = True
    allow_terminal: bool = False
    allow_log_streaming: bool = False


LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
# What the owner may set on the agent inside the server: key -> environment variable. Only the log level: paths, timings
# and every other agent setting stay under the operator's control (the provisioner refuses any other variable).
AGENT_SETTINGS: dict[str, str] = {"log_level": "PAI_LOG_LEVEL"}


def normalize_agent_settings(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Validate what the owner chose for the device agent. Unset (None/empty) keys are dropped = the agent's default.
    Raises ``ManagedServerError('invalid_setting')`` for an unknown key or an invalid value."""
    out: dict[str, Any] = {}
    for key, value in (raw or {}).items():
        if key not in AGENT_SETTINGS:
            if value is None or value == "":
                continue
            raise ManagedServerError("invalid_setting", f"Unknown server setting '{key}'.")
        if value is None or value == "":
            continue
        level = str(value).strip().upper()
        if level not in LOG_LEVELS:
            raise ManagedServerError("invalid_setting", f"Log level must be one of {', '.join(LOG_LEVELS)}.")
        out[key] = level
    return out


def agent_env(settings: dict[str, Any] | None) -> dict[str, str]:
    """The environment variables for the saved settings (already validated at save time; re-checked here)."""
    return {AGENT_SETTINGS[k]: str(v) for k, v in normalize_agent_settings(settings).items()}


def _now() -> datetime:
    return datetime.now(UTC)


def _month(d: datetime) -> str:
    return d.strftime("%Y-%m")


def _month_start(d: datetime) -> datetime:
    return d.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _aware(d: datetime | None) -> datetime | None:
    return d if d is None or d.tzinfo else d.replace(tzinfo=UTC)


class ManagedServerService(Manager):
    name = "managed_servers"

    def __init__(
        self,
        *,
        config: ManagedServersConfig,
        provider: ServerProvider,
        devices: Any,
        backend_url: str | None = None,
        session_factory: Any,
        event_bus: Any = None,
        busy: Busy | None = None,
        poll_seconds: float = 1.0,
    ) -> None:
        super().__init__(event_bus=event_bus, session_factory=session_factory)
        self.config, self._provider, self._devices = config, provider, devices
        self._backend_url = (backend_url or config.backend_url).rstrip("/")
        self._busy, self._poll = busy, poll_seconds
        self._managed: set[str] = set()  # device ids of managed servers
        self._tasks: dict[str, asyncio.Task[None]] = {}  # server id -> its running background step
        self._op_failed: set[str] = set()  # servers whose running operation hit `_fail` (for its trace status)
        self._active: dict[str, datetime] = {}  # device id -> last work seen (flushed lazily)
        self._loop_task: asyncio.Task[None] | None = None

    # ------------------------------------------------------------------ lifecycle
    async def _on_initialize(self) -> None:
        if not self.config.enabled:
            return
        if self.config.require_sandbox_runtime or self.config.runtime:
            sandbox = await self.sandbox_runtime()
            if sandbox is None:
                logger.warning(
                    "managed servers: sandbox runtime {!r} is not available; {}",
                    self.config.runtime,
                    "new servers will be refused"
                    if self.config.require_sandbox_runtime
                    else "containers run under the default runtime",
                )
            else:
                logger.info("managed servers: containers run under the {} sandbox", sandbox)
        await self.reconcile()
        self._loop_task = asyncio.create_task(self._idle_loop(), name="managed-server-idle")

    async def _on_shutdown(self) -> None:
        for t in [self._loop_task, *self._tasks.values()]:
            if t is not None:
                t.cancel()
        await asyncio.gather(*[t for t in [self._loop_task, *self._tasks.values()] if t], return_exceptions=True)
        self._loop_task, self._tasks = None, {}

    async def wait_idle(self) -> None:
        """Wait for the background steps now running (tests, graceful shutdown)."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks.values()), return_exceptions=True)

    # ------------------------------------------------------------------ reads
    async def _row(self, user_id: str) -> ManagedServerModel | None:
        async def _do(s: AsyncSession) -> Any:
            return (
                await s.execute(select(ManagedServerModel).where(ManagedServerModel.user_id == user_id))
            ).scalar_one_or_none()

        return await self._with_session(_do)

    async def list_all(self) -> list[dict[str, Any]]:
        """Every user's server (admin)."""

        async def _do(s: AsyncSession) -> Any:
            return list((await s.execute(select(ManagedServerModel).order_by(ManagedServerModel.created_at))).scalars())

        views = []
        for row in await self._with_session(_do) or []:
            views.append({**await self._view(row), "user_id": row.user_id})
        return views

    async def user_of(self, server_id: str) -> str | None:
        row = await self._with_session(lambda s: s.get(ManagedServerModel, server_id))
        return row.user_id if row else None

    async def get(self, user_id: str) -> dict[str, Any] | None:
        row = await self._row(user_id)
        return await self._view(row) if row else None

    async def server_for_device(self, device_id: str) -> dict[str, Any] | None:
        """The managed server behind ``device_id`` (lets the device routes treat it specially), else None."""

        async def _do(s: AsyncSession) -> Any:
            return (
                await s.execute(select(ManagedServerModel).where(ManagedServerModel.device_id == device_id))
            ).scalar_one_or_none()

        row = await self._with_session(_do)
        return await self._view(row) if row else None

    async def _view(self, row: ManagedServerModel) -> dict[str, Any]:
        preset = self.config.presets.get(row.preset)
        device = await self._devices.get(row.device_id)
        last = max(filter(None, [_aware(row.last_active_at), self._active.get(row.device_id)]))
        return {
            "id": row.id,
            "name": row.name,
            "status": row.status,
            "status_reason": row.status_reason,
            "error": row.error,
            "device_id": row.device_id,
            "provider": row.provider,
            "preset": row.preset,
            "resources": preset.model_dump() if preset else None,
            "idle_timeout_minutes": row.idle_timeout_minutes,
            "agent_settings": dict(row.agent_settings or {}),
            "device_online": bool(
                device is not None
                and device.status == DeviceStatus.ONLINE
                and await self._devices.is_connected(row.device_id)
            ),
            "usage": self.usage(row),
            "last_active_at": last.isoformat(),
            "started_at": _iso(row.started_at),
            "stopped_at": _iso(row.stopped_at),
            "created_at": _iso(row.created_at),
        }

    # ------------------------------------------------------------------ compute quota
    def used_seconds(self, row: ManagedServerModel) -> int:
        """Seconds this server ran in the current month (UTC): closed intervals plus the one running now."""
        now = _now()
        used = row.usage_seconds if row.usage_month == _month(now) else 0
        if row.status == RUNNING and row.started_at is not None:
            used += max(0, int((now - max(_aware(row.started_at), _month_start(now))).total_seconds()))
        return used

    def limit_hours(self, row: ManagedServerModel) -> float | None:
        return row.hours_limit if row.hours_limit is not None else self.config.default_monthly_hours_limit

    def usage(self, row: ManagedServerModel) -> dict[str, Any]:
        limit = self.limit_hours(row)
        used = self.used_seconds(row)
        return {
            "used_hours": round(used / 3600, 2),
            "limit_hours": limit,
            "exceeded": limit is not None and used >= limit * 3600,
        }

    def _check_quota(self, row: ManagedServerModel) -> None:
        if self.usage(row)["exceeded"]:
            raise ManagedServerError(
                "compute_quota_exceeded",
                f"You have used your {self.limit_hours(row):g} server hours for this month. "
                "The server can start again next month, or ask an admin for more hours.",
                403,
            )

    async def set_hours_limit(self, user_id: str, hours: float | None) -> dict[str, Any]:
        """Admin: another monthly limit for this account (None = back to the configured default)."""
        if hours is not None and not 0 < hours <= MAX_HOURS_LIMIT:
            raise ManagedServerError("invalid_hours_limit", "The limit must be between 0 and 744 hours a month.")
        row = await self._need(user_id)
        return await self._view(await self._set(row.id, hours_limit=hours))

    # ------------------------------------------------------------------ create
    async def create(
        self,
        user_id: str,
        *,
        name: str,
        preset: str | None = None,
        idle_timeout_minutes: int | None = None,
        switches: ServerSwitches | None = None,
        agent_settings: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        cfg = self.config
        if not cfg.enabled:
            raise ManagedServerError("managed_servers_disabled", "Cloud servers are not available on this PAI.", 503)
        name = (name or "").strip()
        if not _NAME_OK.match(name):
            raise ManagedServerError("invalid_name", "Give the server a name of 1 to 80 characters.")
        preset = preset or cfg.default_preset
        if preset not in cfg.presets:
            raise ManagedServerError(
                "unknown_preset", f"Unknown size '{preset}'. Choose one of: {', '.join(sorted(cfg.presets))}."
            )
        idle = cfg.default_idle_timeout_minutes if idle_timeout_minutes is None else idle_timeout_minutes
        if not MIN_IDLE_TIMEOUT_MINUTES <= idle <= cfg.max_idle_timeout_minutes:
            raise ManagedServerError(
                "invalid_idle_timeout",
                f"Auto-stop must be between {MIN_IDLE_TIMEOUT_MINUTES} and {cfg.max_idle_timeout_minutes} minutes.",
            )

        chosen = normalize_agent_settings(agent_settings)
        sid = uuid4().hex
        row = ManagedServerModel(
            agent_settings=chosen or None,
            id=sid,
            user_id=user_id,
            device_id=uuid4().hex,
            name=name,
            provider=self._provider.name,
            preset=preset,
            container_name=f"pai-srv-{sid[:16]}",
            volume_name=f"pai-srv-{sid[:16]}-data",
            status=CREATING,
            idle_timeout_minutes=idle,
            last_active_at=_now(),
        )

        async def _insert(s: AsyncSession) -> None:
            s.add(row)
            await s.flush()

        try:
            await self._with_session(_insert)
        except IntegrityError:  # the UNIQUE(user_id): one server per user
            raise ManagedServerError(
                "server_limit_reached", "You already have a cloud server. Remove it to create another.", 409
            ) from None
        self._spawn(sid, self._provision(sid, user_id, switches or ServerSwitches()), op="provision", user_id=user_id)
        return await self._view(row)

    async def _provision(self, sid: str, user_id: str, switches: ServerSwitches) -> None:
        try:
            row = await self._set(sid, status=CREATING)
            await self._ensure_device(row, switches)
            await self._launch(row)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - boundary: logged/reported, defined fallback
            await self._fail(sid, exc, "Could not create the server")

    async def _ensure_device(self, row: ManagedServerModel, switches: ServerSwitches | None) -> None:
        """The device record exists before the container does, so the owner sees it at once and the switches apply."""
        if await self._devices.get(row.device_id) is not None:
            return
        info = DeviceRegistrationInfo(
            name=row.name,
            device_type=DeviceType.SERVER,
            app_version="0.0.0",
            runtime_version="0.0.0",
            platform=DevicePlatform.LINUX,
            platform_version="",
            os_version="",
            architecture=DeviceArchitecture.UNKNOWN,
            hostname=row.container_name,
            metadata={"managed": True, "managed_server_id": row.id},
        )
        device = await self._devices.register(
            DeviceRegistration(device=info, device_id=row.device_id), user_id=row.user_id
        )
        if device.id != row.device_id:
            raise ManagedServerError("device_id_mismatch", "The device could not be created with the expected id.", 500)
        # register() marks a device online; this one is not until its container has connected.
        await self._devices.update_status(row.device_id, DeviceStatus.OFFLINE)
        if switches is not None:
            await self._devices.set_remote_access(
                row.device_id, install=switches.allow_remote_install, invoke=switches.allow_remote_invoke
            )
            await self._devices.set_terminal_access(row.device_id, switches.allow_terminal)
            await self._devices.set_log_streaming(row.device_id, switches.allow_log_streaming)

    # ------------------------------------------------------------------ start / stop / destroy
    async def start(self, user_id: str) -> dict[str, Any]:
        row = await self._need(user_id)
        if row.status in (STARTING, CREATING, RUNNING):
            return await self._view(row)
        if row.status in (STOPPING, DESTROYING):
            raise ManagedServerError("server_busy", "The server is busy; try again in a moment.", 409)
        if not self.config.enabled:
            raise ManagedServerError("managed_servers_disabled", "Cloud servers are not available on this PAI.", 503)
        self._check_quota(row)
        row = await self._set(row.id, status=STARTING, status_reason=None, error=None)
        self._spawn(row.id, self._start_existing(row.id), op="start", user_id=row.user_id)
        return await self._view(row)

    async def _start_existing(self, sid: str) -> None:
        try:
            row = await self._get(sid)
            await self._ensure_device(row, None)  # a device removed by hand comes back with the default switches
            await self._launch(row)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - boundary: logged/reported, defined fallback
            await self._fail(sid, exc, "Could not start the server")

    async def _launch(self, row: ManagedServerModel) -> None:
        cfg = self.config
        preset = cfg.presets[row.preset]
        row = await self._set(row.id, status=STARTING, status_reason=None, error=None)
        if cfg.require_sandbox_runtime and await self.sandbox_runtime() is None:
            raise ManagedServerError(
                "sandbox_unavailable",
                "Cloud servers need the sandbox runtime (gVisor) and it is not available on this PAI.",
                503,
            )

        async def _mint(s: AsyncSession) -> Any:
            return await mint_enrollment(s, row.user_id, row.device_id)

        secret = await self._with_session(_mint)
        await self._pcall(
            "start",
            self._provider.start,
            ContainerSpec(
                name=row.container_name,
                volume=row.volume_name,
                image=cfg.image,
                env={
                    "PAI_BACKEND_URL": self._backend_url,
                    "PAI_ENROLL_TOKEN": secret,
                    "PAI_DEVICE_TYPE": "server",
                    "PAI_DEVICE_NAME": row.name,
                    **agent_env(row.agent_settings),
                },
                cpus=preset.cpus,
                memory_mb=preset.memory_mb,
                disk_gb=preset.disk_gb,
                pids=preset.pids,
                labels={"pai.managed": "true", "pai.server": row.id},
            ),
            server_id=row.id,
            preset=row.preset,
            cpus=preset.cpus,
            memory_mb=preset.memory_mb,
            image=cfg.image,
        )
        await self._await_online(row.id)

    async def _await_online(self, sid: str) -> None:
        async with get_tracer().span(
            "managed_server.await_online", server_id=sid, timeout_seconds=self.config.start_timeout_seconds
        ):
            await self._await_online_inner(sid)

    async def _await_online_inner(self, sid: str) -> None:
        row = await self._get(sid)
        deadline = _now() + timedelta(seconds=self.config.start_timeout_seconds)
        while _now() < deadline:
            # "Connected" means its WebSocket is up: registering over HTTP alone also marks a device online.
            if await self._devices.is_connected(row.device_id):

                async def _revoke(s: AsyncSession) -> None:
                    await revoke_enrollments(s, row.device_id)

                await self._with_session(_revoke)
                self._active[row.device_id] = _now()
                await self._set(sid, status=RUNNING, started_at=_now(), last_active_at=_now(), error=None)
                return
            if await self._provider.state(row.container_name) != ContainerState.RUNNING:
                raise ManagedServerError("container_exited", "The server stopped right after starting. Check its logs.")
            await asyncio.sleep(self._poll)
        raise ManagedServerError(
            "start_timeout", f"The server did not connect within {self.config.start_timeout_seconds} seconds."
        )

    async def stop(self, user_id: str, reason: str = "user") -> dict[str, Any]:
        row = await self._need(user_id)
        if row.status in (STOPPED, STOPPING, DESTROYING):
            return await self._view(row)
        await self._cancel(row.id)
        row = await self._set(row.id, status=STOPPING, status_reason=reason, error=None)
        self._spawn(row.id, self._do_stop(row.id), op="stop", user_id=row.user_id, reason=reason)
        return await self._view(row)

    async def _do_stop(self, sid: str) -> None:
        try:
            row = await self._get(sid)
            await self._pcall("stop", self._provider.stop, row.container_name, server_id=sid)
            await self._set(sid, status=STOPPED, stopped_at=_now())
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - boundary: logged/reported, defined fallback
            await self._fail(sid, exc, "Could not stop the server")

    async def destroy(self, user_id: str) -> None:
        """Remove the container, its volume (everything stored on the server), the device and the record."""
        row = await self._need(user_id)
        await self._cancel(row.id)
        row = await self._set(row.id, status=DESTROYING, error=None)
        self._spawn(row.id, self._do_destroy(row.id), op="destroy", user_id=row.user_id)

    async def _do_destroy(self, sid: str) -> None:
        try:
            row = await self._get(sid)
            await self._pcall("destroy", self._provider.destroy, row.container_name, row.volume_name, server_id=sid)
            await self._devices.unregister(row.device_id)

            async def _drop(s: AsyncSession) -> None:
                await revoke_enrollments(s, row.device_id)
                await s.delete(await s.get(ManagedServerModel, sid))

            await self._with_session(_drop)
            self._active.pop(row.device_id, None)
            self._managed.discard(row.device_id)
            await self._notify(row.user_id, {"id": sid, "status": "destroyed", "device_id": row.device_id})
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - boundary: logged/reported, defined fallback
            await self._fail(sid, exc, "Could not remove the server")

    async def update(
        self,
        user_id: str,
        *,
        name: str | None = None,
        idle_timeout_minutes: int | None = None,
        agent_settings: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        row = await self._need(user_id)
        fields: dict[str, Any] = {}
        if name is not None:
            if not _NAME_OK.match(name.strip()):
                raise ManagedServerError("invalid_name", "Give the server a name of 1 to 80 characters.")
            fields["name"] = name.strip()
        if idle_timeout_minutes is not None:
            if not MIN_IDLE_TIMEOUT_MINUTES <= idle_timeout_minutes <= self.config.max_idle_timeout_minutes:
                raise ManagedServerError(
                    "invalid_idle_timeout",
                    f"Auto-stop must be between {MIN_IDLE_TIMEOUT_MINUTES} and {self.config.max_idle_timeout_minutes} minutes.",
                )
            fields["idle_timeout_minutes"] = idle_timeout_minutes
        if agent_settings is not None:  # replaces the whole set; the agent reads it at its next start
            fields["agent_settings"] = normalize_agent_settings(agent_settings) or None
        return await self._view(await self._set(row.id, **fields)) if fields else await self._view(row)

    async def logs(self, user_id: str, tail: int = 100) -> str:
        row = await self._need(user_id)
        return await self._provider.logs(row.container_name, tail)

    async def sandbox_runtime(self) -> str | None:
        """The sandbox runtime the containers really run under (verified by the provider), None if none / unknown."""
        try:
            return await self._provider.sandbox()
        except Exception as exc:  # noqa: BLE001 - boundary: logged/reported, defined fallback
            logger.debug("managed server sandbox check failed: {}", exc)
            return None

    # ------------------------------------------------------------------ idle auto-stop
    def touch(self, device_id: str) -> None:
        """Work happened on ``device_id`` (an invocation was sent): it is not idle."""
        if device_id in self._managed:
            self._active[device_id] = _now()

    async def sweep(self) -> list[str]:
        """Stop running servers idle for longer than their timeout (volume kept). Returns the stopped server ids."""

        async def _do(s: AsyncSession) -> Any:
            return list(
                (await s.execute(select(ManagedServerModel).where(ManagedServerModel.status == RUNNING))).scalars()
            )

        rows = await self._with_session(_do) or []
        stopped: list[str] = []
        for r in rows:
            if self.usage(r)["exceeded"]:  # compute quota reached: stop now, busy or not
                logger.info("managed server {} reached its monthly hours: stopping", r.id[:8])
                await self.stop(r.user_id, reason="quota")
                stopped.append(r.id)
                continue
            last = max(filter(None, [_aware(r.last_active_at), self._active.get(r.device_id)]))
            if _now() - last < timedelta(minutes=r.idle_timeout_minutes):
                continue
            if self._busy is not None:
                try:
                    if await self._busy(r.user_id, r.device_id):  # a terminal, a watch or a transfer is live
                        self._active[r.device_id] = _now()
                        continue
                except Exception as exc:  # noqa: BLE001 - boundary: logged/reported, defined fallback
                    logger.debug("managed server busy check failed: {}", exc)
                    continue  # unknown = not idle
            logger.info("managed server {} idle for {} min: stopping (volume kept)", r.id[:8], r.idle_timeout_minutes)
            await self.stop(r.user_id, reason="idle")
            stopped.append(r.id)
        return stopped

    async def _idle_loop(self) -> None:
        while True:
            await asyncio.sleep(self.config.check_interval_seconds)
            try:
                await self.sweep()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - boundary: logged/reported, defined fallback
                logger.warning("managed server idle sweep failed: {}", exc)

    # ------------------------------------------------------------------ reconcile after a backend restart
    async def reconcile(self) -> None:
        async def _do(s: AsyncSession) -> Any:
            return list((await s.execute(select(ManagedServerModel))).scalars())

        for row in await self._with_session(_do) or []:
            self._managed.add(row.device_id)
            try:
                await self._reconcile_one(row)
            # Docker down must not stop the backend from starting
            except Exception as exc:  # noqa: BLE001 - boundary: logged, startup continues
                logger.warning("managed server {} not reconciled: {}", row.id[:8], exc)

    async def _reconcile_one(self, row: ManagedServerModel) -> None:
        state = await self._provider.state(row.container_name)
        if row.status in (CREATING, STARTING):
            if state == ContainerState.RUNNING:
                self._spawn(row.id, self._resume_wait(row.id), op="resume", user_id=row.user_id)
            else:
                await self._set(
                    row.id, status=FAILED, error="PAI restarted while the server was starting. Start it again."
                )
        elif row.status == RUNNING and state != ContainerState.RUNNING:
            await self._set(
                row.id,
                status=STOPPED,
                status_reason="lost",
                stopped_at=_now(),
                error="The server's container is gone. Start it again; your files are kept.",
            )
        elif row.status == STOPPING:
            self._spawn(row.id, self._do_stop(row.id), op="stop", user_id=row.user_id, reason="reconcile")
        elif row.status == DESTROYING:
            self._spawn(row.id, self._do_destroy(row.id), op="destroy", user_id=row.user_id, reason="reconcile")
        elif row.status in (STOPPED, FAILED) and state != ContainerState.MISSING:
            await self._provider.stop(row.container_name)  # nothing may keep running while we say it is stopped

    async def _resume_wait(self, sid: str) -> None:
        try:
            await self._await_online(sid)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - boundary: logged/reported, defined fallback
            await self._fail(sid, exc, "Could not start the server")

    # ------------------------------------------------------------------ plumbing
    async def _need(self, user_id: str) -> ManagedServerModel:
        row = await self._row(user_id)
        if row is None:
            raise ManagedServerError("no_server", "You do not have a cloud server yet.", 404)
        return row

    async def _get(self, sid: str) -> ManagedServerModel:
        async def _do(s: AsyncSession) -> Any:
            return await s.get(ManagedServerModel, sid)

        row = await self._with_session(_do)
        if row is None:
            raise ManagedServerError("no_server", "The server no longer exists.", 404)
        return row

    async def _set(self, sid: str, **fields: Any) -> ManagedServerModel:
        async def _do(s: AsyncSession) -> Any:
            row = await s.get(ManagedServerModel, sid)
            if row is None:
                raise ManagedServerError("no_server", "The server no longer exists.", 404)
            if row.status == RUNNING and fields.get("status", RUNNING) != RUNNING and row.started_at is not None:
                now = _now()  # a run just ended: add it to this month's total
                ran = int((now - max(_aware(row.started_at), _month_start(now))).total_seconds())
                base = row.usage_seconds if row.usage_month == _month(now) else 0
                row.usage_month, row.usage_seconds = _month(now), base + max(0, ran)
            for k, v in fields.items():
                setattr(row, k, v)
            await s.flush()
            s.expunge(row)
            return row

        row = await self._with_session(_do)
        self._managed.add(row.device_id)
        await self._notify(row.user_id, await self._view(row))
        return row

    async def _fail(self, sid: str, exc: Exception, headline: str) -> None:
        message = getattr(exc, "message", None) or str(exc)
        logger.warning("managed server {}: {}: {}", sid[:8], headline, exc)
        self._op_failed.add(sid)
        # the code and the headline, not the message: a provider error can quote the command it ran
        async with get_tracer().span(
            "managed_server.fail",
            server_id=sid,
            headline=headline,
            code=getattr(exc, "code", None) or type(exc).__name__,
        ) as fspan:
            fspan.set_error(f"{headline}: {getattr(exc, 'code', None) or type(exc).__name__}")
        try:
            row = await self._get(sid)
            if row.status != DESTROYING:  # a failed start must not leave a container running
                try:
                    await self._pcall("stop", self._provider.stop, row.container_name, server_id=sid, cleanup=True)
                except Exception as stop_exc:  # noqa: BLE001 - boundary: logged/reported, defined fallback
                    logger.debug("managed server {}: cleanup stop failed: {}", sid[:8], stop_exc)
            await self._set(sid, status=FAILED, error=f"{headline}: {message}"[:500], stopped_at=_now())
        except ManagedServerError:
            pass

    def _spawn(
        self, sid: str, coro: Awaitable[None], *, op: str = "", user_id: str | None = None, reason: str | None = None
    ) -> None:
        task = asyncio.create_task(
            self._traced(sid, coro, op, user_id, reason) if op else coro, name=f"managed-server:{sid[:8]}"
        )
        self._tasks[sid] = task
        task.add_done_callback(lambda t, k=sid: self._tasks.get(k) is t and self._tasks.pop(k, None))

    async def _traced(self, sid: str, coro: Awaitable[None], op: str, user_id: str | None, reason: str | None) -> None:
        """Each state change (provision, start, stop, destroy, resume) is its own trace: the provider calls, the wait for the
        device to connect and the failure, if any. Linked to the server by `server_id`, which is never a secret."""
        with get_tracer().start_trace(
            f"managed_server.{op}",
            trace_id=lifecycle_trace_id("msrv", f"{op}_{sid[:12]}_{int(time.time())}"),
            attributes={
                "server_id": sid,
                "user_id": user_id,
                "operation": op,
                "reason": reason,
                "provider": self._provider.name,
            },
        ) as trace:
            self._op_failed.discard(sid)
            await coro
            if sid in self._op_failed:  # `_fail` ran inside this operation
                trace.set_status("failed")
            self._op_failed.discard(sid)

    async def _pcall(self, op: str, fn: Callable[..., Awaitable[Any]], *args: Any, **attrs: Any) -> Any:
        """One call to the container provider (Docker or the provisioner), as a span. Attributes: ids and sizes only."""
        async with get_tracer().span(f"managed_server.provider_{op}", provider=self._provider.name, **attrs):
            return await fn(*args)

    async def _cancel(self, sid: str) -> None:
        task = self._tasks.pop(sid, None)
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _notify(self, user_id: str, view: dict[str, Any]) -> None:
        """Tell the owner's connected devices and the event bus (best effort)."""
        if self._event_bus is not None:
            try:
                await self._event_bus.publish(
                    EventType.MANAGED_SERVER_UPDATED.value, {"user_id": user_id, **view}, source="managed_servers"
                )
            except Exception as exc:  # noqa: BLE001 - boundary: logged/reported, defined fallback
                logger.debug("managed server event publish failed: {}", exc)
        try:
            devices = await self._devices.list_devices(user_id)
        except Exception as exc:  # noqa: BLE001 - boundary: logged/reported, defined fallback
            logger.debug("managed server push: cannot list devices: {}", exc)
            return
        frame = {"type": PUSH_FRAME_TYPE, "server": view}
        for d in devices:
            try:
                if await self._devices.is_connected(d.id):
                    await self._devices.send(d.id, frame)
            except Exception as exc:  # noqa: BLE001 - boundary: logged/reported, defined fallback
                logger.debug("managed server push to {} failed: {}", d.id, exc)


def _iso(d: datetime | None) -> str | None:
    return _aware(d).isoformat() if d else None
