"""Policy that denies critical-risk operations and asks approval for high-risk ones."""

from pai.security.authorization.context import AuthorizationContext

from ..models import Policy, PolicyEffect, PolicyResult


class RiskPolicy(Policy):
    def __init__(self) -> None:
        super().__init__("risk-policy", priority=20, evaluator=self.evaluate)

    @staticmethod
    def evaluate(ctx: AuthorizationContext) -> PolicyResult:
        level = getattr(ctx.risk, "level", "low")
        if level == "critical":
            return PolicyResult("risk-policy", PolicyEffect.DENY, "Critical-risk operation blocked")
        if level == "high":
            return PolicyResult(
                "risk-policy", PolicyEffect.APPROVAL_REQUIRED, "High-risk action requires approval", ["human_approval"]
            )
        return PolicyResult("risk-policy", PolicyEffect.NOT_APPLICABLE, "Risk policy did not require intervention")
