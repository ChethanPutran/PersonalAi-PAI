"""
Top-level AI task orchestrator.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import dataclasses
import hashlib
import json
import re
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

from loguru import logger

from pai.agents.manager import AgentManager
from pai.common.enums.llm import LLMRouteName
from pai.common.enums.permission import Origin
from pai.common.enums.planning import PlanningStrategyName
from pai.common.enums.skills import SkillRunStatus
from pai.common.manager import Manager
from pai.config.models.orchestration import OrchestratorConfig
from pai.devices.manager import DeviceManager
from pai.documents.attachments import MAX_ATTACHMENTS, Attachment, render_block
from pai.event_bus.events import EventType
from pai.executors.manager import ExecutorManager
from pai.llm.breakdown import CAPABILITIES, HISTORY, MEMORY, TOOL_DATA, USER_PROMPT, estimate_tokens, prompt_breakdown
from pai.llm.context_window import PromptTooLarge
from pai.llm.cost import current_user
from pai.llm.models import LLMMessage, LLMRequest
from pai.memory.manager import MemoryManager
from pai.memory.summary import HISTORY_WINDOW, compose_history
from pai.notifications.push_service import PushService
from pai.observability.chain import FollowUpKind, record_follow_up
from pai.observability.views import error_view, plan_view, result_entries_view, task_spec_view
from pai.orchestration.capability_resolver import CapabilityResolver
from pai.orchestration.capability_router import CapabilityRouter
from pai.orchestration.commands import (
    CommandRegistry,
    CommandResult,
    default_command_registry,
)
from pai.orchestration.device_selector import DeviceSelector
from pai.orchestration.execution_context import (
    ContextManager,
    ExecutionContext,
)
from pai.orchestration.fast_route import FastRouter, TurnRoute
from pai.orchestration.hierarchical_flow import HierarchicalFlow, HierarchicalStart
from pai.orchestration.idempotency import IdempotencyPolicy, IdempotencyRegistry
from pai.orchestration.outcome_check import (
    CheckedBy,
    OutcomeReport,
    OutputContract,
    check_outcome,
    failure_classes_of,
    is_tool_entry,
    render_outcome_block,
)
from pai.orchestration.outcome_check import trace_view as outcome_trace_view
from pai.orchestration.outcome_judge import JudgeSkip, OutcomeJudge, apply_judgements, judgeable
from pai.orchestration.pending_question import Pending, PendingQuestions, resume_goal
from pai.orchestration.result_block import fit_json
from pai.orchestration.retry_request import (
    RETRY_KIND,
    RetryChoice,
    RetryDecision,
    RetryOffers,
    RetryReason,
    RetryTurn,
    decide,
    explanation,
    find_target,
    is_retry_message,
    is_retry_yes,
    replan_note,
    rerunnable,
    unsafe_timeouts,
)
from pai.orchestration.session_runs import ActiveRun, Phase, SessionRuns
from pai.orchestration.state_snapshot import capture_state_snapshot
from pai.orchestration.streaming import ChatDeltaEvent, ChatReplyDoneEvent, ReplySink
from pai.planning.dag_models import DagResult, DagStatus, KillRunResult
from pai.planning.dag_scheduler import DAGScheduler
from pai.planning.goal_decomposer import CHAT_ASK_CAPABILITY_ID, CHAT_CAPABILITY_ID, CHAT_CAPABILITY_IDS
from pai.planning.held_events import HELD_PLANNER_EVENTS, HeldEvents
from pai.planning.llm_capability_select import LLMCapabilitySelector
from pai.planning.models import Plan, TaskSpec
from pai.planning.planner import Planner
from pai.planning.recovery import (
    MAX_REPEAT_REASKS,
    carried_after_failure,
    rename_tasks,
    repeat_refused_note,
    repeated_calls,
    replan_decision,
    replan_stage,
)
from pai.planning.requirements import (
    REQUIREMENTS_CONTEXT_KEY,
    REQUIREMENTS_METADATA_KEY,
    requirements_from_record,
)
from pai.planning.stage_refs import prior_outputs_for_next_stage, prior_task_map
from pai.planning.staging import (
    CONTINUE_CAPABILITY_ID,
    OFFER_CONTINUE_CONTEXT_KEY,
    stage_digest,
    stage_untrusted,
    taint_stage,
)
from pai.planning.strategies import (
    STRATEGY_OVERRIDE_KEY,
    PlanningStrategy,
    StagedStrategy,
    StrategyChoice,
    StrategyChosenBy,
    StrategyRegistry,
    build_registry,
)
from pai.planning.strategies.hierarchical import HierarchicalRun, HierarchicalStrategy
from pai.planning.strategies.single_shot import SingleShotStrategy
from pai.plans.auto_resume import ineligible_reason
from pai.plans.record import plan_row, spec_from_record
from pai.plans.resume import PlanResumeError, ResumeJob, request_id_of, request_ids_of
from pai.plugins.manager import PluginManager
from pai.plugins.store import PluginArtifactStore
from pai.prompts.shrink import reply_steps, shrink
from pai.prompts.tracker import PromptVersionTracker
from pai.scheduler.scheduler_service import SchedulerService
from pai.security.audit.models import AuditEventType
from pai.security.authorization.context import ScopeContext
from pai.security.authorization.decision import DecisionEffect
from pai.security.guards.llm_guard import PromptGuard
from pai.security.guards.plugin_guard import PluginGuard
from pai.security.guards.stream_guard import StreamingSanitizer
from pai.security.manager import SecurityManager
from pai.skills.commands import draft_command
from pai.skills.run import LAUNCH_RECORD_KEY, SkillStrategy
from pai.skills.service import RUN_COMMAND, SkillError, SkillService, parse_run_command, status_of
from pai.storage.repositories.chat import ChatRepository
from pai.tasks.manager import TaskManager
from pai.tasks.task_tracker import TaskTracker
from pai.tasks.user_errors import explain_error
from pai_bus import EventBus
from pai_prompts.registry import PromptRegistry
from pai_prompts.shrink import cuts_summary
from pai_trace.tracer import get_tracer, set_attribute_once

if TYPE_CHECKING:
    from pai.llm.limits import UsageGuard

_MAX_CANCEL_REQUESTS = 1000  # remembered cancel flags; the oldest are dropped
RETRY_SCAN_LIMIT = 50  # newest plan records read to find the request "try again" refers to

# at module level
_RETRY_PATTERNS = [
    re.compile(r"\bretry\b", re.I),
    re.compile(r"\btry\s+again\b", re.I),
    re.compile(r"\bagain\b", re.I),
    re.compile(r"\bredo\b", re.I),
    re.compile(r"\brepeat\b", re.I),
    re.compile(r"\bdo\s+(?:it|that)\s+again\b", re.I),
    re.compile(r"\bcontinue\b", re.I),
    re.compile(r"\bsame\b", re.I),
    re.compile(r"\bwhy\s+did\s+(?:it|that|the\s+last\s+\w+)\s+fail\b", re.I),
    re.compile(r"\bwhat\s+happened\b", re.I),
    re.compile(r"\b(?:didn'?t|did\s+not)\s+work\b", re.I),
]


def _clip_clarify(value: Any, limit: int) -> str:
    """Single-line, boundary-escaped, length-clipped text for the clarification block."""
    from pai.security.guards.llm_guard import BOUNDARY_ESCAPE_RE, BOUNDARY_REPLACEMENT

    text = " ".join(str(value or "").split())[:limit]
    return BOUNDARY_ESCAPE_RE.sub(BOUNDARY_REPLACEMENT, text)


def _raw_answer_block(raw: str) -> str:
    """The planner's draft / raw material for the reply, as DATA: clipped, boundary tokens escaped."""
    from pai.security.guards.llm_guard import BOUNDARY_ESCAPE_RE, BOUNDARY_REPLACEMENT

    return BOUNDARY_ESCAPE_RE.sub(BOUNDARY_REPLACEMENT, (raw or "").strip()[:4000])


def _escape_block(text: str) -> str:
    """Boundary tokens escaped (the outcome lines are built by code from ids and codes; this is defence in depth)."""
    from pai.security.guards.llm_guard import BOUNDARY_ESCAPE_RE, BOUNDARY_REPLACEMENT

    return BOUNDARY_ESCAPE_RE.sub(BOUNDARY_REPLACEMENT, text or "")


def _steps_block(prior_results: list[Any]) -> str:
    """One line per step the system really ran: ``capability: status``. The reply may only claim these."""
    lines = []
    for r in prior_results or []:
        if not isinstance(r, dict):
            continue
        cap = " ".join(str(r.get("capability") or "unknown").split())[:80]
        status = " ".join(str(r.get("status") or ("completed" if r.get("success") else "failed")).split())[:20]
        lines.append(f"- {cap}: {status}")
    return "\n".join(lines) or "(none)"


def _looks_like_retry(text: str) -> bool:
    return any(p.search(text) for p in _RETRY_PATTERNS)


class OrchestrationError(RuntimeError):
    pass


def action_idempotency_key(request_id: str, capability: str, params: dict[str, Any]) -> str:
    """Stable key for a direct action: same request + capability + canonical params."""
    canonical = json.dumps(params or {}, sort_keys=True, separators=(",", ":"), default=str)
    digest = hashlib.sha256(canonical.encode()).hexdigest()[:16]
    return f"{request_id}:{capability}:{digest}"


_RUN_HANDLE: ContextVar[ActiveRun | None] = ContextVar("pai_run_handle", default=None)
# The planning strategy this request started with (PAI-ORCH-031). A settings reload swaps `TaskOrchestrator.strategies`
# for new requests only: everything this request spawns (stages, replans) reads its own pinned choice from here.
_REQUEST_STRATEGY: ContextVar[tuple[PlanningStrategy, StrategyChoice] | None] = ContextVar(
    "pai_request_strategy", default=None
)


def _legacy_strategy(orchestrator: Any) -> PlanningStrategy:
    """The strategy the ``staged_planning`` / ``staged_max_stages`` attributes describe (an orchestrator without a
    registry: bare unit tests). ``orchestrator`` is untyped on purpose: those tests pass stand-ins."""
    if getattr(orchestrator, "staged_planning", False):
        return StagedStrategy(max_stages=getattr(orchestrator, "staged_max_stages", 2))
    return SingleShotStrategy()


async def _choose_strategy(
    orchestrator: Any, user_id: str, context: Mapping[str, Any] | None
) -> tuple[PlanningStrategy, StrategyChoice]:
    """The planning strategy of one request, taken from the live registry now and kept for the whole request.

    The configured one, unless the context asks for another AND the caller may: dev tools on, a development
    environment and an admin account (the same gate as the Plugin Lab). Anyone else asking is ignored with a warning.
    A module function (not a method) because ``run`` is also called on stand-ins in unit tests."""
    registry: StrategyRegistry | None = getattr(orchestrator, "strategies", None)
    if registry is None:
        legacy = _legacy_strategy(orchestrator)
        return legacy, StrategyChoice(strategy=legacy.name, chosen_by=StrategyChosenBy.CONFIG, reason="legacy flags")
    requested = (context or {}).get(STRATEGY_OVERRIDE_KEY)
    allowed = False
    if requested is not None and orchestrator.dev_tools_enabled() and orchestrator.is_admin_user is not None:
        allowed = await orchestrator.is_admin_user(user_id)
    return registry.choose(requested, override_allowed=allowed)


def _own_steps(strategy: HierarchicalStrategy) -> tuple[PlanningStrategy, StrategyChoice]:
    """The pin of a run whose steps are given (a skill)."""
    return strategy, StrategyChoice(
        strategy=strategy.name, chosen_by=StrategyChosenBy.SKILL, reason="the steps of a skill"
    )


