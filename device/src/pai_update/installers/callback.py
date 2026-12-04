"""Installer whose steps are supplied by the host application: plugin ingestion on the server, the Android
hand-off, anything bespoke. Keeps the manager free of host-specific code."""
from __future__ import annotations

from pathlib import Path
from typing import Awaitable, Callable, Optional, Set

from ..models import Artifact, ComponentRelease
from .base import Installer


class CallbackInstaller(Installer):
    def __init__(
        self,
        *,
        current: Callable[[], Awaitable[Optional[str]]],
        stage: Callable[[ComponentRelease, Artifact, Optional[Path]], Awaitable[None]],
        activate: Callable[[ComponentRelease, Optional[str]], Awaitable[None]],
        rollback: Callable[[str, str], Awaitable[None]],
        health: Optional[Callable[[ComponentRelease], Awaitable[bool]]] = None,
        cleanup: Optional[Callable[[Set[str]], Awaitable[None]]] = None,
        needs_download: bool = True,
        requires_restart: bool = False,
    ) -> None:
        self._current, self._stage, self._activate, self._rollback = current, stage, activate, rollback
        self._health, self._cleanup = health, cleanup
        self.needs_download, self.requires_restart = needs_download, requires_restart

    async def current_version(self) -> Optional[str]:
        return await self._current()

    async def stage(self, release, artifact, file) -> None:
        await self._stage(release, artifact, file)

    async def activate(self, release, previous) -> None:
        await self._activate(release, previous)

    async def rollback(self, to_version, from_version) -> None:
        await self._rollback(to_version, from_version)

    async def health(self, release) -> bool:
        return await self._health(release) if self._health else True

    async def cleanup(self, keep) -> None:
        if self._cleanup:
            await self._cleanup(keep)
