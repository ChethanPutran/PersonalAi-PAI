"""The authorization pipeline: permission, scope, risk, consent, policies, then a token."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pai.observability.tracer import get_tracer

from .context import AuthorizationContext
from .decision import AuthorizationDecision, DecisionEffect
from .evaluator import AuthorizationEvaluator
from .request import AuthorizationRequest

if TYPE_CHECKING:
    from pai.security.audit.logger import AuditLogger
    from pai.security.consent.manager import ConsentManager
    from pai.security.permissions.validator import PermissionValidator
    from pai.security.policies.combining import PolicyCombiner
    from pai.security.policies.evaluator import PolicyEvaluator
    from pai.security.risk.classifier import RiskClassifier
    from pai.security.scopes.evaluator import ScopeEvaluator


class AuthorizationManager:
    def __init__(
        self,
        permission_validator: PermissionValidator,
        policy_evaluator: PolicyEvaluator,
        combiner: PolicyCombiner,
        consent_manager: ConsentManager,
        scope_evaluator: ScopeEvaluator,
        risk_classifier: RiskClassifier,
        audit_logger: AuditLogger,
        token_issuer: Any,
    ) -> None:
        self.permission_validator = permission_validator
        self.policy_evaluator = policy_evaluator
        self.combiner = combiner
        self.consent_manager = consent_manager
        self.scope_evaluator = scope_evaluator
        self.risk_classifier = risk_classifier
        self.audit_logger = audit_logger
        self.token_issuer = token_issuer

    async def authorize(
        self,
        request: AuthorizationRequest,
        ctx: AuthorizationContext,
        *,
        dry_run: bool = False,
    ) -> AuthorizationDecision:
        """``dry_run=True`` evaluates everything (scope, risk, consent, policies) but writes no
        audit event and issues no token — for "would this need approval?" questions."""

        def _log(decision: AuthorizationDecision) -> None:
            if not dry_run:
                self.audit_logger.log(request, decision)

        tracer = get_tracer()
        async with tracer.span(
            "authz.authorize",
            user_id=request.user_id,
            capability=request.capability,
            device_id=request.device_id,
            plugin_id=request.plugin_id,
        ) as _span:
            try:
                permission = self.permission_validator.validate(request.permission, request.plugin_id, request.action)
                ctx.permission = permission
                ctx.scope_result = self.scope_evaluator.evaluate(request, permission)
                if not ctx.scope_result.allowed:
                    decision = AuthorizationEvaluator.build_decision(ctx, DecisionEffect.DENY, ctx.scope_result.reason)
                    _log(decision)
                    return decision
                ctx.risk = self.risk_classifier.classify(request, permission)
                # check_with_grants = the legacy permission-level record, then any standing
                # (session / always, parameter-bound) grant that covers this exact call.
                ctx.consent = await self.consent_manager.check_with_grants(
                    request,
                    permission,
                    manifest_requires_confirmation=ctx.manifest.requires_confirmation,
                )
                ctx.policy_results = self.policy_evaluator.evaluate(ctx)
                effect, reason, policy_ids, obligations = self.combiner.combine(ctx.policy_results)
                # Explicit user approval resolves APPROVAL_REQUIRED, never DENY.
                if effect == DecisionEffect.APPROVAL_REQUIRED and ctx.manifest.approved:
                    effect, reason = DecisionEffect.ALLOW, f"Approved by user ({reason})"
                decision = AuthorizationEvaluator.build_decision(ctx, effect, reason, policy_ids, obligations)
                decision.confirmation_reason = ctx.manifest.confirmation_reason
                if decision.allowed:
                    decision.consent_grant_id = getattr(ctx.consent, "grant_id", None)
                if decision.allowed and not dry_run:
                    decision.token = self.token_issuer.issue(request, permission, ctx.scope_result, ctx.risk)
                _log(decision)
                return decision
            except Exception as exc:  # noqa: BLE001 - security boundary, fails closed: any error is a DENY
                decision = AuthorizationEvaluator.build_decision(
                    ctx, DecisionEffect.DENY, f"Security evaluation error: {exc}"
                )
                _log(decision)
                return decision