class TaskOrchestrator(Manager):
    name = "TaskOrchestrator"
    skills: SkillService | None = None  # wired in app_context; None = /run is not offered

    def __init__(
        self,
        *,
        context_manager: ContextManager,
        planning_engine: Planner,
        task_manager: TaskManager,
        device_manager: DeviceManager,
        plugin_artifact_store: PluginArtifactStore,
        plugin_manager: PluginManager,
        security_manager: SecurityManager,
        executor_manager: ExecutorManager,
        agent_manager: AgentManager,
        capability_resolver: CapabilityResolver,
        capability_router: CapabilityRouter,
        device_selector: DeviceSelector,
        event_bus: EventBus,
        memory_manager: MemoryManager,
        dag_scheduler: DAGScheduler,
        scheduler_service: SchedulerService,
        chat_repo: ChatRepository,
        push_service: PushService,
        prompt_registry: PromptRegistry,
        prompt_tracker: PromptVersionTracker,
        plugin_guard: PluginGuard,
        command_registry: CommandRegistry | None = None,
        prompt_guard: PromptGuard,
        orchestrator_config: OrchestratorConfig = OrchestratorConfig(),
        plan_repo: Any | None = None,  # storage.repositories.plan.PlanRepository; None = plans are not persisted
    ) -> None:
        super().__init__(event_bus=event_bus)
        self.context_manager = context_manager
        self.planner = planning_engine
        self.task_manager = task_manager
        self.agent_manager = agent_manager
        self.plugin_artifact_store = plugin_artifact_store
        self.plugin_guard = plugin_guard
        self.device_manager = device_manager
        self.plugin_manager = plugin_manager
        self.security_manager = security_manager
        if (
            security_manager is not None
            and plugin_manager is not None
            and getattr(security_manager, "device_config_lookup", None) is None
            and hasattr(plugin_manager, "get_device_config")
        ):
            # the user's per-device plugin settings (allowed/denied folders...) are enforced on every call
            security_manager.device_config_lookup = plugin_manager.get_device_config
        self.executor_manager = executor_manager
        self.memory_manager = memory_manager
        self.capability_router = capability_router
        self.capability_resolver = capability_resolver
        self.device_selector = device_selector
        self.dag_scheduler = dag_scheduler
        self.chat_repo = chat_repo
        self.plan_repo = plan_repo
        self.push_service = push_service
        self.prompts = prompt_registry
        self.prompt_tracker = prompt_tracker
        self.usage_guard: UsageGuard | None = None  # pai.llm.limits.UsageGuard, set by the app context
        self.command_registry = command_registry or default_command_registry()
        from pai.orchestration.slash_commands import register_all  # /devices /tasks /plugins /calc ...

        register_all(self.command_registry)
        self._initialized = False
        self.goal_tokens_trace_size = orchestrator_config.goal_tokens_trace_size
        self.memory_recall_limit = orchestrator_config.memory_recall_limit
        self.memory_block_max_size = orchestrator_config.memory_block_max_size
        self.tool_summary_block_max_size = orchestrator_config.tool_summary_block_max_size
        self.prompt_trace_max_size = orchestrator_config.prompt_trace_max_size
        self.chat_reply_max_tokens = orchestrator_config.chat_reply_max_tokens
        self.chat_reply_temperature = orchestrator_config.chat_reply_temperature
        # Plain conversation skips the planner LLM call (see orchestration/fast_route.py).
        self.documents = None  # DocumentService (wired in app_context); None in bare unit tests
        self.pending_questions = PendingQuestions()  # chat.ask: the open question of a session and its request
        self.user_profiles = None  # UserProfileService (wired in app_context); None in bare unit tests
        self.fast_router = FastRouter(
            getattr(self.planner, "llm", None),
            enabled=orchestrator_config.fast_chat_path,
            timeout_seconds=orchestrator_config.fast_route_timeout_seconds,
        )
        # Plan while the fast router's classifier runs, not after it (PAI-ORCH-036).
        self.speculative_planning = orchestrator_config.speculative_planning
        decomposer = getattr(self.planner, "goal_decomposer", None)
        if decomposer is not None:
            decomposer.capability_retrieval = orchestrator_config.capability_retrieval
            decomposer.capability_retrieval_families = orchestrator_config.capability_retrieval_families
            if orchestrator_config.capability_retrieval_mode in ("llm", "hybrid"):
                decomposer.capability_selector_hybrid = orchestrator_config.capability_retrieval_mode == "hybrid"
                decomposer.capability_selector = LLMCapabilitySelector(
                    getattr(decomposer, "llm", None),
                    route=orchestrator_config.capability_selector_route or LLMRouteName.PLANNER_CAPABILITY_SELECT,
                    timeout_seconds=orchestrator_config.capability_selector_timeout_seconds,
                )
            decomposer.task_references = orchestrator_config.task_references
            decomposer.task_foreach = orchestrator_config.task_foreach
            decomposer.staged_planning = (
                orchestrator_config.effective_planning_strategy() is PlanningStrategyName.STAGED
            )
            decomposer.constrain_capability_ids = orchestrator_config.constrain_capability_ids
            decomposer.constrain_plan_output = orchestrator_config.constrain_plan_output
        verifier = getattr(self.planner, "verifier", None)
        if verifier is not None:
            verifier.task_references = orchestrator_config.task_references
            verifier.task_foreach = orchestrator_config.task_foreach
        if self.dag_scheduler is not None:
            self.dag_scheduler.task_references = orchestrator_config.task_references
            # a fan-out's items are references to the list: no fan-out without task references
            self.dag_scheduler.task_foreach = orchestrator_config.task_foreach and orchestrator_config.task_references
            self.dag_scheduler.resource_locks = orchestrator_config.resource_locks
            self.dag_scheduler.taint_tracking = orchestrator_config.task_reference_taint
        self.plan_lessons = orchestrator_config.plan_lessons
        self.staged_planning = orchestrator_config.effective_planning_strategy() is PlanningStrategyName.STAGED
        # The live strategies (planning/strategies/): replaced as a whole by the settings reload (config/reload.py).
        self.strategies: StrategyRegistry = build_registry(orchestrator_config)
        logger.info(
            "planning strategy: {} (orchestration.planning_strategy = {})",
            self.strategies.default.value,
            orchestrator_config.planning_strategy.value,
        )
        # The per-request strategy override is a dev tool: both callables are wired by the app context and fail closed.
        self.dev_tools_enabled: Callable[[], bool] = lambda: False
        self.is_admin_user: Callable[[str], Awaitable[bool]] | None = None
        self.session_runs = SessionRuns()
        # Requests the user asked to cancel as a whole (bounded, oldest forgotten). Staged planning and replanning
        # read it so a cancelled request is not carried on into a next stage or a replacement plan.
        self._cancel_requested: collections.OrderedDict[str, None] = collections.OrderedDict()
        self.busy_session_policy = orchestrator_config.busy_session_policy
        self.busy_session_wait_seconds = orchestrator_config.busy_session_wait_seconds
        self.staged_max_stages = orchestrator_config.staged_planning_max_stages
        self.replan_on_failure = orchestrator_config.replan_on_failure
        self.replan_max_attempts = orchestrator_config.replan_max_attempts
        self.outcome_check_enabled = orchestrator_config.outcome_check
        # PAI-ORCH-035: the checklist, the model plan check and the model outcome judge (all off by default; the
        # settings reload keeps them in step, config/reload.py `_reload_planning`)
        self.apply_goal_check_flags(orchestrator_config)
        self.outcome_judge = OutcomeJudge(getattr(self.planner, "llm", None), self.prompts, prompt_guard)
        self.retry_without_replan = orchestrator_config.retry_without_replan
        self.retry_window_minutes = orchestrator_config.retry_window_minutes
        self._retry_offer_store: RetryOffers | None = None  # explanations waiting for the user's yes
        self.auto_resume_interrupted = orchestrator_config.auto_resume_interrupted
        self.auto_resume_max_age_minutes = orchestrator_config.auto_resume_max_age_minutes
        self.auto_resume_max_per_start = orchestrator_config.auto_resume_max_per_start
        self.scheduler_service = scheduler_service
        self.prompt_guard = prompt_guard
        self._tracker = TaskTracker()
        # Goal-level idempotency for POST /chat (Idempotency-Key header).
        self.idempotency: IdempotencyRegistry[Any] = IdempotencyRegistry(IdempotencyPolicy())

    async def initialize(self) -> None:
        # ── 3. Sanity: every persisting manager has a session_factory ──
        # Ordered by dependency — insertion order matters.
        # Anything later in this list may assume earlier items are ready.
        ordered: list[tuple[str, Any]] = [
            ("device_manager", self.device_manager),
            ("plugin_manager", self.plugin_manager),
            ("security_manager", self.security_manager),
            ("task_manager", self.task_manager),
            ("executor_manager", self.executor_manager),
            ("agent_manager", self.agent_manager),
            ("memory_manager", self.memory_manager),
            ("capability_router", self.capability_router),
            ("capability_resolver", self.capability_resolver),
            ("dag_scheduler", self.dag_scheduler),
        ]

        initialized: list[str] = []
        for name, mgr in ordered:
            if mgr is None:
                logger.debug("Skipping {} (not wired)", name)
                continue

            logger.info("Initializing {}...", name)
            try:
                init = getattr(mgr, "initialize", None)
                if init is None:
                    logger.debug(
                        "{} has no initialize() — treating as ready",
                        name,
                    )
                else:
                    await init()
                initialized.append(name)
            except Exception:
                logger.exception(
                    "Failed to initialize {} ({} initialized so far: {})",
                    name,
                    len(initialized),
                    initialized,
                )
                # Roll back partial initialization in reverse order.
                await self._shutdown_managers(
                    [n for n in reversed(initialized)],
                )
                raise

        interrupted = await self._sweep_interrupted_plans()
        if self.auto_resume_interrupted and interrupted:
            await self._auto_resume_pass(interrupted)
        self._initialized = True
        logger.info(
            "TaskOrchestrator initialized ({} components ready)",
            len(initialized),
        )

    # =============================================================
    # SLASH COMMANDS
    # =============================================================

    async def _handle_command(
        self,
        *,
        raw: str,
        user_id: str,
        session_id: str | None,
        source_device_id: str | None,
    ) -> dict[str, Any]:

        resolved = self.command_registry.resolve(raw)

        # `/xyz` with an unknown name → helpful error, no context needed
        if resolved is None:
            name = raw.split()[0] if raw.split() else "/"
            msg = f"Unknown command {name}. Type /help for the list."
            logger.info(
                "Unknown command from user={}: {}",
                user_id,
                name,
            )
            return self._command_response(
                status="completed", command_name="unknown", message=msg, session_id=session_id
            )

        cmd, args = resolved

        execution_context = await self.context_manager.create_context(
            user_id=user_id,
            session_id=session_id,
            source_device_id=source_device_id,
            goal=raw,
        )

        tracer = get_tracer()
        with tracer.start_trace(
            "orchestrator.command",
            trace_id=execution_context.request_id,
            attributes={
                "user_id": user_id,
                "command": cmd.name,
                "args": args,
            },
        ) as trace_session:
            async with tracer.span(
                "orchestrator.command.execute",
                user_id=user_id,
            ) as dev_span:
                try:
                    result: CommandResult = await cmd.execute(
                        args,
                        context=execution_context,
                        orchestrator=self,
                    )
                    logger.info(f"Command result : {result}")
                    dev_span.set_attribute("result", result)
                except Exception as exc:  # noqa: BLE001 - boundary: logged, request continues
                    logger.exception(
                        "Command /{} failed for user={}",
                        cmd.name,
                        user_id,
                    )
                    trace_session.set_status("failed")
                    return self._command_response(
                        status="failed",
                        command_name=cmd.name,
                        session_id=execution_context.session_id,
                        message=f"/{cmd.name} failed: {exc}",
                        request_id=execution_context.request_id,
                    )

            trace_session.set_status(result.status)
            logger.info(
                "Command /{} completed for user={}",
                cmd.name,
                user_id,
            )
            return self._command_response(
                status=result.status,
                command_name=cmd.name,
                message=result.message,
                data=result.data,
                session_id=execution_context.session_id,
                request_id=execution_context.request_id,
            )

    @staticmethod
    def _command_response(
        *,
        status: str,
        command_name: str,
        message: str,
        data: dict[str, Any] | None = None,
        session_id: str | None = None,
        request_id: str = "",
    ) -> dict[str, Any]:
        """Shape the response identically to a normal run() result so the
        HTTP route and the frontend don't need to special-case commands."""
        task_id = f"command:{command_name}"
        return {
            "request_id": request_id,
            "status": status,
            "session_id": session_id,
            "results": [
                {
                    "task_id": task_id,
                    "status": status,
                    "capability": f"command.{command_name}",
                    "reply": message,
                    "data": data,
                }
            ],
            "completed": [task_id] if status == "completed" else [],
            "failed": [task_id] if status != "completed" else [],
            "message": message,  # convenience for the HTTP route
        }

    # =============================================================
    # PUBLIC API
    # =============================================================

    @staticmethod
    def _superseded_result(request_id: str | None) -> dict[str, Any]:
        """What a run returns when a newer message of the same session took its place (nothing was acted on)."""
        return {
            "status": "superseded",
            "request_id": request_id,
            "plan_id": None,
            "results": [],
            "failed": [],
            "message": "",
        }

    async def _until_superseded(self, handle: ActiveRun | None, coro: Any) -> Any:
        """Await ``coro`` (the planner) unless a newer message replaces this run first; None = replaced."""
        if handle is None:
            return await coro
        work = asyncio.ensure_future(coro)
        stop = asyncio.ensure_future(handle.superseded.wait())
        try:
            await asyncio.wait({work, stop}, return_when=asyncio.FIRST_COMPLETED)
            if handle.superseded.is_set():
                if not work.done():
                    work.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await work
                return None
            return work.result()
        finally:
            stop.cancel()
            if not work.done():
                work.cancel()

    async def _plan_while_classifying(
        self, strategy: Any, goal: str, context: dict[str, Any]
    ) -> tuple[Plan | None, TurnRoute, str]:
        """Plan and ask the fast router's classifier at the same time (PAI-ORCH-036).

        The classifier (2 to 2.5 s in traces) used to run BEFORE planning on every request the rules could not
        decide, and nearly all of those turned out to need the plan anyway. Now: ACT keeps the plan (the events it
        held back are published in order); CHAT cancels it, drops its events and returns the chat-only plan, exactly as
        if the classifier had answered first. Returns (plan or None when superseded, route, how)."""
        held = HeldEvents()

        async def speculative() -> Plan | None:
            # Set inside this task only: the hold covers this planner run and nothing else of the request.
            HELD_PLANNER_EVENTS.set(held)
            result: Plan | None = await self._until_superseded(
                _RUN_HANDLE.get(None), strategy.plan_first(self.planner, goal, context)
            )
            return result

        planning = asyncio.ensure_future(speculative())
        try:
            async with get_tracer().span("orchestrator.route_classifier") as span:
                route, how = await self.fast_router.classify(goal)
                span.set_attribute("route", route.value)
                span.set_attribute("how", how)
                span.set_attribute("plan_ready_first", planning.done())
            if route is TurnRoute.CHAT:
                planning.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):  # a discarded plan's failure is moot
                    await planning
                held.drop()
                return self.planner.chat_only_plan(goal, context), route, how
            await self.planner.release_held_events(held)
            return await planning, route, how
        finally:
            if not planning.done():
                planning.cancel()

    async def _run_skill(self, user_id: str, kwargs: dict[str, Any]) -> dict[str, Any]:
        """A ``/run <skill>`` message (PAI-ORCH-023): the user's own steps, run in order as one request.

        The steps are pinned as the request's planning strategy; every action still passes the gates every plan
        passes. A skill that cannot start is answered in words and runs nothing."""
        skills = self.skills
        assert skills is not None  # the caller checked
        request_id = kwargs.get("request_id") or uuid.uuid4().hex
        try:
            strategy = await skills.launch(user_id, kwargs["goal"], request_id=request_id)
        except SkillError as exc:
            return self._command_response(
                status="completed",
                command_name=RUN_COMMAND,
                message=str(exc),
                data={"code": exc.code},
                session_id=kwargs.get("session_id"),
                request_id=request_id,
            )
        return await self._following_skill(
            user_id,
            strategy,
            self.run(
                user_id=user_id,
                **{**kwargs, "goal": strategy.launch.goal, "request_id": request_id, "strategy": strategy},
            ),
        )

    async def _following_skill[ResultT: dict[str, Any] | None](
        self, user_id: str, strategy: SkillStrategy, running: Awaitable[ResultT]
    ) -> ResultT:
        """Await a skill run and record how it ended. No result (a resume that found no steps to go on with) = failed."""
        status = SkillRunStatus.FAILED
        try:
            result = await running
            if result is not None:
                status = status_of(result)
            return result
        except asyncio.CancelledError:
            status = SkillRunStatus.STOPPED
            raise
        finally:
            if self.skills is not None:
                await self.skills.finish(user_id, strategy.launch, status)

    async def run(self, *, user_id: str, **kwargs: Any) -> dict[str, Any]:
        """Run a goal for ``user_id`` (arguments: see :meth:`_run`). Every LLM call made while it runs is
        attributed to that user (per-account usage and limit); the attribution ends with the run.

        ``strategy``: a planning strategy with its own steps (a skill run), pinned instead of the configured one."""
        own: HierarchicalStrategy | None = kwargs.pop("strategy", None)
        if (
            own is None
            and getattr(self, "skills", None) is not None
            and not kwargs.get("agent_id")
            and parse_run_command(kwargs.get("goal") or "") is not None
        ):
            return await self._run_skill(user_id, kwargs)
        skills = getattr(self, "skills", None)
        if own is None and skills is not None and skills.config.enabled and not kwargs.get("agent_id"):
            # "make me a skill that ..." is the same as typing /skill new: a draft, never stored by itself
            kwargs["goal"] = draft_command(kwargs.get("goal") or "") or kwargs.get("goal")
            # A phrase that starts a skill is the same as typing /run, unless it answers a question PAI just asked.
            if not self._pending().is_asking(user_id, kwargs.get("session_id")):
                phrase = await skills.command_for_phrase(user_id, kwargs.get("goal") or "")
                if phrase is not None:
                    return await self._run_skill(user_id, {**kwargs, "goal": phrase})
        token = current_user.set(user_id)
        handle: ActiveRun | None = None
        handle_token = None
        strategy_token = None
        try:
            strategy_token = _REQUEST_STRATEGY.set(
                _own_steps(own) if own is not None else await _choose_strategy(self, user_id, kwargs.get("context"))
            )
            goal = kwargs.get("goal") or ""
            if (
                getattr(self, "busy_session_policy", "allow") == "amend"
                and own is None  # the steps of a skill are fixed: a newer message neither amends nor replaces them
                and goal.strip()
                and not kwargs.get("agent_id")
                and not self.command_registry.is_command(goal)
            ):
                handle, kwargs["goal"] = self.session_runs.enter(user_id, kwargs.get("session_id"), goal)
                handle_token = _RUN_HANDLE.set(handle)
                if handle.behind is not None:
                    self._emit(
                        EventType.CHAT_STATUS,
                        {
                            "session_id": kwargs.get("session_id"),
                            "request_id": kwargs.get("request_id"),
                            "stage": "queued",
                            "message": "Waiting for your previous request to finish...",
                        },
                    )
                    if not await self._wait_behind(handle):
                        return self._superseded_result(kwargs.get("request_id"))
                handle.phase = Phase.PLANNING
            return await self._run(user_id=user_id, **kwargs)
        except Exception:
            # A request that raised (empty plan, planner down, ...) never reaches the final status below, so a client
            # following `chat.status` would wait for an end that never comes. Say it failed, then let the caller handle it.
            self._emit(
                EventType.CHAT_STATUS,
                {
                    "session_id": kwargs.get("session_id"),
                    "request_id": kwargs.get("request_id"),
                    "stage": "failed",
                    "message": "Failed",
                },
            )
            raise
        finally:
            if handle is not None:
                self.session_runs.leave(handle)
            if handle_token is not None:
                _RUN_HANDLE.reset(handle_token)
            if strategy_token is not None:
                _REQUEST_STRATEGY.reset(strategy_token)
            current_user.reset(token)

    def _request_strategy(self) -> PlanningStrategy:
        """The strategy pinned to the running request. Outside a request (a resume, a direct call) the live default;
        an orchestrator built without a registry (bare unit tests) behaves from its ``staged_planning`` flags."""
        pinned = _REQUEST_STRATEGY.get()
        if pinned is not None:
            return pinned[0]
        registry: StrategyRegistry | None = getattr(self, "strategies", None)
        if registry is not None:
            return registry.get(registry.default)
        return _legacy_strategy(self)

    async def _wait_behind(self, handle: ActiveRun) -> bool:
        """Wait for the acting run this one is queued behind. False = a newer message replaced this one meanwhile."""
        behind = handle.behind
        waiters = {asyncio.ensure_future(behind.finished.wait()), asyncio.ensure_future(handle.superseded.wait())}
        try:
            await asyncio.wait(waiters, timeout=self.busy_session_wait_seconds, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for w in waiters:
                w.cancel()
        if handle.superseded.is_set():
            return False
        if not behind.finished.is_set():
            logger.warning(
                "Session {}: the earlier request is still running after {:.0f}s; going ahead",
                handle.key[1],
                self.busy_session_wait_seconds,
            )
        return True

    async def _run(
        self,
        *,
        user_id: str,
        goal: str,
        session_id: str | None = None,
        agent_id: str | None = None,
        source_device_id: str | None = None,
        context: dict[str, Any] | None = None,
        request_id: str | None = None,
        reply_sink: ReplySink | None = None,
    ) -> dict[str, Any]:
        """``request_id``: pass the client's Idempotency-Key so task-level idempotency
        (request_id:spec_id) lines up with the goal-level one.

        ``reply_sink``: receives the assistant's reply incrementally (sanitized) while it is
        generated. ``chat.delta`` events are also published on the bus either way."""

        if not self._initialized:
            await self.initialize()

        if not goal or not goal.strip():
            raise ValueError("Goal cannot be empty")

        # ---- Built-in slash command? Bypass the whole pipeline.
        if self.command_registry.is_command(goal):
            return await self._handle_command(
                raw=goal.strip(),
                user_id=user_id,
                session_id=session_id,
                source_device_id=source_device_id,
            )

        # ---- Create execution context ----
        execution_context = await self.context_manager.create_context(
            user_id=user_id,
            session_id=session_id,
            agent_id=agent_id,
            source_device_id=source_device_id,
            goal=goal,
            metadata=context or {},
        )
        if request_id:
            execution_context.request_id = request_id
        await self._apply_user_profile(execution_context)
        if execution_context.origin is None:
            # Who started this: a person typing, a person speaking, or an agent acting alone.
            if agent_id:
                execution_context.origin = Origin.AGENT_AUTONOMOUS
            elif (context or {}).get("mode") == "voice":
                execution_context.origin = Origin.VOICE
            else:
                execution_context.origin = Origin.USER_DIRECT

        # The previous turn asked a question (chat.ask) and this message answers it: plan the WHOLE original request.
        planning_goal = goal
        own_steps = bool(getattr(self._request_strategy(), "own_outline", False))  # a skill run (PAI-ORCH-023)
        pending = None if agent_id or own_steps else self._pending().take(user_id, execution_context.session_id)
        if pending is not None:
            planning_goal = resume_goal(pending, goal)

        logger.info(
            "Orchestrating request={} user={} goal={!r}",
            execution_context.request_id,
            user_id,
            goal,
        )

        tracer = get_tracer()
        t_start = time.perf_counter()

        with tracer.start_trace(
            "orchestrator.run",
            trace_id=execution_context.request_id,
            attributes={
                "user_id": user_id,
                "session_id": execution_context.session_id,
                "source_device_id": source_device_id,
                "goal": goal[:500],
                "request_id": execution_context.request_id,
                "origin": str(getattr(execution_context.origin, "value", execution_context.origin) or ""),
                "mode": str(
                    (context or {}).get("mode") or ""
                ),  # "voice" for spoken turns: shown in the admin Traces list
            },
        ) as trace_session:
            if pending is not None and pending.request_id and planning_goal != goal:
                # This message continues an earlier request (its answer, or the correction after it failed): link the
                # two traces for the admin overview (ids only, PAI-OBS-009).
                record_follow_up(
                    FollowUpKind.CORRECTION if pending.failed else FollowUpKind.ANSWER, pending.request_id
                )
            # ── Device snapshot at request start ──
            # Records the exact set of devices visible to this user *before*
            # any planning happens. If a request fails with "no capabilities",
            # the diff between this snapshot and what the router later reports
            # tells you whether devices were lost mid-request.
            async with tracer.span(
                "orchestrator.device_snapshot",
                user_id=user_id,
            ) as dev_span:
                try:
                    devices = await self.device_manager.list_devices(user_id)
                    dev_span.set_attribute("count", len(devices))
                    dev_span.set_attribute(
                        "devices",
                        [
                            {
                                "id": d.id,
                                "name": getattr(d, "name", "") or "",
                                "type": getattr(d, "device_type", "unknown"),
                                "status": (d.status.value if hasattr(d.status, "value") else str(d.status)),
                                "user_id": getattr(d, "user_id", None),
                                "connected": d.id in self.device_manager._connections,
                            }
                            for d in devices
                        ],
                    )
                except Exception as exc:  # noqa: BLE001 - boundary: logged, request continues
                    dev_span.set_error(str(exc))
                    logger.warning("Device snapshot failed: {}", exc)

            # ---- Publish goal event ----
            goal_event = {
                "request_id": execution_context.request_id,
                "user_id": user_id,
                "session_id": execution_context.session_id,
                "goal": goal,
                "source_device_id": source_device_id,
            }
            async with tracer.span(
                "orchestrator.publish_goal",
                event="agent.goal",
                side_effect=True,
                goal=goal,
                **{k: v for k, v in goal_event.items() if k != "goal"},
            ):
                await self._publish("agent.goal", goal_event)
                self._emit(
                    EventType.CHAT_STATUS,
                    {
                        "session_id": execution_context.session_id,
                        "request_id": execution_context.request_id,
                        "stage": "planning",
                        "message": "Understanding your request...",
                    },
                )

            # ---- Build planning context ----
            planning_context = execution_context.to_dict()
            if context:
                planning_context.update(context)
            planning_context["user_id"] = user_id
            planning_context["source_device_id"] = source_device_id
            strategy = self._request_strategy()
            planning_context[OFFER_CONTINUE_CONTEXT_KEY] = strategy.offers_continue  # the planner offers plan.continue
            planning_context.pop(STRATEGY_OVERRIDE_KEY, None)  # a request knob, not planner input
            pinned = _REQUEST_STRATEGY.get()
            async with tracer.span("orchestrator.strategy") as strategy_span:
                strategy_span.set_attribute("strategy", strategy.name.value)
                if pinned is not None:
                    strategy_span.set_attribute("chosen_by", pinned[1].chosen_by.value)
                    strategy_span.set_attribute("reason", pinned[1].reason)

            # ---- "try again" (PAI-ORCH-035 phase B): rerun the same plan, plan it again, or explain first ----
            retry_turn = None if own_steps else await self._retry_turn(goal, execution_context)
            if retry_turn is not None and retry_turn.planning_goal:
                planning_goal = retry_turn.planning_goal
            elif retry_turn is not None and retry_turn.plan is not None:
                planning_goal = retry_turn.plan.goal  # the request being rerun, not the words "try again"

            # ---- Route: plain conversation skips the planner LLM call ----
            # When the rules cannot tell and the classifier's model call is needed, a plain first plan is made WHILE it
            # runs (speculative planning, PAI-ORCH-036) instead of after it; the classifier's answer is then taken in the
            # planner span below.
            classify_while_planning = False
            async with tracer.span("orchestrator.route") as route_span:
                if retry_turn is not None and retry_turn.planning_goal is None:
                    route, route_how = TurnRoute.ACT, "retry"  # nothing to classify: a rerun or an explanation
                elif own_steps:
                    route, route_how = TurnRoute.ACT, "skill"
                else:
                    quick = self.fast_router.quick(planning_goal)
                    if quick is not None:
                        route, route_how = quick
                    elif (
                        self.speculative_planning
                        and retry_turn is None
                        and not isinstance(strategy, HierarchicalStrategy)
                    ):
                        route, route_how = TurnRoute.ACT, "llm_while_planning"
                        classify_while_planning = True
                    else:
                        route, route_how = await self.fast_router.classify(planning_goal)
                route_span.set_attribute("route", route.value)
                route_span.set_attribute("how", route_how)

            # ---- Planner (span covers full planner work) ----
            hier: HierarchicalRun | None = None  # the running outline of a hierarchical request
            nothing_ran = False  # its first step could not even be planned: only the closing reply is left
            async with tracer.span(
                "orchestrator.planner",
                goal=goal[:200],
            ) as planner_span:
                planner_span.set_attribute("strategy", strategy.name.value)
                if retry_turn is not None and retry_turn.plan is not None:
                    plan = retry_turn.plan  # the same plan again: no planner call
                    planner_span.set_attribute("retry", retry_turn.choice.decision.value)
                elif retry_turn is not None and retry_turn.explain:
                    plan = self.planner.chat_only_plan(goal, planning_context)
                    plan.tasks[0].parameters["answer"] = retry_turn.explain  # said as written, no model call
                    plan.metadata["retry_explained"] = retry_turn.parent_plan_id
                    planner_span.set_attribute("retry", retry_turn.choice.decision.value)
                elif route is TurnRoute.CHAT:
                    plan = self.planner.chat_only_plan(planning_goal, planning_context)
                    planner_span.set_attribute("fast_chat_path", True)
                elif isinstance(strategy, HierarchicalStrategy):
                    # an outline, then ONE step at a time; the plan here is the first wave of steps (or the whole goal in
                    # one shot when the outline is not usable)
                    started: HierarchicalStart | None = await self._until_superseded(
                        _RUN_HANDLE.get(None), self._hier.start(strategy, planning_goal, planning_context)
                    )
                    plan = cast("Plan", started.plan if started is not None else None)  # None = superseded, handled below
                    hier = started.run if started is not None else None
                    nothing_ran = started is not None and started.nothing_ran
                    if started is not None and started.run is None:
                        planner_span.set_attribute("hierarchical_fallback", started.fallback_reason or "unknown")
                elif classify_while_planning:
                    plan, route, route_how = await self._plan_while_classifying(
                        strategy, planning_goal, planning_context
                    )
                    planner_span.set_attribute("speculative_planning", route.value)
                    if route is TurnRoute.CHAT:
                        planner_span.set_attribute("fast_chat_path", True)
                else:
                    plan = await self._until_superseded(
                        _RUN_HANDLE.get(None),
                        strategy.plan_first(self.planner, planning_goal, planning_context),
                    )
                _handle = _RUN_HANDLE.get(None)
                if _handle is not None and (plan is None or _handle.superseded.is_set()):
                    planner_span.set_attribute("superseded", True)
                    self._emit(
                        EventType.CHAT_STATUS,
                        {
                            "session_id": execution_context.session_id,
                            "request_id": execution_context.request_id,
                            "stage": "superseded",
                            "message": "Replaced by your newer message",
                        },
                    )
                    return self._superseded_result(execution_context.request_id)
                if _handle is not None:
                    _handle.phase = Phase.ACTING
                plan_id = plan.id
                task_specs = plan.tasks

                planner_span.set_attribute("plan_id", plan_id)
                planner_span.set_attribute("task_count", len(task_specs))
                set_attribute_once(planner_span, "plan", plan_view(plan))

            logger.info(
                "Created plan={} with {} tasks",
                plan_id,
                len(task_specs),
            )
            self._emit(
                EventType.CHAT_STATUS,
                {
                    "session_id": execution_context.session_id,
                    "request_id": execution_context.request_id,
                    "stage": "planned",
                    "message": f"Plan ready: {len(task_specs)} step(s)",
                    "task_count": len(task_specs),
                    "task_capabilities": [getattr(t, "capability", "?") for t in task_specs],
                },
            )

            if not task_specs:
                trace_session.set_status("failed")
                raise OrchestrationError("Planner returned an empty plan")

            # ---- State at planning time (trace only; see pai.causal) ----
            async with tracer.span("state.snapshot") as snap_span:
                snap_span.set_attribute(
                    "snapshot",
                    await capture_state_snapshot(
                        device_manager=self.device_manager,
                        user_id=user_id,
                        source_device_id=execution_context.source_device_id,
                        prompt_registry=getattr(getattr(self.planner, "goal_decomposer", None), "prompts", None),
                        plugin_manager=self.plugin_manager,
                        include_plugins=any(
                            getattr(t, "capability", None) not in CHAT_CAPABILITY_IDS for t in task_specs
                        ),
                    ),
                )

            # ---- Publish plan.created ----
            plan_event = {
                "request_id": execution_context.request_id,
                "session_id": execution_context.session_id,
                "plan_id": plan_id,
                "user_id": user_id,
                "goal": goal,
                "task_count": len(task_specs),
            }
            async with tracer.span(
                "orchestrator.publish_plan_created", event="plan.created", side_effect=True, **plan_event
            ):
                await self._publish("plan.created", plan_event)

            # ---- Execute plan ----
            async with tracer.span(
                "orchestrator.execute_plan",
                plan_id=plan_id,
                task_count=len(task_specs),
                tasks=[task_spec_view(t) for t in task_specs],
            ) as exec_span:
                rerun = retry_turn is not None and retry_turn.plan is not None
                if nothing_ran:
                    result = {}  # `drive` composes the reply that says what did not run and why
                else:
                    result = await self._execute_plan(
                        plan=plan,
                        task_specs=task_specs,
                        context=execution_context,
                        reply_sink=reply_sink,
                        allow_replan=hier is None,  # an outline re-expands a failed step itself
                        # a rerun reuses what completed steps already produced: they are never sent again
                        prior_outputs=retry_turn.prior if rerun and retry_turn is not None else None,
                    )
                if rerun and retry_turn is not None:
                    result = {
                        **result,
                        "retry_of": retry_turn.parent_plan_id,
                        "reused": sorted(retry_turn.prior),
                        "adopted": sorted(retry_turn.adopted),
                    }
                stage = 1
                if hier is not None:
                    plan, task_specs, result = await self._hier.drive(
                        hier, plan, result, context=execution_context, reply_sink=reply_sink
                    )
                while hier is None and not self.is_cancel_requested(
                    execution_context.request_id
                ) and strategy.wants_next_stage(task_specs, result, stage=stage):
                    stage += 1
                    plan, task_specs, result = await self._run_next_stage(
                        goal=planning_goal,
                        # the checklist of the request goes with it into the next stage (made once per request)
                        planning_context={
                            **planning_context,
                            **self._carried_requirements(plan),
                        },
                        previous=result,
                        stage=stage,
                        context=execution_context,
                        reply_sink=reply_sink,
                        parent_plan_id=self._get_id(plan),
                    )
                exec_span.set_attribute(
                    "status",
                    result.get("status", "unknown"),
                )
                exec_span.set_attribute(
                    "completed",
                    len(result.get("completed", [])),
                )
                exec_span.set_attribute(
                    "failed",
                    len(result.get("failed", [])),
                )
                exec_span.set_attribute(
                    "results", result_entries_view(result.get("results"), {t.id: t.capability for t in task_specs})
                )

            if not agent_id and not own_steps:  # a short message after a skill run is a new request, not a correction
                self._remember_failed_run(
                    result, user_id, execution_context.session_id, planning_goal, execution_context.request_id
                )

            # ---- Persist conversation ----
            async with tracer.span("orchestrator.persist_interaction", side_effect=True):
                await self.context_manager.record_interaction(
                    user_id=user_id,
                    user_message=goal,
                    response=result,
                    session_id=execution_context.session_id,
                )

            # ---- Memory (fire-and-forget, tracked) ----
            success = result.get("status") == "completed"

            # Snapshot capabilities at write time so the memory entry
            # records what was true *when it was recorded*. Combined
            # with `success`, this lets recall filter stale entries
            # after capabilities change.
            capabilities: set[str] | None = None
            if self.capability_router is not None:
                try:
                    capabilities = set(
                        (
                            await self.capability_router.list_capabilities(
                                user_id,
                            )
                        )
                        or []
                    )
                except Exception as exc:  # noqa: BLE001 - boundary: logged, request continues
                    logger.debug(
                        "Could not snapshot capabilities for memory: {}",
                        exc,
                    )

            self._tracker.spawn(
                self._store_interaction(
                    goal=goal,
                    result=result,
                    user_id=user_id,
                    session_id=execution_context.session_id,
                    request_id=execution_context.request_id,
                    success=success,
                    capabilities=capabilities,
                    # what the plan needed corrected (closed-set codes), kept with the goal's procedure on success
                    pitfalls=list((plan.metadata or {}).get("corrections") or []) if self.plan_lessons else None,
                ),
                name=f"store_interaction:{execution_context.request_id}",
            )

            # ---- Final status ----
            elapsed_ms = (time.perf_counter() - t_start) * 1000
            logger.info(
                "orchestrator.run complete: status={} duration={:.1f}ms",
                result.get("status", "unknown"),
                elapsed_ms,
            )
            trace_session.set_status(result.get("status", "completed"), **self._outcome_for_trace(result))

            self._emit(
                EventType.CHAT_STATUS,
                {
                    "session_id": execution_context.session_id,
                    "request_id": execution_context.request_id,
                    "stage": result.get("status", "done"),
                    "message": "Done" if result.get("status") == "completed" else "Failed",
                },
            )

            return result

    # =============================================================
    # PLAN EXECUTION
    # =============================================================

    def is_cancel_requested(self, request_id: str) -> bool:
        # getattr: an orchestrator assembled without __init__ (test doubles) has nothing cancelled.
        return request_id in getattr(self, "_cancel_requested", ())

    async def cancel_request(self, request_id: str, *, user_id: str) -> KillRunResult | None:
        """Cancel a whole running request: every pending step never starts, every running step is told to stop
        (``DAGScheduler.kill_run``: pending first, so killing a running step cannot let a dependent slip in).

        Returns the ``KillRunResult``, or None when no live run has that request id (finished, or never ran here).
        Raises ``PermissionError`` for someone else's run. A step whose capability cannot be cancelled once started
        keeps running (``not_cancellable``); it is reported, never forced. The run then ends as ``cancelled``: no next
        stage is planned and nothing is replanned."""
        dag = self.dag_scheduler
        owner = dag.owner_of(request_id) if dag is not None else None
        if owner is None:
            return None
        if owner != user_id:
            raise PermissionError("not your plan")
        self._cancel_requested[request_id] = None
        while len(self._cancel_requested) > _MAX_CANCEL_REQUESTS:
            self._cancel_requested.popitem(last=False)
        return await dag.kill_run(request_id)

    async def _execute_plan(
        self,
        *,
        plan: Any,
        task_specs: list[TaskSpec],
        context: ExecutionContext,
        reply_sink: ReplySink | None = None,
        stage: int = 1,
        carried: dict[str, Any] | None = None,
        prior_outputs: dict[str, dict[str, Any]] | None = None,
        context_outputs: dict[str, dict[str, Any]] | None = None,
        allow_replan: bool = True,
    ) -> dict[str, Any]:
        """Run a plan and keep a record of it (``plans`` table): written before the first step and closed after the
        last, so a plan that was running when the process died shows as ``interrupted`` and not as running forever."""
        await self._record_plan_started(plan, context, stage)
        try:
            result = await self._execute_plan_body(
                plan=plan,
                task_specs=task_specs,
                context=context,
                reply_sink=reply_sink,
                stage=stage,
                carried=carried,
                prior_outputs=prior_outputs,
                context_outputs=context_outputs,
                allow_replan=allow_replan,
            )
        except asyncio.CancelledError:
            await self._record_plan_ended(plan, "interrupted", None)
            raise
        except Exception:
            await self._record_plan_ended(plan, "failed", None)
            raise
        if self.is_cancel_requested(context.request_id):
            result = {**result, "cancelled": True}
            await self._record_plan_ended(plan, "cancelled", result)
            return result
        await self._record_plan_ended(plan, "completed" if result.get("status") == "completed" else "failed", result)
        return result

    async def prepare_resume(
        self, *, plan_id: str, user_id: str, source_device_id: str | None = None, auto: bool = False
    ) -> ResumeJob:
        """Validate a resume and claim the plan. Raises ``PlanResumeError`` (stable code + HTTP status) when it cannot.

        Only a plan that is ``interrupted`` (the server stopped while it ran) can be resumed. The claim moves it to
        ``superseded`` atomically, so two resumes cannot both run it. What is carried over: the stored output of every
        step that completed. What is not: any approval (every remaining step goes through authorization and the
        confirmation dialog as for a new request)."""
        repo = self.plan_repo
        attempts = getattr(self.task_manager, "attempt_repo", None)
        if repo is None or attempts is None:
            raise PlanResumeError("not_recorded", "Plans are not recorded on this server.", 503)
        row = await repo.get(plan_id, user_id=user_id)
        if row is None:
            raise PlanResumeError("not_found", "Plan not found.", 404)
        if row["status"] != "interrupted":
            raise PlanResumeError(
                "not_interrupted", f"Only an interrupted plan can be resumed (this one is {row['status']})."
            )
        if not row["tasks"]:
            raise PlanResumeError("not_resumable", "The steps of this plan were not kept, so it cannot be resumed.")
        specs = [spec_from_record(t) for t in row["tasks"]]
        rows = await repo.list_for_goal(row["goal_id"], user_id=user_id)
        prior, adopted = await self._carried_state(row, rows, specs, attempts=attempts, user_id=user_id)
        if not await repo.set_status(plan_id, "superseded", {"resumed": True}):
            raise PlanResumeError("already_taken", "This plan was just resumed or changed by another request.")
        plan = Plan(
            goal=row["goal"],
            tasks=specs,
            metadata={
                "goal_id": row["goal_id"],
                "parent_plan_id": row["id"],
                "kind": "resume",
                "version": row["version"] + 1,
                **({"auto_resume": True} if auto else {}),
                # a wave of a hierarchical outline keeps what the rest of the outline needs (no approval is carried)
                **{k: v for k, v in (row.get("extra") or {}).items() if k.startswith("outline")},
            },
        )
        context = ExecutionContext(
            user_id=user_id,
            session_id=row["session_id"],
            origin=Origin.USER_DIRECT,
            source_device_id=source_device_id,
            goal=row["goal"],
            adopted_tasks=dict(adopted),
        )
        return ResumeJob(row=row, plan=plan, specs=specs, prior=prior, context=context, adopted=adopted)

    async def _carried_state(
        self,
        row: dict[str, Any],
        rows: list[dict[str, Any]],
        specs: list[TaskSpec],
        *,
        attempts: Any,
        user_id: str,
    ) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
        """What a resume or a retry carries over from earlier runs of the goal: the stored output of every step that
        completed (``prior``), and the runtime task of every other step an earlier run still owns (``adopted``: recovery
        re-queued it after a restart, it finished, or recovery refused to re-send it), which is joined, never sent again
        under the new run's idempotency key (ISS-0269). ``attempts`` is the task-attempt repository."""
        request_ids = request_ids_of(rows, row["goal_id"])
        found = await attempts.latest_completed_outputs(request_ids, user_id=user_id, stage=row["stage"])
        prior = {sid: v for sid, v in found.items() if sid in {s.id for s in specs}}
        adopted: dict[str, str] = {}
        adopt = getattr(self.task_manager, "adoptable_tasks", None)
        if callable(adopt):
            adopted = await adopt(
                request_ids,
                [s.id for s in specs if s.id not in prior],
                stage=row["stage"],
                user_id=user_id,
                session_id=row["session_id"],
            )
        return prior, adopted

    # =============================================================
    # "TRY AGAIN" (PAI-ORCH-035 phase B)
    # =============================================================

    def _retry_offers(self) -> RetryOffers:
        """The explanations waiting for a yes (created on first use, so an orchestrator built without __init__ works)."""
        offers = getattr(self, "_retry_offer_store", None)
        if offers is None:
            offers = RetryOffers(ttl_seconds=getattr(self, "retry_window_minutes", 60) * 60.0)
            self._retry_offer_store = offers
        return offers

    async def _retry_turn(self, goal: str, context: ExecutionContext) -> RetryTurn | None:
        """What a "try again" message turns this request into, or None (not a retry, nothing to retry, switch off):
        the request is then planned as today. Decided in code from the stored plan record (retry_request.py); never a
        model call, and never an approval: a rerun runs under this request's fresh id with ``pre_approved`` False."""
        if not getattr(self, "retry_without_replan", False) or context.agent_id or self.plan_repo is None:
            return None
        offer = self._retry_offers().take(context.user_id, context.session_id)  # any message consumes the offer
        said_yes = offer is not None and is_retry_yes(goal)
        if not said_yes and not is_retry_message(goal):
            return None
        tracer = get_tracer()
        async with tracer.span("orchestrator.retry", said_yes=said_yes) as span:
            try:
                turn = await self._decide_retry(goal, context, offer.plan_id if said_yes and offer else None)
            except Exception as exc:  # noqa: BLE001 - boundary: "try again" then goes the old way (planned)
                logger.warning("try again: could not decide, planning as usual: {}", exc)
                span.set_error(f"retry_failed: {exc}")
                return None
            if turn is None:
                span.set_attribute("decision", "none")
                return None
            span.set_attribute("decision", turn.choice.decision.value)
            span.set_attribute("reason", turn.choice.reason.value)
            span.set_attribute("parent_plan_id", turn.parent_plan_id)
            record_follow_up(FollowUpKind.RETRY, turn.parent_request_id, plan_id=turn.parent_plan_id)
            if turn.choice.steps:
                span.set_attribute("steps", turn.choice.steps)
            if turn.plan is not None:
                span.set_attribute("plan_id", turn.plan.id)
                span.set_attribute("reused", sorted(turn.prior))
                span.set_attribute("adopted", sorted(turn.adopted))
            return turn

    async def _decide_retry(self, goal: str, context: ExecutionContext, yes_plan_id: str | None) -> RetryTurn | None:
        repo = self.plan_repo
        if repo is None:
            return None
        if yes_plan_id is not None:
            row = await repo.get(yes_plan_id, user_id=context.user_id)
            if row is None or row.get("status") != "failed" or row.get("session_id") != context.session_id:
                return None
            return await self._rerun_turn(goal, row, RetryChoice(RetryDecision.RERUN, RetryReason.USER_SAID_YES), context)
        rows = await repo.list_recent(context.user_id, limit=RETRY_SCAN_LIMIT)
        row = find_target(
            rows, session_id=context.session_id, now=datetime.now(UTC), window_minutes=self.retry_window_minutes
        )
        if row is None:
            return None
        row = dict(row)
        outcome = row.get("outcome") or {}
        classes = outcome.get("failure_classes") or {}
        unsafe = unsafe_timeouts(
            classes, row.get("tasks") or [], self._irreversible_capabilities() | self._builtin_manual_capabilities()
        )
        choice = decide(classes, not_done=outcome.get("not_done") or [], unsafe_steps=unsafe)
        if choice is None:  # failed, but no class was recorded (an older record): the plan is not trusted
            choice = RetryChoice(RetryDecision.REPLAN, RetryReason.UNKNOWN_FAILURE)
        if choice.decision is RetryDecision.RERUN:
            return await self._rerun_turn(goal, row, choice, context)
        if choice.decision is RetryDecision.REPLAN:
            return self._replan_turn(goal, row, choice)
        # denied / ask first: say what happened and wait for an explicit yes (a denial is never worked around)
        self._retry_offers().remember(context.user_id, context.session_id, row["id"], choice.decision)
        caps = {str(t.get("id")): str(t.get("capability")) for t in row.get("tasks") or [] if isinstance(t, dict)}
        return RetryTurn(
            choice=choice, parent_plan_id=row["id"], explain=explanation(choice, caps), parent_request_id=request_id_of(row)
        )

    @staticmethod
    def _replan_turn(goal: str, row: dict[str, Any], choice: RetryChoice) -> RetryTurn:
        """Plan the request again, told what happened (capability ids and failure codes only, as the correction of a
        failed run is: ``pending_question.resume_goal``)."""
        original, happened = replan_note(str(row.get("goal") or ""), row)
        pending = Pending(goal=original, question="", at=time.monotonic(), failed=happened)
        return RetryTurn(
            choice=choice,
            parent_plan_id=row["id"],
            planning_goal=resume_goal(pending, goal),
            parent_request_id=request_id_of(row),
        )

    async def _rerun_turn(
        self, goal: str, row: dict[str, Any], choice: RetryChoice, context: ExecutionContext
    ) -> RetryTurn | None:
        """Claim the failed plan and build its rerun: version N+1 of the same goal (``kind: retry``), the outputs of its
        completed steps carried over, steps an earlier run still owns joined. A plan that cannot be rerun as one plan
        (staged, replaced, an outline, nothing recorded) is planned again instead. None = another request claimed it."""
        repo = self.plan_repo
        if repo is None:
            return None
        attempts = getattr(self.task_manager, "attempt_repo", None)
        goal_rows = await repo.list_for_goal(row["goal_id"], user_id=context.user_id)
        if attempts is None or not rerunnable(goal_rows):
            return self._replan_turn(goal, row, RetryChoice(RetryDecision.REPLAN, RetryReason.NOT_RERUNNABLE))
        specs = [spec_from_record(t) for t in row["tasks"]]
        prior, adopted = await self._carried_state(row, goal_rows, specs, attempts=attempts, user_id=context.user_id)
        if not await repo.claim_failed(row["id"]):
            return None
        plan = Plan(
            goal=row["goal"],
            tasks=specs,
            metadata={
                "goal_id": row["goal_id"],
                "parent_plan_id": row["id"],
                "kind": RETRY_KIND,
                "version": int(row.get("version") or 1) + 1,
                "retry_reason": choice.reason.value,
            },
        )
        # Trusted server code only: join what an earlier run still owns. pre_approved stays False: every step that runs
        # is authorized and confirmed like a new request; nothing approved for the failed run carries over.
        context.adopted_tasks = dict(adopted)
        return RetryTurn(
            choice=choice,
            parent_plan_id=row["id"],
            plan=plan,
            prior=prior,
            adopted=adopted,
            parent_request_id=request_id_of(row),
        )

    async def run_resume(self, job: ResumeJob) -> dict[str, Any]:
        """Run a claimed resume: the steps that did not complete run through the normal path; the others are reused.
        A plan that was one wave of a hierarchical outline then carries on with the steps that had not started.

        Traced under the resume's own request id (`orchestrator.resume`), linked to the interrupted request's trace."""
        ctx = job.context
        with get_tracer().start_trace(
            "orchestrator.resume",
            trace_id=ctx.request_id,
            attributes={
                "user_id": ctx.user_id,
                "session_id": ctx.session_id,
                "source_device_id": ctx.source_device_id,
                "goal": str(job.row.get("goal") or "")[:500],
                "request_id": ctx.request_id,
                "plan_id": job.plan.id,
                "resumed_from": job.row["id"],
                "auto_resume": bool((job.plan.metadata or {}).get("auto_resume")),
            },
        ) as trace_session:
            record_follow_up(FollowUpKind.RESUME, request_id_of(job.row), plan_id=job.row["id"])
            result = await self._run_resume_body(job)
            trace_session.set_status(result.get("status", "completed"), **self._outcome_for_trace(result))
            return result

    async def _run_resume_body(self, job: ResumeJob) -> dict[str, Any]:
        outline_result = await self._resume_outline(job)
        if outline_result is not None:
            return outline_result
        result = await self._execute_plan(
            plan=job.plan, task_specs=job.specs, context=job.context, stage=job.row["stage"], prior_outputs=job.prior
        )
        return {**result, "resumed_from": job.row["id"], "reused": sorted(job.prior), "adopted": sorted(job.adopted)}

    async def _resume_outline(self, job: ResumeJob) -> dict[str, Any] | None:
        """``run_resume`` for a wave of a hierarchical outline (None: not one). The strategy is pinned for the run, since
        a resume has no request of its own to choose it."""
        registry: StrategyRegistry | None = getattr(self, "strategies", None)
        extra = job.row.get("extra") or {}
        if registry is None or not extra.get("outline"):
            return None
        if extra.get(LAUNCH_RECORD_KEY) and self.skills is not None:
            skill = await self.skills.relaunch(extra)
            token = _REQUEST_STRATEGY.set(_own_steps(skill))
            try:
                return await self._following_skill(job.context.user_id, skill, self._hier.resume(job, skill))
            finally:
                _REQUEST_STRATEGY.reset(token)
        strategy = registry.strategies.get(PlanningStrategyName.HIERARCHICAL)
        if not isinstance(strategy, HierarchicalStrategy):
            return None
        token = _REQUEST_STRATEGY.set((strategy, StrategyChoice(strategy=strategy.name, chosen_by=StrategyChosenBy.CONFIG, reason="resume of an outline")))
        try:
            return await self._hier.resume(job, strategy)
        finally:
            _REQUEST_STRATEGY.reset(token)

    @property
    def _hier(self) -> HierarchicalFlow:
        """The hierarchical strategy's side of the orchestrator (stateless: made around ``self`` when needed)."""
        return HierarchicalFlow(self)

    async def resume_plan(self, *, plan_id: str, user_id: str, source_device_id: str | None = None) -> dict[str, Any]:
        """``prepare_resume`` then ``run_resume`` in one call."""
        job = await self.prepare_resume(plan_id=plan_id, user_id=user_id, source_device_id=source_device_id)
        return await self.run_resume(job)

    def spawn_resume(self, job: ResumeJob, on_done: Any) -> None:
        """Run a claimed resume in the background (tracked: shutdown cancels it and its plan closes as ``interrupted``)
        and hand the outcome to ``on_done(job, result_or_exception)``."""

        async def _go() -> None:
            try:
                outcome: Any = await self.run_resume(job)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.exception("Resumed plan {} failed: {}", job.plan.id, exc)
                outcome = exc
            await on_done(job, outcome)

        self._tracker.spawn(_go(), name=f"resume:{job.plan.id}")

    async def _record_plan_started(self, plan: Any, context: ExecutionContext, stage: int) -> None:
        if self.plan_repo is None or not isinstance(plan, Plan):
            return
        try:
            meta = plan.metadata or {}
            await self.plan_repo.create(
                plan_row(
                    plan,
                    goal_id=meta.get("goal_id") or context.request_id,
                    user_id=context.user_id,
                    session_id=context.session_id,
                    stage=stage,
                    parent_plan_id=meta.get("parent_plan_id"),
                    version=int(meta.get("version") or 1),
                    kind=meta.get("kind") or ("initial" if stage <= 1 else "stage"),
                    request_id=context.request_id,
                    origin=getattr(context.origin, "value", context.origin),
                )
            )
        except Exception as exc:  # noqa: BLE001 - bookkeeping must never fail the request
            logger.warning("Could not record plan {}: {}", self._get_id(plan), exc)

    async def _record_plan_ended(self, plan: Any, status: str, result: dict[str, Any] | None) -> None:
        if self.plan_repo is None:
            return
        try:
            outcome: dict[str, Any] | None = (
                None
                if result is None
                else {"completed": list(result.get("completed") or []), "failed": list(result.get("failed") or [])}
            )
            if outcome is not None and result is not None:
                # What "try again" decides from (PAI-ORCH-035 4.3): the class of each failed step, and the outcome check.
                classes = failure_classes_of(result.get("results") or [])
                if classes:
                    outcome["failure_classes"] = classes
                if result.get("goal_met"):
                    outcome["goal_met"] = result["goal_met"]
                    not_done = [
                        v.get("reason")
                        for v in (result.get("outcome_check") or {}).get("verdicts") or []
                        if isinstance(v, dict) and v.get("verdict") == "not_done"
                    ]
                    if not_done:
                        outcome["not_done"] = not_done
            await self.plan_repo.set_status(self._get_id(plan), status, outcome)
        except Exception as exc:  # noqa: BLE001 - boundary: logged, request continues
            logger.warning("Could not close the record of plan {}: {}", self._get_id(plan), exc)

    async def _sweep_interrupted_plans(self) -> list[str]:
        """At startup a plan still marked running belongs to a process that no longer exists. Returns their ids."""
        if self.plan_repo is None:
            return []
        try:
            ids = await self.plan_repo.interrupt_live()
            if ids:
                logger.warning("{} plan(s) were running when the server stopped: marked interrupted", len(ids))
            return ids
        except Exception as exc:  # noqa: BLE001 - boundary: logged, request continues
            logger.warning("Could not sweep interrupted plans: {}", exc)
            return []

    def _irreversible_capabilities(self) -> set[str]:
        """Capability ids any known manifest declares ``sideEffects: irreversible`` (a send, a delete, a purchase)."""
        out: set[str] = set()
        pm = self.plugin_manager
        for info in pm.get_catalog() if pm is not None else []:
            try:
                manifest = pm.get_manifest(info.id)
                for cap in getattr(manifest, "capabilities", None) or []:
                    if getattr(cap, "sideEffects", None) == "irreversible":
                        out.add(cap.id)
            except Exception as exc:  # noqa: BLE001
                logger.debug("auto-resume: manifest of {} unreadable: {}", getattr(info, "id", "?"), exc)
        return out

    def _builtin_manual_capabilities(self) -> set[str]:
        """Built-in capabilities that ask the user first (`requires_confirmation`: they reach an outside service, move a
        file, spend money). A built-in declares no `sideEffects`, so these are treated like irreversible ones."""
        reg = getattr(self, "builtin_registry", None) or getattr(
            getattr(self, "capability_router", None), "builtin_registry", None
        )
        try:
            return {c.id for c in reg.list_all() if c.requires_confirmation} if reg is not None else set()
        except Exception:  # noqa: BLE001
            return set()

    async def _unavailable_capabilities(self, user_id: str, capabilities: list[str]) -> set[str]:
        """Capabilities of a plan that can no longer be offered to this user: known to nothing (the plugin was removed)
        or a built-in plugin the user switched off. A DEVICE having the plugin enabled is not checked here (devices
        are still reconnecting at startup): such a step fails through the normal path."""
        router = getattr(self, "capability_router", None)
        reg = getattr(router, "builtin_registry", None)
        gone: set[str] = set()
        try:
            builtin = reg.describe_with_schema() if reg is not None else {}
            enabled = await router._user_enabled_plugin_ids(user_id) if router is not None else set()
            in_manifests = {
                c.id
                for info in self.plugin_manager.get_catalog()
                for c in (getattr(self.plugin_manager.get_manifest(info.id), "capabilities", None) or [])
            }
            for cap in capabilities:
                entry = builtin.get(cap)
                if entry is not None:
                    if entry.get("requires_user_enable") and not any(
                        t.get("plugin_id") in enabled for t in entry.get("targets", [])
                    ):
                        gone.add(cap)
                elif cap not in in_manifests:
                    gone.add(cap)
        except Exception as exc:  # noqa: BLE001
            logger.debug("auto-resume: capability check failed ({}), treating the plan as manual", exc)
            return set(capabilities)
        return gone

    async def _auto_resume_pass(self, plan_ids: list[str]) -> int:
        """Resume the plans THIS restart interrupted that are safe to resume (``pai.plans.auto_resume``), through the
        same ``prepare_resume`` / ``spawn_resume`` path as the route: a step recovery still owns is joined, nothing
        approved before the restart carries over, every step asks as for a new request. Never raises; returns how many
        plans were resumed. A plan that is not eligible stays ``interrupted`` for the user's manual resume."""
        repo = self.plan_repo
        attempts = getattr(self.task_manager, "attempt_repo", None)
        if repo is None or attempts is None:
            return 0
        resumed = 0
        try:
            irreversible = self._irreversible_capabilities() | self._builtin_manual_capabilities()
        except Exception as exc:  # noqa: BLE001
            logger.warning("auto-resume skipped: cannot tell which steps are irreversible: {}", exc)
            return 0
        now = datetime.now(UTC)
        for plan_id in plan_ids:
            if resumed >= self.auto_resume_max_per_start:
                logger.info("auto-resume: limit of {} plans per start reached", self.auto_resume_max_per_start)
                break
            try:
                row = await repo.get(plan_id)
                if row is None:
                    continue
                rows = await repo.list_for_goal(row["goal_id"], user_id=row["user_id"])
                done = await attempts.latest_completed_outputs(
                    request_ids_of(rows, row["goal_id"]), user_id=row["user_id"], stage=row["stage"]
                )
                last = None
                for rid in request_ids_of(rows, row["goal_id"]):
                    for att in await attempts.for_request(rid, user_id=row["user_id"]):
                        last = max(filter(None, [last, att.get("ended_at")]), default=last)
                gone = await self._unavailable_capabilities(
                    row["user_id"], [t.get("capability") for t in row["tasks"] if t.get("capability")]
                )
                reason = ineligible_reason(
                    row,
                    now=now,
                    max_age_minutes=self.auto_resume_max_age_minutes,
                    completed=done.keys(),
                    irreversible=irreversible,
                    unavailable=gone,
                    last_activity=last,
                )
                if reason is None and self.usage_guard is not None:
                    try:
                        await self.usage_guard.check(row["user_id"])
                    except Exception:  # noqa: BLE001  (limit reached)
                        reason = "usage_limit"
                if reason is not None:
                    logger.info("auto-resume: plan {} stays interrupted ({})", plan_id, reason)
                    continue
                job = await self.prepare_resume(plan_id=plan_id, user_id=row["user_id"], auto=True)
                logger.info(
                    "auto-resume: resuming plan {} (origin=auto_resume, request {})", plan_id, job.context.request_id
                )
                self.spawn_resume(job, self._auto_resume_done)
                resumed += 1
                try:
                    self.security_manager.audit_logger.record(
                        AuditEventType.PLAN_AUTO_RESUMED,
                        user_id=row["user_id"],
                        allowed=True,
                        reason="plan resumed automatically after a restart",
                        metadata={
                            "origin": "auto_resume",
                            "plan_id": plan_id,
                            "new_plan_id": job.plan.id,
                            "request_id": job.context.request_id,
                        },
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.debug("auto-resume audit not written: {}", exc)
                await self._notify_auto_resume(row)
            except PlanResumeError as exc:
                logger.info("auto-resume: plan {} not resumed ({})", plan_id, exc.code)
            except Exception as exc:  # noqa: BLE001
                logger.warning("auto-resume of plan {} failed: {}", plan_id, exc)
        return resumed

    async def _notify_auto_resume(self, row: dict[str, Any]) -> None:
        """Tell the owner (push) that their request was picked up again. Best effort."""
        push = getattr(self, "push_service", None)
        if push is None or not getattr(push, "enabled", False) or self.plan_repo is None:
            return
        try:
            from pai.notifications.push_service import PushTokenRepository

            async with self.plan_repo.session_factory() as db:
                tokens = await PushTokenRepository(db).get_for_user(row["user_id"])
            if tokens:
                await push.send(
                    tokens=tokens,
                    title="Resumed after a restart",
                    body=(row["goal"] or "")[:120],
                    data={"type": "plan_auto_resumed", "plan_id": row["id"]},
                )
        except Exception as exc:  # noqa: BLE001
            logger.debug("auto-resume notification not sent: {}", exc)

    async def _auto_resume_done(self, job: ResumeJob, outcome: Any) -> None:
        """Put the outcome of an automatic resume in the plan's chat session (what the resume route does)."""
        if self.plan_repo is None or not job.row.get("session_id"):
            return
        try:
            from pai.api.routes.chat import _format_chat_message
            from pai.storage.repositories.chat import ChatRepository

            if isinstance(outcome, BaseException):
                status, message = "failed", f"Resuming the plan after the restart failed: {outcome}"
            else:
                status = outcome.get("status", "unknown")
                message = _format_chat_message(
                    goal=job.row["goal"],
                    status=status,
                    results=list(outcome.get("results") or []),
                    failed=list(outcome.get("failed") or []),
                )
            async with self.plan_repo.session_factory() as db:
                await ChatRepository(db).append_message(
                    job.row["session_id"],
                    "assistant",
                    message,
                    plan_id=job.plan.id,
                    status=status,
                    metadata={"resumed_from": job.row["id"], "reused": sorted(job.prior), "origin": "auto_resume"},
                )
                await db.commit()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not store the reply of auto-resumed plan {}: {}", job.plan.id, exc)

    async def _output_contracts(self, user_id: str, capabilities: set[str]) -> dict[str, OutputContract]:
        """What each capability declares about its result (shape, and side effects where a manifest says), for the
        outcome check. Unknown or unreadable = no contract (its steps stay ``unchecked``)."""
        shapes: dict[str, Any] = {}
        router = getattr(self, "capability_router", None)
        if router is not None and capabilities:
            try:
                entries = await router.describe_capabilities_with_schema(user_id)
                shapes = {c: (entries.get(c) or {}).get("output") for c in capabilities}
            except Exception as exc:  # noqa: BLE001 - boundary: the check degrades to "unchecked", the request goes on
                logger.warning("outcome check: capability contracts unavailable: {}", exc)
        side_effects = self._declared_side_effects(capabilities)
        return {
            c: OutputContract(
                output=shapes.get(c) if isinstance(shapes.get(c), dict) else None, side_effects=side_effects.get(c)
            )
            for c in capabilities
        }

    def _declared_side_effects(self, capabilities: set[str]) -> dict[str, str]:
        """capability id -> the ``sideEffects`` a known manifest declares for it (only for ``capabilities``)."""
        out: dict[str, str] = {}
        pm = getattr(self, "plugin_manager", None)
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

    def apply_goal_check_flags(self, orchestrator_config: Any) -> None:
        """Switch the model-backed goal checks (PAI-ORCH-035) on or off from ``orchestration.*``: the requirement
        checklist and the plan check live on the planner, the outcome judge here. Called at start and by the reload."""
        self.outcome_check_judge = bool(orchestrator_config.outcome_check_judge)
        self.planner.requirement_checklist = bool(orchestrator_config.requirement_checklist)
        self.planner.plan_check_llm = bool(orchestrator_config.plan_check_llm)

    async def _check_outcome(
        self, plan: Any, all_results: list[dict[str, Any]], context: ExecutionContext
    ) -> OutcomeReport | None:
        """Run the outcome check on the request's results; record it on the plan and in the trace. Bookkeeping: a
        failure here is logged and the request goes on as if the check were off."""
        tracer = get_tracer()
        async with tracer.span("orchestrator.outcome_check", plan_id=self._get_id(plan)) as span:
            try:
                caps = {str(r.get("capability")) for r in all_results if is_tool_entry(r)}
                contracts = await self._output_contracts(context.user_id, caps) if caps else {}
                # the checklist the planner made (phase C), with the steps that cover each part; none = the plan's steps
                checklist = requirements_from_record((getattr(plan, "metadata", None) or {}).get(REQUIREMENTS_METADATA_KEY))
                report = check_outcome(all_results, contracts, checklist)
            except Exception as exc:  # noqa: BLE001 - boundary: never fails the request
                logger.warning("outcome check of plan {} failed: {}", self._get_id(plan), exc)
                span.set_error(f"outcome_check_failed: {exc}")
                return None
            report = await self._judge_outcome(plan, report, all_results, span)
            span.set_attribute("by", "code+judge" if any(v.by is CheckedBy.JUDGE for v in report.verdicts) else "code")
            span.set_attribute("implicit", report.implicit)
            span.set_attribute("goal_met", report.goal_met.value)
            span.set_attribute("verdicts", outcome_trace_view(report))
            span.set_attribute("not_done", [v.requirement for v in report.not_done()])
            if isinstance(getattr(plan, "metadata", None), dict):
                plan.metadata["outcome"] = {"goal_met": report.goal_met.value, "verdicts": outcome_trace_view(report)}
            return report

    async def _judge_outcome(
        self, plan: Any, report: OutcomeReport, all_results: list[dict[str, Any]], span: Any
    ) -> OutcomeReport:
        """Phase D: a small model judges what the code could not (``unchecked`` parts). Never fails the request: any
        problem leaves the report as the code made it."""
        if not getattr(self, "outcome_check_judge", False) or not judgeable(report):
            return report
        try:
            result = await self.outcome_judge.judge(str(getattr(plan, "goal", "") or ""), report, all_results)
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

    async def _replan_failed_steps(
        self,
        *,
        plan: Any,
        ran_specs: list[TaskSpec],
        failed: list[dict[str, Any]],
        context: ExecutionContext,
        stage: int,
        attempt: int,
        all_results: list[dict[str, Any]],
        all_completed: list[str],
        all_failed: list[str],
        context_outputs: dict[str, dict[str, Any]] | None = None,
    ) -> list[TaskSpec] | None:
        """Ask the planner to replace the steps that failed because of their own call, run the replacement, and merge
        the outcome into the plan's results IN PLACE. Returns the replacement steps that ran, or None when nothing was
        run (the planner failed, offered no step, or only repeated a call that already failed): the failures stand.

        What carries over: the steps that worked keep their results; the replaced failures (and the steps skipped
        because of them) are dropped and one ``plan.replan`` note says which and why, so the reply can be honest about it.
        Safety: the planner sees the outputs and the failures only as the boundary-escaped data block staging uses; every
        replacement step is marked tainted (no remembered grant, no pre-approval: each asks again, once) and goes through
        the normal authorization path; a replacement that repeats a failed call exactly is refused."""
        tracer = get_tracer()
        failed_ids = [str(f.get("spec_id") or f.get("task_id")) for f in failed]
        async with tracer.span(
            "orchestrator.replan", plan_id=self._get_id(plan), attempt=attempt, failed_steps=failed_ids
        ) as span:
            self._emit(
                EventType.CHAT_STATUS,
                {
                    "session_id": context.session_id,
                    "request_id": context.request_id,
                    "stage": "replanning",
                    "message": "A step could not be done as planned; trying another way...",
                },
            )
            planning_context = {
                **(getattr(plan, "context", None) or {}),
                "stage": self.staged_max_stages,
                "max_stages": self.staged_max_stages,
                "stage_results": stage_digest(all_results, ran_specs),
                "recovery": True,
            }
            failed_specs = [t for t in ran_specs if t.id in set(failed_ids)]
            for ask in range(MAX_REPEAT_REASKS + 1):
                try:
                    new_plan = await self.planner.create_plan(getattr(plan, "goal", "") or "", planning_context)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Replan {} of plan {} could not be planned: {}", attempt, self._get_id(plan), exc)
                    span.set_error(f"replan_failed: {exc}")
                    return None
                tool_new = [
                    t for t in new_plan.tasks if not self._is_chat_task(t) and t.capability != CONTINUE_CAPABILITY_ID
                ]
                if not tool_new:
                    span.set_attribute("outcome", "nothing_to_run")
                    return None
                repeated = repeated_calls(tool_new, failed_specs)
                if not repeated:
                    break
                span.set_attribute("repeated_calls", repeated)
                logger.info("Replan {} repeats failed call(s) {}: not run", attempt, repeated)
                if ask >= MAX_REPEAT_REASKS:
                    # asked once more with only that fact and it repeated again: the failures stand and the reply says
                    # what failed. The repeat is never run (it would fail the same way).
                    span.set_attribute("outcome", "no_progress")
                    return None
                span.set_attribute("repeat_reasked", True)
                planning_context = {
                    **planning_context,
                    "stage_results": f"{planning_context['stage_results']}\n{repeat_refused_note(repeated, tool_new)}",
                }
            tool_new = taint_stage(rename_tasks(tool_new, f"r{attempt}_"))
            new_stage = replan_stage(stage, attempt)
            new_plan.tasks = tool_new
            new_plan.metadata.update(
                {
                    "goal_id": context.request_id,
                    "parent_plan_id": self._get_id(plan),
                    "kind": "replan",
                    "version": attempt + 1,
                }
            )
            ctx = dataclasses.replace(context, stage=new_stage)
            await self._record_plan_started(new_plan, ctx, new_stage)
            span.set_attribute("replacement_plan_id", new_plan.id)
            span.set_attribute("replacement_steps", [t.id for t in tool_new])
            try:
                dag_result = await self.dag_scheduler.execute(tool_new, context=ctx, context_outputs=context_outputs)
            except Exception as exc:  # noqa: BLE001
                logger.exception("Replacement plan {} failed to run: {}", new_plan.id, exc)
                dag_result = DagResult(status=DagStatus.FAILED, failed=[t.id for t in tool_new])
                extra = [
                    {
                        "task_id": t.id,
                        "status": "failed",
                        "capability": t.capability,
                        "error": str(exc) or type(exc).__name__,
                    }
                    for t in tool_new
                ]
            else:
                extra = []
            carried = carried_after_failure({"results": all_results}, failed)
            note = carried["results"][-1]
            gone = {
                id(r)
                for r in all_results
                if isinstance(r, dict)
                and (r.get("status") == "skipped" or (r.get("spec_id") or r.get("task_id")) in failed_ids)
            }
            skipped_ids = {
                str(r.get("task_id")) for r in all_results if isinstance(r, dict) and r.get("status") == "skipped"
            }
            all_results[:] = [r for r in all_results if id(r) not in gone]
            all_failed[:] = [i for i in all_failed if i not in set(failed_ids) and i not in skipped_ids]
            all_results.append(note)
            all_results.extend(r.model_dump(mode="json") for r in dag_result.results)
            all_results.extend(extra)
            self._explain_failures(all_results)
            all_completed.extend(dag_result.completed)
            all_failed.extend(dag_result.failed + dag_result.skipped)
            ok = not dag_result.failed and not dag_result.skipped and not extra
            # What had to be repaired, as closed-set codes: kept with the goal's procedure only if the whole run then
            # succeeds (memory stores pitfalls only for a successful run) and only when plan_lessons is on.
            from pai.planning.lessons import MAX_PITFALLS, from_failure_classes
            from pai.planning.recovery import failure_class_of

            learned = [p.value for p in from_failure_classes(failure_class_of(f).value for f in failed)]
            if learned and isinstance(getattr(plan, "metadata", None), dict):
                have = list(plan.metadata.get("corrections") or [])
                plan.metadata["corrections"] = (have + [c for c in learned if c not in have])[:MAX_PITFALLS]
            await self._record_plan_ended(
                new_plan,
                "completed" if ok else "failed",
                {"completed": list(dag_result.completed), "failed": list(dag_result.failed) + list(dag_result.skipped)},
            )
            span.set_attribute("outcome", "completed" if ok else "failed")
            return tool_new

    async def _execute_plan_body(
        self,
        *,
        plan: Any,
        task_specs: list[TaskSpec],
        context: ExecutionContext,
        reply_sink: ReplySink | None = None,
        stage: int = 1,
        carried: dict[str, Any] | None = None,
        prior_outputs: dict[str, dict[str, Any]] | None = None,
        context_outputs: dict[str, dict[str, Any]] | None = None,
        allow_replan: bool = True,
    ) -> dict[str, Any]:

        tracer = get_tracer()

        # Separate chat vs tool tasks up front
        chat_tasks = [t for t in task_specs if self._is_chat_task(t)]
        tool_tasks = [t for t in task_specs if not self._is_chat_task(t)]

        logger.info(
            "Executing plan={} ({} tool task(s), {} chat task(s))",
            self._get_id(plan),
            len(tool_tasks),
            len(chat_tasks),
        )

        # Staged planning: what the earlier stage(s) did is part of this result and of the reply.
        all_results: list[dict[str, Any]] = list((carried or {}).get("results") or [])
        all_completed: list[str] = list((carried or {}).get("completed") or [])
        all_failed: list[str] = list((carried or {}).get("failed") or [])

        # ---------- Phase 1: tool tasks ----------
        if tool_tasks:
            self._emit(
                EventType.CHAT_STATUS,
                {
                    "session_id": context.session_id,
                    "request_id": context.request_id,
                    "stage": "executing",
                    "message": f"Running {len(tool_tasks)} tool task(s)...",
                    "tool_count": len(tool_tasks),
                },
            )
            async with tracer.span(
                "orchestrator.execute_tools",
                plan_id=self._get_id(plan),
                task_count=len(tool_tasks),
                # Full step views are on the parent (`orchestrator.execute_plan.tasks`) and on `dag.execute.tasks`.
                task_ids=[t.id for t in tool_tasks],
            ) as tools_span:
                try:
                    dag_result = await self.dag_scheduler.execute(
                        tool_tasks,
                        # a later stage shares the request id; its stage keeps its runtime tasks apart
                        context=context if stage <= 1 else dataclasses.replace(context, stage=stage),
                        prior_outputs=prior_outputs,
                        context_outputs=context_outputs,
                    )
                except Exception as exc:  # noqa: BLE001 - boundary: logged, request continues
                    logger.exception("DAG execution failed: {}", exc)
                    tools_span.set_attribute("error_detail", error_view(exc))
                    await self._publish(
                        "plan.failed",
                        {
                            "request_id": context.request_id,
                            "session_id": context.session_id,
                            "plan_id": self._get_id(plan),
                            "status": "failed",
                            "error": str(exc),
                        },
                    )
                    dag_result = DagResult(
                        status=DagStatus.FAILED,
                        failed=[self._get_id(t) for t in tool_tasks],
                    )
                    # The chat reply is written from these results: without entries it would
                    # have nothing to say about a plan that never ran.
                    all_results.extend(
                        {
                            "task_id": self._get_id(t),
                            "status": "failed",
                            "capability": self._to_dict(t).get("capability"),
                            "error": str(exc) or type(exc).__name__,
                        }
                        for t in tool_tasks
                    )

                # Seam: the plan-level result is still the legacy dict shape
                # (consumed by chat routes / memory), so convert here once.
                # `stage` says which plan of the request a result belongs to: a later stage names an earlier stage's step
                # `s<stage>_<id>` (planning/stage_refs.py), because every plan numbers its steps task_1.. again
                all_results.extend({**r.model_dump(mode="json"), "stage": stage} for r in dag_result.results)
                self._explain_failures(all_results)
                all_completed.extend(dag_result.completed)
                all_failed.extend(dag_result.failed + dag_result.skipped)
                # The outcome of each step; the outputs are in the parent's `orchestrator.execute_plan.results`.
                tools_span.set_attribute(
                    "results",
                    [
                        {
                            "task_id": r.get("task_id"),
                            "capability": r.get("capability"),
                            "status": r.get("status") or ("completed" if r.get("success") else "failed"),
                            **({"error": str(r.get("error"))[:200]} if r.get("error") else {}),
                        }
                        for r in all_results
                        if isinstance(r, dict)
                    ],
                )
                tools_span.set_attribute("completed", len(all_completed))
                tools_span.set_attribute("failed", len(all_failed))

        # ---------- Phase 1b: replace the steps that failed because of their own call (replan_on_failure) ----------
        replanned = False
        ran_specs: list[TaskSpec] = list(tool_tasks)
        if tool_tasks and self.replan_on_failure and allow_replan and not self.is_cancel_requested(context.request_id):
            for attempt in range(1, self.replan_max_attempts + 1):
                decision = replan_decision(
                    {"results": all_results}, replans_used=attempt - 1, max_replans=self.replan_max_attempts
                )
                if not decision.allowed:
                    if decision.failed:
                        logger.info("Not replanning plan {}: {}", self._get_id(plan), decision.reason)
                    break
                new_specs = await self._replan_failed_steps(
                    plan=plan,
                    ran_specs=ran_specs,
                    failed=decision.failed,
                    context=context,
                    stage=stage,
                    attempt=attempt,
                    all_results=all_results,
                    all_completed=all_completed,
                    all_failed=all_failed,
                    context_outputs=context_outputs,
                )
                if new_specs is None:
                    break
                replanned = True
                ran_specs.extend(new_specs)

        # ---------- Phase 1c: outcome check (PAI-ORCH-035 phase A): did what ran do what was asked? ----------
        # After the LAST stage only (a stage that is continued is not the end of the request) and never for a plan that
        # asks the user a question (nothing was meant to be done yet). It only changes what the reply is told.
        outcome: OutcomeReport | None = None
        asks_user = any(self._to_dict(t).get("capability") == CHAT_ASK_CAPABILITY_ID for t in chat_tasks)
        provisional = {
            "status": "failed" if all_failed else "completed",
            "results": all_results,
            "completed": all_completed,
            "failed": all_failed,
        }
        if (
            getattr(self, "outcome_check_enabled", False)
            and not asks_user
            and not self._request_strategy().wants_next_stage(task_specs, provisional, stage=stage)
        ):
            outcome = await self._check_outcome(plan, all_results, context)

        # ---------- Phase 2: chat task (always runs last) ----------
        for chat_task in chat_tasks:
            self._emit(
                EventType.CHAT_STATUS,
                {
                    "session_id": context.session_id,
                    "request_id": context.request_id,
                    "stage": "replying",
                    "message": "Composing reply...",
                },
            )
            chat_id = self._get_id(chat_task)
            chat_cap = self._to_dict(chat_task).get("capability") or CHAT_CAPABILITY_ID
            asks = chat_cap == CHAT_ASK_CAPABILITY_ID
            try:
                chat_params = self._to_dict(chat_task).get("parameters") or {}
                answer = str(chat_params.get("answer") or "").strip()
                raw = chat_params.get("raw") is True or str(chat_params.get("raw")).strip().lower() == "true"
                tools_ran = bool(tool_tasks) or bool(carried)
                if asks:
                    # chat.ask: the planner's own question, shown as it is. No model call, nothing to compose.
                    reply = await self._ask_user(task=chat_task, context=context, reply_sink=reply_sink)
                    self._pending().remember(
                        context.user_id,
                        context.session_id,
                        getattr(plan, "goal", "") or "",
                        reply,
                        request_id=context.request_id,
                    )
                elif answer and not raw and not all_failed and not replanned and not (outcome and outcome.needs_report):
                    # chat.reply, raw=false: the planner's answer IS the reply, no model call. When tools ran it was
                    # written before them, so it is used only if every one succeeded (and the outcome check found
                    # nothing not done or empty); otherwise it cannot say what happened and the reply is composed from
                    # the real results.
                    reply = await self._say_directly(answer=answer, context=context, reply_sink=reply_sink)
                else:
                    reply = await self._chat_reply(
                        goal=plan.goal if hasattr(plan, "goal") else "",
                        task=chat_task,
                        context=context,
                        prior_results=all_results,
                        reply_sink=reply_sink,
                        raw_answer=answer if (raw or tools_ran) else "",
                        **({"outcome_block": render_outcome_block(outcome)} if outcome is not None else {}),
                    )
                all_results.append(
                    {
                        "task_id": chat_id,
                        "status": "completed",
                        "capability": chat_cap,
                        "reply": reply,
                        # chat.ask: the plan is waiting for the user's answer (their next message continues the request)
                        **({"awaiting_user": True} if asks else {}),
                    }
                )
                all_completed.append(chat_id)
            except Exception as exc:  # noqa: BLE001 - boundary: logged, request continues
                logger.exception("Chat reply failed: {}", exc)
                all_failed.append(chat_id)
                all_results.append(
                    {
                        "task_id": chat_id,
                        "status": "failed",
                        "capability": chat_cap,
                        "error": str(exc),
                    }
                )

        # ---------- Phase 3: publish result ----------
        status = "failed" if all_failed else "completed"
        self._explain_failures(all_results)
        undo = self._add_undo_hints(all_results)
        result: dict[str, Any] = {
            "request_id": context.request_id,
            "plan_id": self._get_id(plan),
            "status": status,
            "results": all_results,
            "session_id": context.session_id,
            "completed": all_completed,
            "failed": all_failed,
            "undo": undo,
            # What went wrong, in plain words, for every step that did not succeed.
            "errors": [
                {
                    "task_id": r.get("task_id"),
                    "capability": r.get("capability"),
                    "message": r.get("user_message"),
                    "hint": r.get("hint"),
                    "kind": r.get("error_kind"),
                }
                for r in all_results
                if r.get("user_message")
            ],
        }

        if outcome is not None:
            result["goal_met"] = outcome.goal_met.value
            result["outcome_check"] = outcome.model_dump(mode="json")
        if not self._request_strategy().wants_next_stage(task_specs, result, stage=stage):
            # (a stage that is about to be continued is not the end of the request: no plan.completed yet)
            await self._publish(
                "plan.completed" if status == "completed" else "plan.failed",
                result,
            )

        return result

    @staticmethod
    def _carried_requirements(plan: Any) -> dict[str, Any]:
        """The checklist kept on ``plan`` as planning context for the next stage (empty when the plan has none)."""
        record = (getattr(plan, "metadata", None) or {}).get(REQUIREMENTS_METADATA_KEY)
        return {REQUIREMENTS_CONTEXT_KEY: record} if requirements_from_record(record) else {}

    async def _run_next_stage(
        self,
        *,
        goal: str,
        planning_context: dict[str, Any],
        previous: dict[str, Any],
        stage: int,
        context: ExecutionContext,
        reply_sink: ReplySink | None = None,
        parent_plan_id: str | None = None,
    ) -> tuple[Plan, list[TaskSpec], dict[str, Any]]:
        """Plan the rest of the goal from what the previous stage returned, then run it (planning/staging.py).

        The results reach the planner as a bounded data block. If any came from content an outsider may have written,
        every task of the new stage asks for approval again, once-only (the values came through model text, which
        reference taint cannot follow). If the new plan cannot be made, the user still gets a reply written from what
        the first stage did."""
        tracer = get_tracer()
        strategy = self._request_strategy()
        async with tracer.span(
            "orchestrator.stage", stage=stage, max_stages=strategy.max_stages, strategy=strategy.name.value
        ) as span:
            results = previous.get("results") or []
            digest = stage_digest(results)
            untrusted = stage_untrusted(results)
            prior = prior_outputs_for_next_stage(results)  # earlier steps this stage may reference
            span.set_attribute("referenceable_steps", sorted(prior))
            span.set_attribute("stage_results_chars", len(digest))
            span.set_attribute("stage_untrusted", untrusted)
            self._emit(
                EventType.CHAT_STATUS,
                {
                    "session_id": context.session_id,
                    "request_id": context.request_id,
                    "stage": "planning",
                    "message": "Planning the next step from what I found...",
                },
            )
            try:
                plan = await self.planner.create_plan(
                    goal,
                    {
                        **planning_context,
                        "stage": stage,
                        "max_stages": strategy.max_stages,
                        "stage_results": digest,
                        "prior_tasks": prior_task_map(prior),
                    },
                )
                if untrusted:
                    taint_stage(plan.tasks)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Staged planning: stage {} could not be planned: {}", stage, exc)
                span.set_error(f"stage_plan_failed: {exc}")
                plan = self.planner.chat_only_plan(goal, planning_context)
            if parent_plan_id and isinstance(plan, Plan):
                plan.metadata["parent_plan_id"] = parent_plan_id  # kept on the plan's record (pai.plans)
            span.set_attribute("plan_id", plan.id)
            span.set_attribute("task_count", len(plan.tasks))
            span.set_attribute("plan", plan_view(plan))
            result = await self._execute_plan(
                plan=plan,
                task_specs=plan.tasks,
                context=context,
                reply_sink=reply_sink,
                stage=stage,
                carried=previous,
                context_outputs=prior,
            )
            return plan, plan.tasks, result

        # =============================================================

    # CHAT HANDLING
    # =============================================================

    @staticmethod
    def _outcome_for_trace(result: dict[str, Any]) -> dict[str, Any]:
        """Why a request ended failed, for the root `trace.end`: the failed steps (capability + raw error, cut) and how many
        were skipped behind them. Empty for a request that completed."""
        if result.get("status") == "completed":
            return {}
        steps = [r for r in result.get("results") or [] if isinstance(r, dict)]
        failed = [
            {
                "task_id": r.get("task_id"),
                "capability": r.get("capability"),
                "error": str(r.get("error") or r.get("user_message") or "failed")[:200],
            }
            for r in steps
            if r.get("status") == "failed" or r.get("success") is False
        ]
        skipped = sum(1 for r in steps if r.get("status") == "skipped")
        first = failed[0] if failed else None
        return {
            "error": f"{first['capability']}: {first['error']}" if first else "the request did not complete",
            "failed_steps": failed[:10],
            "skipped_count": skipped,
        }

    def _add_undo_hints(self, results: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """When a step failed, tell the user how to undo the steps of the same request that already ran and whose
        manifest declares an ``undoHint``. The hint is the manifest author's text, shown as is and never run. Returns
        the list (also appended to the first failed step's ``hint``); empty when nothing failed or nothing declares one."""
        dicts = [r for r in results if isinstance(r, dict)]
        failed = [r for r in dicts if r.get("success") is False or r.get("status") in ("failed", "cancelled")]
        pm = getattr(self, "plugin_manager", None)
        if not failed or pm is None or not hasattr(pm, "get_plugin_for_capability"):
            return []
        out: list[dict[str, Any]] = []
        for r in dicts:
            cap = r.get("capability")
            if (
                not cap
                or r in failed
                or (r.get("success") is not True and r.get("status") not in ("completed", "success"))
            ):
                continue
            try:
                info = pm.get_plugin_for_capability(cap)
                manifest = pm.get_manifest(info.id) if info is not None else None
                spec = manifest.get_capability(cap) if manifest is not None else None
            except Exception as exc:  # noqa: BLE001 - a lookup must not fail a reply
                logger.debug("undo hint lookup for {} failed: {}", cap, exc)
                continue
            hint = getattr(spec, "undoHint", None)
            if isinstance(hint, str) and hint.strip():
                out.append({"task_id": r.get("task_id"), "capability": cap, "undo": hint.strip()})
        if out:
            text = "Steps that already ran were not undone: " + " ".join(f"{u['capability']}: {u['undo']}" for u in out)
            first = failed[0]
            first["hint"] = f"{first['hint']} {text}" if first.get("hint") else text
        return out

    @staticmethod
    def _explain_failures(results: list[dict[str, Any]]) -> None:
        """Add ``user_message`` / ``hint`` / ``error_kind`` to every result that did not succeed.

        These are what the chat reply is told to report, and what clients show: a failed or
        skipped step is never summarised as "done", and the user always learns why.
        """
        for r in results:
            if not isinstance(r, dict) or r.get("user_message"):
                continue
            failed = r.get("success") is False or r.get("status") in ("failed", "skipped", "cancelled")
            if not failed:
                continue
            if r.get("status") == "skipped":
                r["user_message"] = "Skipped because an earlier step it depends on did not succeed."
                r["error_kind"] = "failed"
                continue
            info = explain_error(r.get("error"), r.get("capability"))
            r["user_message"], r["hint"], r["error_kind"] = info.message, info.hint, info.kind

    @classmethod
    def _is_chat_task(cls, task: Any) -> bool:
        """True iff the task is a conversational reply request."""
        data = (
            cls._to_dict(task)
            if hasattr(cls, "_to_dict")
            else (
                task
                if isinstance(task, dict)
                else task.to_dict()
                if hasattr(task, "to_dict")
                else getattr(task, "__dict__", {})
            )
        )
        cap = data.get("capability") or data.get("type")
        return cap in CHAT_CAPABILITY_IDS

    async def _apply_user_profile(self, ctx: ExecutionContext) -> None:
        """What the user told us about themselves: their time zone for planning ("remind me at 6pm") and
        a bounded data block for the reply prompt. Cached; a failure never blocks the turn."""
        profiles = getattr(self, "user_profiles", None)
        if profiles is None:
            return
        try:
            profile = await profiles.get(ctx.user_id)
        except Exception as exc:  # noqa: BLE001 - boundary: logged, request continues
            logger.debug("user profile unavailable: {}", exc)
            return
        if profile.timezone:
            ctx.user_preferences.setdefault("timezone", profile.timezone)
        block = profile.block
        if block:
            ctx.user_preferences["profile_block"] = block

    def _remember_failed_run(
        self, result: dict[str, Any], user_id: str, session_id: str | None, goal: str, request_id: str | None = None
    ) -> None:
        """A run that ended with a failed step and no question is remembered, so a short correction continues it.

        Only capability and status go in (never output values). Bookkeeping: it can never fail the request."""
        try:
            rows = [r for r in (result.get("results") or []) if isinstance(r, dict)]
            if not result.get("failed") or any(r.get("awaiting_user") for r in rows):
                return
            steps = "; ".join(
                f"{r.get('capability')} {r.get('status')}"
                + (f" ({r.get('error_kind')})" if r.get("error_kind") else "")
                for r in rows
                if r.get("capability") and r.get("capability") not in CHAT_CAPABILITY_IDS
            )
            if steps:
                self._pending().remember_failure(user_id, session_id, goal, steps, request_id=request_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("could not remember the failed run: {}", exc)

    def _pending(self) -> PendingQuestions:
        """The open-question store (created on first use, so an orchestrator built without __init__ still works)."""
        store = getattr(self, "pending_questions", None)
        if store is None:
            store = self.pending_questions = PendingQuestions()
        return store

    async def _deliver_text(self, text: str, *, context: ExecutionContext, reply_sink: ReplySink | None = None) -> str:
        """Show text the planner wrote, as it is, with no model call: cleaned like any model text on its way out
        (secrets, tool-call syntax), then pushed to the reply sink and the event bus like a streamed reply."""
        sanitizer = StreamingSanitizer(self.prompt_guard)
        sanitizer.feed(text)
        sanitizer.flush()
        reply = sanitizer.fallback_reply if sanitizer.needs_fallback() else sanitizer.text.strip()
        if reply_sink is not None:
            try:
                await reply_sink.on_delta(reply)
                await reply_sink.on_done(reply)
            except Exception as exc:  # noqa: BLE001 - a slow/broken consumer must not lose the text
                logger.warning("reply_sink failed for a direct reply: {}", exc)
        await self._publish(
            EventType.CHAT_DELTA,
            ChatDeltaEvent(session_id=context.session_id, request_id=context.request_id, seq=1, delta=reply).model_dump(
                mode="json"
            ),
        )
        await self._publish(
            EventType.CHAT_REPLY_DONE,
            ChatReplyDoneEvent(session_id=context.session_id, request_id=context.request_id, text=reply).model_dump(
                mode="json"
            ),
        )
        return reply

    async def _say_directly(
        self, *, answer: str, context: ExecutionContext, reply_sink: ReplySink | None = None
    ) -> str:
        """``chat.reply`` with raw=false: the planner's own answer goes to the user. No model call."""
        tracer = get_tracer()
        async with tracer.span("orchestrator.chat_direct", request_id=context.request_id) as span:
            reply = await self._deliver_text(answer.strip(), context=context, reply_sink=reply_sink)
            span.set_attribute("llm_calls", 0)
            span.set_attribute("reply", reply)
            return reply

    async def _ask_user(
        self,
        *,
        task: Any,
        context: ExecutionContext,
        reply_sink: ReplySink | None = None,
    ) -> str:
        """``chat.ask``: put the planner's ONE question to the user, with its options. Calls no model.

        The text is plan output (a model wrote it), so it is cleaned like any model text on its way out (secrets,
        tool-call syntax) and clipped; options are listed after it so the user can answer in a word. The request is
        then waiting for the user: their next message answers it and the request is planned again with that answer.
        """
        tracer = get_tracer()
        async with tracer.span("orchestrator.chat_ask", request_id=context.request_id) as span:
            params = self._to_dict(task).get("parameters") or {}
            question = " ".join(str(params.get("question") or "").split())[:300]
            if not question:
                question = "Could you tell me a bit more about what you would like me to do?"
            options = params.get("options")
            if isinstance(options, (list, tuple)):
                shown = [" ".join(str(o).split())[:60] for o in list(options)[:10] if o is not None and str(o).strip()]
                if shown:
                    question = f"{question} Options: {', '.join(shown)}."
            reply = await self._deliver_text(question, context=context, reply_sink=reply_sink)
            span.set_attribute("llm_calls", 0)
            span.set_attribute("reply", reply)
            span.set_attribute("awaiting_user", True)
            return reply

    async def _chat_reply(
        self,
        *,
        goal: str,
        task: Any,
        context: ExecutionContext,
        prior_results: list[dict[str, Any]],
        reply_sink: ReplySink | None = None,
        raw_answer: str = "",
        outcome_block: str = "",
    ) -> str:
        """Generate a natural-language reply via the LLM (streamed).

        Injects:
        • Live capabilities   — ground truth about what's installable
        • Chat history        — recent turns in this session
        • Memory              — past sessions; on retry, this session's
                                failed turn is included too (with its error)

        The three sources are complementary, not redundant: history gives
        conversational continuity (even on success), memory gives long-term
        recall, and the retry path threads the needle by surfacing the
        detailed failure reason that only memory has (``raw_result``).
        """
        tracer = get_tracer()

        async with tracer.span(
            "orchestrator.chat_reply",
            goal=goal[: self.goal_tokens_trace_size],
            prior_result_count=len(prior_results),
        ) as span:
            task_dict = self._to_dict(task)
            params = task_dict.get("parameters") or {}
            tone = params.get("tone", "friendly")
            # Retry intent: when the user says "try again" / "what happened"
            # / "why did it fail", we surface the previous attempt from
            # *this* session in the memory block. Otherwise it stays excluded.
            is_retry = _looks_like_retry(goal or "")
            modality = "voice" if (context.metadata or {}).get("mode") == "voice" else "text"
            span.set_attribute("modality", modality)
            span.set_attribute("tone", tone)
            span.set_attribute("is_retry", is_retry)

            # ── 1. Live capabilities ──
            capability_block = ""
            current_capabilities: set[str] = set()
            if self.capability_router is not None:
                try:
                    caps_by_id = await self.capability_router.describe_capabilities_with_schema(context.user_id)
                    current_capabilities = set(caps_by_id.keys())
                    if caps_by_id:
                        lines = [
                            "YOUR LIVE CAPABILITIES — verified, currently "
                            "installed and enabled for this user. You CAN "
                            "use them on the user's devices:",
                        ]
                        for cap_id in sorted(caps_by_id):
                            info = caps_by_id[cap_id] or {}
                            desc = (info.get("description") or "").strip()
                            lines.append(f"- {cap_id}: {desc}" if desc else f"- {cap_id}")
                        capability_block = "\n".join(lines)
                        span.set_attribute("capability_count", len(caps_by_id))
                        set_attribute_once(
                            span,
                            "capabilities",
                            sorted(caps_by_id.keys()),
                        )
                except Exception as exc:  # noqa: BLE001 - boundary: logged, request continues
                    logger.warning(
                        "Failed to fetch capabilities for chat prompt: {}",
                        exc,
                    )

            # ── 2. Chat history (recent turns in this session) ──
            history_block = ""
            if self.chat_repo is not None and context.session_id:
                try:
                    msgs = await self.chat_repo.recent_messages(
                        context.session_id,
                        user_id=context.user_id,
                        limit=HISTORY_WINDOW,
                    )
                    if msgs:
                        history_block = "\n".join(
                            f"{getattr(m, 'role', 'unknown')}: {str(getattr(m, 'content', '') or '')[:300]}"
                            for m in msgs
                        )
                        span.set_attribute("history_message_count", len(msgs))
                except Exception as exc:  # noqa: BLE001 - boundary: logged, request continues
                    logger.warning("Failed to fetch chat history: {}", exc)
                    span.set_error(f"history_fetch_failed: {exc}")

            # The running summary of the turns older than those (PAI-MEM-008; "" while off): data, guarded with the history.
            summary_text = ""
            summarizer = getattr(self, "session_summarizer", None)
            if summarizer is not None:
                summary_text = await summarizer.summary_for(context.user_id, context.session_id)
                if summary_text:
                    span.set_attribute("history_summary_tokens", estimate_tokens(summary_text))

            # ── 3. Memories ──
            #
            # exclude_session=False on retry: the *current* session's failed
            # turn lives in memory with `raw_result` metadata that carries the
            # actual error (e.g. "camera device busy"). Excluding the session
            # would drop that, leaving the LLM with only the sanitized chat
            # text ("I'm sorry, I couldn't take the photo") and no reason.
            #
            # include_failed follows the same switch — auto-derived inside
            # recall_for_prompt, passed explicitly here for clarity.
            memory_block = ""
            if self.memory_manager is not None:
                memory_block = await self.memory_manager.recall_for_prompt(
                    goal,
                    user_id=context.user_id,
                    limit=self.memory_recall_limit,
                    session_id=context.session_id,
                    exclude_session=not is_retry,
                    current_capabilities=current_capabilities,
                    include_failed=is_retry,
                )
                memory_block = memory_block[: self.memory_block_max_size]
                span.set_attribute("memory_injected", bool(memory_block))

            # ── 4. Tool results ──
            prior_results_block = ""
            if prior_results:
                prior_results_block = fit_json(prior_results, self.tool_summary_block_max_size)

            # ── 4a. Attached files (untrusted data, text only; chat route resolved + clipped them) ──
            attachment_items = [
                Attachment(
                    id="",
                    name=str(a.get("name") or "file"),
                    text=str(a.get("text") or ""),
                    truncated=bool(a.get("truncated")),
                )
                for a in ((context.metadata or {}).get("attachments") or [])[:MAX_ATTACHMENTS]
                if isinstance(a, dict)
            ]
            attachments_block = render_block(attachment_items)
            span.set_attribute("attachments", bool(attachments_block))

            # ── 4b. INSPECT + SANITIZE INPUTS (pre-LLM) ──
            inspection = self.prompt_guard.inspect_request(
                user_text=goal,
                memory_block=memory_block,
                history_block=compose_history(summary_text, history_block),
                tool_results_block=prior_results_block,
                attachments_block=attachments_block,
                span=span,
            )

            # ── 5. Render via registry (was: inline system_prompt + user_msg) ──
            template = self.prompts.get("chat.reply")

            # The guard's output, not the originals: boundary tokens in any of them are already escaped, so none of
            # them can close its own envelope and start writing instructions.
            def _render_reply(insp: Any) -> str:
                return template.render(
                    goal=insp.user_text,
                    capability_block=capability_block,
                    memory_block=insp.memory_block,
                    history_block=insp.history_block,
                    prior_results_block=insp.tool_results_block,
                    steps_block=_steps_block(prior_results),
                    raw_answer_block=_raw_answer_block(raw_answer),
                    tone=tone,
                    is_retry=is_retry,
                    modality=modality,
                    intent="reply",
                    clarify_question="",
                    clarify_options="",
                    user_profile_block=str((context.user_preferences or {}).get("profile_block") or ""),
                    attachments_block=insp.attachments_block,  # boundary tokens escaped by the guard
                    outcome_block=_escape_block(outcome_block),  # code-built verdict lines (outcome_check)
                )

            prompt = _render_reply(inspection)
            span.set_attribute("prompt", prompt[: self.prompt_trace_max_size])
            span.set_attribute("prompt_length", len(prompt))
            prompt_tokens_by_part = prompt_breakdown(
                prompt,
                {
                    CAPABILITIES: capability_block,
                    HISTORY: history_block,
                    MEMORY: memory_block,
                    TOOL_DATA: prior_results_block,
                    USER_PROMPT: goal,
                },
            )
            span.set_attribute("prompt_tokens_estimate", prompt_tokens_by_part)

            # ── 5b. Track version (non-fatal) ──
            await self.prompt_tracker.record(
                template=template,
                rendered_text=prompt,
                user_id=context.user_id,
                session_id=context.session_id,
                span=span,
                extra={
                    "is_retry": is_retry,
                    "tone": tone,
                    "prior_result_count": len(prior_results),
                    "injection_tags": [t for t, _ in inspection.injection_tags],
                },
            )

            # ── 6. Stream the reply; sanitize incrementally (post-LLM guard) ──
            sanitizer = StreamingSanitizer(self.prompt_guard)
            finish_reason: str | None = None
            usage = None
            seq = 0

            async def _out(piece: str) -> None:
                nonlocal seq
                if not piece:
                    return
                seq += 1
                if seq == 1:
                    # What the user feels: request start -> first streamed token (route, planning, recall, LLM).
                    span.set_attribute(
                        "first_token_ms_since_request",
                        round((datetime.now(UTC) - context.created_at).total_seconds() * 1000),
                    )
                if reply_sink is not None:
                    try:
                        await reply_sink.on_delta(piece)
                    except Exception as exc:  # noqa: BLE001 - a slow/broken consumer must not kill the reply
                        logger.warning("reply_sink.on_delta failed: {}", exc)
                await self._publish(
                    EventType.CHAT_DELTA,
                    ChatDeltaEvent(
                        session_id=context.session_id, request_id=context.request_id, seq=seq, delta=piece
                    ).model_dump(mode="json"),
                )

            shrunk_once = False
            while True:
                try:
                    async for chunk in self.planner.llm.stream_request(
                        LLMRequest(
                            messages=[LLMMessage(role="user", content=prompt)],
                            temperature=self.chat_reply_temperature,
                            max_tokens=self.chat_reply_max_tokens,
                            breakdown=prompt_tokens_by_part,
                        ),
                        route=LLMRouteName.CHAT,
                    ):
                        if chunk.delta:
                            await _out(sanitizer.feed(chunk.delta))
                        if chunk.finish_reason:
                            finish_reason = chunk.finish_reason
                        if chunk.usage is not None:
                            usage = chunk.usage
                    await _out(sanitizer.flush())
                    break
                except PromptTooLarge as too_big:
                    # Refused before anything was streamed (PAI-LLM-009): give up the least valuable text in a fixed order
                    # (PAI-MEM-007) and ask once more. The guard runs again on what is kept.
                    if shrunk_once or seq:
                        span.set_error(f"llm_failed: {too_big}")
                        raise
                    shrunk_once = True

                    def _reply_inputs(st: dict[str, Any]) -> Any:
                        return self.prompt_guard.inspect_request(
                            user_text=goal,
                            memory_block=st["memory"],
                            history_block=compose_history(st["summary"], st["history"]),
                            tool_results_block=(fit_json(st["results"], st["results_max"]) if st["results"] else ""),
                            attachments_block=render_block(st["attachments"]),
                            span=span,
                        )

                    scale = min(1.6, max(0.8, too_big.prompt_tokens / max(1, estimate_tokens(prompt))))
                    shrunk = shrink(
                        {
                            "history": history_block,
                            "summary": summary_text,
                            "memory": memory_block,
                            "attachments": attachment_items,
                            "results": prior_results,
                            "results_max": self.tool_summary_block_max_size,
                        },
                        reply_steps(),
                        lambda st: _render_reply(_reply_inputs(st)),
                        need_tokens=too_big.over_by + max(0, self.chat_reply_max_tokens - 256),
                        scale=scale,
                    )
                    for k, v in cuts_summary(shrunk).items():
                        span.set_attribute(f"shrink_{k}", v)
                    logger.warning(
                        "Reply prompt too large for the model window; shrank {} -> {} est. tokens ({})",
                        shrunk.tokens_before,
                        shrunk.tokens_after,
                        [c.step for c in shrunk.cuts],
                    )
                    if not shrunk.cuts:
                        span.set_error(f"llm_failed: {too_big}")
                        raise
                    prompt = _render_reply(_reply_inputs(shrunk.state))
                    prompt_tokens_by_part = prompt_breakdown(
                        prompt,
                        {
                            CAPABILITIES: capability_block,
                            HISTORY: compose_history(shrunk.state["summary"], shrunk.state["history"]),
                            MEMORY: shrunk.state["memory"],
                            TOOL_DATA: "",
                            USER_PROMPT: goal,
                        },
                    )
                except Exception as exc:
                    span.set_error(f"llm_failed: {exc}")
                    raise

            if sanitizer.needs_fallback():
                await _out(sanitizer.fallback_reply)
                reply = sanitizer.fallback_reply
            else:
                reply = sanitizer.text.strip()
            span.set_attribute("guard.response.tool_calls_stripped", sanitizer.stats.tool_calls_stripped)
            span.set_attribute("guard.response.secrets_redacted", sanitizer.stats.secrets_redacted)
            span.set_attribute("guard.response.jailbreak_success", sanitizer.stats.jailbreak_markers > 0)

            if reply_sink is not None:
                try:
                    await reply_sink.on_done(reply)
                except Exception as exc:  # noqa: BLE001 - boundary: logged, request continues
                    logger.warning("reply_sink.on_done failed: {}", exc)
            await self._publish(
                EventType.CHAT_REPLY_DONE,
                ChatReplyDoneEvent(session_id=context.session_id, request_id=context.request_id, text=reply).model_dump(
                    mode="json"
                ),
            )

            span.set_attribute("reply", reply)
            span.set_attribute("reply_length", len(reply))
            span.set_attribute("finish_reason", finish_reason)
            if usage is not None:
                span.set_attribute("prompt_tokens", usage.prompt_tokens)
                span.set_attribute("completion_tokens", usage.completion_tokens)
                span.set_attribute("total_tokens", usage.total_tokens)

            if finish_reason == "length":
                logger.warning(
                    "chat reply truncated at max_tokens={} (request={})",
                    self.chat_reply_max_tokens,
                    context.request_id,
                )

            logger.info(
                "Chat reply generated: request={} length={} finish_reason={} sanitized=%s",
                context.request_id,
                len(reply),
                finish_reason,
                sanitizer.stats.tool_calls_stripped or sanitizer.stats.secrets_redacted,
            )
            return reply

    # =============================================================
    # DIRECT CAPABILITY API
    # =============================================================

    async def execute_action(
        self,
        *,
        user_id: str,
        capability: str,
        params: dict[str, Any] | None = None,
        device_id: str | None = None,
        session_id: str | None = None,
        source_device_id: str | None = None,
        request_id: str | None = None,
        agent_id: str | None = None,
        agent_tools: list[str] | None = None,
    ) -> dict[str, Any]:

        params = params or {}

        context = await self.context_manager.create_context(
            user_id=user_id,
            session_id=session_id,
            agent_id=agent_id,  # set when an agent is acting: authorization + audit attribute it
            source_device_id=source_device_id,
            goal=capability,
        )
        if request_id:
            context.request_id = request_id

        # One (request, capability, params) -> one task. A repeated call joins the
        # existing task instead of executing the action a second time.
        action_key = action_idempotency_key(context.request_id, capability, params)
        existing = await self.task_manager.find_by_idempotency_key(
            action_key, user_id=context.user_id, session_id=context.session_id
        )
        if existing is not None:
            logger.info("execute_action: joining existing task {} (key={})", existing.id, action_key)
            joined = await self.task_manager.join_existing(existing, wait=True)
            return {
                "status": "completed" if existing.status.value == "completed" else existing.status.value,
                "task_id": existing.id,
                "capability": capability,
                "plugin_id": existing.plugin,
                "device_id": existing.device_id,
                "executor_id": existing.executor_id,
                "result": joined,
                "idempotent_replay": True,
            }

        tracer = get_tracer()

        with tracer.start_trace(
            "orchestrator.execute_action",
            trace_id=context.request_id,
            attributes={
                "user_id": user_id,
                "capability": capability,
                "device_id": device_id,
                "source_device_id": source_device_id,
            },
        ) as trace_session:
            # ---- Resolve plugin ----
            async with tracer.span(
                "action.resolve_capability",
                capability=capability,
            ) as res_span:
                plugin_resolution = await self.capability_resolver.resolve(
                    {
                        "type": capability,
                        "capability": capability,
                        "parameters": params,
                    },
                    user_id=user_id,
                )
                res_span.set_attribute(
                    "plugin_id",
                    plugin_resolution.plugin_id,
                )

            # Create task specification
            task_spec = TaskSpec(
                name=f"execute_{capability}",
                input="Task input for capability execution",
                capability=capability,
                parameters=params,
            )
            task_spec.retryable = self.task_manager.manifest_retryable(plugin_resolution, task_spec)
            for attr, value in self.task_manager.manifest_execution(plugin_resolution).items():
                setattr(task_spec, attr, value)

            # ---- Select device ----
            async with tracer.span(
                "action.select_device",
                capability=capability,
                preferred_device_id=device_id,
            ) as sel_span:
                target = await self.device_selector.select(
                    user_id=user_id,
                    capability=capability,
                    task_spec=task_spec,
                    preferred_device=device_id,
                    targets=plugin_resolution.targets,
                    requester_device=source_device_id,
                )
                sel_span.set_attribute("device_id", target.device_id)
                sel_span.set_attribute("executor_id", target.executor_id)

            # ---- Authorize ----
            # Same rule as TaskRunner: only plugin capabilities (target.requires_device) go through
            # device+plugin authorization. Built-ins are system-provided (no installable plugin to
            # be "enabled"), so they skip it exactly as they do on the planner path.
            authorization = None
            async with tracer.span(
                "action.authorize",
                capability=capability,
                device_id=target.device_id,
                builtin=not target.requires_device,
            ):
                if target.requires_device:
                    authorization = await self.security_manager.authorize(
                        user_id=user_id,
                        plugin_id=plugin_resolution.plugin_id,
                        capability=capability,
                        device_id=target.device_id,
                        plugin_manifest=plugin_resolution.plugin_manifest,
                        parameters=params,
                        scope=ScopeContext.from_execution_context(context).with_device(target.device_id),
                        task_id=None,
                        source_device_id=source_device_id,
                        agent_id=context.agent_id,
                        session_id=context.session_id,
                        origin=context.origin or Origin.AGENT_AUTONOMOUS,
                        trace_id=context.request_id,
                    )
                    if authorization.effect == DecisionEffect.DENY:
                        raise PermissionError(f"Authorization denied: {authorization.reason}")

            # ---- Create + submit task ----
            async with tracer.span(
                "action.create_task",
                capability=capability,
            ):
                runtime_task = await self.task_manager.create_task(
                    task_spec,
                    user_id=context.user_id,
                    session_id=context.session_id,
                    executor_id=target.executor_id,
                    device_id=target.device_id,
                    idempotency_key=action_key,
                    controls=self.task_manager.controls_for(task_spec.capability, plugin_resolution.plugin_manifest),
                    metadata={
                        "plugin_id": plugin_resolution.plugin_id,
                        "request_id": context.request_id,
                        "session_id": context.session_id,
                        "user_id": context.user_id,
                        "source_device_id": context.source_device_id,
                        # lets the approval dialog offer "this session" for the agent's other tools too
                        **(
                            {"agent_id": agent_id, "agent_tools": list(agent_tools)} if agent_id and agent_tools else {}
                        ),
                    },
                )
                runtime_task.plugin = runtime_task.plugin or plugin_resolution.plugin_id
                if authorization is not None:  # built-ins have none (see above)
                    await self.task_manager.apply_authorization(runtime_task, authorization, context)
                elif capability in self.task_manager.confirming_builtins:
                    # Built-in that asks first (image.describe, document.generate_*, transfer.send...): an
                    # agent call pauses behind the same gate as on the planner path; never pre-approved (ISS-0078).
                    runtime_task.requires_confirmation = True
                    runtime_task.confirmation_reason = self.task_manager.confirming_builtins[capability]
                    await self.task_manager.store.save(runtime_task)

            async with tracer.span(
                "action.submit_task",
                task_id=runtime_task.id,
            ) as submit_span:
                result = await self.task_manager.submit(
                    runtime_task.id,
                    wait=True,
                )
                note = getattr(self.device_selector, "note_outcome", None)
                if note is not None:
                    note(task_spec.id, result)
                submit_span.set_attribute(
                    "result_status",
                    result.get("status") if isinstance(result, dict) else "unknown",
                )

            trace_session.set_status("completed")

            return {
                "status": "completed",
                "task_id": self._get_id(runtime_task),
                "capability": capability,
                "plugin_id": plugin_resolution.plugin_id,
                "device_id": target.device_id,
                "executor_id": target.executor_id,
                "result": result,
            }

    async def grant_agent_tools(self, task: Any, *, user_id: str) -> list[str]:
        """Session approvals for the other tools of the agent that ran ``task`` (see SecurityManager)."""

        async def resolve(capability: str) -> tuple[str, Any] | None:
            try:
                res = await self.capability_resolver.resolve(
                    {"type": capability, "capability": capability, "parameters": {}}, user_id=user_id
                )
            except Exception as exc:  # noqa: BLE001 - an unresolvable tool is skipped
                logger.debug("grant_agent_tools: cannot resolve {}: {}", capability, exc)
                return None
            return (res.plugin_id, res.plugin_manifest) if res.plugin_id else None

        return await self.security_manager.grant_agent_tools(task, user_id=user_id, resolve=resolve)

    # =============================================================
    # MEMORY
    # =============================================================

    async def _store_interaction(
        self,
        *,
        goal: str,
        result: dict[str, Any],
        user_id: str,
        session_id: str | None = None,
        request_id: str | None = None,
        success: bool = True,
        capabilities: set[str] | None = None,
        pitfalls: list[str] | None = None,
    ) -> None:
        if self.memory_manager is None:
            raise RuntimeError("Memory manager is not configured")

        tracer = get_tracer()
        async with tracer.span(
            "orchestrator.store_interaction",
            side_effect=True,
            user_id=user_id,
            success=success,
        ):
            try:
                await self.memory_manager.store_interaction(
                    goal,
                    result,
                    user_id=user_id,
                    session_id=session_id,
                    request_id=request_id,
                    success=success,
                    capabilities=capabilities,
                    pitfalls=pitfalls,
                )
            except Exception as exc:  # noqa: BLE001 - boundary: logged, request continues
                logger.warning("Failed to store interaction: {}", exc)

    async def sweep_stale_capability_memories(
        self,
        user_id: str | None = None,
    ) -> int:
        """
        Remove memories that made negative claims about capabilities
        that are now available.

        Called after `CapabilityRouter.invalidate()` — i.e. any time
        a plugin is enabled/disabled, installed, or a device comes
        online. The read-time filter in `_chat_reply` already handles
        correctness; this is housekeeping so the vector store doesn't
        accumulate dead entries over time.

        Returns the total number of stale documents deleted.
        """
        memory_manager: MemoryManager | None = self.memory_manager
        capability_router: CapabilityRouter | None = self.capability_router
        if memory_manager is None or capability_router is None:
            return 0

        sweep = getattr(
            memory_manager,
            "sweep_stale_capability_memories",
            None,
        )
        if sweep is None:
            return 0

        # Resolve which users to sweep.
        target_user = user_id or self._default_sweep_user_id()
        if target_user is None:
            logger.debug("sweep_stale: no user_id and no default — skipping")
            return 0

        try:
            capabilities = set(await capability_router.list_capabilities(target_user))
        except Exception as exc:  # noqa: BLE001 - boundary: logged, request continues
            logger.warning(
                "sweep_stale: could not list capabilities for {}: {}",
                target_user,
                exc,
            )
            return 0

        if not capabilities:
            return 0

        total = 0
        for cap_id in capabilities:
            try:
                removed = await sweep(cap_id, user_id=target_user)
                total += removed or 0
            except Exception as exc:  # noqa: BLE001 - boundary: logged, request continues
                logger.debug(
                    "sweep_stale for {} failed: {}",
                    cap_id,
                    exc,
                )

        if total:
            logger.info(
                "sweep_stale: removed {} stale memory doc(s) for user={} (now-available capabilities={})",
                total,
                target_user,
                sorted(capabilities),
            )
        return total

    def _default_sweep_user_id(self) -> str | None:
        """
        When `invalidate()` was called without a user_id, there is no
        single user to sweep. Sweeping every user in the cache is the
        most thorough option, but `CapabilityRouter` doesn't expose the
        cache keys — and sweeping every user on every global invalidation
        (which fires on every plugin install across all users) would be
        wasteful.

        Practical answer: skip. The read-time filter covers those cases;
        the sweep catches the common case where a user enabled their own
        plugin.
        """
        return None

    async def get_status(self, *, user_id: str | None = None) -> dict[str, Any]:
        return {
            "initialized": self._initialized,
            "user_id": user_id,
            "planner": await self.planner.get_status(user_id=user_id),
            "task_manager": await self.task_manager.get_status(user_id=user_id),
            "device_manager": await self.device_manager.get_status(user_id=user_id),
            "plugin_manager": await self.plugin_manager.get_status(user_id=user_id),
            "executor_manager": await self.executor_manager.get_status(user_id=user_id),
            "capability_resolver": await self.capability_resolver.get_status(user_id=user_id),
            "security_manager": await self.security_manager.get_status(user_id=user_id),
            "device_selector": await self.device_selector.get_status(user_id=user_id),
        }

    # =============================================================
    # HELPERS
    # =============================================================

    @staticmethod
    def _to_dict(value: Any) -> dict[str, Any]:
        if isinstance(value, dict):
            return value
        if hasattr(value, "to_dict"):
            return value.to_dict()
        if hasattr(value, "__dict__"):
            return dict(value.__dict__)
        raise TypeError(f"Cannot convert {type(value)} to dict")

    @classmethod
    def _get_id(cls, value: Any) -> str:
        data = cls._to_dict(value)
        return str(data.get("id", getattr(value, "id", "")))

    async def shutdown(self) -> None:
        if not self._initialized:
            return
        self._initialized = False

        # 1. Drain tracked background tasks first — they may write to
        #    memory, which we're about to close.
        await self._tracker.cancel_all(timeout=5.0)

        # 2. Shut down components in reverse initialization order.
        #    Dependents go before dependencies so nothing is still
        #    reading a closed backend.
        # task_manager BEFORE executor_manager: stopping the executors first would cancel the
        # in-flight device calls while the TaskManager is not yet "shutting down", and those
        # tasks would be recorded as user-cancelled instead of staying recoverable.
        ordered = [
            "dag_scheduler",
            "task_manager",
            "capability_resolver",
            "capability_router",
            "memory_manager",
            "agent_manager",
            "executor_manager",
            "security_manager",
            "plugin_manager",
            "device_manager",
            "context_manager",
            "llm",  # closes provider HTTP / SDK clients (see _shutdown_managers)
            "event_bus",
        ]
        await self._shutdown_managers(ordered)

        logger.info("TaskOrchestrator shutdown complete")

    _SHUTDOWN_STEP_TIMEOUT = 8.0

    async def _shutdown_managers(self, names: list[str]) -> None:
        """Best-effort shutdown of named components. Never raises."""
        for name in names:
            mgr = self.planner.llm if name == "llm" else getattr(self, name, None)
            if mgr is None:
                continue
            try:
                if name == "executor_manager":
                    call = mgr.shutdown_all()
                elif name == "llm":
                    call = mgr.aclose()
                else:
                    shutdown = getattr(mgr, "shutdown", None)
                    if shutdown is None:
                        continue
                    call = shutdown()
                if asyncio.iscoroutine(call):
                    # Bounded: one stuck component must not hold the whole shutdown hostage.
                    await asyncio.wait_for(call, timeout=self._SHUTDOWN_STEP_TIMEOUT)
            except TimeoutError:
                logger.error("shutdown of {} timed out after {}s", name, self._SHUTDOWN_STEP_TIMEOUT)
            except Exception as exc:  # noqa: BLE001 - boundary: logged, request continues
                logger.warning(
                    "Failed to shut down {}: {}: {}",
                    name,
                    type(exc).__name__,
                    exc,
                )
