"""``pai-desktop-update``: keeps the Linux desktop app (the Flutter bundle) up to date.

A GUI app must not restart under the user, so updates are staged while it runs and applied the next time it starts:

    pai-desktop-update launch        what the menu entry runs. Applies a staged update, starts the app, keeps checking and
                                     downloading in the background, confirms the new version after it has stayed up,
                                     and returns to the previous version when the new one cannot stay up
    pai-desktop-update setup ...     one-time: adopt an unpacked bundle as version X and write the menu entry
    pai-desktop-update install       update to the newest release of the channel; with nothing installed yet it does the
                                     first install instead (download, verify, unpack, menu entry) so `setup` is optional
    pai-desktop-update status | check | rollback

Layout (``$PAI_APP_ROOT``, default ``~/.local/share/pai-app``)::

    app/slots/1.4.0/ pai_mobile lib/ data/ ...     previous versions kept for rollback
    app/current -> slots/1.4.0                     the one thing an update switches (atomic)
    update-state.json, staging/                    state and verified downloads

The same signed manifests and checks as everywhere else (``pai_update``): signature, signed sha256 + size, safe
archive extraction, boot counting, automatic rollback.
"""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import json
import logging
import os
import platform as _platform
import shutil
import signal
import sys
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from types import FrameType
from typing import Any

from .errors import DownloadError, UpdateError
from .installers.slot import SlotInstaller
from .manager import LAUNCHER_ENV, UpdateManager
from .models import Artifact
from .settings import ComponentPolicy, UpdateSettings
from .source import FetchedManifest, HttpSource, Progress
from .state import StateStore
from .versioning import Channel, require_version

logger = logging.getLogger("pai_update.desktop")

COMPONENT = "app"
ICON_NAME = "pai.svg"  # shipped inside this package
BINARY = "pai_mobile"  # BINARY_NAME in frontend/linux/CMakeLists.txt
COMMAND = "pai-desktop-update"  # the console script (device/pyproject.toml)
WM_CLASS = "com.example.pai_mobile"  # APPLICATION_ID in frontend/linux/CMakeLists.txt: lets the dock match the window
LAUNCH_LOCK = "launch.lock"  # held by the launcher that supervises the app


def default_root() -> Path:
    return Path(os.environ.get("PAI_APP_ROOT") or Path.home() / ".local/share/pai-app")


def _own_command() -> str:
    """The command the menu entry runs: the one on PATH, else the very script running now (a venv's
    ``bin/pai-desktop-update`` is often not on PATH, and a bare name in ``Exec=`` would then start nothing)."""
    on_path = shutil.which(COMMAND)
    if on_path:
        return on_path
    me = Path(sys.argv[0])
    return str(me.absolute()) if me.name == COMMAND and me.is_file() else COMMAND


def _arch() -> str:
    m = _platform.machine().lower()
    return {"amd64": "x86_64", "aarch64": "arm64"}.get(m, m)


class _OfflineSource:
    """Used at launch: never wait for the network. The manager then falls back to its last VERIFIED manifest, and an
    already downloaded (and re-verified) update file is used as is."""

    async def fetch_manifest(self, channel: Channel, etag: str | None = None) -> FetchedManifest | None:
        raise DownloadError("offline (launch must not wait for the network)")

    async def download(self, artifact: Artifact, dest: Path, progress: Progress | None = None) -> Path:
        raise DownloadError("offline (launch does not download)")


