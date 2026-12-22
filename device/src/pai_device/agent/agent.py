"""The device agent: login, registration, WebSocket, sync, dispatch.

``DeviceAgent`` is the top-level long-running component that runs on every
managed device. Its responsibilities, in execution order:

  * **Authentication** — log in with the configured credentials *first* so
    bad credentials fail fast, before we attempt registration.
  * **Plugin discovery** — load any plugins already present in the on-disk
    plugin root. Loading only populates the manager's in-memory registry;
    plugins are not started until the sync loop decides the backend wants
    them running.
  * **Registration** — call ``/device/register`` with a stable device
    identity. If a prior device id is persisted under ``state_dir/device_id``
    it is sent along so the backend can restore the same row.
  * **Transport** — open a WebSocket to the backend and react to close
    codes that mean "re-authenticate" (4401) or "stop the agent" (4003).
  * **Background loops** — heartbeat, WebSocket reconnect / message
    dispatch, and periodic state reconciliation with the backend.
  * **Graceful shutdown** — cancel background tasks, close the WS, stop
    plugins, and close the HTTP client when SIGINT/SIGTERM arrives.

Entry point: :meth:`DeviceAgent.run`.
"""

from __future__ import annotations

import asyncio
import logging
import platform as _platform
import signal
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from websockets.exceptions import ConnectionClosed, WebSocketException

from pai_device.agent.capabilities import BuiltinCapabilities
from pai_device.channels import ChannelRunner
from pai_device.manifest_schema import check_manifest_schema
from pai_device.terminal import TerminalRunner

from ..blobs import STORE_DIR_NAME
from ..config import (
    DeviceConfig,
    DeviceRegistrationInfo,
    RegisterRequest,
    ensure_writable_dir,
)
from ..files_plugin import files_plugin_id, files_values
from ..files_policy import strict_refusal
from ..indexer import DocumentIndexer
from ..indexer import enabled as index_enabled
from ..indexer import policy_changed as index_policy_changed
from ..invoke_guard import InvokeDedup
from ..outbox import ResultOutbox
from ..path_policy import PathPolicy, apply_roots_env, has_policy, unreadable_settings_refusal
from ..plugin_config_store import PluginConfigStore
from ..plugins import DevicePluginManager
from ..resources import ResourceCollector
from ..transfer import TransferHandler
from ..transfer.client import TransferClient
from ..transport import APIClient, WSClient, sha256_file
from ..watch import WatchRunner
from ..watch.policy import path_refusal as watch_path_refusal

logger = logging.getLogger(__name__)

# How many invokes this device runs at once. The backend already limits what it sends to one device; this is the
# device's own floor, so a misbehaving or older backend cannot pile unbounded work onto a phone.
MAX_CONCURRENT_INVOKES = 8
# A cancel waits this long for the invoke to unwind before it reports ``failure`` (the backend gives up after 3 s).
CANCEL_WAIT_SECONDS = 2.0
# What this agent understands beyond the base protocol, sent at registration (`metadata.features`). The backend
# pauses a transfer only on a device that lists "transfer.pause".
DEVICE_FEATURES = ("transfer.pause",)


def _deadline(value: Any) -> float | None:
    """The backend's per-task time limit in seconds; None (no limit) when absent, not a number or not positive."""
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    return seconds if 0 < seconds < float("inf") else None


# WebSocket close codes emitted by the backend that require special handling.
#
#   _WS_CLOSE_AUTH            -> the access token is stale / revoked;
#                                re-login and reconnect on the next iteration.
#   _WS_CLOSE_OWNERSHIP       -> this device id belongs to another user;
#                                the agent cannot recover, so stop entirely.
#   _WS_CLOSE_REGISTER_FAILED -> the backend could not register the device for
#                                this connection; back off and retry.
_WS_CLOSE_AUTH = 4401
_WS_CLOSE_OWNERSHIP = 4003
_WS_CLOSE_REGISTER_FAILED = 4500


INDEX_PLUGIN_ID = "files"  # the Linux files plugin owns the "Index documents" setting


def _describe_result(result: Any) -> str:
    """What a result looks like, never what it says: results can hold file contents or secrets."""
    if isinstance(result, (str, bytes)):
        return f"{len(result)} chars"
    if isinstance(result, (dict, list)):
        return f"{type(result).__name__} of {len(result)}"
    return type(result).__name__


