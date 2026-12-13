"""Runs every enabled policy against a request; a policy that raises counts as a DENY."""

from typing import Any

from .models import PolicyEffect, PolicyResult
from .repository import PolicyRepository


class PolicyEvaluator:
    def __init__(self, repository: PolicyRepository) -> None:
        self.repository = repository

    def evaluate(self, context: Any) -> list[PolicyResult]:
        results: list[PolicyResult] = []
        for policy in self.repository.all():
            try:
                result = policy.evaluator(context)
                if result is not None:
                    results.append(result)
            except Exception as exc:  # noqa: BLE001 - security boundary, fails closed: a broken policy is a DENY
                results.append(PolicyResult(policy.policy_id, PolicyEffect.DENY, f"Policy error: {exc}"))
        return results