class DesktopUpdater:
    def __init__(
        self,
        root: Path,
        settings: UpdateSettings | None = None,
        *,
        source: Any = None,
        confirm_after: float | None = None,
        stable_seconds: float = 60.0,
        backoff: Sequence[float] = (1, 2, 5, 10, 30),
    ) -> None:
        self.root = Path(root)
        env_channel = os.environ.get("PAI_UPDATE_CHANNEL")
        self.settings = settings or UpdateSettings(**({"channel": Channel(env_channel.lower())} if env_channel else {}))
        self.installer = SlotInstaller(self.root, COMPONENT, required_files=(BINARY,))
        self._source = source
        self.confirm_after = self.settings.confirm_after_seconds if confirm_after is None else confirm_after
        self.stable_seconds, self.backoff = stable_seconds, list(backoff)
        self._stopping = False
        self._child: asyncio.subprocess.Process | None = None

    # ---- manager construction ------------------------------------------------------------------------
    def manager(self, *, online: bool, auto_install: bool = False) -> UpdateManager:
        settings = self.settings.model_copy(deep=True)
        settings.components[COMPONENT] = ComponentPolicy(
            **{**settings.policy_for(COMPONENT).model_dump(), "auto_install": auto_install}
        )
        source = (
            self._source
            if self._source is not None and online
            else (
                HttpSource(
                    settings.base_url,
                    allowed_hosts=settings.allowed_hosts,
                    rate_limit_kbps=settings.download_rate_limit_kbps,
                )
                if online
                else _OfflineSource()
            )
        )
        return UpdateManager(
            settings=settings,
            state=StateStore(self.root / "update-state.json"),
            source=source,
            installers={COMPONENT: self.installer},
            platform="linux",
            arch=_arch(),
            staging_dir=self.root / "staging",
        )

    # ---- one-time setup --------------------------------------------------------------------------------
    def setup(self, bundle: Path, version: str, *, desktop_entry: bool = False, exe: str | None = None) -> Path:
        require_version(version)
        bundle = Path(bundle)
        if not (bundle / BINARY).is_file():
            raise SystemExit(f"{bundle} does not contain {BINARY}: point --from at the unpacked bundle")
        if self.installer.current.is_symlink():
            raise SystemExit(f"already set up ({self.installer.current} exists); use `install` to update")
        dest = self.installer.slot_path(version)
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(bundle, dest, symlinks=True)
        self.installer.adopt(version)
        if desktop_entry:
            self.write_desktop_entry(exe)
        return dest

    def write_desktop_entry(self, exe: str | None = None) -> Path:
        """(Re)write the app-menu entry ``pai.desktop``; the icon is copied next to the install so it survives
        the package being moved or upgraded."""
        icon = self.root / ICON_NAME
        self.root.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(Path(__file__).with_name(ICON_NAME), icon)
        apps = Path.home() / ".local/share/applications"
        apps.mkdir(parents=True, exist_ok=True)
        entry = apps / "pai.desktop"
        command = exe or _own_command()
        if " " in command:
            command = f'"{command}"'  # Desktop Entry spec: an argument with a space is quoted
        # The menu does not carry this shell's environment: keep a non-default channel in the command itself, or the
        # launcher's background checks would follow `stable` and never offer the builds of the chosen channel.
        channel = self.settings.channel_for(COMPONENT)
        if channel != Channel.STABLE:
            command = f"env PAI_UPDATE_CHANNEL={channel.value} {command}"
        entry.write_text(
            "[Desktop Entry]\nType=Application\nName=PAI\nComment=Personal AI\n"
            f"Exec={command} launch\n"
            f"Icon={icon}\nTerminal=false\nCategories=Utility;\nStartupWMClass={WM_CLASS}\n",
            encoding="utf-8",
        )
        return entry

    # ---- applying a staged update (at launch, before the window exists) ----------------------------------
    async def apply_staged(self) -> str | None:
        """Install a previously downloaded, still-valid update. Never touches the network; any problem means
        "start the current version"."""
        mgr = self.manager(online=False)
        try:
            await mgr.check()
            cand = next((c for c in mgr.last_result.candidates if c.component_id == COMPONENT and c.installable), None)
            st = mgr.state.read().components.get(COMPONENT)
            if cand is None or st is None or st.staged is None or st.staged.version != cand.version:
                return None
            if st.pending is not None:
                return None
            res = await mgr.install(cand)
            logger.info("applied update %s: %s", cand.version, res.status)
            return cand.version if res.status != "rolled_back" else None
        except UpdateError as exc:
            logger.warning("could not apply the staged update: %s", exc)
            return None

    async def _count_boot(self) -> list[str]:
        os.environ.pop(LAUNCHER_ENV, None)  # this process counts the boot; the app must not
        report = await self.manager(online=False).startup()
        return report.rolled_back

    # ---- the launch loop -----------------------------------------------------------------------------------
    def _on_signal(self, signum: int, _frame: FrameType | None = None) -> None:
        self._stopping = True
        if self._child and self._child.returncode is None:
            self._child.send_signal(signum)

    @contextmanager
    def _only_launcher(self) -> Iterator[bool]:
        """True while this is the only running launcher of this install. The kernel drops the lock with the process, so
        a crash leaves nothing behind."""
        self.root.mkdir(parents=True, exist_ok=True)
        with (self.root / LAUNCH_LOCK).open("w", encoding="utf-8") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
            yield True

    async def launch(self, extra_args: Sequence[str] = ()) -> int:
        """Run the app until it ends (see the module docstring).

        While another launcher runs, only start the app, which shows the window that is already open and exits. No update
        work: that instant exit would count as a failed start of a new version, and a few of them roll it back.
        """
        with self._only_launcher() as only:
            if only:
                return await self._supervise(extra_args)
            cur = self.installer.current_path()
            if cur is None:
                return self._nothing_installed()
            second = await asyncio.create_subprocess_exec(
                str(cur / BINARY), *extra_args, env={**os.environ, LAUNCHER_ENV: "1"}, cwd=str(cur)
            )
            return await second.wait()

    def _nothing_installed(self) -> int:
        print(f"nothing installed at {self.installer.current}; run `pai-desktop-update setup`", file=sys.stderr)
        return 2

    async def _supervise(self, extra_args: Sequence[str]) -> int:
        for s in (signal.SIGINT, signal.SIGTERM):
            signal.signal(s, self._on_signal)
        streak = 0
        while not self._stopping:
            await self.apply_staged()
            rolled = await self._count_boot()
            if rolled:
                logger.warning("rolled back %s before starting", ", ".join(rolled))
            cur = self.installer.current_path()
            if cur is None:
                return self._nothing_installed()
            started = time.monotonic()
            self._child = await asyncio.create_subprocess_exec(
                str(cur / BINARY), *extra_args, env={**os.environ, LAUNCHER_ENV: "1"}, cwd=str(cur)
            )
            stop = asyncio.Event()
            background = [asyncio.create_task(self._confirm_later(stop)), asyncio.create_task(self._keep_staging(stop))]
            code = await self._child.wait()
            self._child = None
            stop.set()
            for t in background:
                t.cancel()
            await asyncio.gather(*background, return_exceptions=True)
            if self._stopping or code == 0:
                return 0 if code in (0, -signal.SIGTERM, -signal.SIGINT) else code
            streak = 1 if time.monotonic() - started >= self.stable_seconds else streak + 1
            delay = self.backoff[min(streak - 1, len(self.backoff) - 1)]
            logger.error(
                "the app exited with %s after %.1fs; restarting in %.0fs", code, time.monotonic() - started, delay
            )
            await asyncio.sleep(delay)
        return 0

    async def _confirm_later(self, stop: asyncio.Event) -> None:
        try:
            await asyncio.wait_for(stop.wait(), timeout=self.confirm_after)
            return  # it exited first: not confirmed
        except TimeoutError:
            pass
        await self.manager(online=False).confirm(COMPONENT)

    async def _keep_staging(self, stop: asyncio.Event) -> None:
        """Check and DOWNLOAD while the app runs (no install: that waits for the next launch)."""
        try:
            await self.manager(online=True, auto_install=False).run_forever(stop, initial_delay=60.0)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("background update check failed")


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s")
    p = argparse.ArgumentParser(prog=COMMAND)
    p.add_argument("--root", type=Path, default=None)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("setup")
    s.add_argument("--from", dest="bundle", required=True, type=Path, help="the unpacked bundle directory")
    s.add_argument("--version", required=True)
    s.add_argument("--desktop-entry", action="store_true")
    sub.add_parser("desktop-entry", help="(re)write the app-menu entry with its icon")
    launch = sub.add_parser("launch")
    launch.add_argument("args", nargs="*")
    for name in ("status", "check", "install", "rollback"):
        sub.add_parser(name)
    a = p.parse_args(argv)
    up = DesktopUpdater(a.root or default_root())
    try:
        if a.cmd == "setup":
            print(f"installed {up.setup(a.bundle, a.version, desktop_entry=a.desktop_entry)}")
            return 0
        if a.cmd == "desktop-entry":
            print(f"wrote {up.write_desktop_entry()}")
            return 0
        if a.cmd == "launch":
            return asyncio.run(up.launch(a.args))
        return asyncio.run(_oneshot(up, a.cmd))
    except UpdateError as exc:
        print(f"error ({exc.code}): {exc}", file=sys.stderr)
        return 1