class DeviceAgent:
    """Top-level device agent.

    Owns the HTTP client, WebSocket client, and plugin manager for the
    lifetime of the process. See the module docstring for the full
    lifecycle.
    """

    def __init__(self, config: DeviceConfig) -> None:
        """Build the agent's collaborators and prepare the state directory.

        No network I/O is performed here — the clients are constructed lazily
        and do their work on first call.
        """
        self.config = config

        # Persistent local state (device id, etc.) lives under ``state_dir``.
        self.state_dir = ensure_writable_dir(Path(config.state_dir), "state")
        ensure_writable_dir(Path(config.plugin_dir), "plugin")
        self.device_id_file = self.state_dir / "device_id"

        # --- collaborators ---------------------------------------------------
        self.api = APIClient(
            config.api_base,
            config.email,
            config.password,
            enroll_token=config.enroll_token,
            token_file=self.state_dir / "device_token",
        )
        self.ws = WSClient(config.ws_url, self.api)
        self.outbox = ResultOutbox(self.state_dir / "outbox")
        self.plugins = DevicePluginManager(config.plugin_dir, blob_dir=self.state_dir / STORE_DIR_NAME)
        # Effective per-plugin settings (the user's choices), persisted so they apply before/without the backend.
        self.config_store = PluginConfigStore(self.state_dir / "plugin_config")
        self.plugin_configs: dict[str, dict[str, Any]] = self.config_store.load_all()

        # --- runtime state ---------------------------------------------------
        self.device_id: str | None = None
        # What the owner allows OTHER devices to do to this one: fail closed (nothing) until the backend
        # reports the owner's setting (the ``connected`` frame, then ``device.remote_access`` frames).
        # A value in the config file is not trusted here: it is APPLIED to the backend once per start (see
        # _sync_remote_access_from_config), and then comes back as the owner's setting like any other.
        self.remote_access: dict[str, bool] = {"install": False, "invoke": False}
        self._remote_access_synced = False
        # One plugin change at a time. Without it the sync loop (which uninstalls local plugins the
        # backend "does not know") ran in the middle of an install, whose dependency step takes tens
        # of seconds, and removed the plugin that was being installed.
        self._plugin_lock = asyncio.Lock()
        # ``_stop`` is set by the signal handlers (or by the WS loop when the
        # backend sends a terminal close code) to tear everything down.
        self._stop = asyncio.Event()
        # Background asyncio.Tasks started by ``run``; cancelled on shutdown.
        self._background: list[asyncio.Task] = []
        self._folders_reporter: Any = None  # KnownFoldersReporter, built on first connect (needs device_id)
        self.updater = None  # DeviceUpdater (automatic updates); exit_code 75 asks the launcher to restart
        self.builtins = BuiltinCapabilities()
        # Files moving between the user's devices (through the backend): this device applies its own folder rules.
        self.transfers = TransferHandler(
            TransferClient(self.api), self._files_values, files_installed=self._files_installed
        )
        self._transfer_tasks: set[asyncio.Task] = set()
        # Live log channels (design: design_docs/04_communication/channels_design.md). Fail closed: nothing streams until the backend reports the
        # owner's ``allow_log_streaming`` switch for THIS device (``connected`` / ``device.switches`` frames).
        self.device_switches: dict[str, bool] = {
            "allow_log_streaming": False,
            "allow_terminal": False,
            "allow_resource_reporting": True,
        }  # on by default; the owner can turn it off
        self._active_tasks = 0
        # Every invoke runs as its own asyncio task, keyed by the backend's request_id, so a ``control`` (cancel) frame
        # can be read and honoured while it runs (ISS-0017). ``MAX_CONCURRENT_INVOKES`` bounds how many run at once.
        self._invokes: dict[str, asyncio.Task] = {}
        self._invoke_sources: dict[str, str | None] = {}  # request_id -> the device that asked (None = not a device)
        self._control_tasks: set[asyncio.Task] = set()
        self._invoke_slots = asyncio.Semaphore(MAX_CONCURRENT_INVOKES)
        # The same idempotency key never runs twice (ISS-0018).
        self.dedup = InvokeDedup()
        self._hb_sent_at: float | None = None
        self._rtt_ms: float | None = None
        self._resources = ResourceCollector(
            disk_path=self.config.state_dir if hasattr(self.config, "state_dir") else None,
            tasks=lambda: self._active_tasks,
        )
        # Live terminal for the owner (the backend opens it; fail closed until the owner's switch is reported).
        self.terminal = TerminalRunner(
            send=lambda frame: self.ws.send(frame), allowed=lambda: self.device_switches["allow_terminal"]
        )
        self.channels = ChannelRunner(
            send=lambda frame: self.ws.send(frame),
            files_values=self._files_values,
            files_installed=self._files_installed,
            streaming_allowed=lambda: self.device_switches["allow_log_streaming"],
            remote_invoke_allowed=lambda requested_by: (
                not self._is_remote(requested_by) or self.remote_access["invoke"]
            ),
        )
        # Watches on long-running jobs (training, builds...): the backend gives us the list, we check locally and
        # report; the log folder rules are the Files plugin's, when the user set them.
        self.watches = WatchRunner(
            send=lambda frame: self.ws.send(frame),
            path_refusal=lambda p: watch_path_refusal(p, self._files_values()),
            device_patterns=lambda: (self._files_values() or {}).get("redactPatterns"),
            context_refusal=lambda p: strict_refusal(
                p, self._files_values(), "files.read", self._files_installed(), what="saving the last log lines"
            ),
        )
        # Document search (Files plugin "Index documents"): own task, woken by settings changes.
        self._index_wake = asyncio.Event()
        self._index_ok_once = False
        self._index_force_clear = False
        self._indexer: DocumentIndexer | None = None

        logger.debug(
            "DeviceAgent initialised (state_dir=%s, plugin_dir=%s)",
            self.state_dir,
            config.plugin_dir,
        )

    # ------------------------------------------------------------------
    # Entry point
    # ------------------------------------------------------------------

    async def run(self) -> None:
        """Main coroutine: authenticate, register, run loops until stopped."""
        # 1. Login first — surfaces bad credentials immediately, before
        #    we try to register a device.
        logger.info(
            "Logging in as %s against %s", self.config.email or "this device's credential", self.config.api_base
        )
        try:
            await self.api.login()
        except Exception as exc:
            logger.error("Initial login failed: %s", exc)
            raise
        logger.info("Initial login succeeded")

        logger.info(
            "Built-in capabilities: %s",
            self.builtins.list(),
        )

        # 2. Load locally-installed plugins from disk.
        await self.plugins.load_existing()
        logger.info(
            "Loaded %d existing plugin(s) from %s",
            len(self.plugins.list_all()),
            self.config.plugin_dir,
        )

        # 3. Register (or restore) the device.
        await self._register()

        # 4. Signal handlers → graceful stop.
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, self._stop.set)
            except NotImplementedError:
                # Windows event loops do not support add_signal_handler.
                pass

        # 5. Background loops.
        self._background.append(asyncio.create_task(self._upload_crash_reports()))
        logger.info("Starting background loops (ws, heartbeat, sync)")
        self._background.append(asyncio.create_task(self._ws_loop()))
        self._background.append(asyncio.create_task(self._heartbeat_loop()))
        self._background.append(asyncio.create_task(self._sync_loop()))
        self._background.append(asyncio.create_task(self._index_loop()))
        try:
            from ..updater import DeviceUpdater

            self.updater = DeviceUpdater(self)
            await self.updater.start()
        except Exception:  # an updater problem must never stop the agent
            logger.exception("Automatic updates could not start")

        # Block until someone sets the stop event (signal or fatal WS close).
        await self._stop.wait()

        logger.info("Shutting down device agent...")
        if self.updater is not None:
            await self.updater.stop()
        for t in self._background:
            t.cancel()
        for t in self._background:
            try:
                await t
            except asyncio.CancelledError:
                pass

        for t in list(self._transfer_tasks):
            t.cancel()
        for t in list(self._invokes.values()) + list(self._control_tasks):
            t.cancel()  # running invokes: no result is sent for work cut short by a shutdown
        await self.watches.shutdown()
        await self.ws.close()
        await self.plugins.shutdown()
        await self.api.close()
        logger.info("Device agent stopped")

    # ------------------------------------------------------------------
    # Registration
    # ------------------------------------------------------------------

    async def _register(self) -> None:
        """Register this device with the backend, retrying on transient errors.

        If a ``device_id`` file exists from a previous run it is sent along in
        the payload so the backend can restore the same row (and thus the same
        device's plugin assignments) instead of creating a new one. The
        returned id is persisted to ``state_dir/device_id``.

        Retries up to 5 times with exponential backoff (2, 4, 8, 16, 32 s,
        capped at 60 s). Raises :class:`RuntimeError` if all attempts fail.
        """
        existing_id = None
        if self.api.enrolled_device_id:
            # A device credential is bound to one device id: that id wins over whatever is on disk.
            existing_id = self.api.enrolled_device_id
        elif self.device_id_file.exists():
            existing_id = self.device_id_file.read_text().strip() or None
            if existing_id:
                logger.debug("Found existing device_id on disk: %s", existing_id)
            else:
                logger.debug("device_id file present but empty; will register fresh")
        else:
            logger.debug("No existing device_id on disk; will register fresh")

        # Snapshot the local device metadata the backend stores alongside the
        # device row. Capabilities start empty — the sync loop reconciles them.
        info = DeviceRegistrationInfo(
            name=self.config.device_name,
            device_type=self.config.device_type,
            app_version=self.config.app_version,
            runtime_version=self.config.runtime_version,
            platform=self.config.platform,
            platform_version=_platform.version(),
            os_version=self.config.os_version,
            architecture=self.config.architecture,
            hostname=self.config.hostname,
            capabilities=[],
            metadata={"agent": "pai-device-agent/1.0", "features": list(DEVICE_FEATURES)},
        )
        payload = RegisterRequest(device=info, device_id=existing_id)

        for attempt in range(1, 6):
            try:
                resp = await self.api.register(payload.model_dump())
                self.device_id = resp["device_id"]
                self.api.device_id = self.device_id  # X-PAI-Device-Id on every later call
                self.device_id_file.write_text(self.device_id)
                logger.info(
                    "Registered as device %s (%s)",
                    self.device_id,
                    resp.get("message", ""),
                )
                return
            except Exception as exc:  # noqa: BLE001 - boundary: logged, the loop carries on
                delay = min(60, 2**attempt)
                logger.warning(
                    "Registration attempt %d failed: %s (retry in %ds)",
                    attempt,
                    exc,
                    delay,
                )
                await asyncio.sleep(delay)

        raise RuntimeError("Could not register with backend")

    # ------------------------------------------------------------------
    # WebSocket loop
    # ------------------------------------------------------------------

    async def _ws_loop(self) -> None:
        """Maintain the WebSocket connection, reconnecting as needed.

        Handles the two terminal close codes by either re-logging in (4401)
        or stopping the whole agent (4003). Any other close results in an
        exponential-backoff reconnect attempt.
        """
        backoff = self.config.reconnect_min
        need_relogin = False

        while not self._stop.is_set():
            # If the previous attempt closed with 4401, refresh the token
            # before reconnecting; back off if the re-login itself fails.
            if need_relogin:
                try:
                    await self.api.login()
                    need_relogin = False
                    logger.info("Re-login successful")
                except Exception as exc:  # noqa: BLE001 - boundary: logged, the loop carries on
                    logger.error(
                        "Re-login failed: %s — retrying in %.1fs",
                        exc,
                        backoff,
                    )
                    await asyncio.sleep(backoff)
                    backoff = min(self.config.reconnect_max, backoff * 2)
                    continue

            try:
                logger.debug("Opening WebSocket to %s", self.config.ws_url)
                await self.ws.connect(self.device_id)
                backoff = self.config.reconnect_min
                logger.info("WebSocket connected (device_id=%s)", self.device_id)

                # Announce ourselves; the backend uses this to mark the
                # device as online with a fresh agent version.
                await self.ws.send(
                    {
                        "type": "event",
                        "event": "agent_ready",
                        "agent_version": self.config.app_version,
                        "channels": self.channels.kinds(),  # the kinds of live stream this device can produce
                    }
                )
                await self._flush_outbox()

                try:
                    await self._ws_message_loop()
                finally:
                    await self.channels.stop_all("the connection to the backend ended")
                    await self.terminal.stop_all("the connection to the backend ended")

            except ConnectionClosed as exc:
                code = exc.rcvd.code if exc.rcvd else None

                if code == _WS_CLOSE_AUTH:
                    # Token expired / revoked: fetch a new one and reconnect.
                    logger.warning("WS auth rejected (4401) — re-login on next attempt")
                    need_relogin = True
                    continue

                if code == _WS_CLOSE_OWNERSHIP:
                    # Fatal: this device id is claimed by another user.
                    logger.error("WS ownership rejected (4003) — device belongs to a different user. Stopping agent.")
                    self._stop.set()
                    return

                if code == _WS_CLOSE_REGISTER_FAILED:
                    # Transient (backend couldn't register this WS session);
                    # fall through to the backoff path below.
                    logger.error("WS device-register failed (4500) — backing off")

                logger.warning("WS closed (code=%s): %s", code, exc)

            except (TimeoutError, OSError, EOFError, WebSocketException) as exc:
                # The backend is restarting or unreachable (its port answers before the web server is ready, so the
                # handshake gets no HTTP reply). Expected and temporary: one line, not a traceback.
                logger.warning("Backend not reachable yet (%s: %s)", type(exc).__name__, exc)

            except Exception:
                logger.exception("WS loop error")

            if self._stop.is_set():
                return

            logger.info("Reconnecting WS in %.1fs", backoff)
            await asyncio.sleep(backoff)
            backoff = min(self.config.reconnect_max, backoff * 2)

    async def _ws_message_loop(self) -> None:
        """Drain incoming messages from the WS until disconnect or stop.

        Each message is handled independently inside a try/except so a bug
        in one handler cannot take down the receive loop.
        """
        while not self._stop.is_set():
            message = await self.ws.recv()
            logger.debug("WS recv: type=%r", message.get("type"))
            try:
                await self._handle_ws_message(message)
            except Exception:
                logger.exception("Failed to handle WS message: %s", message)

    def _resolve_artifact(self, vinfo: dict[str, Any]) -> tuple[str | None, str | None]:
        """
        Return (platform_key, sha256) for the best-installable artifact.

        Uses the same resolution order as _install_plugin:
        1. the device's own platform
        2. "python" (server devices only)
        3. any other platform the manifest advertises

        Returns (None, None) if nothing is installable for this device.
        """
        artifacts = vinfo.get("artifacts") or {}
        shas = vinfo.get("sha256") or {}

        candidates: list[str] = []

        def _add(p: str | None) -> None:
            if p and p not in candidates:
                candidates.append(p)

        _add(self.config.platform)
        if self.config.device_type == "server":
            _add("python")
        for p in artifacts.keys():
            _add(p)

        for plat in candidates:
            if plat not in artifacts:
                continue
            if plat == "python" and self.config.device_type != "server":
                continue
            return plat, shas.get(plat)
        return None, None

    async def _handle_ws_message(self, message: dict[str, Any]) -> None:
        """Dispatch a decoded WS message to the appropriate handler."""
        msg_type = message.get("type")

        if msg_type == "connected":
            logger.info("WS handshake complete for %s", self.device_id)
            self._apply_remote_access(message.get("remote_access"))
            await self._apply_device_switches(message.get("device_switches"))
            await self._report_tasks()
            self._background.append(asyncio.create_task(self._sync_plugin_configs()))
            self._background.append(asyncio.create_task(self._report_known_folders()))
            if not self._index_ok_once:
                self._index_wake.set()
            if not self._remote_access_synced:  # once per start: a reconnect must not undo the owner
                self._remote_access_synced = True
                self._background.append(asyncio.create_task(self._sync_remote_access_from_config()))
            return

        if msg_type in ("transfer.upload", "transfer.download", "transfer.pause"):
            task = asyncio.create_task(self.transfers.handle(message), name=f"transfer:{message.get('transfer_id')}")
            self._transfer_tasks.add(task)
            task.add_done_callback(self._transfer_tasks.discard)
            return

        if msg_type == "watch.set":
            self.watches.set_watches(message.get("watches") or [])
            return

        if msg_type == "device.remote_access":
            self._apply_remote_access(message.get("remote_access"))
            return

        if msg_type == "device.switches":
            await self._apply_device_switches(message.get("device_switches"))
            return

        if isinstance(msg_type, str) and msg_type.startswith("terminal."):
            await self.terminal.handle(message)
            return

        if isinstance(msg_type, str) and msg_type.startswith("channel."):
            await self.channels.handle(message)
            return

        # The backend pushes install/uninstall progress to every device of the user (so apps can show it
        # live). This agent is the one doing the work; it has nothing to display.
        if msg_type == "plugin.operation":
            logger.debug("operation update: %s", (message.get("operation") or {}).get("status"))
            return

        # Trivial control messages — nothing to do but acknowledge.
        if msg_type == "pong":
            return

        if msg_type == "result_ack":
            self.outbox.remove(str(message.get("request_id") or ""))
            return

        if msg_type == "heartbeat_ack":
            if self._hb_sent_at is not None:
                self._rtt_ms = round((time.perf_counter() - self._hb_sent_at) * 1000, 1)
                self._hb_sent_at = None
            return

        # Plugin lifecycle commands.
        if msg_type == "plugin.install":
            await self._handle_install(message)
            return

        if msg_type == "plugin.uninstall":
            await self._handle_uninstall(message)
            return

        if msg_type == "plugin.config":
            await self._handle_plugin_config(message)
            return

        # Backend-initiated liveness check.
        if msg_type == "ping":
            await self.ws.send({"type": "pong", "device_id": self.device_id})
            return

        # Backend task EVENTS (task.created / started / completed ...) are broadcast to every device of the
        # user. They describe work running ANYWHERE and carry a capability (and sometimes a request_id), so
        # they must never be mistaken for an instruction to run it here.
        if isinstance(msg_type, str) and msg_type.startswith(
            ("task.", "plan.", "schedule.", "agent.", "transfer.progress", "managed_server.")
        ):
            logger.debug("Ignoring backend event %s", msg_type)
            return

        # Only an explicit invoke (or the legacy ``task`` envelope) runs a capability on this device.
        if msg_type in ("invoke", "task") and message.get("request_id") and message.get("capability"):
            self._start_invoke(message)
            return

        # pause / resume / cancel of a running invoke. Answered from its own task: waiting for the plugin to stop
        # must not hold up the receive loop.
        if msg_type == "control":
            task = asyncio.create_task(self._handle_control(message), name=f"control:{message.get('request_id')}")
            self._control_tasks.add(task)
            task.add_done_callback(self._control_tasks.discard)
            return

        if msg_type == "device.presence":  # another of the user's devices went online / offline
            logger.debug("Device presence: %s", message)
            return

        logger.warning("Unhandled WS message: %s", message)

    # ------------------------------------------------------------------
    # Plugin settings (per-device configuration chosen by the user)
    # ------------------------------------------------------------------

    def _set_plugin_config(self, plugin_id: str, values: Any) -> None:
        """Remember (memory + disk) the effective settings of a plugin and align the native upper bound."""
        if not isinstance(values, dict) or not plugin_id:
            return
        previous = self.plugin_configs.get(plugin_id)
        self.plugin_configs[plugin_id] = values
        if plugin_id == INDEX_PLUGIN_ID and index_policy_changed(previous, values):
            if index_enabled(previous) and not index_enabled(values):
                self._index_force_clear = True  # turned off: clear the server even if local state is gone
            self._index_wake.set()  # re-index now / clear promptly when turned off
        try:
            self.config_store.save(plugin_id, values)
        except Exception:
            logger.exception("Could not persist the settings of %s", plugin_id)
        apply_roots_env(plugin_id, PathPolicy.from_values(values) if has_policy(values) else None)

    async def _handle_plugin_config(self, message: dict[str, Any]) -> None:
        """``plugin.config``: the user changed a plugin's settings. Same remote rule as installs; fail closed."""
        plugin_id = message.get("plugin_id")
        if message.get("device_id") not in (None, self.device_id):
            logger.warning("Ignoring plugin.config meant for another device")
            return
        if not plugin_id or not isinstance(message.get("config"), dict):
            logger.warning("Malformed plugin.config: %s", message)
            return
        if self._is_remote(message.get("requested_by_device")) and not self.remote_access["install"]:
            logger.warning("Refused remote settings change for %s: remote install is off on this device", plugin_id)
            return
        self._set_plugin_config(plugin_id, message["config"])
        logger.info("Settings of %s updated", plugin_id)

    async def _upload_crash_reports(self) -> None:
        """Send the redacted tracebacks of earlier crashes (saved by `crash.record`) now that we are back online."""
        try:
            from .. import crash

            if self.device_id:
                await crash.upload_pending(self.api, self.device_id, self.state_dir)
        except Exception:
            logger.debug("crash reports not uploaded", exc_info=True)

    async def _report_known_folders(self) -> None:
        """After each connect: tell the backend where Downloads, Documents... are on this device (sent only if changed)."""
        from ..known_folders import KnownFoldersReporter

        if self._folders_reporter is None:
            self._folders_reporter = KnownFoldersReporter(self.api, self.device_id)
        await self._folders_reporter.report()

    async def _sync_plugin_configs(self) -> None:
        """After (re)connecting: fetch each installed plugin's settings so changes made while offline apply.
        The backend is the user's choice; what is already stored here keeps being enforced if it is unreachable."""
        if not self.device_id:
            return
        for plugin_id in self.plugins.list_ids():
            try:
                state = await self.api.get_plugin_config(self.device_id, plugin_id)
            except Exception as exc:  # noqa: BLE001 - boundary: logged, the loop carries on
                logger.debug("No settings fetched for %s: %s", plugin_id, exc)
                continue
            eff = (state or {}).get("effective") if isinstance(state, dict) else None
            if isinstance(eff, dict) and eff != self.plugin_configs.get(plugin_id):
                self._set_plugin_config(plugin_id, eff)
                logger.info("Settings of %s synced from the backend", plugin_id)
            if plugin_id in self.config_store.problems and isinstance(eff, dict):
                self.config_store.problems.remove(plugin_id)
                logger.info(
                    "The unreadable local settings of %s were replaced by the ones saved on the server", plugin_id
                )
        for plugin_id in self.config_store.problems:
            logger.error(
                "Plugin %r still runs on its default settings: its local settings file was unreadable and the "
                "server's could not be fetched. Open the plugin's settings in the app and save them again.",
                plugin_id,
            )

    # ------------------------------------------------------------------
    # Document index (runs beside the WS loop; file work happens in a worker thread)
    # ------------------------------------------------------------------

    # The Files plugin is `files` on a desktop and `files_server` on a server device; everything that follows the
    # owner's folder rules reads them through these two.
    def _files_values(self) -> dict[str, Any] | None:
        return files_values(self.plugins.has, self.plugin_configs)

    def _files_installed(self) -> bool:
        return files_plugin_id(self.plugins.has) is not None

    async def _index_cycle(self) -> None:
        if not self.device_id:
            return
        if self._indexer is None or self._indexer.device_id != self.device_id:
            self._indexer = DocumentIndexer(self.api, self.device_id, self.state_dir)
        values = self.plugin_configs.get(INDEX_PLUGIN_ID)
        force = self._index_force_clear
        report = await self._indexer.apply(values, force_clear=force)
        if force and not report.stopped:
            self._index_force_clear = False
        if report.stopped:
            logger.info("Document indexing: %s", report.message)
        elif report.enabled:
            self._index_ok_once = True
            logger.info(
                "Document indexing done: %d sent (%d chunks), %d unchanged, %d removed, skipped %s",
                report.files_sent,
                report.chunks_sent,
                report.files_unchanged,
                report.files_removed,
                dict(report.skipped) or "none",
            )
        else:
            self._index_ok_once = True

    async def _index_loop(self) -> None:
        """Once shortly after connecting, then every ``index_interval_minutes``, and at once when the folder or
        indexing settings change (which cancels a run in progress so a removed folder is dropped promptly)."""
        interval = max(60.0, self.config.index_interval_minutes * 60.0)
        try:
            await asyncio.wait_for(self._index_wake.wait(), timeout=15.0)  # first: shortly after connect
        except TimeoutError:
            pass
        while not self._stop.is_set():
            self._index_wake.clear()
            cycle = asyncio.create_task(self._index_cycle())
            wake = asyncio.create_task(self._index_wake.wait())
            try:
                await asyncio.wait({cycle, wake}, return_when=asyncio.FIRST_COMPLETED)
            except asyncio.CancelledError:
                cycle.cancel()
                wake.cancel()
                raise
            if not cycle.done():  # settings changed mid-run: start over now
                cycle.cancel()
                wake.cancel()
                await asyncio.gather(cycle, wake, return_exceptions=True)
                continue
            wake.cancel()
            try:
                cycle.result()
            except Exception:
                logger.exception("Document indexing failed")
            try:
                await asyncio.wait_for(self._index_wake.wait(), timeout=interval)
            except TimeoutError:
                pass

    def _enforce_plugin_config(self, capability: str, parameters: dict[str, Any]) -> str | None:
        """Plain-words refusal when the plugin's folder settings forbid this call (else ``None``)."""
        plugin = self.plugins.find_by_capability(capability)
        if plugin is not None:
            paused = unreadable_settings_refusal(plugin.id, self.config_store.problems)
            if paused is not None:
                return paused
        values = self.plugin_configs.get(plugin.id) if plugin else None
        if plugin is None or not has_policy(values):
            return None
        policy = PathPolicy.from_values(values)
        error = policy.check(capability, parameters)
        if error is None:
            apply_roots_env(plugin.id, policy)  # native upper bound = allowed folders
        return error

    # ------------------------------------------------------------------
    # Install / uninstall
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Remote access (the owner's switches for this device)
    # ------------------------------------------------------------------

    async def _sync_remote_access_from_config(self) -> None:
        """Make the backend's setting for THIS device match the config file (``remote_access.install`` /
        ``.invoke``), for the keys the file sets. The agent signs in as the device's owner, so this is the
        owner's own setting, written from the device. Done once per start: if the owner later turns it off in the
        app, a network blip must not turn it back on. A key the file leaves null is not touched."""
        wanted = {
            k: v
            for k, v in (("install", self.config.remote_access_install), ("invoke", self.config.remote_access_invoke))
            if v is not None
        }
        differing = {k: v for k, v in wanted.items() if self.remote_access.get(k) != v}
        if not differing or not self.device_id:
            return
        logger.info(
            "The config file sets remote access %s but the owner's setting on the backend is %s: "
            "applying the config file's value to the backend",
            wanted,
            {k: self.remote_access[k] for k in differing},
        )
        try:
            reply = await self.api.set_remote_access(
                self.device_id, install=differing.get("install"), invoke=differing.get("invoke")
            )
        except Exception as exc:  # noqa: BLE001 - boundary: logged, the loop carries on
            logger.warning(
                "Could not apply remote access from the config file (%s); staying with the owner's "
                "setting on the backend",
                exc,
            )
            return
        self._apply_remote_access(
            {"install": reply.get("allow_remote_install"), "invoke": reply.get("allow_remote_invoke")}
        )

    def _apply_remote_access(self, raw: dict[str, Any] | None) -> None:
        if not isinstance(raw, dict):
            return
        was_invoke = self.remote_access.get("invoke")
        self.remote_access = {"install": bool(raw.get("install")), "invoke": bool(raw.get("invoke"))}
        logger.info(
            "Remote access on this device: install=%s invoke=%s",
            self.remote_access["install"],
            self.remote_access["invoke"],
        )
        if was_invoke and not self.remote_access["invoke"]:
            self._cancel_remote_invokes()

    def _cancel_remote_invokes(self) -> None:
        """The owner turned remote use off: stop what is running for someone else (ISS-0266). A task this device started
        for itself keeps running. No result frame is sent for a cancelled invoke; the backend already failed the call."""
        for request_id, task in list(self._invokes.items()):
            if self._is_remote(self._invoke_sources.get(request_id)):
                logger.warning("Remote use turned off: stopping running task %s", request_id)
                task.cancel()

    async def _apply_device_switches(self, raw: dict[str, Any] | None) -> None:
        """The owner's per-device switches (today ``allow_log_streaming``). Turning streaming off stops every reader now."""
        if not isinstance(raw, dict):
            return
        if "allow_log_streaming" in raw:
            allow = raw.get("allow_log_streaming") is True
            was = self.device_switches["allow_log_streaming"]
            self.device_switches["allow_log_streaming"] = allow
            if allow != was:
                logger.info("Log streaming on this device: %s", "on" if allow else "off")
            if was and not allow:
                await self.channels.stop_all("streaming turned off")
        if "allow_resource_reporting" in raw:
            allow_r = raw.get("allow_resource_reporting") is not False  # on unless the owner said off
            if allow_r != self.device_switches["allow_resource_reporting"]:
                logger.info("Resource reporting on this device: %s", "on" if allow_r else "off")
            self.device_switches["allow_resource_reporting"] = allow_r
        if "allow_terminal" in raw:
            allow_t = raw.get("allow_terminal") is True
            was_t = self.device_switches["allow_terminal"]
            self.device_switches["allow_terminal"] = allow_t
            if allow_t != was_t:
                logger.info("Terminal on this device: %s", "on" if allow_t else "off")
            if was_t and not allow_t:
                await self.terminal.stop_all("terminal turned off")

    def _is_remote(self, source_device_id: str | None) -> bool:
        """Anything not asked by this device itself is remote."""
        return not source_device_id or source_device_id != self.device_id

    async def _progress(self, operation_id: str | None, status: str, **extra: Any) -> None:
        """Tell the backend how far an install/uninstall got (best effort; the final result also
        goes through the report endpoints)."""
        if not operation_id:
            return
        try:
            await self.ws.send({"type": "plugin.progress", "operation_id": operation_id, "status": status, **extra})
        except Exception:
            logger.debug("progress frame %s not sent", status, exc_info=True)

    # ------------------------------------------------------------------
    # Install / uninstall
    # ------------------------------------------------------------------

    async def _handle_install(self, message: dict[str, Any]) -> None:
        async with self._plugin_lock:
            await self._handle_install_locked(message)

    async def _handle_install_locked(self, message: dict[str, Any]) -> None:
        """Handle a ``plugin.install`` command from the backend.

        Refuses a remote request unless the owner allowed remote installs on this device, then
        downloads, verifies and installs, reporting each stage (``plugin.progress``) and the final
        result (``/report-install``).
        """
        plugin_meta = message.get("plugin") or {}
        plugin_id = plugin_meta.get("id")
        version = plugin_meta.get("version")
        op_id = message.get("operation_id")
        if not plugin_id or not version:
            logger.warning("Malformed plugin.install: %s", message)
            await self._progress(op_id, "failed", error="Malformed install request")
            return

        if self._is_remote(message.get("requested_by_device")) and not self.remote_access["install"]:
            logger.warning("Refused remote install of %s: remote install is off on this device", plugin_id)
            err = "Remote plugin install is turned off on this device"
            await self._progress(op_id, "failed", error=err, error_code="remote_install_disabled")
            await self._report_install_failure(plugin_id, version, op_id, err)
            return

        if isinstance(message.get("config"), dict):  # chosen at install time: in force from the start
            self._set_plugin_config(plugin_id, message["config"])

        logger.info("Installing plugin %s@%s", plugin_id, version)
        current = {"stage": "downloading"}
        keepalive: asyncio.Task | None = None
        try:

            async def stage(name: str) -> None:
                current["stage"] = name
                await self._progress(op_id, name)

            # A long step (installing dependencies can take minutes) sends nothing by itself; without
            # a periodic sign of life the backend's watchdog would fail a healthy install as
            # "device unresponsive". Repeat the current stage until the install ends.
            async def beat() -> None:
                while True:
                    await asyncio.sleep(self.config.progress_keepalive_seconds)
                    await self._progress(op_id, current["stage"])

            keepalive = asyncio.create_task(beat(), name=f"install-keepalive:{plugin_id}")

            await self._install_plugin(plugin_id, version, stage=stage)
            await self.api.report_install(
                plugin_id,
                {
                    "device_id": self.device_id,
                    "operation_id": op_id,
                    "version": version,
                    "success": True,
                    "artifact_sha256": self._sha_for(plugin_id),
                },
            )
            logger.info("Install complete: %s@%s", plugin_id, version)
        except Exception as exc:
            logger.exception("Install %s failed", plugin_id)
            await self._report_install_failure(plugin_id, version, op_id, str(exc)[:500])
        finally:
            if keepalive is not None:
                keepalive.cancel()
                await asyncio.gather(keepalive, return_exceptions=True)

    async def _report_install_failure(
        self,
        plugin_id: str,
        version: str,
        op_id: str | None,
        error: str,
    ) -> None:
        try:
            await self.api.report_install(
                plugin_id,
                {
                    "device_id": self.device_id,
                    "operation_id": op_id,
                    "version": version,
                    "success": False,
                    "error": error,
                },
            )
        except Exception:
            logger.exception("Could not report the install failure of %s", plugin_id)
            await self._progress(op_id, "failed", error=error)

    async def _handle_uninstall(self, message: dict[str, Any]) -> None:
        async with self._plugin_lock:
            await self._handle_uninstall_locked(message)

    async def _handle_uninstall_locked(self, message: dict[str, Any]) -> None:
        """Handle a ``plugin.uninstall`` command from the backend."""
        plugin_id = (message.get("plugin") or {}).get("id") or message.get("plugin_id")
        op_id = message.get("operation_id")
        if not plugin_id:
            return
        if self._is_remote(message.get("requested_by_device")) and not self.remote_access["install"]:
            logger.warning("Refused remote uninstall of %s: remote install is off on this device", plugin_id)
            err = "Remote plugin install is turned off on this device"
            await self._progress(op_id, "failed", error=err, error_code="remote_install_disabled")
            await self.api.report_uninstall(
                plugin_id, {"device_id": self.device_id, "operation_id": op_id, "success": False, "error": err}
            )
            return
        logger.info("Uninstalling plugin %s", plugin_id)
        await self._progress(op_id, "installing")  # "working on it"
        try:
            await self.plugins.uninstall(plugin_id)
            self.plugin_configs.pop(plugin_id, None)
            try:
                self.config_store.delete(plugin_id)
            except Exception:
                logger.exception("Could not remove the settings of %s", plugin_id)
            await self.api.report_uninstall(
                plugin_id,
                {
                    "device_id": self.device_id,
                    "operation_id": op_id,
                    "success": True,
                },
            )
            logger.info("Uninstall complete: %s", plugin_id)
        except Exception as exc:
            logger.exception("Uninstall %s failed", plugin_id)
            await self.api.report_uninstall(
                plugin_id,
                {
                    "device_id": self.device_id,
                    "operation_id": op_id,
                    "success": False,
                    "error": str(exc)[:500],
                },
            )

    # ------------------------------------------------------------------
    # Task dispatch
    # ------------------------------------------------------------------

    async def _handle_task(self, message: dict[str, Any]) -> None:
        """Dispatch a capability invocation to the plugin manager.

        The result (or error) is sent back to the backend on the same WS
        connection, keyed by ``request_id``.
        """
        request_id = message["request_id"]
        capability = message.get("capability")
        parameters = message.get("parameters") or {}

        # Device-side timing, sent back with the result so the backend's trace can tell the plugin's own run time
        # from network + queueing (durations only: this clock is not the backend's).
        t_handle = time.perf_counter()
        run_ms: float | None = None

        def timing() -> dict[str, Any]:
            now = time.perf_counter()
            out: dict[str, Any] = {"handle_ms": round((now - t_handle) * 1000, 1)}
            if run_ms is not None:
                out["run_ms"] = run_ms
            return out

        if self._is_remote(message.get("source_device_id")) and not self.remote_access["invoke"]:
            logger.warning("Refused remote task %s (%s): remote use is off on this device", request_id, capability)
            await self.ws.send(
                {
                    "type": "result",
                    "request_id": request_id,
                    "error": "Remote plugin use is turned off on this device.",
                    "success": False,
                    "result": {"ok": False, "error": "Remote plugin use is turned off on this device."},
                    "device_timing": timing(),
                }
            )
            return

        if not capability:
            logger.warning("Task %s missing capability", request_id)
            await self.ws.send(
                {
                    "type": "result",
                    "request_id": request_id,
                    "result": {"ok": False, "error": "Missing capability"},
                    "device_timing": timing(),
                }
            )
            return

        # The same idempotency key must not run twice: join the run in progress, or replay its recent success.
        key = str(message.get("idempotency_key") or "")
        if key:
            hit = self.dedup.lookup(key)
            if hit is not None:
                kind, value = hit
                logger.info("Task %s repeats idempotency key %s (%s): not running it again", request_id, key, kind)
                payload = value if kind == "done" else await asyncio.shield(value)
                await self._send_result(
                    {
                        "type": "result",
                        "request_id": request_id,
                        "result": payload,
                        "device_timing": timing(),
                        "deduplicated": True,
                    }
                )
                return

        if not self.builtins.handles(capability):
            refusal = self._enforce_plugin_config(capability, parameters)
            if refusal:
                logger.warning("Task %s refused by plugin settings: %s", request_id, refusal)
                await self.ws.send(
                    {
                        "type": "result",
                        "request_id": request_id,
                        "success": False,
                        "error": refusal,
                        "result": {"ok": False, "error": refusal},
                        "device_timing": timing(),
                    }
                )
                return

        logger.info("Dispatching task %s (capability=%s)", request_id, capability)
        t_run = time.perf_counter()
        if key:
            self.dedup.start(key)
        payload: dict[str, Any] = {"ok": False, "error": "Cancelled on the device"}
        try:
            payload = await self._run_capability(request_id, capability, parameters, message.get("timeout_seconds"))
        finally:
            # Also on cancel: whoever joined this run gets an answer, and a retry may run again.
            if key:
                self.dedup.finish(key, payload)

        run_ms = round((time.perf_counter() - t_run) * 1000, 1)
        await self._send_result(
            {
                "type": "result",
                "request_id": request_id,
                "result": payload,
                "device_timing": timing(),
            }
        )

    async def _run_capability(
        self, request_id: str, capability: str, parameters: dict[str, Any], timeout: Any
    ) -> dict[str, Any]:
        """Run one capability and return the result payload. Raises only ``CancelledError`` (a cancel frame)."""
        limit = _deadline(timeout)
        try:
            async with asyncio.timeout(limit) as deadline:
                if self.builtins.handles(capability):
                    result = await self.builtins.invoke(capability, parameters)
                else:
                    result = await self.plugins.invoke(capability, parameters)
            logger.info("Task %s completed (capability=%s, %s)", request_id, capability, _describe_result(result))
            logger.debug("Task %s result: %.2000s", request_id, result)
            return {"ok": True, "data": result}
        except TimeoutError as exc:
            if limit is None or not deadline.expired():  # the plugin's own TimeoutError, not our deadline
                logger.exception("Task %s failed (capability=%s)", request_id, capability)
                return {"ok": False, "error": str(exc) or "TimeoutError"}
            logger.warning("Task %s (capability=%s) stopped: it ran longer than %ss", request_id, capability, limit)
            return {"ok": False, "error": f"Timed out on the device after {limit:g}s", "code": "device_timeout"}
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("Task %s failed (capability=%s)", request_id, capability)
            return {"ok": False, "error": str(exc)}

    # ------------------------------------------------------------------
    # Running invokes: one task each, cancellable (ISS-0017)
    # ------------------------------------------------------------------

    def _start_invoke(self, message: dict[str, Any]) -> None:
        request_id = str(message["request_id"])
        if request_id in self._invokes:
            logger.warning("Ignoring invoke %s: this request_id is already running", request_id)
            return
        task = asyncio.create_task(self._run_invoke(message), name=f"invoke:{request_id}")
        self._invokes[request_id] = task
        self._invoke_sources[request_id] = message.get("source_device_id")
        task.add_done_callback(
            lambda t, rid=request_id: (self._invokes.pop(rid, None), self._invoke_sources.pop(rid, None))
        )

    async def _run_invoke(self, message: dict[str, Any]) -> None:
        self._active_tasks += 1
        try:
            async with self._invoke_slots:
                await self._handle_task(message)
        except asyncio.CancelledError:
            # The backend asked us to stop and has already stopped waiting: no result frame, nothing to resend.
            logger.info("Task %s cancelled by the backend", message.get("request_id"))
        finally:
            self._active_tasks -= 1

    async def _drain_invokes(self) -> None:
        """Wait for every running invoke (tests, shutdown)."""
        while self._invokes:
            await asyncio.gather(*list(self._invokes.values()), return_exceptions=True)

    async def _handle_control(self, message: dict[str, Any]) -> None:
        """``control``: cancel stops a running invoke and acks; pause / resume are not supported and say so.

        The ack carries ``operation`` and ``status`` (the names the backend matches on): ``success`` = it stopped,
        ``unknown`` = nothing of that request is running here (finished, or never started), ``failure`` = it did not
        stop in time (a plugin blocked in synchronous code can only stop at its next await), ``none`` = not supported.
        """
        request_id = str(message.get("request_id") or "")
        operation = str(message.get("operation") or message.get("op") or "")
        if operation == "cancel":
            task = self._invokes.get(request_id)
            if task is None:
                status = "unknown"
            else:
                task.cancel()
                done, _ = await asyncio.wait({task}, timeout=CANCEL_WAIT_SECONDS)
                status = "success" if done else "failure"
        else:
            status = "none"
        logger.info("Control %s for %s: %s", operation or "?", request_id, status)
        try:
            await self.ws.send(
                {
                    "type": "control_ack",
                    "request_id": request_id,
                    "task_id": message.get("task_id"),
                    "operation": operation or "none",
                    "status": status,
                    "success": status in ("success", "unknown"),
                }
            )
        except Exception as exc:  # noqa: BLE001 - boundary: logged, the loop carries on
            logger.warning("Could not send the control ack for %s: %s", request_id, exc)

    async def _send_result(self, frame: dict[str, Any]) -> None:
        """Send a finished task's result. It is kept on disk until the backend acknowledges it (``result_ack``), so a
        result lost on a dying connection is resent after the next connect, not only one that could not be sent."""
        kept = self.outbox.save(frame)
        try:
            await self.ws.send(frame)
        except Exception as exc:  # noqa: BLE001 - boundary: logged, the loop carries on
            logger.warning(
                "Could not send result of %s (%s): %s",
                frame.get("request_id"),
                exc,
                "kept to resend after reconnect" if kept else "NOT kept",
            )

    def _task_report(self) -> dict[str, Any]:
        """The invokes running here and the finished results still held (waiting to be sent or acknowledged)."""
        return {"running": sorted(self._invokes), "unsent": self.outbox.ids()}

    async def _report_tasks(self) -> None:
        """Tell the backend what this device is running and which finished results it still holds, after every
        (re)connect. The backend stops waiting for requests it sent earlier that are in neither list (this device
        restarted and lost them, or never got them) instead of waiting out their timeout."""
        try:
            await self.ws.send({"type": "device.tasks", "device_id": self.device_id, **self._task_report()})
        except Exception as exc:  # noqa: BLE001 - boundary: logged, the loop carries on
            logger.warning("Could not report running tasks: %s", exc)

    async def _flush_outbox(self) -> None:
        """Resend every result the backend has not acknowledged (marked ``late``). A file goes only when its
        ``result_ack`` arrives; a repeat of a result the backend already has is ignored there and acknowledged again."""
        for frame in self.outbox.pending():
            try:
                await self.ws.send(frame)
            except Exception as exc:  # noqa: BLE001 - boundary: logged, the loop carries on
                logger.warning("Resend of %s failed, will try after the next connect: %s", frame.get("request_id"), exc)
                return
            logger.info("Resent unacknowledged result of %s", frame.get("request_id"))

    # ------------------------------------------------------------------
    # Background loops
    # ------------------------------------------------------------------

    async def _heartbeat_loop(self) -> None:
        """Send periodic liveness signals to the backend.

        Prefers the WS path when connected (cheap, ordered with other
        traffic); otherwise falls back to the HTTP heartbeat so the backend's
        ``last_seen`` stays fresh during reconnects.
        """
        heartbeat_failing = False
        beat = 0
        while not self._stop.is_set():
            await asyncio.sleep(self.config.heartbeat_interval)
            try:
                extra = await self._resource_extra(beat)
                beat += 1
                if self.ws.connected:
                    self._hb_sent_at = time.perf_counter()
                    await self.ws.send(
                        {
                            "type": "heartbeat",
                            "device_id": self.device_id,
                            "tasks": self._task_report(),  # the lease: what this device is running right now
                            **extra,
                        }
                    )
                    logger.debug("WS heartbeat sent")
                else:
                    await self.api.heartbeat(self.device_id, extra)
                    logger.debug("HTTP heartbeat sent")
                if heartbeat_failing:
                    logger.info("Heartbeat to the backend works again")
                    heartbeat_failing = False
            except Exception as exc:
                logger.debug("Heartbeat failed", exc_info=True)
                if not heartbeat_failing:  # once per outage, not every beat
                    logger.warning("Heartbeat to the backend failed (%s); will keep trying", exc)
                    heartbeat_failing = True

    #: The static hardware profile is re-sent every this many heartbeats (the first beat always carries it).
    PROFILE_EVERY_BEATS = 30

    async def _resource_extra(self, beat: int) -> dict[str, Any]:
        """``resources`` (+ ``profile``) for this heartbeat while the owner shares them; {} otherwise. Measuring runs in
        a thread and can never break the heartbeat."""
        if not self.device_switches.get("allow_resource_reporting", True):
            return {}
        try:
            sample = await asyncio.to_thread(self._resources.sample, self._rtt_ms)
            if sample is None:
                return {}
            extra: dict[str, Any] = {"resources": sample}
            if beat % self.PROFILE_EVERY_BEATS == 0:
                profile = await asyncio.to_thread(self._resources.profile)
                if profile:
                    extra["profile"] = profile
            return extra
        except Exception:
            logger.debug("resource sample failed", exc_info=True)
            return {}

    async def _sync_loop(self) -> None:
        """Run :meth:`_sync_once` on a fixed schedule until stopped.

        A small initial delay lets the WS handshake complete first so the
        first reconcile does not race with the initial state push.
        """
        await asyncio.sleep(2.0)
        logger.info(
            "Plugin sync runs every %gs: enable/disable and install changes made in the app reach "
            "this device at the next run",
            self.config.reconcile_interval,
        )
        while not self._stop.is_set():
            try:
                async with self._plugin_lock:
                    await self._sync_once()
            except Exception:
                logger.exception("Sync failed")
            await asyncio.sleep(self.config.reconcile_interval)

    async def _sync_once(self) -> None:
        """
        Reconcile local plugin state with the backend's `device_plugins` table.

        Actions per tick, per plugin:
        1. backend knows, enabled, not installed          → install
        2. backend knows, enabled, installed, drift       → re-install
        3. backend knows, enabled, installed, no drift    → start if stopped
        4. backend knows, disabled, running               → stop
        5. backend doesn't know, local install exists     → uninstall
        6. after all of the above: report actual state via reconcile

        Runs every `reconcile_interval` (60s by default). Safe to call
        repeatedly; each branch is idempotent.
        """
        logger.debug("Sync tick started for device %s", self.device_id)
        backend = await self.api.list_installed(self.device_id)
        backend_plugins = backend.get("plugins", [])
        backend_map = {p["plugin_id"]: p for p in backend_plugins}
        logger.debug(
            "Backend knows %d plugin(s): %s",
            len(backend_map),
            sorted(backend_map),
        )

        # ---- lazy registry index cache (one fetch per tick, only if needed)
        index_cache: dict[str, Any] | None = None

        async def _index_entry(pid: str) -> dict[str, Any] | None:
            nonlocal index_cache
            if index_cache is None:
                try:
                    index_cache = await self.api.fetch_index()
                except Exception as exc:  # noqa: BLE001 - boundary: logged, the loop carries on
                    logger.warning("fetch_index failed: %s", exc)
                    index_cache = {"plugins": []}
            for p in index_cache.get("plugins", []):
                if p["id"] == pid:
                    return p
            return None

        # ------------------------------------------------------------------
        # Pass 1: per-plugin reconciliation against the backend
        # ------------------------------------------------------------------
        for pid, entry in backend_map.items():
            should_run = bool(entry.get("enabled_on_device", False))
            backend_version = entry.get("version")
            installed = self.plugins.has(pid)
            running = self.plugins.is_running(pid)

            # --- 4. disabled on backend: stop if running ---
            if not should_run:
                if running:
                    logger.info("Sync stop %s (disabled on backend)", pid)
                    try:
                        await self.plugins.stop(pid)
                    except Exception as exc:  # noqa: BLE001 - boundary: logged, the loop carries on
                        logger.error("Sync stop %s failed: %s", pid, exc)
                continue

            # --- 1. enabled, not installed: install ---
            if not installed:
                idx = await _index_entry(pid)
                version = backend_version or (idx or {}).get("latest")
                if not version:
                    logger.warning(
                        "Cannot install %s: backend has no version and plugin is not in registry index",
                        pid,
                    )
                    continue
                try:
                    await self._install_plugin(pid, version)
                except Exception as exc:  # noqa: BLE001 - boundary: logged, the loop carries on
                    logger.error("Sync install %s@%s failed: %s", pid, version, exc)
                continue

            # --- installed: find local record for drift checks ---
            local = next((p for p in self.plugins.list_all() if p.id == pid), None)
            if local is None:
                # has() said True but list_all() didn't include it —
                # shouldn't happen, but be defensive.
                logger.warning(
                    "Sync inconsistency: has(%s)=True but not in list_all()",
                    pid,
                )
                continue

            idx = await _index_entry(pid)
            target_version = backend_version or (idx or {}).get("latest")

            # --- 2a. version drift: local != backend target ---
            if target_version and target_version != local.version:
                logger.info(
                    "Version drift for %s: local=%s backend=%s — reinstalling",
                    pid,
                    local.version,
                    target_version,
                )
                try:
                    await self._install_plugin(pid, target_version)
                except Exception as exc:  # noqa: BLE001 - boundary: logged, the loop carries on
                    logger.error(
                        "Drift reinstall %s@%s failed: %s",
                        pid,
                        target_version,
                        exc,
                    )
                continue

            # --- 2b. sha drift at same version ---
            if idx and local.version:
                vinfo = (idx.get("versions") or {}).get(local.version) or {}
                _, expected_sha = self._resolve_artifact(vinfo)
                if expected_sha and local.sha256 and expected_sha != local.sha256:
                    logger.info(
                        "Sha drift for %s@%s: local=%.12s backend=%.12s — reinstalling",
                        pid,
                        local.version,
                        local.sha256,
                        expected_sha,
                    )
                    try:
                        await self._install_plugin(pid, local.version)
                    except Exception as exc:  # noqa: BLE001 - boundary: logged, the loop carries on
                        logger.error(
                            "Sha-drift reinstall %s@%s failed: %s",
                            pid,
                            local.version,
                            exc,
                        )
                    continue

            # --- 3. no drift: ensure running ---
            if not running:
                logger.info("Sync start %s@%s (enabled on backend)", pid, local.version)
                try:
                    await self.plugins.start(pid)
                except Exception as exc:  # noqa: BLE001 - boundary: logged, the loop carries on
                    logger.error("Sync start %s failed: %s", pid, exc)

        # ------------------------------------------------------------------
        # Pass 2: uninstall local plugins the backend no longer knows about
        # ------------------------------------------------------------------
        for pid in list(self.plugins.list_ids()):
            if pid in backend_map:
                continue
            logger.info("Sync uninstall %s (not in backend)", pid)
            try:
                await self.plugins.uninstall(pid)
            except Exception as exc:  # noqa: BLE001 - boundary: logged, the loop carries on
                logger.error("Sync uninstall %s failed: %s", pid, exc)
                continue
            try:
                await self.api.report_uninstall(
                    pid,
                    {
                        "device_id": self.device_id,
                        "success": True,
                    },
                )
            except Exception as exc:  # noqa: BLE001 - boundary: logged, the loop carries on
                # report_uninstall can 404 if the backend already forgot
                # about this plugin. That's fine — nothing to reconcile.
                logger.warning("report_uninstall %s failed (continuing): %s", pid, exc)

        # ------------------------------------------------------------------
        # Pass 3: report actual state
        # ------------------------------------------------------------------
        reports = [
            {
                "id": p.id,
                "version": p.version,
                "enabled": p.running,
                "sha256": p.sha256,
            }
            for p in self.plugins.list_all()
        ]
        try:
            await self.api.reconcile(self.device_id, reports)
            logger.debug("Sync tick complete (%d plugin(s) reported)", len(reports))
        except Exception as exc:  # noqa: BLE001 - boundary: logged, the loop carries on
            logger.warning("reconcile failed: %s", exc)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    async def _install_plugin(
        self,
        plugin_id: str,
        version: str,
        stage: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        """Download, verify, and install a single plugin version.

        Steps:
          1. Fetch the manifest and registry index for ``plugin_id``.
          2. Pick the best platform artifact to install (see
             ``_resolve_artifact`` for the resolution order).
          3. Download the artifact to a temp location, verify its sha256,
             and hand it to the plugin manager, which moves it into place
             and starts the plugin.
        """
        logger.debug("Fetching manifest for %s@%s", plugin_id, version)
        manifest = await self.api.fetch_manifest(plugin_id, version)
        check_manifest_schema(manifest)  # a manifest newer than this agent reads is never installed
        info = await self.api.fetch_plugin_info(plugin_id, version)
        vinfo = self.api.version_entry(info)
        if not vinfo["artifacts"]:
            raise RuntimeError(f"{plugin_id}@{version} has no downloadable package")

        logger.info(f"Installing {plugin_id}@{version} on {self.config.platform}...")
        logger.info(f"  - vinfo: {vinfo}")
        logger.info(f"  - {manifest.get('name')} — {manifest.get('description')}")
        logger.info(f"  - capabilities: {manifest.get('capabilities')}")
        logger.info(f"  - platforms: {manifest.get('platforms')}")
        logger.info(f"  - architectures: {manifest.get('architectures')}")
        logger.info(f"  - device_types: {manifest.get('device_types')}")

        # ---- resolve which platform artifact to download ----
        candidates: list[str] = []

        def _add(p: str | None) -> None:
            if p and p not in candidates:
                candidates.append(p)

        _add(self.config.platform)
        if self.config.device_type == "server":
            _add("python")
        for p in vinfo["artifacts"].keys():
            _add(p)

        effective_platform: str | None = None
        expected_sha: str | None = None
        for plat in candidates:
            if plat not in vinfo["artifacts"]:
                continue
            if plat == "python" and self.config.device_type != "server":
                continue
            effective_platform = plat
            expected_sha = vinfo["sha256"].get(plat)
            break

        if effective_platform is None:
            raise RuntimeError(
                f"No artifact for {plugin_id}@{version} installable on "
                f"platform={self.config.platform!r} "
                f"device_type={self.config.device_type!r}; "
                f"manifest declares {list(vinfo['artifacts'].keys())}"
            )

        logger.debug(
            "Resolved artifact for %s@%s: platform=%s",
            plugin_id,
            version,
            effective_platform,
        )

        # ---- take the extension from the manifest's artifact path ----
        manifest_platforms = manifest.get("platforms") or {}
        platform_entry = manifest_platforms.get(effective_platform) or {}
        artifact_rel = platform_entry.get("artifact") or ""
        suffix = Path(artifact_rel).suffix or ".bin"

        tmp = self.config.plugin_dir / "_downloads" / f"{plugin_id}-{version}{suffix}"
        if stage:
            await stage("downloading")
        await self.api.download_artifact(vinfo["artifacts"][effective_platform], tmp)
        logger.debug("Downloaded %s@%s to %s", plugin_id, version, tmp)

        if stage:
            await stage("verifying")
        actual = sha256_file(tmp)
        if not expected_sha:
            tmp.unlink(missing_ok=True)
            raise RuntimeError(f"no SHA256 published for {plugin_id}@{version}: refusing to install unverified code")
        if actual != expected_sha:
            tmp.unlink(missing_ok=True)
            raise RuntimeError(f"SHA256 mismatch: expected {expected_sha}, got {actual}")
        logger.debug("SHA256 verified for %s@%s", plugin_id, version)

        if stage:
            await stage("installing")
        await self.plugins.install(plugin_id, version, manifest, tmp, expected_sha)

    def _sha_for(self, plugin_id: str) -> str | None:
        """Return the recorded sha256 for an installed plugin, or None."""
        for p in self.plugins.list_all():
            if p.id == plugin_id:
                return p.sha256
        return None
