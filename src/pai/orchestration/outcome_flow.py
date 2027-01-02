"""Checking a finished request against what its steps promised (PAI-ORCH-035; moved here by PAI-ORCH-037 step 4).

``outcome_check.py`` decides in code and ``outcome_judge.py`` asks a small model about the rest. This module feeds them and
records what they said. It never re-runs, re-plans or approves anything.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

from loguru import logger

from pai.orchestration.capability_router import CapabilityRouter
from pai.orchestration.execution_context import ExecutionContext
from pai.orchestration.outcome_check import CheckedBy, OutcomeReport, OutputContract, check_outcome, is_tool_entry
from pai.orchestration.outcome_check import trace_view as outcome_trace_view
from pai.orchestration.outcome_judge import JudgeSkip, OutcomeJudge, apply_judgements, judgeable
from pai.planning.requirements import REQUIREMENTS_METADATA_KEY, requirements_from_record
from pai.plugins.manager import PluginManager
from pai_trace.tracer import get_tracer


class OutcomeHost(Protocol):
    """What the outcome check needs from ``TaskOrchestrator``."""

    capability_router: CapabilityRouter
    plugin_manager: PluginManager
    outcome_check_judge: bool
    outcome_judge: OutcomeJudge

    def _get_id(self, value: Any) -> str: ...


class OutcomeFlow:
    """Runs the outcome check of one request."""

    def __init__(self, host: OutcomeHost) -> None:
        self.host = host

    async def check(
        self,
        plan: Any,
        all_results: list[dict[str, Any]],
        context: ExecutionContext,
        parts: Mapping[str, str] | None = None,
        unplanned: bool = False,
    ) -> OutcomeReport | None:
        """Run the outcome check on the request's results; record it on the plan and in the trace. Bookkeeping: a
        failure here is logged and the request goes on as if the check were off.

        ``parts``: what the script of the plan knows about results that are not everything, by the id of the step.
        ``unplanned``: a later stage could not be planned."""
        tracer = get_tracer()
        async with tracer.span("orchestrator.outcome_check", plan_id=self.host._get_id(plan)) as span:
            try:
                caps = {str(r.get("capability")) for r in all_results if is_tool_entry(r)}
                contracts = await self._contracts(context.user_id, caps) if caps else {}
                # the checklist the planner made (phase C), with the steps that cover each part; none = the plan's steps
                checklist = requirements_from_record(
                    (getattr(plan, "metadata", None) or {}).get(REQUIREMENTS_METADATA_KEY)
                )
                report = check_outcome(all_results, contracts, checklist, parts, unplanned)
            except Exception as exc:  # noqa: BLE001 - boundary: never fails the request
                logger.warning("outcome check of plan {} failed: {}", self.host._get_id(plan), exc)
                span.set_error(f"outcome_check_failed: {exc}")
                return None
            report = await self._judge(plan, report, all_results, span)
            span.set_attribute("by", "code+judge" if any(v.by is CheckedBy.JUDGE for v in report.verdicts) else "code")
            span.set_attribute("implicit", report.implicit)
            span.set_attribute("goal_met", report.goal_met.value)
            span.set_attribute("verdicts", outcome_trace_view(report))
            span.set_attribute("not_done", [v.requirement for v in report.not_done()])
            if isinstance(getattr(plan, "metadata", None), dict):
                plan.metadata["outcome"] = {"goal_met": report.goal_met.value, "verdicts": outcome_trace_view(report)}
            return report

    async def _judge(
        self, plan: Any, report: OutcomeReport, all_results: list[dict[str, Any]], span: Any
    ) -> OutcomeReport:
        """Phase D: a small model judges what the code could not (``unchecked`` parts). Never fails the request: any
        problem leaves the report as the code made it."""
        if not getattr(self.host, "outcome_check_judge", False) or not judgeable(report):
            return report
        try:
            result = await self.host.outcome_judge.judge(str(getattr(plan, "goal", "") or ""), report, all_results)
        except Exception as exc:  # noqa: BLE001 - boundary: the judge is an extra, never a requirement
            logger.warning("outcome judge failed: {}", exc)
            span.set_attribute("judge", f"skipped:{JudgeSkip.ERROR.value}")
            return report
        span.set_attribute("judge", "ok" if result.ok else f"skipped:{(result.skipped or JudgeSkip.ERROR).value}")
        span.set_attribute("judge_asked", result.asked)
        span.set_attribute("judge_ms", round(result.elapsed_ms, 1))
        if not result.ok:
            return report
        span.set_attribute("judge_verdicts", [j.model_dump(mode="json") for j in result.judgements])
        return apply_judgements(report, result.judgements)

    async def _contracts(self, user_id: str, capabilities: set[str]) -> dict[str, OutputContract]:
        """What each capability declares about its result (shape, and side effects where a manifest says), for the
        outcome check. Unknown or unreadable = no contract (its steps stay ``unchecked``)."""
        shapes: dict[str, Any] = {}
        router = getattr(self.host, "capability_router", None)
        if router is not None and capabilities:
            try:
                entries = await router.describe_capabilities_with_schema(user_id)
                shapes = {c: (entries.get(c) or {}).get("output") for c in capabilities}
            except Exception as exc:  # noqa: BLE001 - boundary: the check degrades to "unchecked", the request goes on
                logger.warning("outcome check: capability contracts unavailable: {}", exc)
        side_effects = self._side_effects(capabilities)
        return {
            c: OutputContract(
                output=shapes.get(c) if isinstance(shapes.get(c), dict) else None, side_effects=side_effects.get(c)
            )
            for c in capabilities
        }

    def _side_effects(self, capabilities: set[str]) -> dict[str, str]:
        """capability id -> the ``sideEffects`` a known manifest declares for it (only for ``capabilities``)."""
        out: dict[str, str] = {}
        pm = getattr(self.host, "plugin_manager", None)
        if pm is None or not capabilities:
            return out
        try:
            catalog = list(pm.get_catalog())
        except Exception as exc:  # noqa: BLE001
            logger.debug("outcome check: plugin catalog unreadable: {}", exc)
            return out
        for info in catalog:
            try:
                manifest = pm.get_manifest(info.id)
                for cap in getattr(manifest, "capabilities", None) or []:
                    declared = getattr(cap, "sideEffects", None)
                    if cap.id in capabilities and declared and cap.id not in out:
                        out[cap.id] = str(declared)
            except Exception as exc:  # noqa: BLE001
                logger.debug("outcome check: manifest of {} unreadable: {}", getattr(info, "id", "?"), exc)
        return out
