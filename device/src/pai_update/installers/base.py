"""Installer contract.

An installer makes a new version available SIDE BY SIDE with the running one (``stage``), switches to it atomically
(``activate``) and can switch back (``rollback``). Nothing in ``stage`` changes what is running, so a failed download,
unpack or smoke test leaves the system exactly as it was.
"""

from __future__ import annotations

import asyncio
import os
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from pathlib import Path

from ..errors import InstallError
from ..models import Artifact, ComponentRelease


async def run_command(
    argv: Sequence[str],
    *,
    timeout: float = 600,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[int, str]:
    """Run a command (never through a shell). -> (returncode, combined output)."""
    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=str(cwd) if cwd else None,
        env={**os.environ, **(env or {})},
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError as exc:
        proc.kill()
        await proc.wait()
        raise InstallError(f"command timed out after {timeout:.0f}s: {argv[0]}") from exc
    return proc.returncode or 0, out.decode(errors="replace")


class Installer(ABC):
    #: the artifact must be downloaded by the manager (False: the installer fetches it itself, e.g. docker pull)
    needs_download: bool = True
    #: activating only takes effect after a process restart
    requires_restart: bool = True

    @abstractmethod
    async def current_version(self) -> str | None:
        """The version that is active right now, or None."""

    @abstractmethod
    async def stage(self, release: ComponentRelease, artifact: Artifact, file: Path | None) -> None:
        """Prepare ``release`` next to the active version. Must not change what is running."""

    @abstractmethod
    async def activate(self, release: ComponentRelease, previous: str | None) -> None:
        """Atomically make the staged version the active one."""

    @abstractmethod
    async def rollback(self, to_version: str, from_version: str) -> None:
        """Make ``to_version`` (still on disk) the active version again."""

    async def health(self, release: ComponentRelease) -> bool:
        """For installers that need no restart: is the new version working? (Others are confirmed by the app.)"""
        return True

    async def cleanup(self, keep: set[str]) -> None:
        """Delete everything except the versions in ``keep``."""
        return None
