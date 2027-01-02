"""Plan validation and safety checks."""

from __future__ import annotations

from typing import Any

from loguru import logger

from pai.core.lifecycle import Lifecycle
from pai.orchestration.capability_router import (
    CapabilityRouter,
)
from pai.planning.artifacts import SELECTORS, file_reference_problem
from pai.planning.coverage import coverage_issues
from pai.planning.data_ops import selected_file_problem
from pai.planning.foreach import ForeachLimits, spec_problem
from pai.planning.models import Plan, ScriptCallForm, TaskSpec
from pai.planning.references import RefError, aggregate_problem, find_items, find_refs, is_computed, ref_denied
from pai.planning.script.bound import refused_in_script
from pai.planning.script.prepared import ScriptRunLimits
from pai.planning.script.record import given_steps
from pai_trace.tracer import get_tracer


def is_policy_denial(issue: str) -> bool:
    """A verifier issue that is a rule the plan must not get around, not a mistake worth correcting."""
    low = str(issue).lower()
    return "cannot take values from another task" in low or "must be written in the plan" in low


class PlanVerifier(Lifecycle):
    #: Set by the orchestrator from config (orchestrator.task_references). Off: any reference is an issue.
    task_references = False
    #: Set by the orchestrator (orchestration.task_foreach): off, a step with `foreach` is an issue.
    task_foreach = False
    #: The fan-out caps (security.authorization.foreach_*), set by the app context.
    foreach_limits = ForeachLimits()
    #: The caps on loops in a script (security.authorization.script_*), set by the app context.
    script_limits = ScriptRunLimits()

    def __init__(self, capability_router: CapabilityRouter) -> None:
        self.capability_router = capability_router

    async def initialize(self) -> None:
        if self.capability_router:
            await self.capability_router.initialize()
        logger.info("PlanVerifier initialized")

    async def shutdown(self) -> None:
        if self.capability_router:
            await self.capability_router.shutdown()
        logger.info("PlanVerifier shutdown complete")

    def is_initialized(self) -> bool:
        if self.capability_router:
            return self.capability_router.is_initialized()
        return True

    async def verify(self, plan: Plan) -> dict[str, Any]:
        tracer = get_tracer()

        async with tracer.span(
            "plan_verifier.verify",
            plan_id=plan.id,
            task_count=len(plan.tasks),
        ) as span:
            issues: list[str] = []

            logger.debug(
                "Verifying plan {} ({} tasks)",
                plan.id,
                len(plan.tasks),
            )

            async with tracer.span(
                "plan_verifier.validate_tasks",
                task_count=len(plan.tasks),
            ) as tasks_span:
                task_issues = self._validate_tasks(plan.tasks)
                issues.extend(task_issues)
                tasks_span.set_attribute("issue_count", len(task_issues))

            async with tracer.span(
                "plan_verifier.validate_dependencies",
                task_count=len(plan.tasks),
            ) as dep_span:
                dep_issues = self._validate_dependencies(plan)
                issues.extend(dep_issues)
                dep_span.set_attribute("issue_count", len(dep_issues))

            ref_issues = self._validate_references(plan)
            issues.extend(ref_issues)
            issues.extend(self._validate_foreach(plan))
            issues.extend(self._validate_computed(plan))

            gap_issues = coverage_issues(plan.goal, plan.tasks)
            issues.extend(gap_issues)

            if self.capability_router is not None:
                user_id = (plan.context or {}).get("user_id")
                async with tracer.span(
                    "plan_verifier.validate_capabilities",
                    user_id=user_id,
                    task_count=len(plan.tasks),
                ) as cap_span:
                    cap_issues = await self._validate_capabilities(plan, user_id)
                    issues.extend(cap_issues)
                    cap_span.set_attribute("issue_count", len(cap_issues))

            valid = not issues
            span.set_attribute("valid", valid)
            span.set_attribute("issue_count", len(issues))
            if not valid:
                span.set_attribute("issues", issues)

            if valid:
                logger.info("Plan {} passed verification", plan.id)
            else:
                logger.warning(
                    "Plan {} failed verification: {}",
                    plan.id,
                    issues,
                )

            return {
                "valid": valid,
                "issues": issues,
                "plan_id": plan.id,
            }

    # ------------------------------------------------------------------
    # Task validation
    # ------------------------------------------------------------------

    def _validate_tasks(self, tasks: list[TaskSpec]) -> list[str]:
        issues = []
        ids: set[str] = set()

        for task in tasks:
            if task.id in ids:
                issues.append(f"Duplicate task ID: {task.id}")
            ids.add(task.id)

            if not task.type:
                issues.append(f"Task {task.id} has no type")

            if not task.capability:
                issues.append(f"Task {task.id} has no capability")

        return issues

    # ------------------------------------------------------------------
    # Dependency validation
    # ------------------------------------------------------------------

    def _validate_dependencies(self, plan: Plan) -> list[str]:
        issues = []
        task_ids = {task.id for task in plan.tasks}

        for task in plan.tasks:
            for dependency in task.depends_on:
                if dependency not in task_ids:
                    issues.append(f"Task {task.id} depends on unknown task {dependency}")
                if dependency == task.id:
                    issues.append(f"Task {task.id} depends on itself")
            issues += [f"Task {task.id} waits for unknown task {step}" for step in task.after if step not in task_ids]

        if self._has_cycle(plan):
            issues.append("Plan contains a cyclic dependency")

        return issues

    def _validate_references(self, plan: Plan) -> list[str]:
        """Task references (planning/references.py): the structure of every reference, whoever wrote the plan.

        The planner already rejects bad ones; this also covers plans that reach the scheduler another way."""
        issues: list[str] = []
        ids = {t.id for t in plan.tasks}
        prior = (plan.context or {}).get("prior_tasks") or {}  # steps of earlier stages: label -> capability
        by_id = {t.id: t for t in plan.tasks}

        def capability_of(step: str) -> str | None:
            hit = by_id.get(step)
            return hit.capability if hit is not None else prior.get(step)

        for task in plan.tasks:
            try:
                refs = find_refs(task.parameters)
            except RefError as exc:
                issues.append(f"Task {task.id}: {exc}")
                continue
            # The switch is about references a model writes. Those of a script are written by PAI's compiler (ISS-0541).
            if refs and not self.task_references and task.script is None:
                issues.append(f"Task {task.id}: task references are not enabled")
                continue
            for param, ref in refs.items():
                fans_out = ref.task in by_id and by_id[ref.task].foreach is not None
                if fans_out != (ref.aggregate is not None):
                    issues.append(f"Task {task.id}: {aggregate_problem(param, ref, fans_out)}")
                if ref.task == task.id:
                    issues.append(f"Task {task.id}: {param!r} refers to its own output")
                elif ref.task in prior and ref.task not in ids:
                    pass  # an earlier stage's step: already ran
                elif ref.task not in ids:
                    issues.append(f"Task {task.id}: {param!r} refers to unknown task {ref.task}")
                elif ref.task not in task.depends_on:
                    issues.append(f"Task {task.id}: {param!r} reads {ref.task}, which it does not depend on")
                producer = next((t.capability for t in plan.tasks if t.id == ref.task), None) or prior.get(ref.task)
                why = ref_denied(task.capability, param, producer=producer, pointer=ref.pointer)
                if why:
                    issues.append(f"Task {task.id}: {why}")
                producer_task = by_id.get(ref.task)
                why = (
                    selected_file_problem(
                        producer_task.parameters, capability_of, task.capability or "", param, ref.pointer
                    )
                    if producer in SELECTORS and producer_task is not None
                    else file_reference_problem(producer, task.capability, param, ref.pointer)
                )
                if why:
                    issues.append(f"Task {task.id}: {why}")
        return issues

    def _validate_computed(self, plan: Plan) -> list[str]:
        """Parameters a script works out later: only in a step of a script, and never where a reference is refused."""
        issues: list[str] = []
        loops = sum(1 for task in plan.tasks if task.script is not None and task.script.form is ScriptCallForm.EACH)
        if loops > self.script_limits.max_loops:
            issues.append(f"{loops} tools are called in loops; at most {self.script_limits.max_loops} may be")
        ids = {task.id for task in plan.tasks}
        known = ids | given_steps(plan.metadata)
        for task in plan.tasks:
            waiting = {name for name, value in task.parameters.items() if is_computed(value)}
            if task.script is None:
                if waiting:
                    issues.append(f"Task {task.id}: {min(waiting)!r} is worked out by a script, and there is none")
                continue
            if waiting != task.script.computed.keys():
                issues.append(f"Task {task.id}: its parameters do not fit its call in the script")
            needed = {*task.script.reads, *task.script.decided_by}
            if needed - known:
                issues.append(f"Task {task.id} needs unknown task {min(needed - known)}")
            if needed.difference(task.after, task.depends_on) & ids:
                issues.append(f"Task {task.id} does not wait for every result it needs")
            for name in sorted(waiting):
                why = refused_in_script(task.capability or "", name)
                if why:
                    issues.append(f"Task {task.id}: {why}")
        return issues

    def _validate_foreach(self, plan: Plan) -> list[str]:
        """`foreach` steps and `$item` values (planning/foreach.py, phase A), whoever wrote the plan: enabled, a step that
        may fan out, an earlier step's list it waits for, one level deep, at most `max_per_plan` of them."""
        issues: list[str] = []
        by_id = {t.id: t for t in plan.tasks}
        prior = (plan.context or {}).get("prior_tasks") or {}
        fanouts = [t for t in plan.tasks if t.foreach is not None]
        if fanouts and not (self.task_foreach and self.task_references):
            return [f"Task {t.id}: running a step once per item (foreach) is not enabled" for t in fanouts]
        if len(fanouts) > self.foreach_limits.max_per_plan:
            issues.append(
                f"At most {self.foreach_limits.max_per_plan} steps of one plan may run once per item; this plan has "
                f"{len(fanouts)}"
            )
        for task in plan.tasks:
            try:
                items = find_items(task.parameters)
            except RefError as exc:
                issues.append(f"Task {task.id}: {exc}")
                continue
            source = task.foreach
            if source is None:
                if items:
                    issues.append(f'Task {task.id}: {{"$item": ...}} is only for a step with "foreach"')
                continue
            why = spec_problem(task)
            if why:
                issues.append(f"Task {task.id}: {why}")
            if not items:
                issues.append(f'Task {task.id}: a step with "foreach" takes the item in a parameter ({{"$item": ...}})')
            for param in items:
                why = ref_denied(task.capability, param)
                if why:
                    issues.append(f"Task {task.id}: {why}")
            producer = by_id.get(source.task)
            if source.task == task.id:
                issues.append(f"Task {task.id}: foreach runs over its own output")
            elif producer is None and source.task not in prior:
                issues.append(f"Task {task.id}: foreach names unknown task {source.task}")
            elif producer is not None and source.task not in task.depends_on:
                issues.append(f"Task {task.id}: foreach reads {source.task}, which it does not depend on")
            if producer is not None and producer.foreach is not None:
                issues.append(f"Task {task.id}: foreach over {source.task}, which itself runs once per item")
        return issues

    def _has_cycle(self, plan: Plan) -> bool:
        graph = {task.id: [*task.depends_on, *task.after] for task in plan.tasks}
        visiting: set[str] = set()
        visited: set[str] = set()

        def visit(node: str) -> bool:
            if node in visiting:
                return True
            if node in visited:
                return False
            visiting.add(node)
            for dependency in graph.get(node, []):
                if visit(dependency):
                    return True
            visiting.remove(node)
            visited.add(node)
            return False

        return any(visit(task_id) for task_id in graph)

    # ------------------------------------------------------------------
    # Capability validation — now user-aware
    # ------------------------------------------------------------------

    async def _validate_capabilities(
        self,
        plan: Plan,
        user_id: str | None,
    ) -> list[str]:
        from pai.planning.goal_decomposer import CHAT_CAPABILITY_IDS

        issues: list[str] = []
        router = self.capability_router

        if router is None:
            return issues

        if not user_id:
            logger.warning(
                "PlanVerifier: plan {} has no user_id in context — skipping capability validation",
                plan.id,
            )
            return issues

        for task in plan.tasks:
            capability = task.capability
            if not capability:
                continue

            # Virtual capability, handled by the orchestrator directly
            if capability in CHAT_CAPABILITY_IDS:
                continue

            try:
                targets = await router.resolve(
                    capability=capability,
                    user_id=user_id,
                    preferred_device_id=task.preferred_device,
                )
                if not targets:
                    issues.append(f"Task {task.id}: no routable target for capability '{capability}'")
            except Exception as exc:  # noqa: BLE001 - routing errors are classified just below
                # Import locally to avoid a circular import
                from pai.orchestration.capability_router import (
                    CapabilityNotAvailable,
                )

                if isinstance(exc, CapabilityNotAvailable):
                    issues.append(
                        f"Task {task.id}: capability '{capability}' "
                        f"unavailable ({exc.error.detail.get('stage')}) — "
                        f"{exc.error.reason}"
                    )
                else:
                    logger.exception(
                        "PlanVerifier: capability check failed for {}: {}",
                        capability,
                        exc,
                    )
                    issues.append(f"Task {task.id}: capability check errored: {exc}")

        return issues
