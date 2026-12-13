"""Process launcher: starts the ``current`` version of a component, restarts it for an update, and rolls back when a
new version cannot stay up.

    pai-update-launcher --root /var/lib/pai/app --component agent -- {current}/bin/pai-agent --serve

* exit code 75 (``EX_RESTART``) from the child  -> start the (new) ``current`` immediately (an update was installed)
* exit code 0                                    -> the child stopped on purpose: so does the launcher
* any other exit                                 -> a crash: restart with backoff
* while an update is unconfirmed, every start of the new version is counted BEFORE it is spawned; after
  ``max_boot_attempts`` unconfirmed starts (or when the confirmation deadline passed) the launcher rolls back and
  starts the previous version instead. This works even when the new version dies at import time, before any of its own
  code could react, which is why it lives outside the application.

Run it as the service's ExecStart (systemd ``Restart=always`` then also covers the launcher itself).
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from types import FrameType

from .installers.slot import SlotInstaller
from .manager import EX_RESTART, LAUNCHER_ENV, UpdateManager
from .models import Artifact
from .settings import UpdateSettings
from .source import FetchedManifest, Progress
from .state import StateStore
from .versioning import Channel

logger = logging.getLogger("pai_update.launcher")


class _NoSource:
    async def fetch_manifest(
        self, channel: Channel, etag: str | None = None
    ) -> FetchedManifest | None:  # the launcher never goes online
        raise RuntimeError("the launcher does not fetch manifests")

    async def download(self, artifact: Artifact, dest: Path, progress: Progress | None = None) -> Path:
        raise RuntimeError("the launcher does not download")


class Launcher:
    def __init__(
        self,
        *,
        installer: SlotInstaller,
        component_id: str,
        command: Sequence[str],
        state_path: Path,
        settings: UpdateSettings | None = None,
        stable_seconds: float = 60.0,
        backoff: Sequence[float] = (1, 2, 5, 10, 30),
    ) -> None:
        self.installer, self.component_id, self.command = installer, component_id, list(command)
        self.state_path = Path(state_path)
        self.settings = settings or UpdateSettings()
        self.stable_seconds, self.backoff = stable_seconds, list(backoff)
        self._child: subprocess.Popen | None = None
        self._stopping = False

    # -- recovery -----------------------------------------------------------------------------------
    def recover(self) -> list[str]:
        """Count this boot of a pending update and roll back if it exceeded its attempts. -> rolled-back components."""
        mgr = UpdateManager(
            settings=self.settings,
            state=StateStore(self.state_path),
            source=_NoSource(),  # type: ignore[arg-type]
            installers={self.component_id: self.installer},
            platform="any",
            arch="any",
            staging_dir=self.state_path.parent / "staging",
        )
        os.environ.pop(LAUNCHER_ENV, None)  # THIS process counts the boot (the child must not)
        report = asyncio.run(mgr.startup())
        return report.rolled_back

    def resolve(self) -> list[str]:
        cur = self.installer.current_path()
        if cur is None:
            raise SystemExit(f"{self.component_id}: nothing is installed at {self.installer.current}")
        return [a.replace("{current}", str(cur)) for a in self.command]

    # -- main loop ----------------------------------------------------------------------------------
    def _on_signal(self, signum: int, _frame: FrameType | None) -> None:
        self._stopping = True
        if self._child and self._child.poll() is None:
            self._child.send_signal(signum)

    def run(self) -> int:
        old = {s: signal.signal(s, self._on_signal) for s in (signal.SIGINT, signal.SIGTERM)}
        streak = 0
        try:
            while not self._stopping:
                rolled = self.recover()
                if rolled:
                    logger.warning("rolled back %s before starting", ", ".join(rolled))
                argv = self.resolve()
                started = time.monotonic()
                self._child = subprocess.Popen(argv, env={**os.environ, LAUNCHER_ENV: "1"})
                logger.info("started %s (pid %d)", " ".join(argv), self._child.pid)
                code = self._child.wait()
                self._child = None
                if self._stopping:
                    return code if code >= 0 else 0
                if code == EX_RESTART:
                    streak = 0
                    continue
                if code == 0:
                    return 0
                streak = 1 if time.monotonic() - started >= self.stable_seconds else streak + 1
                delay = self.backoff[min(streak - 1, len(self.backoff) - 1)]
                logger.error(
                    "%s exited with %s after %.1fs; restarting in %.0fs",
                    self.component_id,
                    code,
                    time.monotonic() - started,
                    delay,
                )
                end = time.monotonic() + delay
                while not self._stopping and time.monotonic() < end:
                    time.sleep(0.1)
            return 0
        finally:
            for s, h in old.items():
                signal.signal(s, h)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="pai-update-launcher", description=__doc__.split("\n\n")[0])
    ap.add_argument("--root", required=True, type=Path, help="install root holding <component>/slots and /current")
    ap.add_argument("--component", required=True)
    ap.add_argument("--state", type=Path, help="update state file (default: <root>/update-state.json)")
    ap.add_argument("--max-boot-attempts", type=int, default=3)
    ap.add_argument("--confirm-timeout", type=int, default=300)
    ap.add_argument("--stable-seconds", type=float, default=60.0)
    ap.add_argument("command", nargs=argparse.REMAINDER, help="-- command {current}/...")
    a = ap.parse_args(argv)
    cmd = a.command[1:] if a.command[:1] == ["--"] else a.command
    if not cmd:
        ap.error("give the command to run after --")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s")
    settings = UpdateSettings(max_boot_attempts=a.max_boot_attempts, confirm_timeout_seconds=a.confirm_timeout)
    return Launcher(
        installer=SlotInstaller(a.root, a.component),
        component_id=a.component,
        command=cmd,
        state_path=a.state or a.root / "update-state.json",
        settings=settings,
        stable_seconds=a.stable_seconds,
    ).run()


if __name__ == "__main__":
    sys.exit(main())
