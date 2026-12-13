"""Automatic updates for the device agent (the shared engine is ``pai_update``).

* ``agent``  itself: installed by ``pai-update-launcher`` slots when started under the launcher (then the agent exits
             with code 75 so the launcher starts the new version, and rolls back if it never gets healthy);
             without the launcher it is only reported (``pai-device update status`` says so).
* plugins    already installed on this device move to the newest compatible version the BACKEND serves, but only when
             the update adds, removes or changes no capability (anything else waits for the user), and under the same
             lock as every other plugin change.
* manifests  come through the backend relay (``GET /updates/manifest``, signature verified here again) and fall back
             to GitHub directly. Artifacts are always checked against the SIGNED sha256 and size.

Settings (environment; defaults in brackets): PAI_UPDATE_ENABLED [true], PAI_UPDATE_CHANNEL [stable],
PAI_UPDATE_INTERVAL_HOURS [6], PAI_UPDATE_AUTO_PLUGINS [true], PAI_UPDATE_REPOSITORY.
"""

from __future__ import annotations

import asyncio
import logging
import os
import platform as _platform
import sys
from collections.abc import Sequence
from importlib import metadata
from pathlib import Path
from typing import Any

import httpx

from pai_update.errors import UpdateError
from pai_update.installers.slot import VenvInstaller
from pai_update.manager import EX_RESTART, LAUNCHER_ENV, UpdateManager
from pai_update.settings import ComponentPolicy, UpdateSettings  # noqa: F401 - ComponentPolicy re-export
from pai_update.source import CallbackManifestSource, FetchedManifest, HttpSource
from pai_update.state import StateStore
from pai_update.versioning import Channel

logger = logging.getLogger(__name__)


def _flag(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    return default if v is None or not v.strip() else v.strip().lower() in ("1", "true", "yes", "on")


def settings_from_env() -> UpdateSettings:
    kw: dict[str, Any] = {
        "enabled": _flag("PAI_UPDATE_ENABLED", True),
        "channel": Channel(os.environ.get("PAI_UPDATE_CHANNEL", "stable").lower()),
        "check_interval_hours": float(os.environ.get("PAI_UPDATE_INTERVAL_HOURS", "6")),
    }
    if os.environ.get("PAI_UPDATE_REPOSITORY"):
        kw["repository"] = os.environ["PAI_UPDATE_REPOSITORY"]
    return UpdateSettings(**kw)


def installed_agent_version(fallback: str = "0.0.0") -> str:
    try:
        return metadata.version("pai-device")
    except metadata.PackageNotFoundError:
        return fallback


def _arch() -> str:
    m = _platform.machine().lower()
    return {"amd64": "x86_64", "aarch64": "arm64"}.get(m, m)


def _platform_name() -> str:
    return {"linux": "linux", "darwin": "macos", "win32": "windows"}.get(sys.platform, sys.platform)


class DeviceUpdater:
    """Owns the UpdateManager and the plugin auto-update loop of one DeviceAgent."""

    def __init__(self, agent: Any, settings: UpdateSettings | None = None) -> None:
        self.agent = agent
        self.settings = settings or settings_from_env()
        self.exit_code = 0
        self.under_launcher = os.environ.get(LAUNCHER_ENV) == "1"
        self.manager: UpdateManager | None = None
        self._stop = asyncio.Event()
        self._tasks: list[asyncio.Task] = []

    # ---- manifest source: backend relay first, GitHub as the fallback ----------------------------
    def _build_source(self) -> HttpSource:
        direct = HttpSource(
            self.settings.base_url,
            allowed_hosts=self.settings.allowed_hosts,
            rate_limit_kbps=self.settings.download_rate_limit_kbps,
        )

        async def fetch(channel: Channel, etag: str | None) -> FetchedManifest | None:
            try:
                r = await self.agent.api._request("GET", f"/updates/manifest?channel={channel.value}")
                return FetchedManifest(r.content, r.headers.get("etag"))
            except (httpx.HTTPError, OSError) as exc:
                logger.info("update relay unavailable (%s); asking GitHub directly", exc)
                return await direct.fetch_manifest(channel, etag)

        relay = CallbackManifestSource(
            fetch,
            self.settings.base_url,
            allowed_hosts=self.settings.allowed_hosts,
            rate_limit_kbps=self.settings.download_rate_limit_kbps,
        )
        return relay

    async def _healthy(self, _component: str) -> bool:
        return bool(self.agent.device_id) and bool(self.agent.api.token)

    async def _restart(self, component_id: str, argv: Sequence[str]) -> None:
        logger.warning("%s was updated; restarting under the launcher (exit code %d)", component_id, EX_RESTART)
        self.exit_code = EX_RESTART
        self.agent._stop.set()

    def build(self) -> UpdateManager:
        root = Path(self.agent.state_dir) / "updates"
        installers: dict[str, Any] = {}
        if self.under_launcher:
            installers["agent"] = VenvInstaller(root / "installs", "agent", package="pai_device")
        version = installed_agent_version(self.agent.config.runtime_version)
        self.manager = UpdateManager(
            settings=self.settings,
            state=StateStore(root / "state.json"),
            source=self._build_source(),
            installers=installers,
            platform=_platform_name(),
            arch=_arch(),
            staging_dir=root / "staging",
            reported=lambda: {"agent": version},
            context_versions=lambda: {"agent": version},
            restart=self._restart,
            health_probe=self._healthy,
            emit=lambda event, payload: logger.info("%s %s", event, payload),
        )
        return self.manager

    # ---- lifecycle ---------------------------------------------------------------------------------
    async def start(self) -> None:
        if not self.settings.enabled:
            logger.info("Automatic updates are off (PAI_UPDATE_ENABLED=false)")
            return
        mgr = self.build()
        if mgr.trust.is_empty():
            logger.warning("No trusted update signing key is configured: updates will be reported, never installed")
        report = await mgr.startup()
        if report.rolled_back:
            logger.error("Rolled back %s after a failed start", report.rolled_back)
        self._tasks = [
            asyncio.create_task(mgr.watch_pending(self._stop), name="update-watch"),
            asyncio.create_task(mgr.run_forever(self._stop), name="update-loop"),
        ]
        if _flag("PAI_UPDATE_AUTO_PLUGINS", True):
            self._tasks.append(asyncio.create_task(self._plugin_loop(), name="update-plugins"))

    async def stop(self) -> None:
        self._stop.set()
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []

    # ---- plugins ------------------------------------------------------------------------------------
    async def _plugin_loop(self) -> None:
        await asyncio.sleep(120)  # let the agent finish connecting first
        while not self._stop.is_set():
            try:
                await self.update_plugins_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("plugin auto-update pass failed")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.settings.check_interval_hours * 3600)
            except TimeoutError:
                pass

    @staticmethod
    def silent_update(item: dict[str, Any]) -> bool:
        """Only an update that changes nothing about what the plugin can do is applied without asking."""
        diff = item.get("capabilities") or {}
        return bool(
            item.get("update_available")
            and item.get("latest_version")
            and not item.get("blocked")
            and not (diff.get("added") or diff.get("removed") or diff.get("changed"))
        )

    async def update_plugins_once(self) -> list[str]:
        agent = self.agent
        if not agent.device_id:
            return []
        r = await agent.api._request("GET", f"/plugins/updates?device_id={agent.device_id}")
        info = (r.json().get("devices") or {}).get(agent.device_id) or {}
        done: list[str] = []
        for item in info.get("updates", []):
            pid, version = item.get("plugin_id"), item.get("latest_version")
            if not self.silent_update(item) or self.settings.policy_for(f"plugin:{pid}").auto_install is False:
                continue
            if not agent.plugins.has(pid):
                continue
            async with agent._plugin_lock:
                try:
                    await agent._install_plugin(pid, version)
                    await agent.api.report_install(
                        pid,
                        {
                            "device_id": agent.device_id,
                            "version": version,
                            "success": True,
                            "artifact_sha256": agent._sha_for(pid),
                        },
                    )
                    done.append(f"{pid}@{version}")
                    logger.info("Plugin %s updated to %s", pid, version)
                except Exception as exc:  # noqa: BLE001 - one plugin's failed update is logged and does not stop the others
                    logger.warning("Plugin %s update to %s failed: %s", pid, version, exc)
        return done


