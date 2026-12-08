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

    async def sandbox(self) -> Optional[str]:
        """The sandbox runtime containers really run under (for example ``runsc``), verified against what the
        container engine has installed; None when they run under the engine's default runtime."""


class UnconfiguredProvider:
    """Stands in when the feature is switched on without a usable provider (for example no provisioner secret):
    every action fails with a message that says what to set, and nothing is reported as running."""
    name = "docker"

    def __init__(self, reason: str = "Cloud servers are not set up on this PAI yet (PAI_PROVISIONER_TOKEN is missing).") -> None:
        self._reason = reason

    async def start(self, spec: ContainerSpec) -> None:
        raise ProviderError(self._reason)

    async def stop(self, container: str) -> None:
        raise ProviderError(self._reason)

    async def destroy(self, container: str, volume: str) -> None:
        raise ProviderError(self._reason)

    async def state(self, container: str) -> ContainerState:
        raise ProviderError(self._reason)              # unknown, not "missing": reconcile must not rewrite records

    async def logs(self, container: str, tail: int = 100) -> str:
        raise ProviderError(self._reason)

    async def sandbox(self) -> Optional[str]:
        return None
