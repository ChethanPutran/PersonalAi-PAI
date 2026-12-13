"""Scope types: the policy scope levels and the result of a scope check."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class PolicyScope(StrEnum):
    GLOBAL = "global"
    USER = "user"
    PLUGIN = "plugin"
    DEVICE = "device"
    SESSION = "session"
    TASK = "task"


@dataclass
class ScopeResult:
    allowed: bool
    reason: str
    effective_scope: dict[str, Any]
