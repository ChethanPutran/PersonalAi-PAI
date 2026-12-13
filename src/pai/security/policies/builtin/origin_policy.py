"""Policy that asks for approval for sensitive actions not started directly by a user."""

from pai.common.enums.permission import Origin
from pai.security.authorization.context import AuthorizationContext

from ..models import Policy, PolicyEffect, PolicyResult

SENSITIVE_ACTIONS = {"write", "create", "update", "delete", "execute", "control", "share", "manage"}


class OriginPolicy(Policy):
    """Autonomous / scheduled requests are not a user's tap.

    A sensitive action with no user in the loop (agent-autonomous, scheduled,
    plugin-initiated) needs explicit approval; ``user_direct`` is unaffected.
    """

    def __init__(self) -> None:
        super().__init__("origin-policy", priority=25, evaluator=self.evaluate)

    @staticmethod
    def evaluate(ctx: AuthorizationContext) -> PolicyResult:
        req = ctx.request
        if req.origin != Origin.USER_DIRECT and req.action.value in SENSITIVE_ACTIONS:
            return PolicyResult(
                "origin-policy",
                PolicyEffect.APPROVAL_REQUIRED,
                f"'{req.action.value}' initiated by {req.origin.value} needs approval",
                ["human_approval"],
            )
        return PolicyResult("origin-policy", PolicyEffect.NOT_APPLICABLE, "Origin is acceptable")
