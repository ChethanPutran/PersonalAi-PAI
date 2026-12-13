"""Policy types: the effect and result of one policy and the base policy class."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pai.security.authorization.context import AuthorizationContext


class PolicyEffect(StrEnum):
    ALLOW = "allow"
    DENY = "deny"
    APPROVAL_REQUIRED = "approval_required"
    NOT_APPLICABLE = "not_applicable"


@dataclass
class PolicyResult:
    policy_id: str
    effect: PolicyEffect
    reason: str
    obligations: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class Policy:
    """
    Base security policy.

    A policy should answer:

        Is this operation allowed?

    It should NOT execute the operation.
    """

    policy_id: str
    priority: int = 100
    enabled: bool = True
    evaluator: Any = None

    def evaluate(self, ctx: AuthorizationContext) -> PolicyResult | None:
        raise NotImplementedError
