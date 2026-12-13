"""Classifies the risk of an authorization request from the static registry and the permission declaration."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar

from pai.common.enums.permission import RiskLevel

if TYPE_CHECKING:
    from pai.security.authorization.request import AuthorizationRequest
    from pai.security.permissions.declaration import PermissionDeclaration

    from .registry import RiskRegistry


@dataclass
class RiskAssessment:
    level: RiskLevel
    reasons: list[str]


class RiskClassifier:
    ORDER: ClassVar[dict[str, int]] = {"low": 0, "medium": 1, "high": 2, "critical": 3}

    def __init__(self, registry: RiskRegistry) -> None:
        self.registry = registry

    def classify(self, request: AuthorizationRequest, permission: PermissionDeclaration) -> RiskAssessment:
        # Static registry override wins; otherwise the permission declaration's
        # own risk; unknown permissions are treated as high risk (fail-safe).
        found: RiskLevel | str | None = self.registry.get(request.permission)
        if found is None and request.capability:
            found = self.registry.get(request.capability)
        if found is None:
            found = getattr(permission, "risk", None) or "high"

        level = RiskLevel(found)
        reasons = [f"Permission risk: {level}"]
        if request.action in ("write", "execute", "control"):
            level = RiskLevel(max(level, "high", key=lambda x: self.ORDER[x]))
            reasons.append(f"Action {request.action} raises risk")
        return RiskAssessment(level, reasons)
