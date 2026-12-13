"""Scope check for permissions without a specific scope: always accepted."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .models import ScopeResult

if TYPE_CHECKING:
    from pai.security.authorization.request import AuthorizationRequest
    from pai.security.permissions.declaration import PermissionDeclaration


class GenericScope:
    @staticmethod
    def evaluate(request: AuthorizationRequest, permission: PermissionDeclaration) -> ScopeResult:
        return ScopeResult(True, "Generic scope accepted", {})
