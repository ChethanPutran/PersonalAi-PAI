"""PAI-managed cloud server: one container per user running ``pai-device`` (see README.md).

Names are loaded lazily so the provisioner sidecar can import ``pai.managed_servers.provisioner`` without pulling in
the database and the rest of the backend."""

from typing import Any

__all__ = [
    "ContainerSpec",
    "ContainerState",
    "ManagedServerError",
    "ManagedServerService",
    "ProviderError",
    "ServerProvider",
    "ServerSwitches",
]

_SOURCES = {
    "ContainerSpec": "provider",
    "ContainerState": "provider",
    "ProviderError": "provider",
    "ServerProvider": "provider",
    "ManagedServerError": "service",
    "ManagedServerService": "service",
    "ServerSwitches": "service",
}


def __getattr__(name: str) -> Any:
    if name in _SOURCES:
        import importlib

        return getattr(importlib.import_module(f".{_SOURCES[name]}", __name__), name)
    raise AttributeError(name)
