"""Executor that routes device-plugin invocations over WebSocket."""

from __future__ import annotations

import asyncio
import inspect
import sys
import time
import uuid
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

from loguru import logger

from pai.common.enums.device import DeviceControlOp, DeviceMessageType, DeviceOpStatus
from pai.common.enums.task import TaskType
from pai.devices.manager import DeviceManager
from pai.devices.models import DeviceFrame, DeviceMessage
from pai.executors.base import BaseExecutor
from pai.observability import frames as frame_trace
from pai.observability.frames import mask_frame
from pai.observability.views import error_view, task_result_view
from pai.tasks.command_output import hidden_command_failure
from pai.tasks.models import Task, TaskResult, get_task_timeout
from pai_trace.sensitive import mask_parameters
from pai_trace.tracer import get_tracer


def device_timing(frame: DeviceFrame, round_trip_ms: float) -> dict[str, Any]:
    """Where the time went: the invoke's round trip as the backend saw it, what the device says it spent
    (``device_timing`` in the result frame: ``handle_ms`` from receipt to reply, ``run_ms`` in the plugin) and, from
    those, the network + queueing share. An older device sends no timing: only the round trip is known."""
    out: dict[str, Any] = {"round_trip_ms": round(round_trip_ms, 1)}
    dt = (frame.model_extra or {}).get("device_timing")
    if isinstance(dt, dict):
        handle, run = dt.get("handle_ms"), dt.get("run_ms")
        if isinstance(handle, (int, float)):
            out["device_handle_ms"] = handle
            out["network_and_queue_ms"] = round(max(0.0, round_trip_ms - handle), 1)
        if isinstance(run, (int, float)):
            out["device_plugin_run_ms"] = run
    return out


# Plugin error codes that depend on the request or the screen, not on luck.
NON_RETRYABLE_DEVICE_ERRORS = frozenset(
    {
        "stale_element",
        "not_editable",
        "no_text_field",
        "password_field",
        "invalid_parameter",
        "unsupported",
        "accessibility_not_enabled",
        "permission_denied",
        # Files: the path, the folder rules or the file itself decide; the same call fails the same way (and every retry
        # would ask the user to approve again).
        "file_not_found",
        "not_a_file",
        "not_a_directory",
        "is_a_directory",
        "already_exists",
        "exists",
        "path_outside_allowed_roots",
        "path_denied",
        "bad_parameter",
        "missing_required_param",
        "binary_file",
        "file_too_large",
        "content_too_large",
        "cannot_delete_root",
        "unknown_capability",
        # Shell: the command, its options and its folder decide, and every retry would ask for approval again (ISS-0483).
        "bad_command",
        "command_not_found",
        "command_not_whitelisted",
        "cwd_outside_allowed_roots",
        "option_not_allowed",
        "unsafe_repository_config",
    }
)


def plugin_failure(result: Any) -> dict[str, Any] | None:
    """The plugin's own ``{"ok": false, ...}`` answer, or None when the action worked.

    Android and the other native apps put it at the top of the reply. ``pai-device`` wraps every plugin result in an
    envelope, ``{"ok": true, "data": <what the plugin returned>}``, so a Python plugin's failure sits one level down:
    reading only the top level counted a missing folder as a success (trace a701556a: ``files.list`` "completed" with
    ``file_not_found`` inside, and the steps after it ran on that). A shell command whose failure a pipe hid is one
    too (``pai.tasks.command_output``)."""
    if not isinstance(result, dict):
        return None
    if result.get("ok") is False:
        return result
    inner = result.get("data")
    if "ok" in result and isinstance(inner, dict):
        return inner if inner.get("ok") is False else hidden_command_failure(inner)
    return hidden_command_failure(result)


def device_result_retryable(result: dict[str, Any]) -> bool | None:
    """What a failed plugin result says about trying again: the plugin's own ``retryable`` flag, else False for an
    error that depends on the request (see NON_RETRYABLE_DEVICE_ERRORS), else None (nothing known: transient, retry)."""
    if "retryable" in result and result["retryable"] is not None:
        return bool(result["retryable"])
    return False if result.get("error") in NON_RETRYABLE_DEVICE_ERRORS else None


