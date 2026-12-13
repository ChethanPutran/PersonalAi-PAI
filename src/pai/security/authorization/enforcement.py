"""Turns a non-allow authorization decision into an exception."""

from .decision import AuthorizationDecision


class AuthorizationDenied(PermissionError):
    def __init__(self, decision: AuthorizationDecision) -> None:
        self.decision = decision
        super().__init__(f"Authorization denied: {decision.reason}")


def enforce(decision: AuthorizationDecision) -> None:
    if not decision.allowed:
        raise AuthorizationDenied(decision)
