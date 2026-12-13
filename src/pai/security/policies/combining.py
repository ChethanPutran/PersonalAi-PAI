"""Combines the results of all policies into one decision (deny overrides approval overrides allow)."""

from collections.abc import Iterable
from itertools import chain

from ..authorization.decision import DecisionEffect
from .models import PolicyEffect, PolicyResult


class PolicyCombiner:
    def combine(self, results: Iterable[PolicyResult]) -> tuple[DecisionEffect, str, list[str], list[str]]:
        results = list(results)
        denies = [r for r in results if r.effect == PolicyEffect.DENY]
        if denies:
            return DecisionEffect.DENY, "; ".join(r.reason for r in denies), [r.policy_id for r in denies], []
        approvals = [r for r in results if r.effect == PolicyEffect.APPROVAL_REQUIRED]
        if approvals:
            return (
                DecisionEffect.APPROVAL_REQUIRED,
                "; ".join(r.reason for r in approvals),
                [r.policy_id for r in approvals],
                list(chain.from_iterable(r.obligations for r in approvals)),
            )
        allows = [r for r in results if r.effect == PolicyEffect.ALLOW]
        if allows:
            return (
                DecisionEffect.ALLOW,
                "; ".join(r.reason for r in allows),
                [r.policy_id for r in allows],
                list(chain.from_iterable(r.obligations for r in allows)),
            )
        return DecisionEffect.DENY, "No policy allowed this request", ["default-deny"], []
