"""Picks the scope check for a permission (filesystem, network, device, generic) and runs it."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from .device import DeviceScope
from .filesystem import FilesystemScope
from .generic import GenericScope
from .models import ScopeResult
from .network import NetworkScope

if TYPE_CHECKING:
    from pai.security.authorization.request import AuthorizationRequest
    from pai.security.permissions.declaration import PermissionDeclaration

__all__ = ["ScopeEvaluator", "ScopeResult"]


class ScopeEvaluator:
    def evaluate(self, request: AuthorizationRequest, permission: PermissionDeclaration) -> ScopeResult:
        kind = permission.scopes[0] if permission.scopes else "generic"
        evaluators: dict[str, Callable[[AuthorizationRequest, PermissionDeclaration], ScopeResult]] = {
            "filesystem": FilesystemScope.evaluate,
            "network": NetworkScope.evaluate,
            "device": DeviceScope.evaluate,
        }
        evaluator = evaluators.get(kind, GenericScope.evaluate)
        return evaluator(request, permission)
