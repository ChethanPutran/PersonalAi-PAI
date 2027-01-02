"""High-level planning engine."""

from __future__ import annotations

import asyncio
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from loguru import logger

from pai.common.enums.planning import PlanLanguage
from pai.common.enums.task import TaskType
from pai.core.lifecycle import Lifecycle
from pai.llm.router import LLMRouter
from pai.memory.manager import MemoryManager
from pai.observability.views import plan_view
from pai.orchestration.capability_router import CapabilityRouter
from pai.planning.artifacts import LISTING_AS_FILES
from pai.planning.checklist import ChecklistResult, ChecklistWriter
from pai.planning.coverage import (
    coverage_issues,
    cross_device_copy_issues,
    device_issues,
    device_param_issues,
    missing_device_kind,
    redundant_listing_issues,
    unmet_requests,
)
from pai.planning.device_hint import KINDS
from pai.planning.errors import NoScriptError
from pai.planning.goal_decomposer import (
    CHAT_ASK_CAPABILITY_ID,
    CHAT_CAPABILITY_ID,
    CHAT_CAPABILITY_IDS,
    DeviceCannotDo,
    GoalDecomposer,
    PlanValidationError,
    StageFirstSuggested,
)
from pai.planning.held_events import HELD_PLANNER_EVENTS, HeldEvents
from pai.planning.lessons import classify
from pai.planning.missing_tools import MissingToolsError, files_by_device, missing_files_message, needs_files
from pai.planning.models import (
    Plan,
    PlanStatus,
    TaskSpec,
)
from pai.planning.plan_critic import CriticResult, CriticSkip, PlanCritic, is_checkable
from pai.planning.plan_links import link_final_reply, link_made_files
from pai.planning.plan_verifier import PlanVerifier, is_policy_denial
from pai.planning.requirements import (
    REQUIREMENTS_BLOCK_CONTEXT_KEY,
    REQUIREMENTS_CONTEXT_KEY,
    REQUIREMENTS_METADATA_KEY,
    ChecklistSource,
    Requirement,
    RequirementMapping,
    SkipReason,
    checklist_view,
    is_single_part,
    map_requirements,
    render_checklist,
    requirements_from_record,
    requirements_record,
)
from pai.planning.script.history import ScriptSoFar
from pai.planning.script.planner import ScriptPlanner
from pai.planning.stage_first import probe_problems, stage_first_feedback
from pai.planning.staging import CONTINUE_CAPABILITY_ID, EXPAND_CONTEXT_KEY, continue_offered, has_continue
from pai.planning.strategies.outline import Outline, OutlineRevision
from pai.planning.strategies.outline_planner import OutlinePlanner
from pai.prompts.tracker import PromptVersionTracker
from pai.security.guards.llm_guard import BOUNDARY_ESCAPE_RE, BOUNDARY_REPLACEMENT, PromptGuard
from pai.storage.repositories.chat import ChatRepository
from pai_bus import EventBus
from pai_prompts.registry import PromptRegistry
from pai_trace.tracer import Tracer, get_tracer, set_attribute_once

#: Most model calls a request may spend correcting its plan (validation errors, verifier issues, coverage gaps together).
MAX_REPLANS = 2
FILE_FROM_TEXT = "names a file, so it takes a file from an earlier task"  # artifacts.file_reference_problem


def _is_reference_denial(issue: str) -> bool:
    """transfer.* given a value from another task. The model can fix it by writing the path in the plan (save with
    files.write, send that path), which is what the rule asks for. Other denials (shell, input, schedules ...) stay
    final: a plan that tries them again would only be looking for a way around the rule."""
    low = str(issue).lower()
    return "cannot take values from another task" in low and " transfer." in f" {low}"


#: Said once, with the rejected plan's issues, when a reference was refused (trace a701556a: artifact.create, then
#: transfer.send with a reference to it, was rejected and never corrected).
REFERENCE_DENIED_HINT = (
    "A step that moves or runs something takes only values written in the plan. To send a file to a device: save it "
    "with files.write at a path you write (for several results, one files.write per result with append: true), then "
    "transfer.send with that same written path and to_device. (A artifact.create file may be sent: transfer.send path = the whole "
    "artifact.create result as a reference, to_device written.) transfer.send takes no other reference."
)