class RemoteUseRevokedError(Exception):
    """The owner turned "remote plugin use" off on the device while a task from elsewhere was running on it."""


class DeviceDisconnectedError(Exception):
    """The device's connection dropped while a task waited for its answer and it did not come back in time."""


class DeviceExecutor(BaseExecutor):
    """
    Executes capabilities that live on a connected device.

    Routed by CapabilityRouter (`_executor_for`) when the capability is
    provided by a plugin with a downloadable artifact, whatever its
    `runtime.kind` (camera, files, browser_linux, ...). Sends an `invoke` payload over the device
    WebSocket and awaits the correlated `result` message.

    Requires:
      - DeviceManager (to send via WebSocket and receive results)
      - A response registry keyed by request_id to correlate
    """

    supports_control_ack = True

    def __init__(self, device_manager: DeviceManager) -> None:
        super().__init__(
            name="device_executor",
            executor_id=str(uuid.uuid4()),
        )
        self.device_manager = device_manager

        # request_id → asyncio.Future[Dict]
        self._pending: dict[str, asyncio.Future[Any]] = {}

        # task_id → (request_id, device_id)
        self._in_flight: dict[str, tuple[str, str]] = {}

        # Requests this executor GAVE UP on (timeout, lost device) while the device may still finish and answer:
        # request_id -> (task_id, device_id). Bounded; a late `result` frame for one of them goes to
        # ``late_result_handler(task_id, TaskResult)`` (TaskManager.accept_late_result) instead of being dropped.
        self._abandoned: OrderedDict[str, tuple[str, str]] = OrderedDict()
        # request_id → when it was sent (monotonic) and device_id → when its current connection was accepted. A request
        # sent BEFORE the device's current connection travelled on an older one: a device that reports its tasks after
        # reconnecting and does not list it never got it, or lost it in a restart (see ``reconcile_device``).
        self._sent_at: dict[str, float] = {}
        self._connected_at: dict[str, float] = {}
        # A heartbeat report only counts for requests older than this (the report was built before the device could
        # have seen anything newer; a heartbeat is built at most one network trip before it arrives).
        self.lease_min_age_seconds: float = 15.0
        self.max_abandoned: int = 500
        self.late_result_handler: Callable[[str, TaskResult], Awaitable[Any]] | None = None
        # (request_id, operation) → Future[DeviceFrame] for control acks
        self._pending_acks: dict[tuple[str, str], asyncio.Future[Any]] = {}
        self.control_ack_timeout: float = 5.0
        self.cancel_ack_timeout: float = 3.0
        # A dropped socket often comes back within seconds (and a long-running task has no deadline at all, so
        # without this it would wait forever): tasks still waiting on a device that has not reconnected by then fail.
        self.disconnect_grace_seconds: float = 30.0
        self._grace_watchers: dict[str, asyncio.Task[Any]] = {}
        # How many ONE-SHOT calls one device may hold at once (0 = no limit). More wait their turn, first come first
        # served, instead of piling onto a phone. Streams and long-running tasks are not counted: they hold a device for
        # as long as they run and would starve everything else.
        self.max_in_flight_per_device: int = 0
        self._slots: dict[str, asyncio.Semaphore] = {}
        on_disconnect = getattr(device_manager, "on_disconnect", None)
        if callable(on_disconnect):
            on_disconnect(self._device_disconnected)
        # task_id -> the device the request came from (None = web / schedule / agent): who may be cut off when the owner
        # turns "remote plugin use" off while the task runs. Pruned against `_in_flight` on every insert.
        self._sources: dict[str, str | None] = {}
        self._revoke_tasks: set[asyncio.Task[Any]] = set()
        # task_id -> (user, plugin, capability) of what is running: who a plugin switch-off or a revoked permission hits
        self._running_what: dict[str, tuple[Any, ...]] = {}
        on_plugin_revoked = getattr(device_manager, "on_plugin_access_revoked", None)
        if callable(on_plugin_revoked):
            on_plugin_revoked(self._plugin_access_revoked)
        on_revoked = getattr(device_manager, "on_remote_invoke_revoked", None)
        if callable(on_revoked):
            on_revoked(self._remote_invoke_revoked)

    async def _send_cancel_frame(self, device_id: str, request_id: str, task_id: str) -> None:
        """Tell the device to stop one request without waiting for its ack (the caller was already failed)."""
        try:
            await self.device_manager.send(
                device_id,
                DeviceMessage(
                    type=DeviceMessageType.CONTROL,
                    operation=DeviceControlOp.CANCEL,
                    request_id=request_id,
                    task_id=task_id,
                    status=DeviceOpStatus.RUNNING,
                ),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("DeviceExecutor: cancel frame for task={} failed: {}", task_id, exc)

    def _remote_invoke_revoked(self, device_id: str) -> None:
        """The owner turned remote use OFF on ``device_id``: stop every task running there that did not come from the
        device itself (ISS-0266). Fire and forget; the device re-checks on its own side too."""
        victims = [
            t for t, (_, dev) in list(self._in_flight.items()) if dev == device_id and self._sources.get(t) != device_id
        ]
        self._stop_running(
            victims, "Remote plugin use was turned off on this device while the task was running, so it was stopped."
        )

    def _plugin_access_revoked(
        self,
        *,
        user_id: str | None = None,
        plugin_id: str,
        device_id: str | None = None,
        capabilities: list[Any] | None = None,
    ) -> None:
        """A plugin was disabled (for a user, or on one device) or a permission it needs was taken back: stop the tasks
        of that plugin already running (ISS-0273). ``None`` = any user / device / capability. Tasks of other plugins,
        other users and other devices are untouched."""
        wanted = set(capabilities) if capabilities else None
        victims = []
        for task_id, (_, dev) in list(self._in_flight.items()):
            who, plugin, capability = self._running_what.get(task_id, (None, None, None))
            if plugin != plugin_id or (device_id and dev != device_id) or (user_id and who != user_id):
                continue
            if wanted is not None and capability not in wanted:
                continue
            victims.append(task_id)
        self._stop_running(
            victims,
            "The plugin was turned off, or a permission it needs was taken back, while the task was running, so it was stopped.",
        )

    def _stop_running(self, victims: list[Any], message: str) -> None:
        """Fail the waiting call with ``message`` and tell the device to stop each task (fire and forget)."""
        for task_id in victims:
            request_id, device_id = self._in_flight[task_id]
            logger.warning("DeviceExecutor: stopping running task {} on {}: {}", task_id, device_id, message)
            fut = self._pending.get(request_id)
            if fut is not None and not fut.done():  # the waiting call fails with a plain reason
                fut.set_exception(RemoteUseRevokedError(message))
            t = asyncio.get_running_loop().create_task(  # and the device is told to stop
                self._send_cancel_frame(device_id, request_id, task_id)
            )
            self._revoke_tasks.add(t)
            t.add_done_callback(self._revoke_tasks.discard)

    def in_flight_count(self, device_id: str) -> int:
        """Tasks sent to ``device_id`` that have not come back yet (the load PAI itself put there)."""
        return sum(1 for _, dev in self._in_flight.values() if dev == device_id)

    def note_connected(self, device_id: str) -> None:
        """The device's connection was just accepted (call before the ``connected`` frame is sent)."""
        self._connected_at[device_id] = time.monotonic()

    def reconcile_device(
        self, device_id: str, running: Iterable[str], unsent: Iterable[str], *, min_age: float | None = None
    ) -> int:
        """A device that just (re)connected says what it is running (``running``) and which finished results it still
        holds (``unsent``, resent right after). Every request we are still waiting on that was sent on an EARLIER
        connection and is in neither list is not coming back: the device never received it, or restarted and lost it.
        Fail those now instead of waiting out the timeout (a long-running task has none). The error is the same
        "may or may not have run" one a disconnect gives, so a non-idempotent action is not retried blindly.
        With ``min_age`` (a heartbeat's report, ISS-0242) the cut-off is not the connection start but "sent at least
        ``min_age`` seconds ago": the device built its report before it could have seen anything newer, so a
        connected device that went silent on a running task is found within one heartbeat, with no per-task timer.
        Returns how many requests were failed."""
        known = set(running) | set(unsent)
        since: float | None
        if min_age is not None:
            since = time.monotonic() - min_age
        else:
            since = self._connected_at.get(device_id)
        if since is None:
            return 0  # we never saw this connection start: nothing can be told apart safely
        failed = 0
        for request_id, dev in list(self._in_flight.values()):
            sent = self._sent_at.get(request_id)
            fut = self._pending.get(request_id)
            if dev != device_id or fut is None or fut.done() or sent is None:
                continue
            if request_id in known or sent >= since:
                continue
            fut.set_exception(
                DeviceDisconnectedError(
                    f"Device {device_id} {'reconnected' if min_age is None else 'is connected'} and does not know this "
                    f"request; the action may or may not have run"
                )
            )
            failed += 1
        if failed:
            logger.warning(
                "DeviceExecutor: failed {} task(s) the reconnected device {} no longer has", failed, device_id
            )
        return failed

    def _device_disconnected(self, device_id: str) -> None:
        """Device manager hook: start the grace period for tasks waiting on this device."""
        if not any(dev == device_id for _, dev in self._in_flight.values()):
            return
        old = self._grace_watchers.get(device_id)
        if old is not None and not old.done():
            return
        try:
            self._grace_watchers[device_id] = asyncio.get_running_loop().create_task(self._fail_after_grace(device_id))
        except RuntimeError:  # no running loop (a synchronous caller): nothing to wait on
            pass

    async def _fail_after_grace(self, device_id: str) -> None:
        try:
            await asyncio.sleep(self.disconnect_grace_seconds)
            is_connected = getattr(self.device_manager, "is_connected", None)
            if callable(is_connected):
                back = is_connected(device_id)
                if inspect.isawaitable(back):
                    back = await back
                if back:
                    return  # it came back: its result can still arrive
            failed = 0
            for request_id, dev in list(self._in_flight.values()):
                fut = self._pending.get(request_id)
                if dev == device_id and fut is not None and not fut.done():
                    fut.set_exception(
                        DeviceDisconnectedError(
                            f"Device {device_id} disconnected before it answered "
                            f"(not back after {self.disconnect_grace_seconds:g}s); the action may or may not have run"
                        )
                    )
                    failed += 1
            if failed:
                logger.warning("DeviceExecutor: failed {} task(s) waiting on disconnected device {}", failed, device_id)
        finally:
            self._grace_watchers.pop(device_id, None)

    async def initialize(self) -> None:
        self._initialized = True
        logger.info("DeviceExecutor initialized")

    async def start(self) -> None:
        if not self._initialized:
            await self.initialize()
        self._running = True
        logger.info("DeviceExecutor started")

    # ------------------------------------------------------------------
    # Pause / resume / cancel — forwarded to the device if it supports it
    # ------------------------------------------------------------------

    async def pause_task(self, task_id: str) -> bool:
        return await self._send_control(task_id, DeviceControlOp.PAUSE, DeviceOpStatus.RUNNING)

    async def resume_task(self, task_id: str) -> bool:
        return await self._send_control(task_id, DeviceControlOp.RESUME, DeviceOpStatus.RUNNING)

    async def cancel_task(self, task_id: str) -> bool:
        """Stop waiting NOW and ask the device to stop.

        Returns True iff the device ACKNOWLEDGED the cancel (``control_ack``) in time. The
        local wait is cancelled either way — the ack only tells us whether the device
        confirms it stopped (False = "abandoned": it may still have completed the action).
        """
        entry = self._in_flight.pop(task_id, None)
        if entry is None:
            return False
        request_id, device_id = entry

        # Authoritative and immediate: even if the device ignores the frame, the backend
        # stops waiting.
        fut = self._pending.pop(request_id, None)
        if fut is not None and not fut.done():
            fut.cancel()

        key = (request_id, DeviceControlOp.CANCEL.value)
        ack: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending_acks[key] = ack
        try:
            await self.device_manager.send(
                device_id,
                DeviceMessage(
                    type=DeviceMessageType.CONTROL,
                    operation=DeviceControlOp.CANCEL,
                    request_id=request_id,
                    task_id=task_id,
                    status=DeviceOpStatus.RUNNING,
                ),
            )
            frame: DeviceFrame = await asyncio.wait_for(ack, self.cancel_ack_timeout)
            return frame.status not in (DeviceOpStatus.FAILURE.value, DeviceOpStatus.NONE.value)
        except TimeoutError:
            logger.warning("DeviceExecutor: no cancel ack for task={} (abandoned)", task_id)
            return False
        except Exception as exc:  # noqa: BLE001 - boundary: logged/reported, defined fallback
            logger.warning("DeviceExecutor: cancel frame failed for task={}: {}", task_id, exc)
            return False
        finally:
            self._pending_acks.pop(key, None)

    async def _send_control(
        self,
        task_id: str,
        op: DeviceControlOp,
        status: DeviceOpStatus,
    ) -> bool:
        """Send a CONTROL frame and wait (bounded) for the device's CONTROL_ACK.

        True  -> device acknowledged and did not report failure.
        False -> not in flight, send failed, no ack in time, or device refused.
        """
        entry = self._in_flight.get(task_id)
        if entry is None:
            return False
        request_id, device_id = entry
        key = (request_id, op.value)
        ack: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending_acks[key] = ack
        try:
            await self.device_manager.send(
                device_id,
                DeviceMessage(
                    type=DeviceMessageType.CONTROL,
                    operation=op,
                    request_id=request_id,
                    task_id=task_id,
                    status=status,
                ),
            )
            logger.info(
                "DeviceExecutor: {} frame sent for task={} (req={})",
                op.value,
                task_id,
                request_id,
            )
            frame: DeviceFrame = await asyncio.wait_for(ack, self.control_ack_timeout)
            return frame.status not in (DeviceOpStatus.FAILURE.value, DeviceOpStatus.NONE.value)
        except TimeoutError:
            logger.warning("DeviceExecutor: no {} ack for task={}", op.value, task_id)
            return False
        except Exception as exc:  # noqa: BLE001 - boundary: logged/reported, defined fallback
            logger.warning(
                "DeviceExecutor: {} failed for task={}: {}",
                op.value,
                task_id,
                exc,
            )
            return False
        finally:
            self._pending_acks.pop(key, None)

    def handle_control_ack(self, frame: DeviceFrame) -> bool:
        """Called by the device WS route for a `control_ack` frame."""
        fut = self._pending_acks.get((frame.request_id or "", frame.operation or ""))
        if fut is None or fut.done():
            return False
        fut.set_result(frame)
        return True

    async def invoke(
        self,
        device_id: str,
        capability: str,
        parameters: dict[str, Any],
        timeout: float = 60.0,
    ) -> Any:
        """
        Send a capability call to `device_id` over the WS and wait for
        the matching result message. Raises asyncio.TimeoutError if the
        device doesn't reply in `timeout` seconds.
        """
        request_id = str(uuid.uuid4())
        fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = fut
        try:
            self.device_manager.note_activity(device_id)
            await self.device_manager.send(
                device_id,
                DeviceMessage(
                    type=DeviceMessageType.INVOKE,
                    request_id=request_id,
                    capability=capability,
                    parameters=parameters,
                ),
            )

            return await asyncio.wait_for(fut, timeout)
        finally:
            self._pending.pop(request_id, None)

    # Called by the WebSocket route when a device sends a `result` frame
    @staticmethod
    def _apply_frame(frame: DeviceFrame, task_result: TaskResult) -> str:
        """Put a device's `result` frame into ``task_result``. Returns "completed", "device_reported_failure" or
        "action_failed" (shared by the normal path and a late result)."""
        # A reply can itself report failure; don't count it as success.
        if frame.failed:
            task_result.success = False
            task_result.error = frame.error or "Device reported failure"
            task_result.output = frame.result
            return "device_reported_failure"
        res = plugin_failure(frame.result)
        if res is not None:
            # The device answered, but the plugin says the action did not happen (e.g. Android
            # refused a gesture: {"ok": false, "error": "gesture_failed", "message": ...}).
            task_result.success = False
            task_result.error = str(res.get("message") or res.get("error") or "Device action failed")
            task_result.output = res
            # Re-sending the identical call cannot fix these: the caller must change the
            # request (observe again, pick another element). The plugin may also say so itself.
            retryable = device_result_retryable(res)
            if retryable is not None:
                task_result.retryable = retryable
            return "action_failed"
        task_result.success = True
        task_result.output = frame.result
        return "completed"

    def _deliver_late(self, request_id: str, frame: DeviceFrame, device_id: str | None) -> bool:
        """A `result` for a request we stopped waiting on. Hand it to the task layer when it is the device we asked."""
        entry = self._abandoned.get(request_id)
        if entry is None:
            logger.debug("DeviceExecutor: no pending future for request_id={}", request_id)
            return False
        task_id, expected_device = entry
        if device_id is not None and device_id != expected_device:
            logger.warning(
                "DeviceExecutor: late result for {} came from {}, not {}: ignored",
                request_id,
                device_id,
                expected_device,
            )
            return False
        del self._abandoned[request_id]
        handler = self.late_result_handler
        if handler is None:
            return False
        result = TaskResult(task_id=task_id, success=False, device_id=expected_device)
        self._apply_frame(frame, result)
        try:
            asyncio.get_running_loop().create_task(handler(task_id, result))
        except RuntimeError:
            return False
        return True

    def _remember_abandoned(self, request_id: str, task_id: str, device_id: str) -> None:
        self._abandoned[request_id] = (task_id, device_id)
        while len(self._abandoned) > self.max_abandoned:
            self._abandoned.popitem(last=False)

    def deliver_result(self, request_id: str, frame: DeviceFrame, device_id: str | None = None) -> bool:
        """
        Resolve the pending future for `request_id`, if any.

        Returns True if this executor owned the request and delivered
        the frame, False otherwise (already timed out, wrong executor).
        """
        fut = self._pending.pop(request_id, None)
        if fut is None:
            return self._deliver_late(request_id, frame, device_id)
        if not fut.done():
            fut.set_result(frame)
            return True
        logger.debug(
            "DeviceExecutor: future for {} already done ({})",
            request_id,
            "cancelled" if fut.cancelled() else "resolved",
        )
        return False

    @staticmethod
    def _source_device_of(task: Task) -> str | None:
        """The device the request came from, as recorded on the task (trusted server data)."""
        auth = getattr(task, "authorization", None)
        src = getattr(auth, "source_device_id", None)
        if not src:
            src = (getattr(task, "metadata", None) or {}).get("source_device_id")
        return src or None

    def _slot(self, device_id: str) -> asyncio.Semaphore:
        slot = self._slots.get(device_id)
        if slot is None or getattr(slot, "_pai_cap", None) != self.max_in_flight_per_device:
            slot = asyncio.Semaphore(self.max_in_flight_per_device)
            slot._pai_cap = self.max_in_flight_per_device  # a changed cap starts a fresh queue
            self._slots[device_id] = slot
        return slot

    async def execute_task(self, task: Task) -> TaskResult:
        """Send the task to its device (see ``_execute_task``), after waiting for a free slot on that device when a
        per-device cap is set and the task is a one-shot call."""
        if self.max_in_flight_per_device > 0 and task.device_id and task.type == TaskType.ONE_SHOT:
            async with self._slot(task.device_id):
                return await self._execute_task(task)
        return await self._execute_task(task)

    async def _execute_task(self, task: Task) -> TaskResult:
        capability = task.capability
        device_id = task.device_id
        params = task.parameters
        task_id = task.id

        tracer = get_tracer()
        async with tracer.span(
            "executor.device.execute_task",
            task_id=task_id,
            runtime_task_id=task_id,
            capability=capability,
            device_id=device_id,
            plugin_id=task.plugin,
            parameters=mask_parameters(capability, params),
            attempt=task.retry_count + task.recovery_count,
            idempotency_key=task.idempotency_key or task.id,
        ) as span:
            if not self._running:
                span.set_error("executor_not_running")
                return TaskResult(
                    task_id=task_id,
                    error="Executor is not running",
                )
            if not device_id:
                span.set_error("missing_device_id")
                return TaskResult(
                    task_id=task_id,
                    error="Task has no device_id",
                )

            request_id = str(uuid.uuid4())
            fut: asyncio.Future[Any] = asyncio.get_event_loop().create_future()
            self._pending[request_id] = fut
            if task_id:
                self._in_flight[task_id] = (request_id, device_id)
                self._sources = {k: v for k, v in self._sources.items() if k in self._in_flight}
                self._sources[task_id] = self._source_device_of(task)
                self._running_what = {k: v for k, v in self._running_what.items() if k in self._in_flight}
                self._running_what[task_id] = (
                    getattr(task, "user_id", None),
                    getattr(task, "plugin", None),
                    getattr(task, "capability", None),
                )

            timeout: float | None = get_task_timeout(task)
            if timeout is not None and timeout == float("inf"):
                timeout = None  # long-running / streaming: no deadline

            payload = DeviceMessage(
                type=DeviceMessageType.INVOKE,
                request_id=request_id,
                task_id=task_id,
                capability=capability,
                parameters=params,
                idempotency_key=task.idempotency_key or task.id,
                attempt=task.retry_count + task.recovery_count,
                timeout_seconds=timeout,
                source_device_id=self._source_device_of(task),
            )

            span.set_attribute("type", task.type)
            span.set_attribute("timeout", timeout)
            span.set_attribute("request_id", request_id)
            span.set_attribute("source_device_id", payload.source_device_id)

            task_result = TaskResult(task_id=task_id, success=False, device_id=device_id)
            answered = False
            frame_trace.bind(request_id, device_id=device_id, task_id=task_id, capability=capability)
            t_sent = time.perf_counter()
            try:
                self.device_manager.note_activity(device_id)
                self._sent_at[request_id] = time.monotonic()
                await self.device_manager.send(device_id, payload, **({"plugin": task.plugin} if task.plugin else {}))

                if timeout is not None:
                    frame: DeviceFrame = await asyncio.wait_for(fut, timeout=timeout)
                else:
                    frame = await fut
                answered = True

                span.set_attribute("timing", device_timing(frame, (time.perf_counter() - t_sent) * 1000))
                span.set_attribute(
                    "device_response", mask_frame(capability, frame.model_dump(mode="json", exclude_none=True))
                )
                outcome = self._apply_frame(frame, task_result)
                if outcome == "completed":
                    span.set_attribute("status", "completed")
                else:
                    span.set_error(outcome)

            except TimeoutError:
                span.set_error("timeout")
                span.set_attribute("device_response", {"error": f"no reply from device within {timeout}s"})
                task_result.success = False
                task_result.error = f"Device {device_id} did not respond in {timeout}s"
                # Giving up here does not stop the device: tell it to, so a retry (same idempotency key) or the
                # user's next attempt does not repeat an action that is still running over there.
                acked = await self.cancel_task(task_id) if task_id else False
                span.set_attribute("cancel_sent_on_timeout", True)
                span.set_attribute("cancel_acked", acked)

            except RemoteUseRevokedError as exc:
                span.set_error("remote_use_revoked")
                task_result.success = False
                task_result.error = str(exc)
                task_result.retryable = False  # a retry would be refused the same way
            except Exception as exc:  # noqa: BLE001 - boundary: logged/reported, defined fallback
                span.set_error(f"{type(exc).__name__}: {exc}")
                span.set_attribute("error_detail", error_view(exc))
                task_result.success = False
                task_result.error = str(exc)
            finally:
                self._pending.pop(request_id, None)
                self._sent_at.pop(request_id, None)
                if task_id:
                    self._in_flight.pop(task_id, None)
                    if not answered and not isinstance(sys.exc_info()[1], asyncio.CancelledError):
                        self._remember_abandoned(request_id, task_id, device_id)
                span.set_attribute("frames", frame_trace.unbind(request_id))
                span.set_attribute("result", task_result_view(task_result, capability))
                # The plugin's real answer (what `tool.result` is meant to be). Its content is subject to
                # `tracing.tool_results`; the event always carries who ran it, where, and whether it worked.
                tracer.log_tool_call(
                    capability=capability,
                    plugin=task.plugin or "unknown",
                    device_id=device_id,
                    result=task_result.output if task_result.output is not None else {},
                    error=None if task_result.success else (task_result.error or "failed"),
                    duration_ms=(time.perf_counter() - t_sent) * 1000,
                )

            return task_result

    async def stop(self) -> None:
        self._running = False

    async def shutdown(self) -> None:
        self._running = False
        watchers = list(self._grace_watchers.values())
        self._grace_watchers.clear()
        for watcher in watchers:  # disconnect grace periods still counting down
            watcher.cancel()
        await asyncio.gather(*watchers, return_exceptions=True)
        # Fail any pending requests
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.cancel()
        self._pending.clear()
