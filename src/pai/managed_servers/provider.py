"""The seam between the server lifecycle and whatever actually runs the container.

``ManagedServerService`` only talks to a :class:`ServerProvider`; Docker today, E2B / Daytona / a remote host later,
without touching the service. A provider knows nothing about users, devices or enrollment: it runs a container
described by a :class:`ContainerSpec` and reports what exists.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Dict, Optional, Protocol, runtime_checkable


class ProviderError(RuntimeError):
    """The provider could not do what was asked; the message is safe to show to the owner."""


class ContainerState(StrEnum):
    RUNNING = "running"
    STOPPED = "stopped"        # the container exists but is not running (exited, created, paused...)
    MISSING = "missing"        # no such container


@dataclass(frozen=True)
class ContainerSpec:
    name: str                              # container name (unique, safe characters only)
    volume: str                            # persistent volume for the device's state dir
    image: str
    env: Dict[str, str]                    # includes the enrollment secret: never log it
    cpus: float
    memory_mb: int
    disk_gb: int
    pids: int
    labels: Dict[str, str] = field(default_factory=dict)


@runtime_checkable
class ServerProvider(Protocol):
    name: str

    async def start(self, spec: ContainerSpec) -> None:
        """Create the volume if needed, remove a stale container of the same name, run a fresh one."""

    async def stop(self, container: str) -> None:
        """Stop and remove the container. The volume stays. Idempotent."""

    async def destroy(self, container: str, volume: str) -> None:
        """Remove the container AND the volume. Idempotent."""

    async def state(self, container: str) -> ContainerState: ...

    async def logs(self, container: str, tail: int = 100) -> str: ...