class Planner(Lifecycle):
    # Class-level default so a Planner built without `__init__` (tests use `__new__`) reads the flag as off.
    requirement_checklist: bool = False
    plan_check_llm: bool = False
    plan_language: PlanLanguage = PlanLanguage.JSON
    plan_language_fallback: bool = True
    script_changing_loops: bool = False
    script_schedules: bool = False

    def __init__(
        self,
        event_bus: EventBus,
        llm_router: LLMRouter,
        capability_router: CapabilityRouter,
        memory_manager: MemoryManager,
        chat_repo: ChatRepository,
        prompt_registry: PromptRegistry,
        prompt_tracker: PromptVersionTracker,
        prompt_guard: PromptGuard,
    ) -> None:
        self._event_bus = event_bus
        self.llm = llm_router
        if self.llm is None:
            raise ValueError("Planner requires an LLM provider")

        self.goal_decomposer = GoalDecomposer(
            self.llm,
            capability_router=capability_router,
            memory_manager=memory_manager,
            chat_repo=chat_repo,
            prompt_registry=prompt_registry,
            prompt_tracker=prompt_tracker,
            prompt_guard=prompt_guard,
        )
        self.verifier = PlanVerifier(capability_router=capability_router)
        # A plan written as a script (PAI-ORCH-042), used while `plan_language` is `script`.
        self.script_planner = ScriptPlanner(self.goal_decomposer, self.verifier)
        # The outline and revise calls of the hierarchical strategy (PAI-ORCH-031); the steps of an outline are planned
        # by `create_plan` itself (with EXPAND_CONTEXT_KEY in the context), so they pass the same checks.
        self.outline_planner = OutlinePlanner(self.goal_decomposer)
        # The requirement checklist of a multi-part goal (PAI-ORCH-035 phase C): the orchestrator switches it on from
        # `orchestration.requirement_checklist` (off by default). The call runs beside the first planner call.
        self.requirement_checklist = False
        # The plan check (PAI-ORCH-035): a small model names problems from a closed list; code words the correction.
        # Switched on from `orchestration.plan_check_llm` (off by default), multi-part goals only.
        self.plan_check_llm = False
        self.plan_critic = PlanCritic(self.llm, prompt_registry, prompt_guard)
        self.checklist_writer = ChecklistWriter(self.llm, prompt_registry, prompt_guard, chat_repo=chat_repo)
        self._checklist_jobs: set[asyncio.Task[ChecklistResult]] = set()
        self._initialized = False

    async def initialize(self) -> None:
        await self.goal_decomposer.initialize()
        await self.outline_planner.initialize()
        if self.requirement_checklist:
            self.checklist_writer.check_prompt()
        if self.plan_check_llm:
            self.plan_critic.check_prompt()
        self._initialized = True
        logger.info("Planner initialized")

    async def shutdown(self) -> None:
        for job in list(self._checklist_jobs):
            job.cancel()
        if self._checklist_jobs:
            await asyncio.gather(*self._checklist_jobs, return_exceptions=True)
        await self.goal_decomposer.shutdown()
        self._initialized = False
        logger.info("Planner shutdown complete")

    def is_initialized(self) -> bool:
        return self._initialized

    async def create_outline(self, goal: str, context: dict[str, Any], *, max_steps: int) -> Outline:
        """The first outline of a goal (hierarchical strategy). Raises ``OutlineError`` for an unusable answer."""
        return await self.outline_planner.create_outline(goal, context, max_steps=max_steps)

    async def revise_outline(
        self, goal: str, context: dict[str, Any], outline: Outline, results_text: str, *, max_steps: int
    ) -> OutlineRevision:
        """Ask once whether the steps of ``outline`` that have not started still hold."""
        return await self.outline_planner.revise_outline(goal, context, outline, results_text, max_steps=max_steps)

    async def output_shapes(self, user_id: str | None) -> dict[str, dict[str, Any]]:
        """capability id -> its declared result shape (``outputSchema`` / built-in ``output``), where one is declared."""
        router = getattr(self.goal_decomposer, "capability_router", None)
        if router is None or not user_id:
            return {}
        entries = await router.describe_capabilities_with_schema(user_id)
        return {cid: e["output"] for cid, e in entries.items() if isinstance(e.get("output"), dict)}

    async def get_status(self, *, user_id: str | None = None) -> dict[str, Any]:
        return {
            "initialized": self._initialized,
        }

    def chat_only_plan(self, goal: str, context: dict[str, Any] | None = None) -> Plan:
        """A one-task plan (``chat.reply``) without calling the planner LLM: for turns the fast router
        decided are plain conversation. It is exactly the plan the planner would have returned."""
        from pai.planning.goal_decomposer import _CHAT_CAPABILITY_SPEC, CHAT_CAPABILITY_ID, GoalDecomposer

        task = TaskSpec(
            id="task_1",
            type=GoalDecomposer._manifest_task_type(dict(_CHAT_CAPABILITY_SPEC)),
            capability=CHAT_CAPABILITY_ID,
            parameters={"tone": "friendly"},
        )
        plan = Plan(
            id=f"plan_{uuid.uuid4().hex[:12]}",
            goal=goal,
            tasks=[task],
            context=context or {},
            metadata={"planner": "fast_chat"},
        )
        plan.status = PlanStatus.VERIFIED
        return plan

    async def create_plan(
        self,
        goal: str,
        context: dict[str, Any] | None = None,
    ) -> Plan:
        if not goal or not goal.strip():
            raise ValueError("Goal cannot be empty")

        context = context or {}
        tracer = get_tracer()
        # Planning ONE step of an outline (hierarchical strategy): the goal-coverage checks look at that step's own
        # words, not at the whole goal (a step that only searches must not be told it forgot to save the note).
        expanding = bool(context.get(EXPAND_CONTEXT_KEY))
        check_goal = str(context.get(EXPAND_CONTEXT_KEY)) if expanding else goal

        async with tracer.span(
            "planner.create_plan_internal",
            goal=goal[:200],
        ) as span:
            logger.info("Creating plan for goal: {}", goal)

            if self.plan_language is PlanLanguage.SCRIPT and ScriptPlanner.can_plan(context):
                scripted = await self._plan_as_script(goal, context, span)
                if scripted is not None:
                    return scripted

            replans = 0  # model calls spent correcting a plan; capped at MAX_REPLANS in total
            asked = False
            file_hints = 0  # corrections spent on a path-from-text mistake (one hint, then the question)
            feedback: list[str] = []
            corrections: list[str] = []  # every checker message that led to a re-plan (pitfalls, see lessons.py)
            # Try one stage before asking (PAI-ORCH-034 4.5): the question a stage-first attempt replaces. Set = that
            # attempt is being made (at most once per request); it is asked if the attempt fails in any way.
            fallback: Plan | None = None
            can_stage = continue_offered(context, bool(getattr(self.goal_decomposer, "staged_planning", False)))
            # PAI-ORCH-035 phase C: the checklist is written beside the first planner call (no added latency)
            carried, checklist_job = self._start_checklist(goal, context, expanding, span)
            while True:
                try:
                    plan, verification = await self._plan_and_verify(
                        goal,
                        {**context, "plan_feedback": feedback} if feedback else context,
                        tracer,
                        span,
                        show_all=False,
                    )
                    if feedback:
                        plan.context = context
                    break
                except DeviceCannotDo as exc:
                    # The user named a device that cannot do the step. Planning again would move it elsewhere (and cost
                    # another model call): ask instead, with the devices that can as options.
                    span.set_attribute("device_cannot_do", str(exc)[:300])
                    logger.info("Plan needs a device that cannot do it ({}); asking the user", exc)
                    plan, verification, asked = (
                        self._question_plan(goal, context, exc),
                        {"valid": True, "issues": []},
                        True,
                    )
                    break
                except PlanValidationError as exc:
                    if fallback is not None:
                        # The stage-first attempt broke a rule too: ask, as before it existed.
                        span.set_attribute("stage_first", f"asked: {str(exc)[:200]}")
                        plan, verification, asked = fallback, {"valid": True, "issues": []}, True
                        break
                    if isinstance(exc, StageFirstSuggested):
                        # Only raised while a stage is offered and not yet tried: the decomposer's own question waits.
                        fallback = self._question_task_plan(goal, context, exc.question, exc.asked)
                        feedback = [str(exc)]
                        span.set_attribute("stage_first", f"trying: {exc.asked}")
                        await self._status(context, "Looking first, then planning the rest...")
                        continue
                    # The model broke a rule (wrong capability for a parameter, a reference inside text, broken JSON ...):
                    # tell it what and plan again. After MAX_REPLANS corrections the last failure is raised as it is.
                    is_file_choice = FILE_FROM_TEXT in str(exc) or LISTING_AS_FILES in str(exc)
                    if replans >= MAX_REPLANS and not is_file_choice:
                        await self._raise_if_files_missing(goal, context, [str(exc)], span)
                        raise
                    if is_file_choice:
                        # A path cannot come from a listing's text. Saying the same thing again does not change the
                        # model's mind (trace fdd8b216: three identical rejections, 75 s): one hint for THIS mistake,
                        # then ask the user. An earlier, different correction (a bad `/entries/0/path`) does not use up
                        # that hint: the live tier ran `newest_log_summary` into the question 8 of 8 times that way.
                        if file_hints >= 1 or replans >= MAX_REPLANS:
                            if can_stage:
                                # Which file only the listing tells: list it first, choose from what it returned.
                                fallback = self._ask_for_paths(goal, context)
                                feedback = [f"{exc} " + stage_first_feedback("which file(s) to use")]
                                span.set_attribute("stage_first", "trying: file_choice")
                                await self._status(context, "Looking first, then planning the rest...")
                                continue
                            span.set_attribute("file_choice_asked", True)
                            plan, verification, asked = (
                                self._ask_for_paths(goal, context),
                                {"valid": True, "issues": []},
                                True,
                            )
                            break
                        replans += 1
                        file_hints += 1
                        if LISTING_AS_FILES in str(exc):
                            feedback = [
                                str(exc)
                            ]  # this message already says what works (one files.grep, or written paths)
                        else:
                            feedback = [
                                f"{exc} Text from a result (files.du, files.grep, files.read ...) can never be a path. "
                                "A file that depends on what a folder holds ('the newest', 'the 3 largest', 'every log') is ONE ENTRY "
                                'of ONE files.list ({"$ref": {"task": "<id>", "path": "/entries/0"}}; its `sort`, `order`, '
                                "`limit` and `pattern` choose which; no second listing or search is needed), or use ONE "
                                "files.grep with glob, sort and max_files to search inside files (its result is text, "
                                "not a list of files). Only when no capability can choose: use agent.start when it is available, "
                                "otherwise ask the user for the exact paths with chat.ask."
                            ]
                        corrections += feedback
                        span.set_attribute("replan_for_validation_1", feedback[0][:300])
                        await self._status(context, "Adjusting the plan...")
                        continue
                    replans += 1
                    feedback = [str(exc)]
                    corrections += feedback
                    span.set_attribute(f"replan_for_validation_{replans}", str(exc)[:300])
                    logger.info("Plan rejected ({}); re-planning ({}/{})", exc, replans, MAX_REPLANS)
                    await self._status(context, "Adjusting the plan...")

            # ---- 4b. One re-plan when the verifier itself rejected the plan (unknown capability, parameters that do
            #          not match the schema ...): hand its issues back to the model so it can correct them. Hard policy
            #          denials are not retried (the model would only look for a way around them). Counts as THE re-plan:
            #          step 5 does not run another. Kept only when it is better than the first plan. ----
            if fallback is not None and not asked:
                plan, verification, asked = await self._settle_stage_first(plan, verification, fallback, context, span)
            if replans < MAX_REPLANS and not asked and fallback is None and not verification["valid"]:
                gap_only = all(i in coverage_issues(check_goal, plan.tasks) for i in verification["issues"])  # step 5's case
                fixable = [i for i in verification["issues"] if not is_policy_denial(i) or _is_reference_denial(i)]
                if not gap_only and fixable and len(fixable) == len(verification["issues"]):
                    replans += 1
                    corrections += fixable
                    span.set_attribute("replan_for_verifier", fixable[:5])
                    logger.info("Plan {} rejected by the verifier; re-planning once: {}", plan.id, fixable)
                    await self._status(context, "Adjusting the plan...")
                    feedback_issues = (
                        [*fixable, REFERENCE_DENIED_HINT] if any(_is_reference_denial(i) for i in fixable) else fixable
                    )
                    retry_plan, retry_verification = await self._plan_and_verify(
                        goal,
                        {**context, "plan_feedback": feedback_issues},
                        tracer,
                        span,
                        show_all=any("unknown capability" in i for i in fixable),
                    )
                    span.set_attribute("replan_valid", retry_verification["valid"])
                    if retry_verification["valid"] or len(retry_verification["issues"]) < len(verification["issues"]):
                        plan, verification = retry_plan, retry_verification
                        plan.context = context

            # ---- 5. One re-plan when the ONLY problems are things the goal asks for but the plan lacks: a step
            #         (save a file), a named device ("in catanzaro") that no step runs on, or a part of the
            #         requirement checklist no step does (PAI-ORCH-035 4.1) ----
            requirements = await self._finish_checklist(carried, checklist_job, asked, span)
            stage = int(context.get("stage") or 1)
            mapping = map_requirements(requirements, plan.tasks, stage=stage) if requirements and not asked else None
            devices = (
                []
                if asked
                else await self.goal_decomposer._online_devices((context or {}).get("user_id"))
                if hasattr(self.goal_decomposer, "_online_devices")
                else []
            )
            offered = None if asked else await self._offered_capabilities((context or {}).get("user_id"))
            question = None if asked else await self._missing_kind_question(goal, check_goal, context, plan, devices, span)
            if question is not None:
                plan, verification, asked = question, {"valid": True, "issues": []}, True
            gaps = [] if asked else coverage_issues(check_goal, plan.tasks, offered)
            device_gaps = (
                []
                if asked
                else [
                    *device_issues(check_goal, plan.tasks, devices),
                    *device_param_issues(check_goal, plan.tasks, devices),
                    *cross_device_copy_issues(check_goal, plan.tasks, devices, offered),
                ]
            )
            # The model plan check (PAI-ORCH-035): only for a plan that passed everything else, so its call is never
            # spent on a plan that is being corrected anyway.
            check_eligible = (
                not asked
                and not expanding
                and not context.get("recovery")
                and not context.get("stage_results")
                and not is_single_part(check_goal)
            )
            critic = (
                await self._plan_check(check_goal, plan, requirements, span, "plan_check")
                if check_eligible and verification["valid"] and not gaps and not device_gaps
                else None
            )
            # Soft gaps the verifier does not report (a listing that only feeds per-file greps, a dropped notification):
            # they cost one re-plan, but never reject a plan that is otherwise fine.
            soft = (
                []
                if asked
                else [
                    i
                    for i in [
                        *gaps,
                        *redundant_listing_issues(plan.tasks),
                        *(mapping.issues if mapping else []),
                        *(critic.issues if critic else []),
                    ]
                    if i not in verification["issues"]
                ]
            )
            only_gaps = all(i in gaps for i in verification["issues"])
            if replans < MAX_REPLANS and fallback is None and (gaps or device_gaps or soft) and only_gaps:
                replans += 1
                feedback = [*dict.fromkeys([*gaps, *soft]), *device_gaps]
                corrections += feedback
                span.set_attribute("replan_for_coverage", feedback)
                logger.info("Plan {} misses what the goal asks for; re-planning once: {}", plan.id, feedback)
                await self._status(context, "Adjusting the plan...")
                retry_plan, retry_verification = await self._plan_and_verify(
                    goal,
                    {**context, "plan_feedback": feedback, **self._checklist_for_prompt(requirements)},
                    tracer,
                    span,
                    show_all=False,
                )
                retry_device_gaps = [
                    *device_issues(check_goal, retry_plan.tasks, devices),
                    *device_param_issues(check_goal, retry_plan.tasks, devices),
                    *cross_device_copy_issues(check_goal, retry_plan.tasks, devices, offered),
                ]
                # the model checks the corrected plan once too: a re-plan that is no better is not kept
                retry_critic = (
                    await self._plan_check(check_goal, retry_plan, requirements, span, "plan_check_retry")
                    if critic is not None and critic.problems and retry_verification["valid"]
                    else None
                )
                retry_soft = [
                    i
                    for i in [
                        *(retry_critic.issues if retry_critic else []),
                        *coverage_issues(check_goal, retry_plan.tasks, offered),
                        *redundant_listing_issues(retry_plan.tasks),
                        *(map_requirements(requirements, retry_plan.tasks, stage=stage).issues if mapping and requirements else []),
                    ]
                    if i not in retry_verification["issues"]
                ]
                span.set_attribute("replan_valid", retry_verification["valid"] and not retry_device_gaps)
                before = len(verification["issues"]) + len(device_gaps) + len(soft)
                after = len(retry_verification["issues"]) + len(retry_device_gaps) + len(retry_soft)
                # Keep the retry only if it is better; either way the original context is what the plan records.
                if after < before:
                    plan, verification, device_gaps = retry_plan, retry_verification, retry_device_gaps
                    plan.context = context
                    # The first plan may only have replied ("your phone is offline"), so nothing was checked above; the
                    # corrected plan acts, and must not leave the missing device out without a word (ISS-0480).
                    question = await self._missing_kind_question(goal, check_goal, context, plan, devices, span)
                    if question is not None:
                        plan, verification, asked = question, {"valid": True, "issues": []}, True
                        device_gaps = []
            if not asked:
                self._add_reply_notes(plan.tasks, unmet_requests(check_goal, plan.tasks, offered))
            if mapping is not None and requirements and not asked:
                # What the final plan covers; a part still uncovered is reported by the outcome check, never blocking
                self._record_requirements(plan, map_requirements(requirements, plan.tasks, stage=stage), carried, span)
            if device_gaps:
                # Running on the wrong device puts the result where the user did not ask for it: reject, say why.
                verification = {**verification, "valid": False, "issues": [*verification["issues"], *device_gaps]}

            if not verification["valid"]:
                plan.status = PlanStatus.FAILED
                plan.verification_issues = verification["issues"]
                await self._publish(
                    "plan.rejected",
                    {
                        "plan_id": plan.id,
                        "goal": plan.goal[:200],
                        "issues": verification["issues"],
                        "session_id": context.get("session_id"),
                        "user_id": context.get("user_id"),
                        "request_id": context.get("request_id"),
                    },
                )
                await self._raise_if_files_missing(goal, context, verification["issues"], span)
                span.set_error("invalid_plan: " + "; ".join(verification["issues"]))
                raise ValueError("Invalid plan: " + "; ".join(verification["issues"]))

            if replans and corrections:
                # What had to be corrected, as closed-set codes: stored with the goal's procedure if the plan then works.
                plan.metadata["corrections"] = [c.value for c in classify(corrections)]
            plan.status = PlanStatus.VERIFIED
            plan.updated_at = datetime.now(UTC)
            await self._announce(plan, context)
            return plan

    async def _announce(self, plan: Plan, context: dict[str, Any]) -> None:
        """Tell everybody about a plan that passed the checks."""
        await self._publish(
            "plan.created",
            {
                "plan_id": plan.id,
                "goal": plan.goal[:500],
                "task_count": len(plan.tasks),
                "session_id": context.get("session_id"),
                "user_id": context.get("user_id"),
                "request_id": context.get("request_id"),
                "capabilities": sorted({t.capability for t in plan.tasks if t.capability}),
            },
        )
        logger.info("Created verified plan {} with {} tasks", plan.id, len(plan.tasks))

    async def _plan_as_script(self, goal: str, context: dict[str, Any], span: Any) -> Plan | None:
        """The plan as a script (PAI-ORCH-042), or the question to ask instead. ``None``: plan as JSON.

        Raises ``NoScriptError`` when there is none and ``plan_language_fallback`` is off."""
        plan = await self._scripted(goal, context, span)
        if plan is None:
            if not self.plan_language_fallback:
                span.set_error("no_script")
                raise NoScriptError
            span.set_attribute("plan_language", "json after script")
            await self._status(context, "Planning another way...")
        return plan

    async def go_on_with_script(self, goal: str, context: dict[str, Any], so_far: ScriptSoFar) -> Plan | None:
        """The whole script again after one that did not get to the end (PAI-ORCH-044, section 7). ``None``: the model
        has no better one, and nothing else is tried."""
        async with get_tracer().span("planner.go_on_with_script", goal=goal[:200]) as span:
            return await self._scripted(goal, context, span, so_far)

    async def _scripted(
        self, goal: str, context: dict[str, Any], span: Any, so_far: ScriptSoFar | None = None
    ) -> Plan | None:
        plan = await self.script_planner.plan(
            goal,
            context,
            changing_loops=self.script_changing_loops,
            scheduled_scripts=self.script_schedules,
            so_far=so_far,
        )
        if plan is None:
            return None
        user_id = context.get("user_id")
        devices = await self.goal_decomposer._online_devices(user_id)
        check_goal = str(context.get(EXPAND_CONTEXT_KEY) or goal)  # of a step of a skill only its own words
        question = await self._missing_kind_question(goal, check_goal, context, plan, devices, span)
        if question is not None:
            question.status = PlanStatus.VERIFIED
            plan = question
        else:
            self._add_reply_notes(
                plan.tasks, unmet_requests(check_goal, plan.tasks, await self._offered_capabilities(user_id))
            )
        span.set_attribute("plan_language", PlanLanguage.SCRIPT.value)
        span.set_attribute("plan_id", plan.id)
        span.set_attribute("task_count", len(plan.tasks))
        set_attribute_once(span, "plan", plan_view(plan))
        await self._announce(plan, context)
        return plan

    async def _publish(
        self,
        event_type: str,
        data: dict[str, Any] | None = None,
        *,
        distributed: bool = False,
    ) -> None:
        """Publish, unless this run plans speculatively and the request may still be plain chat: then the event waits
        in the run's ``HeldEvents`` (released in order on ACT, dropped on CHAT; PAI-ORCH-036)."""
        held = HELD_PLANNER_EVENTS.get()
        if held is not None and held.hold(event_type, data, distributed):
            return
        await super()._publish(event_type, data, distributed=distributed)

    async def release_held_events(self, held: HeldEvents) -> int:
        """Publish what a speculative run held back (the request turned out to need the plan)."""
        return await held.release(super()._publish)

    # ------------------------------------------------------------------ plan check by a model (PAI-ORCH-035)

    async def _plan_check(
        self, goal: str, plan: Plan, requirements: list[Requirement] | None, span: Any, attribute: str
    ) -> CriticResult | None:
        """Run the small-model plan check on ``plan`` (None when it is off or the plan is not worth checking). The
        result goes on the span and the plan's metadata; a skipped check is recorded and changes nothing."""
        if not self.plan_check_llm or not is_checkable(plan.tasks):
            return None
        result = await self.plan_critic.review(goal, plan.tasks, requirements)
        if not result.checked:
            span.set_attribute(attribute, f"skipped:{(result.skipped or CriticSkip.ERROR).value}")
        else:
            span.set_attribute(attribute, "ok" if not result.problems else f"problems:{len(result.problems)}")
        span.set_attribute(f"{attribute}_ms", round(result.elapsed_ms, 1))
        plan.metadata["plan_check"] = {
            "checked": result.checked,
            "problems": [p.model_dump(mode="json") for p in result.problems],
            **({"skipped": result.skipped.value} if result.skipped else {}),
        }
        return result

    # ------------------------------------------------------------------ requirement checklist (PAI-ORCH-035 phase C)

    def _start_checklist(
        self, goal: str, context: dict[str, Any], expanding: bool, span: Any
    ) -> tuple[list[Requirement] | None, asyncio.Task[ChecklistResult] | None]:
        """The checklist an earlier stage of this request made, or the small model call started for a multi-part goal
        (it runs while the planner plans). None, None: no checklist for this request (the reason is on the span)."""
        carried = requirements_from_record(context.get(REQUIREMENTS_CONTEXT_KEY))
        if carried is not None:
            span.set_attribute("requirements", f"{ChecklistSource.CARRIED.value}:{len(carried)}")
            return carried, None
        if not self.requirement_checklist:
            return None, None
        if expanding or context.get("recovery") or context.get("stage_results"):
            # one step of an outline, a replacement after a failure, a later stage: not the user's whole goal
            span.set_attribute("requirements", f"skipped:{SkipReason.NOT_PLANNING_A_GOAL.value}")
            return None, None
        if is_single_part(goal):
            span.set_attribute("requirements", f"skipped:{SkipReason.SINGLE_PART.value}")
            return None, None
        job = asyncio.create_task(self.checklist_writer.write(goal, context), name="requirement_checklist")
        self._checklist_jobs.add(job)
        job.add_done_callback(self._checklist_jobs.discard)
        owner = asyncio.current_task()
        if owner is not None:

            def _stop_checklist(_owner: asyncio.Task[Any]) -> None:
                # A plan that ends before awaiting its checklist (cancelled: a speculative plan the request turned out
                # not to need, PAI-ORCH-036, or a superseded request; or failed) must not leave the call running.
                job.cancel()

            owner.add_done_callback(_stop_checklist)
        return None, job

    async def _finish_checklist(
        self,
        carried: list[Requirement] | None,
        job: asyncio.Task[ChecklistResult] | None,
        asked: bool,
        span: Any,
    ) -> list[Requirement] | None:
        """Wait for the checklist call (it has its own timeout). A plan that became a question needs none."""
        if job is None:
            return carried
        if asked:
            job.cancel()
            span.set_attribute("requirements", "skipped:question")
            return None
        result = await job
        span.set_attribute("requirements_ms", round(result.elapsed_ms, 1))
        if not result.ok:
            span.set_attribute("requirements", f"skipped:{(result.skipped or SkipReason.UNPARSABLE).value}")
            return None
        span.set_attribute("requirements", f"{ChecklistSource.MODEL.value}:{len(result.requirements)}")
        return result.requirements

    @staticmethod
    def _checklist_for_prompt(requirements: list[Requirement] | None) -> dict[str, str]:
        """The checklist block for a correction call (boundary tokens escaped: the texts are the user's words)."""
        if not requirements:
            return {}
        return {REQUIREMENTS_BLOCK_CONTEXT_KEY: BOUNDARY_ESCAPE_RE.sub(BOUNDARY_REPLACEMENT, render_checklist(requirements))}

    @staticmethod
    def _record_requirements(
        plan: Plan, mapping: RequirementMapping, carried: list[Requirement] | None, span: Any
    ) -> None:
        """Keep the checklist and what covers it on the plan (the outcome check and the next stage read it)."""
        source = ChecklistSource.CARRIED if carried is not None else ChecklistSource.MODEL
        plan.metadata[REQUIREMENTS_METADATA_KEY] = requirements_record(mapping, source=source)
        span.set_attribute("requirement_checklist", checklist_view(mapping.requirements))
        if mapping.uncovered:
            span.set_attribute("requirements_uncovered", mapping.uncovered)
        if mapping.issues:
            span.set_attribute("requirement_issues", [i[:200] for i in mapping.issues])

    async def _status(self, context: dict[str, Any], message: str) -> None:
        """Progress line for the chat stream, so a second model call does not look like a hang."""
        await self._publish(
            "chat.status",
            {
                "session_id": context.get("session_id"),
                "request_id": context.get("request_id") or "",
                "stage": "planning",
                "message": message,
            },
        )

    async def _offered_capabilities(self, user_id: str | None) -> set[str] | None:
        """The capability ids this user can use now, or None when that cannot be told (checks that need it then skip)."""
        entries = await self._capability_entries(user_id)
        return None if entries is None else set(entries)

    async def _raise_if_files_missing(self, goal: str, context: dict[str, Any], issues: list[str], span: Any) -> None:
        """Raise `MissingToolsError` when a plan is rejected only because no device offers the Files plugin.

        Otherwise return: the caller raises its own error."""
        user_id = context.get("user_id")
        if not user_id or not needs_files(issues, await self._offered_capabilities(user_id)):
            return
        router = self.goal_decomposer.capability_router
        online = {d["id"] for d in await self.goal_decomposer._online_devices(user_id)}
        devices = await files_by_device(router.device_manager, router.plugin_manager, user_id, online)
        span.set_attribute("files_missing", {d.id: d.state.value for d in devices})
        span.set_error("missing_tools: " + "; ".join(issues))
        raise MissingToolsError(missing_files_message(goal, devices))

    async def _capability_entries(self, user_id: str | None) -> dict[str, dict[str, Any]] | None:
        """capability id -> its description as the planner is shown it (``requires_confirmation`` ...), or None when
        that cannot be told."""
        router = getattr(self.goal_decomposer, "capability_router", None)
        if router is None or not user_id:
            return None
        try:
            return dict(await router.describe_capabilities_with_schema(user_id))
        except Exception as exc:  # noqa: BLE001 - optional hint; None means "unknown"
            logger.debug("Planner: could not list offered capabilities: {}", exc)
            return None

    async def _settle_stage_first(
        self, plan: Plan, verification: dict[str, Any], question: Plan, context: dict[str, Any], span: Any
    ) -> tuple[Plan, dict[str, Any], bool]:
        """Keep the plan of a stage-first attempt, or fall back to the question it replaced. Returns
        ``(plan, verification, asked)``.

        Kept: a valid plan that ends with `plan.continue` and whose every step may run before the user is asked
        anything (`stage_first.probe_problems`), or a valid complete plan (the note let the model plan it all). A plan
        that is only a question is the decomposer's own (a more precise one) and is kept as it is."""
        answered = {"valid": True, "issues": []}
        if plan.tasks and all(t.capability == CHAT_ASK_CAPABILITY_ID for t in plan.tasks):
            span.set_attribute("stage_first", "asked_by_planner")
            return plan, answered, True
        if not verification["valid"]:
            span.set_attribute("stage_first", f"asked: invalid plan ({'; '.join(verification['issues'])[:200]})")
            return question, answered, True
        if not has_continue(plan.tasks):
            span.set_attribute("stage_first", "planned_whole")
            plan.metadata["stage_first"] = "planned_whole"
            return plan, verification, False
        entries = await self._capability_entries((context or {}).get("user_id"))
        problems = probe_problems(plan.tasks, entries)
        probes = [t for t in plan.tasks if t.capability not in (*CHAT_CAPABILITY_IDS, CONTINUE_CAPABILITY_ID, None)]
        if problems or not probes:
            # A step that changes something or asks first must not run before the user has been asked anything.
            span.set_attribute("stage_first", f"asked: not a read-only stage ({', '.join(problems) or 'no step'})")
            logger.info("Stage-first plan {} is not read-only ({}); asking the user", plan.id, problems or "no step")
            return question, answered, True
        span.set_attribute("stage_first", "staged")
        plan.metadata["stage_first"] = "staged"
        return plan, verification, False

    @staticmethod
    def _question_task_plan(goal: str, context: dict[str, Any], task: TaskSpec, asked: str) -> Plan:
        """A plan that is only ``task`` (a `chat.ask`); nothing runs until the user answers."""
        return Plan(
            id=f"plan_{uuid.uuid4().hex[:12]}",
            goal=goal,
            tasks=[task],
            context=context,
            metadata={"planner": "default", "asked": asked},
        )

    @staticmethod
    def _add_reply_notes(tasks: list[TaskSpec], notes: list[str]) -> None:
        """Put what the plan cannot do into the closing reply's raw material, so the user is told instead of it being dropped
        silently. Only for a plan that runs tools (a chat-only plan claims nothing)."""
        if not notes or not any(t.capability and t.capability not in CHAT_CAPABILITY_IDS for t in tasks):
            return
        reply = next((t for t in reversed(tasks) if t.capability == CHAT_CAPABILITY_ID), None)
        if reply is None:
            return
        have = str((reply.parameters or {}).get("answer") or "").strip()
        reply.parameters = {
            **(reply.parameters or {}),
            "raw": True,
            "answer": "\n".join(x for x in (have, *notes) if x),
        }

    async def _missing_kind_question(
        self,
        goal: str,
        check_goal: str,
        context: dict[str, Any],
        plan: Plan,
        devices: list[dict[str, str]],
        span: Any,
    ) -> Plan | None:
        """The question to ask instead of ``plan`` when it acts although no connected device is of a kind the goal
        names. "send it to my phone" and no phone is connected: another device would put the file where the user did
        not ask (trace 194f5523), and re-planning cannot invent a phone. None: nothing is missing."""
        kind = missing_device_kind(check_goal, plan.tasks, devices)
        if not kind:
            return None
        span.set_attribute("device_kind_missing", kind)
        offline: list[dict[str, str]] = []
        if hasattr(self.goal_decomposer, "_offline_devices"):
            offline = await self.goal_decomposer._offline_devices(
                (context or {}).get("user_id"), {d["id"] for d in devices}
            )
        return self._ask_device_kind(goal, context, kind, devices, offline)

    @staticmethod
    def _ask_device_kind(
        goal: str,
        context: dict[str, Any],
        kind: str,
        devices: list[dict[str, str]],
        offline: list[dict[str, str]] | None = None,
    ) -> Plan:
        """A plan that is only the question: the goal names a kind of device ("my phone", "my mobile") that is not
        connected. If one of that kind is registered but offline, the question names it."""
        types = KINDS.get(kind.lower(), frozenset({kind.lower()}))
        names = [d["name"] for d in devices][:6]
        known = next((d["name"] for d in (offline or []) if (d.get("type") or "").lower() in types), None)
        why = (
            f"Your {kind} ({known}) is offline right now, so I can't reach it."
            if known
            else f"No {kind} is connected right now, so I can't do that there."
        )
        task = TaskSpec(
            id="task_1",
            name="Ask which device",
            type=TaskType.ONE_SHOT,
            capability=CHAT_ASK_CAPABILITY_ID,
            parameters={
                "question": f"{why} Which of your connected devices should I use instead?",
                "options": [*names, "Cancel"],
            },
        )
        return Plan(
            id=f"plan_{uuid.uuid4().hex[:12]}",
            goal=goal,
            tasks=[task],
            context=context,
            metadata={"planner": "default", "asked": "device_kind"},
        )

    @staticmethod
    def _ask_for_paths(goal: str, context: dict[str, Any]) -> Plan:
        """A plan that is only a question: the files depend on a listing, which plans cannot read."""
        task = TaskSpec(
            id="task_1",
            name="Ask which files",
            type=TaskType.ONE_SHOT,
            capability=CHAT_ASK_CAPABILITY_ID,
            parameters={
                "question": "I cannot choose files by what a folder listing returns. Which exact file paths "
                "should I use? (Or turn on the Agent plugin, which can look at the folder and decide.)",
                "options": ["Cancel"],
            },
        )
        return Plan(
            id=f"plan_{uuid.uuid4().hex[:12]}",
            goal=goal,
            tasks=[task],
            context=context,
            metadata={"planner": "default", "asked": "file_choice"},
        )

    @staticmethod
    def _question_plan(goal: str, context: dict[str, Any], exc: DeviceCannotDo) -> Plan:
        """A plan that is only the question (`chat.ask`); nothing runs until the user answers."""
        task = TaskSpec(
            id="task_1",
            name="Ask which device to use",
            type=TaskType.ONE_SHOT,
            capability=CHAT_ASK_CAPABILITY_ID,
            parameters={"question": exc.question(), "options": [*exc.alternatives, "Cancel"]},
        )
        return Plan(
            id=f"plan_{uuid.uuid4().hex[:12]}",
            goal=goal,
            tasks=[task],
            context=context,
            metadata={"planner": "default", "asked": "device_cannot_do"},
        )

    async def create_fixed_plan(
        self, capability: str, parameters: dict[str, Any], context: dict[str, Any], *, title: str
    ) -> Plan:
        """The plan of one fixed call a person wrote (a step of a skill, PAI-ORCH-023): no model, the same verifier.

        Raises ``ValueError`` when the call does not fit what the user can use now."""
        task = await self.goal_decomposer.fixed_task(capability, parameters, context, title=title)
        plan = Plan(
            id=f"plan_{uuid.uuid4().hex[:12]}",
            goal=capability,
            tasks=[task],
            context=context,
            metadata={"planner": "fixed"},
        )
        verification = await self.verifier.verify(plan)
        if not verification["valid"]:
            raise PlanValidationError("; ".join(str(issue) for issue in verification["issues"]))
        plan.status = PlanStatus.VERIFIED
        return plan

    async def _plan_and_verify(
        self, goal: str, context: dict[str, Any], tracer: Tracer, span: Any, *, show_all: bool = False
    ) -> tuple[Plan, dict[str, Any]]:
        """Decompose, normalize, build the Plan and verify it. Returns ``(plan, verification)``."""
        # ---- 1. Decompose (already has its own span) ----
        t0 = time.perf_counter()
        task_specs = await self.goal_decomposer.decompose(goal, context, _show_all=show_all)
        span.set_attribute(
            "decompose_ms",
            round((time.perf_counter() - t0) * 1000, 1),
        )
        span.set_attribute("task_count", len(task_specs))

        # ---- 2. Normalize dependencies ----
        t0 = time.perf_counter()
        self._normalize_dependencies(task_specs)
        self._collapse_to_question(task_specs)
        if not context.get(EXPAND_CONTEXT_KEY):  # an outline step has no reply of its own: the run ends with one
            self._ensure_final_reply(task_specs)
        waits = link_made_files(task_specs) + link_final_reply(task_specs)
        span.set_attribute("waits_added", [f"{step} waits for {other}" for step, other in waits])
        self._mark_reports_raw(task_specs)
        span.set_attribute(
            "normalize_ms",
            round((time.perf_counter() - t0) * 1000, 1),
        )

        # ---- 3. Build Plan ----
        plan = Plan(
            id=f"plan_{uuid.uuid4().hex[:12]}",
            goal=goal,
            tasks=task_specs,
            context=context,
            metadata={"planner": "default"},
        )
        span.set_attribute("plan_id", plan.id)
        set_attribute_once(span, "plan", plan_view(plan))

        logger.info(
            "Created plan {} with {} tasks",
            plan.id,
            len(plan.tasks),
        )

        # ---- 4. Verify ----
        async with tracer.span(
            "planner.verify",
            plan_id=plan.id,
            task_count=len(plan.tasks),
        ) as verify_span:
            t0 = time.perf_counter()
            verification = await self.verifier.verify(plan)
            verify_span.set_attribute(
                "verify_ms",
                round((time.perf_counter() - t0) * 1000, 1),
            )
            verify_span.set_attribute("valid", verification["valid"])
            verify_span.set_attribute("verification", verification)
            if not verification["valid"]:
                verify_span.set_attribute(
                    "issues",
                    verification["issues"],
                )

        return plan, verification

    @staticmethod
    def _collapse_to_question(tasks: list[TaskSpec]) -> None:
        """A plan that asks the user a question runs NOTHING else: the request is incomplete, so half of it is not
        started (the answer comes next turn and the whole request is planned again, see pending_question.py). A model
        that puts steps and a question in one plan gets the question only."""
        asks = [t for t in tasks if t.capability == CHAT_ASK_CAPABILITY_ID]
        if not asks or len(tasks) == 1:
            return
        ask = asks[0]
        ask.depends_on = []
        tasks[:] = [ask]

    @staticmethod
    def _mark_reports_raw(tasks: list[TaskSpec]) -> None:
        """A chat.reply that comes in a plan with tool tasks is written BEFORE they run, so its `answer` cannot report
        what they did. Mark it raw: the system then writes the reply from the real results (the orchestrator enforces
        the same rule when it runs the plan). A reply the model explicitly wrote with ``raw: false`` is kept: the
        orchestrator then says it directly if every tool succeeded, and composes from the results if one did not."""
        if not any(t.capability and t.capability not in CHAT_CAPABILITY_IDS for t in tasks):
            return
        for t in tasks:
            params = t.parameters or {}
            if t.capability == CHAT_CAPABILITY_ID and str(params.get("answer") or "").strip():
                if params.get("raw") is False or str(params.get("raw")).strip().lower() == "false":
                    continue
                t.parameters = {**params, "raw": True}

    @staticmethod
    def _ensure_final_reply(tasks: list[TaskSpec]) -> None:
        """Safety net: a plan that does something ends with the reply that tells the user what happened. The prompt
        asks for it, but a plan without one would run and then say nothing at all."""
        if not tasks or any(t.capability in CHAT_CAPABILITY_IDS for t in tasks):
            return
        if has_continue(tasks):
            return  # a staged plan: the reply comes with the last stage
        ids = {t.id for t in tasks}
        depended_on = {dep for t in tasks for dep in t.depends_on}
        reply_id = "task_reply"
        while reply_id in ids:
            reply_id += "_"
        tasks.append(
            TaskSpec(
                id=reply_id,
                name="Tell the user",
                capability=CHAT_CAPABILITY_ID,
                parameters={"tone": "friendly"},
                depends_on=[t.id for t in tasks if t.id not in depended_on],
            )
        )

    @staticmethod
    def _normalize_dependencies(tasks: list[TaskSpec]) -> None:
        task_ids = {task.id for task in tasks}
        for task in tasks:
            task.depends_on = [dependency for dependency in task.depends_on if dependency in task_ids]
