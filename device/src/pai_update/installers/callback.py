"""Installer whose steps are supplied by the host application: plugin ingestion on the server, the Android
hand-off, anything bespoke. Keeps the manager free of host-specific code."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path

from ..models import Artifact, ComponentRelease
from .base import Installer


class CallbackInstaller(Installer):
    def __init__(
        self,
        *,
        current: Callable[[], Awaitable[str | None]],
        stage: Callable[[ComponentRelease, Artifact, Path | None], Awaitable[None]],
        activate: Callable[[ComponentRelease, str | None], Awaitable[None]],
        rollback: Callable[[str, str], Awaitable[None]],
        health: Callable[[ComponentRelease], Awaitable[bool]] | None = None,
        cleanup: Callable[[set[str]], Awaitable[None]] | None = None,
        needs_download: bool = True,
        requires_restart: bool = False,
    ) -> None:
        self._current, self._stage, self._activate, self._rollback = current, stage, activate, rollback
        self._health, self._cleanup = health, cleanup
        self.needs_download, self.requires_restart = needs_download, requires_restart

    async def current_version(self) -> str | None:
        return await self._current()

    async def stage(self, release: ComponentRelease, artifact: Artifact, file: Path | None) -> None:
        await self._stage(release, artifact, file)

    async def activate(self, release: ComponentRelease, previous: str | None) -> None:
        await self._activate(release, previous)

    async def rollback(self, to_version: str, from_version: str) -> None:
        await self._rollback(to_version, from_version)

    async def health(self, release: ComponentRelease) -> bool:
        return await self._health(release) if self._health else True

    async def cleanup(self, keep: set[str]) -> None:
        if self._cleanup:
            await self._cleanup(keep)
