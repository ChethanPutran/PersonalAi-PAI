"""Python adapter for the plugin contract. See ../CONTRACT.md (the source of truth)."""
from abc import ABC, abstractmethod
from typing import Any

INTERFACE_VERSION = 1


def ok(**fields: Any) -> dict:
    return {"ok": True, **fields}


def error(code: str, message: str, hint: str | None = None) -> dict:
    out: dict = {"ok": False, "error": code, "message": message}
    if hint:
        out["hint"] = hint
    return out


class Plugin(ABC):
    def __init__(self, config: dict): ...

    def attach(self, context: Any) -> None:
        """Optional: host context, injected before any invoke."""

    def describe(self) -> dict:
        """Optional self-description; the manifest is authoritative."""
        return {"name": type(self).__name__, "capabilities": [], "permissions": []}

    @abstractmethod
    def invoke(self, capability: str, parameters: dict) -> dict:
        """Return ok(...) or error(...). Unknown capability -> error("unknown_capability", ...)."""

    def request_permissions(self, permissions: list[str]) -> dict:
        """Optional. Default: everything granted (hosts normally own permission prompts)."""
        return ok(granted=list(permissions))

    @abstractmethod
    def shutdown(self) -> None: ...
