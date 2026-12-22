"""Remote plugin install / uninstall as a tracked operation.

Why: the old flow answered "install requested" and left every client to poll
``GET /plugins/device/{id}/installed`` until something changed. That cannot show progress, cannot
tell "the device never answered" from "still working", and surfaces raw errors. Here the server
owns an *operation*:

    [queued ->] requested -> delivered -> downloading -> verifying -> installing [-> awaiting_permission]
              -> succeeded | failed(code, message, hint)

* A device does ONE install/uninstall at a time. A request that arrives while another operation of that device is
  still running is ``queued`` (the command is NOT sent yet); when the running one finishes (any way), the oldest
  queued one is sent and moves on to ``requested``. Queued operations never time out for waiting.

* The target device reports progress (WebSocket ``plugin.progress`` frames; the final result also
  arrives through ``POST /plugins/{id}/report-install``). Status only moves forward; a finished
  operation never changes.
* Every change is pushed to the owner's connected devices (``{"type": "plugin.operation", ...}``
  on their existing device WebSocket) and published on the event bus, so clients never poll.
* A watchdog fails an operation whose device went offline or fell silent, with a clear reason,
  instead of leaving the user waiting for a client-side timeout.
"""

from __future__ import annotations

import asyncio
import builtins
import re
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, TypeVar

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from pai.event_bus.events import EventType
from pai.storage.models import PluginOperationModel

T = TypeVar("T")

QUEUED = "queued"
REQUESTED, DELIVERED, DOWNLOADING, VERIFYING, INSTALLING = (
    "requested",
    "delivered",
    "downloading",
    "verifying",
    "installing",
)
AWAITING_PERMISSION, SUCCEEDED, FAILED = "awaiting_permission", "succeeded", "failed"

RUNNING_STATUSES = (REQUESTED, DELIVERED, DOWNLOADING, VERIFYING, INSTALLING, AWAITING_PERMISSION)
ACTIVE_STATUSES = (QUEUED, *RUNNING_STATUSES)
TERMINAL_STATUSES = (SUCCEEDED, FAILED)
_EARLY = (REQUESTED, DELIVERED)  # a device that already started never goes back to these

PUSH_FRAME_TYPE = "plugin.operation"


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(dt: datetime | None) -> datetime | None:
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt


# --------------------------------------------------------------------------------------
# Failure text: stable code + plain words + what to do. Raw device text stays in error_detail.
# --------------------------------------------------------------------------------------
_FAILURES: list[tuple[re.Pattern[str], str, str, str]] = [
    (
        re.compile(r"sha-?256 mismatch|checksum", re.I),
        "sha_mismatch",
        "The downloaded plugin package didn't match its checksum, so it was not installed.",
        "Try again. If it keeps happening, the package on the server may be damaged.",
    ),
    (
        re.compile(r"no artifact|not installable on|no downloadable package", re.I),
        "no_package_for_device",
        "There is no build of this plugin for that device.",
        "Pick a plugin version that supports the device's platform.",
    ),
    (
        re.compile(r"incompatible|requires app|minappversion|minpaiversion", re.I),
        "incompatible_version",
        "This plugin version can't run on that device.",
        "Update the PAI app on the device, or install an older plugin version.",
    ),
    (
        re.compile(r"permission", re.I),
        "permission_needed",
        "The device needs you to allow a permission before the plugin can be used.",
        "Open the PAI app on that device and allow the permission the plugin asks for.",
    ),
    (
        re.compile(r"not connected|disconnected|offline", re.I),
        "device_offline",
        "The device went offline.",
        "Open the PAI app on that device, make sure it is connected, then try again.",
    ),
    (
        re.compile(r"manifest schema .* newer than", re.I),
        "schema_unsupported",
        "This plugin was built for a newer version of PAI than the device runs.",
        "Update the PAI app or device agent on that device, then try again.",
    ),
    (
        re.compile(r"timed? ?out|timeout", re.I),
        "device_timeout",
        "The device took too long to finish.",
        "Check its network connection and try again.",
    ),
    (
        re.compile(r"disk|space|no space", re.I),
        "no_space",
        "The device ran out of storage.",
        "Free some space on that device and try again.",
    ),
]