# ---- `pai-device update ...` -------------------------------------------------------------------------
def cli(argv: Sequence[str]) -> int:
    """Works offline from the local state; talks to GitHub directly (no login needed)."""
    import argparse
    import json

    p = argparse.ArgumentParser(prog="pai-device update")
    p.add_argument("action", choices=["status", "check", "install", "rollback"])
    p.add_argument("component", nargs="?", default="agent")
    args = p.parse_args(list(argv))

    from .config import pai_home

    state_dir = Path(os.environ.get("PAI_STATE_DIR") or pai_home() / "state")
    settings = settings_from_env()

    class _Stub:  # the manager only needs these from the agent
        device_id = None
        api = None
        config = type("C", (), {"runtime_version": "0.0.0"})()

    stub = _Stub()
    stub.state_dir = state_dir

    async def run() -> int:
        up = DeviceUpdater(stub, settings)
        root = state_dir / "updates"
        installers = {}
        if up.under_launcher:
            installers["agent"] = VenvInstaller(root / "installs", "agent", package="pai_device")
        version = installed_agent_version()
        mgr = UpdateManager(
            settings=settings,
            state=StateStore(root / "state.json"),
            source=HttpSource(settings.base_url, allowed_hosts=settings.allowed_hosts),
            installers=installers,
            platform=_platform_name(),
            arch=_arch(),
            staging_dir=root / "staging",
            reported=lambda: {"agent": version},
            context_versions=lambda: {"agent": version},
        )
        try:
            if args.action == "status":
                print(json.dumps(await mgr.status(), indent=2, default=str))
            elif args.action == "check":
                await mgr.check()
                print(json.dumps(await mgr.status(), indent=2, default=str))
            elif args.action == "install":
                await mgr.check()
                cand = next((c for c in mgr.last_result.candidates if c.component_id == args.component), None)
                if cand is None:
                    print(f"no update available for {args.component}")
                    return 1
                await mgr.download(cand)
                res = await mgr.install(cand)
                print(f"{res.component_id} {res.version}: {res.status} {res.detail}")
                if res.status == "restart_pending":
                    print("Restart the agent (or let pai-update-launcher do it) to run the new version.")
            else:
                ok = await mgr.rollback(args.component, "requested on the command line")
                print("rolled back" if ok else "nothing to roll back to")
                return 0 if ok else 1
        except UpdateError as exc:
            print(f"error ({exc.code}): {exc}", file=sys.stderr)
            return 1
        return 0

    return asyncio.run(run())
