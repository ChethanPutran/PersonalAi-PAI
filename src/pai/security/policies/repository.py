"""The set of active policies and the built-in policy stack."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from .builtin.approval_policy import ApprovalPolicy
from .builtin.default_deny import DefaultDenyPolicy
from .builtin.origin_policy import OriginPolicy
from .builtin.risk_policy import RiskPolicy
from .builtin.role_policy import RolePolicy
from .builtin.system_restrictions import SystemRestrictionsPolicy
from .models import Policy
from .rules import RulePolicy


class PolicyRepository:
    def __init__(self, policies: Iterable[Policy] | None = None) -> None:
        self._policies = list(policies or [])

    def add(self, policy: Policy) -> None:
        self._policies.append(policy)

    def all(self) -> list[Policy]:
        return sorted((p for p in self._policies if p.enabled), key=lambda p: p.priority)

    @classmethod
    def with_builtins(
        cls,
        *,
        role_permissions: Mapping[str, set[str]] | None = None,
        default_role: str = "user",
        rules: Iterable[dict[str, Any]] | None = None,
        origin_policy: bool = True,
        always_approve: Iterable[tuple[str, str]] | None = None,
    ) -> PolicyRepository:
        """Builtins + optional RBAC (``role_permissions``) + declarative ``rules`` (dicts).

        ``always_approve``: the (resource, action) pairs that can never be remembered (None = the strict
        default); see ``ApprovalPolicy.always_approve_for``."""
        policies: list[Policy] = [
            SystemRestrictionsPolicy(),
            RiskPolicy(),
            ApprovalPolicy(always_approve),
            DefaultDenyPolicy(),
        ]
        if origin_policy:
            policies.append(OriginPolicy())
        if role_permissions is not None:
            policies.append(RolePolicy(role_permissions, default_role))
        policies.extend(RulePolicy(r) for r in (rules or []))
        return cls(policies)
