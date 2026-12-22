"""Policy with the hard denies that no consent can override."""

from typing import ClassVar

from pai.security.authorization.context import AuthorizationContext

from ..models import Policy, PolicyEffect, PolicyResult


class SystemRestrictionsPolicy(Policy):
    """Hard denies that no consent can override.

    Shell execution used to be here. It is now a HIGH-risk action that is asked about every time
    (or once per session, bound to the exact command), see ``consent.binding.BOUND_PARAMETERS``.
    Add resources/actions here (or load from config) to extend.
    """

    # Empty on purpose: the old names (system.shutdown, system.format, security.disable) are not registrable permissions,
    # so they never matched. CRITICAL-risk actions are hard-denied by the risk registry instead (ISS-0012).
    BLOCKED: ClassVar[set[str]] = set()
    # (resource-type, action) pairs that are always denied.
    BLOCKED_RESOURCE_ACTIONS: ClassVar[set[tuple[str, str]]] = set()

    def __init__(self) -> None:
        super().__init__("system-restrictions", priority=0, evaluator=self.evaluate)

    @classmethod
    def evaluate(cls, ctx: AuthorizationContext) -> PolicyResult:
        req = ctx.request
        resource_type = req.permission.split(".", 1)[0]
        if (
            req.action in cls.BLOCKED
            or req.permission in cls.BLOCKED
            or (resource_type, req.action) in cls.BLOCKED_RESOURCE_ACTIONS
        ):
            return PolicyResult("system-restrictions", PolicyEffect.DENY, "Operation is blocked by system restrictions")
        return PolicyResult("system-restrictions", PolicyEffect.NOT_APPLICABLE, "No system restriction matched")