async def _oneshot(up: DesktopUpdater, cmd: str) -> int:
    mgr = up.manager(online=True, auto_install=False)
    if cmd in ("status", "check"):
        if cmd == "check":
            await mgr.check()
        print(json.dumps(await mgr.status(), indent=2, default=str))
        return 0
    if cmd == "install":
        if await up.installer.current_version() is None:
            return await _first_install(up, mgr)
        await mgr.check()
        cand = next((c for c in mgr.last_result.candidates if c.component_id == COMPONENT), None)
        if cand is None:
            print("already up to date")
            return 0
        await mgr.download(cand)
        res = await mgr.install(cand)
        print(f"{res.version}: {res.status}. It runs the next time you start the app.")
        return 0
    ok = await up.manager(online=False).rollback(COMPONENT, "requested on the command line")
    print("rolled back" if ok else "nothing to roll back to")
    return 0 if ok else 1


async def _first_install(up: DesktopUpdater, mgr: UpdateManager) -> int:
    """Nothing installed yet: install the newest release of the channel through the same signed, verified path as
    an update (``UpdateManager.bootstrap``) and write the menu entry. Without this, ``install`` found no installed
    version to compare with and wrongly answered "already up to date"."""
    channel = up.settings.channel_for(COMPONENT).value
    print(f"the app is not installed in {up.root}: installing the newest {channel} release")
    res = await mgr.bootstrap(COMPONENT)
    if res.status == "rolled_back":
        print(f"{res.version}: could not be activated ({res.detail})", file=sys.stderr)
        return 1
    # Confirm at once: with no earlier version there is nothing to roll back to, and an unconfirmed first install
    # would only block the next `install` ("still awaiting confirmation") until the app had been started.
    await mgr.confirm(COMPONENT)
    entry = up.write_desktop_entry()
    print(f"installed {res.version}. Start it from the app menu (PAI) or `{COMMAND} launch`; menu entry: {entry}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
