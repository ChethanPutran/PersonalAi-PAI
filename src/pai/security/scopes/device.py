"""Scope check for device permissions: the target device must be on the allowlist."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .models import ScopeResult

if TYPE_CHECKING:
    from pai.security.authorization.request import AuthorizationRequest
    from pai.security.permissions.declaration import PermissionDeclaration


class DeviceScope:
    @staticmethod
    def evaluate(request: AuthorizationRequest, permission: PermissionDeclaration) -> ScopeResult:
        device = request.resource.id or request.target_device_id or request.parameters.get("device_id")
        allowed = request.context.get("allowed_devices", [])
        ok = bool(device and device in allowed)
        return ScopeResult(ok, "Device allowed" if ok else "Device is not allowlisted", {"device_id": device})