def describe_failure(raw: str | None) -> tuple[str, str, str]:
    """(code, message, hint) for a raw error string from a device."""
    text = (raw or "").strip()
    for pattern, code, message, hint in _FAILURES:
        if pattern.search(text):
            return code, message, hint
    return (
        "install_failed",
        "The device couldn't finish the installation.",
        "Try again. If it keeps failing, check the device's agent log.",
    )


def view_of(row: PluginOperationModel) -> dict[str, Any]:
    """What clients see (never raw device text; that stays in ``error_detail``)."""
    failed = row.status == FAILED
    return {
        "id": row.id,
        "plugin_id": row.plugin_id,
        "device_id": row.device_id,
        "version": row.version,
        "kind": row.kind,
        "status": row.status,
        "terminal": row.status in TERMINAL_STATUSES,
        "requested_by_device": row.requested_by_device,
        "error": ({"code": row.error_code, "message": row.error_message, "hint": row.error_hint} if failed else None),
        "created_at": _aware(row.created_at).isoformat() if row.created_at else None,
        "updated_at": _aware(row.updated_at).isoformat() if row.updated_at else None,
    }


class PluginOperations:
    STALL_SECONDS = 120.0  # no progress from the device for this long => failed
    OFFLINE_GRACE_SECONDS = 20.0  # device disconnected for this long => failed
    HARD_LIMIT_SECONDS = 900.0  # nothing runs longer than this
    TICK_SECONDS = 5.0

    def __init__(self, *, sessions: Any, device_manager: Any, event_bus: Any = None) -> None:
        self._sessions = sessions
        self._devices = device_manager
        self._bus = event_bus
        self._watchers: dict[str, asyncio.Task[None]] = {}
        self._offline_since: dict[str, float] = {}
        self._held: dict[str, Callable[[], Awaitable[None]]] = {}  # queued op id -> sends its command
        self._released_at: dict[str, datetime] = {}  # when a queued op left the queue
        self._queue_lock = asyncio.Lock()

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        """Operations left running by a previous process can never finish: close them."""

        async def _do(s: AsyncSession) -> int:
            rows = (
                (await s.execute(select(PluginOperationModel).where(PluginOperationModel.status.in_(ACTIVE_STATUSES))))
                .scalars()
                .all()
            )
            for r in rows:
                self._finish(
                    r,
                    FAILED,
                    "server_restarted",
                    "The server restarted before the device reported back.",
                    "Check the plugin's state on the device, then try again.",
                    None,
                )
            return len(rows)

        n = await self._run(_do)
        if n:
            logger.info("PluginOperations: closed {} operation(s) left by a previous run", n)

    async def stop(self) -> None:
        tasks, self._watchers = list(self._watchers.values()), {}
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _run(self, fn: Callable[[AsyncSession], Awaitable[T]]) -> T:
        async with self._sessions.session() as s:
            return await fn(s)

    # ------------------------------------------------------------------ create / read
    async def create(
        self,
        *,
        user_id: str,
        device_id: str,
        plugin_id: str,
        version: str | None,
        kind: str,
        requested_by_device: str | None = None,
    ) -> dict[str, Any]:
        row = PluginOperationModel(
            id=uuid.uuid4().hex,
            user_id=user_id,
            device_id=device_id,
            plugin_id=plugin_id,
            version=version,
            kind=kind,
            status=REQUESTED,
            requested_by_device=requested_by_device,
        )

        superseded: list[dict[str, Any]] = []

        async def _do(s: AsyncSession) -> dict[str, Any]:
            superseded.clear()  # a retried transaction must not report the same operation twice
            # A newer request replaces an older one still open for the same target.
            for old in (
                await s.execute(
                    select(PluginOperationModel).where(
                        PluginOperationModel.device_id == device_id,
                        PluginOperationModel.plugin_id == plugin_id,
                        PluginOperationModel.status.in_(ACTIVE_STATUSES),
                    )
                )
            ).scalars():
                self._finish(old, FAILED, "superseded", "A newer request replaced this one.", "", None)
                self._held.pop(old.id, None)
                superseded.append(view_of(old))
            await s.flush()
            # One operation at a time per device: wait behind whatever is still running there.
            busy = (
                await s.execute(
                    select(PluginOperationModel.id)
                    .where(
                        PluginOperationModel.device_id == device_id, PluginOperationModel.status.in_(RUNNING_STATUSES)
                    )
                    .limit(1)
                )
            ).first()
            if busy is not None:
                row.status = QUEUED
            s.add(row)
            await s.flush()
            return view_of(row)

        view = await self._run(_do)
        for old_view in superseded:  # the owner's devices must see the replaced operation end, not hang open
            await self._notify(user_id, old_view)
        await self._notify(user_id, view)
        self._watch(row.id, user_id)
        return view

    async def get(self, op_id: str, *, user_id: str) -> dict[str, Any] | None:
        async def _do(s: AsyncSession) -> dict[str, Any] | None:
            row = await s.get(PluginOperationModel, op_id)
            return view_of(row) if row is not None and row.user_id == user_id else None

        return await self._run(_do)

    async def list(
        self,
        *,
        user_id: str,
        device_id: str | None = None,
        plugin_id: str | None = None,
        active_only: bool = False,
        limit: int = 50,
    ) -> builtins.list[dict[str, Any]]:
        async def _do(s: AsyncSession) -> list[dict[str, Any]]:
            q = select(PluginOperationModel).where(PluginOperationModel.user_id == user_id)
            if device_id:
                q = q.where(PluginOperationModel.device_id == device_id)
            if plugin_id:
                q = q.where(PluginOperationModel.plugin_id == plugin_id)
            if active_only:
                q = q.where(PluginOperationModel.status.in_(ACTIVE_STATUSES))
            q = q.order_by(PluginOperationModel.created_at.desc()).limit(max(1, min(limit, 200)))
            return [view_of(r) for r in (await s.execute(q)).scalars()]

        return await self._run(_do)

    async def active_for(self, device_id: str, plugin_id: str) -> str | None:
        """Id of the newest still-open operation for this target (for the REST report path)."""

        async def _do(s: AsyncSession) -> str | None:
            row = (
                (
                    await s.execute(
                        select(PluginOperationModel)
                        .where(
                            PluginOperationModel.device_id == device_id,
                            PluginOperationModel.plugin_id == plugin_id,
                            PluginOperationModel.status.in_(RUNNING_STATUSES),
                        )  # a queued one has not started
                        .order_by(PluginOperationModel.created_at.desc())
                        .limit(1)
                    )
                )
                .scalars()
                .first()
            )
            return row.id if row else None

        return await self._run(_do)

    # ------------------------------------------------------------------ transitions
    async def progress(
        self,
        op_id: str,
        *,
        device_id: str,
        status: str,
        error: str | None = None,
        error_code: str | None = None,
        version: str | None = None,
    ) -> dict[str, Any] | None:
        """Apply a report from the target device. Reports about someone else's operation, or
        for a finished one, are ignored (``None``)."""
        if status == QUEUED or status not in ACTIVE_STATUSES + TERMINAL_STATUSES:
            logger.warning("PluginOperations: unknown status {!r} from {}", status, device_id)
            return None

        async def _do(s: AsyncSession) -> tuple[dict[str, Any], str] | None:
            row = await s.get(PluginOperationModel, op_id)
            if row is None or row.device_id != device_id or row.status in TERMINAL_STATUSES or row.status == QUEUED:
                return None  # (a queued operation has not been sent: nothing to report)
            if status == FAILED:
                code, message, hint = describe_failure(error)
                self._finish(row, FAILED, error_code or code, message, hint, error)
            elif status == SUCCEEDED:
                if version:
                    row.version = version
                self._finish(row, SUCCEEDED, None, None, None, None)
            else:
                if status in _EARLY and row.status not in _EARLY:
                    return None  # never move backwards
                row.status, row.updated_at = status, _now()
            await s.flush()
            return view_of(row), row.user_id

        out = await self._run(_do)
        if out is None:
            return None
        view, user_id = out
        await self._notify(user_id, view)
        if view["terminal"]:
            await self._release_next(view["device_id"])
        return view

    async def mark_delivered(self, op_id: str) -> None:
        await self._advance(op_id, DELIVERED)

    async def fail(
        self, op_id: str, *, code: str, message: str, hint: str = "", detail: str | None = None
    ) -> dict[str, Any] | None:
        async def _do(s: AsyncSession) -> tuple[dict[str, Any], str] | None:
            row = await s.get(PluginOperationModel, op_id)
            if row is None or row.status in TERMINAL_STATUSES:
                return None
            self._finish(row, FAILED, code, message, hint, detail)
            await s.flush()
            return view_of(row), row.user_id

        out = await self._run(_do)
        if out is None:
            return None
        await self._notify(out[1], out[0])
        await self._release_next(out[0]["device_id"])
        return out[0]

    # ------------------------------------------------------------------ queue
    def hold(self, op_id: str, sender: Callable[[], Awaitable[None]]) -> None:
        """Keep what sends a QUEUED operation's command to its device; called when its turn comes."""
        self._held[op_id] = sender

    async def _release_next(self, device_id: str) -> None:
        """Send the oldest queued operation of this device when nothing else is running there."""
        async with self._queue_lock:
            while True:

                async def _do(s: AsyncSession) -> tuple[dict[str, Any], str] | None:
                    if (
                        await s.execute(
                            select(PluginOperationModel.id)
                            .where(
                                PluginOperationModel.device_id == device_id,
                                PluginOperationModel.status.in_(RUNNING_STATUSES),
                            )
                            .limit(1)
                        )
                    ).first():
                        return None
                    row = (
                        (
                            await s.execute(
                                select(PluginOperationModel)
                                .where(
                                    PluginOperationModel.device_id == device_id, PluginOperationModel.status == QUEUED
                                )
                                .order_by(PluginOperationModel.created_at.asc())
                                .limit(1)
                            )
                        )
                        .scalars()
                        .first()
                    )
                    if row is None:
                        return None
                    row.status, row.updated_at = REQUESTED, _now()
                    await s.flush()
                    return view_of(row), row.user_id

                out = await self._run(_do)
                if out is None:
                    return
                view, user_id = out
                self._released_at[view["id"]] = _now()
                await self._notify(user_id, view)
                sender = self._held.pop(view["id"], None)
                try:
                    if sender is None:
                        raise RuntimeError("the queued request was lost")
                    await sender()
                    await self.mark_delivered(view["id"])
                    return
                except Exception as exc:  # noqa: BLE001 - any send failure fails the operation, reported to the owner
                    code, message, hint = describe_failure("device offline")
                    await self._fail_no_release(view["id"], code, message, hint, str(exc))
                    # the next queued operation (if any) is tried on the next pass of this loop

    async def _fail_no_release(
        self, op_id: str, code: str, message: str, hint: str, detail: str
    ) -> dict[str, Any] | None:
        async def _do(s: AsyncSession) -> tuple[dict[str, Any], str] | None:
            row = await s.get(PluginOperationModel, op_id)
            if row is None or row.status in TERMINAL_STATUSES:
                return None
            self._finish(row, FAILED, code, message, hint, detail)
            await s.flush()
            return view_of(row), row.user_id

        out = await self._run(_do)
        if out is not None:
            await self._notify(out[1], out[0])
            return out[0]
        return None  # loop again for the next queued one

    async def _advance(self, op_id: str, status: str) -> None:
        async def _do(s: AsyncSession) -> tuple[dict[str, Any], str] | None:
            row = await s.get(PluginOperationModel, op_id)
            if row is None or row.status != REQUESTED:
                return None
            row.status, row.updated_at = status, _now()
            await s.flush()
            return view_of(row), row.user_id

        out = await self._run(_do)
        if out is not None:
            await self._notify(out[1], out[0])

    @staticmethod
    def _finish(
        row: PluginOperationModel,
        status: str,
        code: str | None,
        message: str | None,
        hint: str | None,
        detail: str | None,
    ) -> None:
        now = _now()
        row.status, row.updated_at, row.finished_at = status, now, now
        row.error_code, row.error_message, row.error_hint = code, message, hint
        row.error_detail = (detail or None) and detail[:2000]

    # ------------------------------------------------------------------ push
    async def _notify(self, user_id: str, view: dict[str, Any]) -> None:
        """Tell the owner's connected devices (they hold an open WebSocket) and the event bus."""
        if self._bus is not None:
            try:
                await self._bus.publish(
                    EventType.PLUGIN_OPERATION.value, {"user_id": user_id, **view}, source="plugin_operations"
                )
            except Exception as exc:  # noqa: BLE001 - a push failure must not break the operation; logged
                logger.debug("PluginOperations: event publish failed: {}", exc)
        try:
            devices = await self._devices.list_devices(user_id)
        except Exception as exc:  # noqa: BLE001 - a push failure must not break the operation; logged
            logger.debug("PluginOperations: cannot list devices for push: {}", exc)
            return
        frame = {"type": PUSH_FRAME_TYPE, "operation": view}
        for d in devices:
            try:
                if await self._devices.is_connected(d.id):
                    await self._devices.send(d.id, frame)
            except Exception as exc:  # noqa: BLE001 - one dead socket must not stop the rest
                logger.debug("PluginOperations: push to {} failed: {}", d.id, exc)

    # ------------------------------------------------------------------ watchdog
    def _watch(self, op_id: str, user_id: str) -> None:
        task = asyncio.create_task(self._watchdog(op_id, user_id), name=f"plugin-op:{op_id[:8]}")
        self._watchers[op_id] = task

        def _forget(_task: asyncio.Task[None], key: str = op_id) -> None:
            self._watchers.pop(key, None)
            self._released_at.pop(key, None)
            self._held.pop(key, None)

        task.add_done_callback(_forget)

    async def _watchdog(self, op_id: str, user_id: str) -> None:
        loop = asyncio.get_running_loop()
        offline_since: float | None = None
        try:
            while True:
                await asyncio.sleep(self.TICK_SECONDS)
                view = await self._snapshot(op_id)
                if view is None or view["terminal"]:
                    return
                device_id = view["device_id"]
                now = _now()
                started = self._released_at.get(op_id) or _aware(datetime.fromisoformat(view["created_at"]))
                age = (now - started).total_seconds()
                idle = (now - _aware(datetime.fromisoformat(view["updated_at"]))).total_seconds()
                waiting = view["status"] == QUEUED  # behind another operation: nothing to time out

                connected = False
                try:
                    connected = bool(await self._devices.is_connected(device_id))
                except Exception as exc:  # noqa: BLE001 - an unreachable device counts as not connected; logged
                    logger.debug("PluginOperations: connection check for {} failed: {}", device_id, exc)
                if connected:
                    offline_since = None
                elif offline_since is None:
                    offline_since = loop.time()

                if offline_since is not None and loop.time() - offline_since >= self.OFFLINE_GRACE_SECONDS:
                    code, message, hint = describe_failure("device offline")
                    await self.fail(
                        op_id,
                        code=code,
                        message=message,
                        hint=hint,
                        detail="device disconnected while the operation was running",
                    )
                    return
                if not waiting and (age >= self.HARD_LIMIT_SECONDS or idle >= self.STALL_SECONDS):
                    await self.fail(
                        op_id,
                        code="device_unresponsive",
                        message="The device stopped responding before the installation finished.",
                        hint="Open the PAI app on that device and check it is running, then try again.",
                        detail=f"no progress for {int(idle)}s (operation age {int(age)}s)",
                    )
                    return
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the watchdog must never die silently; logged with traceback
            logger.exception("PluginOperations: watchdog for {} crashed", op_id)

    async def _snapshot(self, op_id: str) -> dict[str, Any] | None:
        async def _do(s: AsyncSession) -> dict[str, Any] | None:
            row = await s.get(PluginOperationModel, op_id)
            return view_of(row) if row is not None else None

        return await self._run(_do)
