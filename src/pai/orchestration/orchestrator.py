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
import time
import uuid
from collections.abc import Awaitable, Callable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

from loguru import logger

from pai.agents.manager import AgentManager
from pai.common.enums.llm import LLMRouteName
from pai.common.enums.permission import Origin
from pai.common.enums.planning import PlanLanguage, PlanningStrategyName
from pai.common.enums.skills import SkillRunStatus
from pai.common.manager import Manager
from pai.config.models.orchestration import OrchestratorConfig
from pai.devices.manager import DeviceManager
from pai.event_bus.events import EventType
from pai.executors.manager import ExecutorManager
from pai.llm.cost import current_user
from pai.memory.manager import MemoryManager
from pai.notifications.push_service import PushService
from pai.observability.chain import FollowUpKind, record_follow_up
from pai.observability.views import error_view, plan_view, result_entries_view, task_spec_view
from pai.orchestration import plan_records, run_memory
from pai.orchestration.auto_resume import AutoResume
from pai.orchestration.capability_resolver import CapabilityResolver
from pai.orchestration.capability_router import CapabilityRouter, needs_authorization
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
from pai.orchestration.explore_repair import ExploreRepair
from pai.orchestration.failure_report import add_undo_hints, explain_failures, outcome_for_trace
from pai.orchestration.fast_route import FastRouter, TurnRoute
from pai.orchestration.hierarchical_flow import HierarchicalFlow, HierarchicalStart
from pai.orchestration.idempotency import IdempotencyPolicy, IdempotencyRegistry
from pai.orchestration.outcome_check import (
    OutcomeReport,
    render_outcome_block,
    unfinished_report,
)
from pai.orchestration.outcome_flow import OutcomeFlow
from pai.orchestration.outcome_judge import OutcomeJudge
from pai.orchestration.pending_question import PendingQuestions, resume_goal
from pai.orchestration.recovery_flow import RecoveryFlow
from pai.orchestration.repair_learning import observe_run
from pai.orchestration.reply_composer import BEFORE_KEY, ReplyComposer
from pai.orchestration.request_strategy import (
    REQUEST_STRATEGY,
    choose_strategy,
    legacy_strategy,
    own_steps,
    settle_strategy,
)
from pai.orchestration.resume_flow import OnDone, ResumeFlow
from pai.orchestration.retry_flow import RetryFlow
from pai.orchestration.retry_request import (
    RetryOffers,
    RetryTurn,
)
from pai.orchestration.script_continuation import ScriptContinuation
from pai.orchestration.script_reply import SaidAs, answer_of, parts_of
from pai.orchestration.session_runs import ActiveRun, Phase, SessionRuns
from pai.orchestration.state_snapshot import capture_state_snapshot
from pai.orchestration.step_repair import step_repairer_for
from pai.orchestration.streaming import ReplySink
from pai.planning.capability_index import CapabilityIndex
from pai.planning.capability_retrieval import STEPS, CapabilityRetriever, Chooser
from pai.planning.dag_models import DagResult, DagStatus, KillRunResult
from pai.planning.dag_scheduler import DAGScheduler
from pai.planning.explore import ATTENDED, ExploreLimits
from pai.planning.goal_decomposer import CHAT_ASK_CAPABILITY_ID, CHAT_CAPABILITY_ID, CHAT_CAPABILITY_IDS
from pai.planning.held_events import HELD_PLANNER_EVENTS, HeldEvents
from pai.planning.llm_capability_select import LLMCapabilitySelector
from pai.planning.models import Plan, TaskSpec
from pai.planning.planner import Planner
from pai.planning.recovery import (
    replan_decision,
)
from pai.planning.requirements import (
    REQUIREMENTS_CONTEXT_KEY,
    REQUIREMENTS_METADATA_KEY,
    requirements_from_record,
)
from pai.planning.script.calls import CallLog
from pai.planning.script.prepared import StepOutcome
from pai.planning.script.runner import ScriptRunner
from pai.planning.stage_refs import prior_outputs_for_next_stage, prior_task_map
from pai.planning.staging import (
    OFFER_CONTINUE_CONTEXT_KEY,
    STAGE_NOT_PLANNED_KEY,
    stage_digest,
    stage_untrusted,
    taint_stage,
)
from pai.planning.step_repair import RepairLimits
from pai.planning.strategies import (
    STRATEGY_OVERRIDE_KEY,
    PlanningStrategy,
    StrategyRegistry,
    build_registry,
)
from pai.planning.strategies.hierarchical import (
    QUESTION_RESULT_KEY,
    SAID_RESULT_KEY,
    HierarchicalRun,
    HierarchicalStrategy,
)
from pai.planning.tool_search import ToolSearchSettings
from pai.plans.resume import ResumeJob
from pai.plugins.manager import PluginManager
from pai.plugins.store import PluginArtifactStore
from pai.prompts.tracker import PromptVersionTracker
from pai.scheduler.scheduler_service import SchedulerService
from pai.security.authorization.context import ScopeContext
from pai.security.authorization.decision import DecisionEffect
from pai.security.guards.llm_guard import PromptGuard
from pai.security.guards.plugin_guard import PluginGuard
from pai.security.manager import SecurityManager
from pai.situation.direct import DirectAnswer, plan_of
from pai.skills import entry as skill_entry
from pai.skills.run import SkillStrategy
from pai.skills.service import RUN_COMMAND, SkillError, SkillService, status_of
from pai.storage.repositories.chat import ChatRepository
from pai.tasks.approval_groups import PlanSteps
from pai.tasks.manager import TaskManager
from pai.tasks.private_data import EXPLORED_KEY
from pai.tasks.task_tracker import TaskTracker
from pai_bus import EventBus
from pai_prompts.registry import PromptRegistry
from pai_trace.tracer import get_tracer, set_attribute_once

if TYPE_CHECKING:
    from pai.documents.service import DocumentService
    from pai.llm.limits import UsageGuard
    from pai.suggestions.service import SuggestionService

_MAX_CANCEL_REQUESTS = 1000  # remembered cancel flags; the oldest are dropped


def _clip_clarify(value: Any, limit: int) -> str:
    """Single-line, boundary-escaped, length-clipped text for the clarification block."""
    from pai.security.guards.llm_guard import BOUNDARY_ESCAPE_RE, BOUNDARY_REPLACEMENT

    text = " ".join(str(value or "").split())[:limit]
    return BOUNDARY_ESCAPE_RE.sub(BOUNDARY_REPLACEMENT, text)


class OrchestrationError(RuntimeError):
    pass


def action_idempotency_key(request_id: str, capability: str, params: dict[str, Any]) -> str:
    """Stable key for a direct action: same request + capability + canonical params."""
    canonical = json.dumps(params or {}, sort_keys=True, separators=(",", ":"), default=str)
    digest = hashlib.sha256(canonical.encode()).hexdigest()[:16]
    return f"{request_id}:{capability}:{digest}"


_RUN_HANDLE: ContextVar[ActiveRun | None] = ContextVar("pai_run_handle", default=None)


@dataclass
class RequestTurn:
    """What the phases of ``TaskOrchestrator._run`` share about one request."""

    goal: str  # the user's words
    planning_goal: str  # what is planned: the words, or the earlier request they answer or repeat
    context: ExecutionContext
    planning_context: dict[str, Any]
    strategy: PlanningStrategy
    retry: RetryTurn | None  # what "try again" became
    own_steps: bool  # a skill run
    agent_id: str | None
    route: TurnRoute = TurnRoute.ACT
    route_how: str = ""
    classify_while_planning: bool = False
    direct: DirectAnswer | None = None  # "stop it", "is anything wrong?": answered by code


@dataclass
class PlannedRun:
    """The first plan, and the outline that goes on after it (hierarchical requests)."""

    plan: Plan
    hier: HierarchicalRun | None = None
    nothing_ran: bool = False  # the first step could not even be planned: only the closing reply is left


@dataclass
class StageRun:
    """What the phases of ``TaskOrchestrator._execute_plan_body`` share about one plan."""

    plan: Any
    context: ExecutionContext
    stage: int
    tool_tasks: list[TaskSpec]
    chat_tasks: list[TaskSpec]
    carried: bool  # an earlier stage ran
    results: list[dict[str, Any]]
    completed: list[str]
    failed: list[str]
    replanned: bool = False
    outcome: OutcomeReport | None = None
    script: ScriptRunner | None = None  # of a plan that was written as a script
    calls: CallLog | None = None  # what the scripts of this plan called, while it may go on after a failure
    outcomes: dict[str, StepOutcome] = field(default_factory=dict)  # how its steps ended
    not_needed: list[str] = field(default_factory=list)  # steps the script did not come to
    handled: list[str] = field(default_factory=list)  # steps that failed inside a `try` of the script


class TaskOrchestrator(Manager):
    name = "TaskOrchestrator"
    skills: SkillService | None = None  # wired in app_context; None = /run is not offered
    explore_limits: ExploreLimits | None = None  # None = never look around after a failure
    step_repair_limits: RepairLimits | None = None  # None = never correct a step while its plan runs
    script_group_approvals: bool = False  # set by apply_plan_language; off = every step asks by itself

    # Set by app_context once file transfers exist: a plan -> the question to ask instead (pai.transfer.preflight).
    transfer_check: Callable[[Plan, ExecutionContext], Awaitable[Plan | None]] | None = None
    #: Set when the situation feature is wired (pai.situation.direct): answers some messages without a model.
    situation_answers: Callable[[str, str, str | None], Awaitable[DirectAnswer | None]] | None = None
    #: Offers the chat route accepts (pai.suggestions); set when wired.
    suggestions: SuggestionService | None = None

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
        self.documents: DocumentService | None = None  # (wired in app_context); None in bare unit tests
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
            self.apply_tool_selection(orchestrator_config)
            decomposer.task_references = orchestrator_config.task_references
            decomposer.task_foreach = orchestrator_config.task_foreach
            decomposer.staged_planning = orchestrator_config.planning_strategy is PlanningStrategyName.STAGED
            decomposer.constrain_capability_ids = orchestrator_config.constrain_capability_ids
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
        self.staged_planning = orchestrator_config.planning_strategy is PlanningStrategyName.STAGED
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
        self.apply_repair_settings(orchestrator_config)
        self.apply_plan_language(orchestrator_config)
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

        interrupted = await plan_records.interrupt_running(self.plan_repo)
        if self.auto_resume_interrupted and interrupted:
            await AutoResume(self).resume(interrupted)
        self._initialized = True
        self._warm_tool_index()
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
                "session_id": execution_context.session_id,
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

    def apply_tool_selection(self, orchestrator_config: OrchestratorConfig) -> None:
        """Use the configured way to choose the planner's tools, at startup and when the settings are reloaded."""
        decomposer = getattr(self.planner, "goal_decomposer", None)
        if decomposer is None:
            return
        # Built first, then swapped: a request being planned keeps the retriever it already asked.
        known = getattr(getattr(decomposer, "capability_retriever", None), "index", None)
        retriever = self._capability_retriever(orchestrator_config, getattr(decomposer, "llm", None), known)
        decomposer.capability_retriever = retriever
        decomposer.capability_retrieval = orchestrator_config.capability_retrieval
        decomposer.compact_tool_text = orchestrator_config.compact_tool_text
        decomposer.tool_search = ToolSearchSettings(
            on_refusal=orchestrator_config.tool_search_on_refusal,
            by_planner=orchestrator_config.tool_search_by_planner,
            limit=orchestrator_config.tool_search_limit,
            max_asks=orchestrator_config.tool_search_max_asks,
        )
        if getattr(self, "_initialized", False):  # a reload; the first time, `initialize` does it
            self._warm_tool_index()

    def _warm_tool_index(self) -> None:
        """Build the tool index in the background, so the first request does not find it unbuilt and see every tool."""
        decomposer = getattr(getattr(self, "planner", None), "goal_decomposer", None)
        index = getattr(getattr(decomposer, "capability_retriever", None), "index", None)
        if index is None or not getattr(decomposer, "capability_retrieval", False):
            return
        self._tracker.spawn(index.warm(self._known_tools()), name="capability_index.warm")

    def _known_tools(self) -> dict[str, dict[str, Any]]:
        """Every tool the server knows, whoever may use it: built-ins, the newest version of each plugin, services."""
        tools: dict[str, dict[str, Any]] = {}
        plugins = self.plugin_manager
        manifests = [plugins.get_manifest(info.id) for info in plugins.get_catalog()]
        for manifest in [*manifests, *plugins.services.values()]:
            if manifest is not None:
                tools.update(manifest.capability_schemas)
        registry = getattr(self.capability_router, "builtin_registry", None)
        if registry is not None:
            tools.update(registry.describe_with_schema())
        return tools

    def _capability_retriever(
        self, orchestrator_config: OrchestratorConfig, llm: Any, known: CapabilityIndex | None = None
    ) -> CapabilityRetriever:
        """Who chooses the tools the planner is shown, with only the choosers the configured mode uses. ``known``: the
        index in use until now, whose vectors are kept."""
        steps = STEPS[orchestrator_config.capability_retrieval_mode]
        store = getattr(self.memory_manager, "vector_store", None)  # it owns the embedding model
        return CapabilityRetriever(
            mode=orchestrator_config.capability_retrieval_mode,
            ranking=orchestrator_config.capability_keyword_ranking,
            keyword_families=orchestrator_config.capability_retrieval_families,
            llm=LLMCapabilitySelector(
                llm,
                route=orchestrator_config.capability_selector_route or LLMRouteName.PLANNER_CAPABILITY_SELECT,
                timeout_seconds=orchestrator_config.capability_selector_timeout_seconds,
            )
            if Chooser.LLM in steps
            else None,
            index=CapabilityIndex(
                store.embed,
                families=orchestrator_config.capability_rag_families,
                timeout_seconds=orchestrator_config.capability_rag_timeout_seconds,
                known=known,
            )
            if {Chooser.RAG, Chooser.TOOLS} & set(steps) and store is not None
            else None,
        )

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
            strategy = await skill_entry.open_run(
                skills, user_id, kwargs["goal"], request_id=request_id, session_id=kwargs.get("session_id")
            )
        except SkillError as exc:
            return self._command_response(
                status="completed",
                command_name=RUN_COMMAND,
                message=str(exc),
                data={"code": exc.code},
                session_id=kwargs.get("session_id"),
                request_id=request_id,
            )
        result = await self._following_skill(
            user_id,
            strategy,
            self.run(
                user_id=user_id,
                **{**kwargs, "goal": strategy.launch.goal, "request_id": request_id, "strategy": strategy},
            ),
        )
        return skill_entry.with_question(result, strategy)

    async def _following_skill[ResultT: dict[str, Any] | None](
        self, user_id: str, strategy: SkillStrategy, running: Awaitable[ResultT]
    ) -> ResultT:
        """Await a skill run and record how it ended. No result (a resume that found no steps to go on with) = failed."""
        status = SkillRunStatus.FAILED
        try:
            result = await running
            if result is not None:
                status = status_of(result, waiting=strategy.waiting_question is not None)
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
        skills = getattr(self, "skills", None)
        if own is None and skills is not None and not kwargs.get("agent_id"):
            answering = self._pending().is_asking(user_id, kwargs.get("session_id"))
            kwargs["goal"] = await skill_entry.as_command(
                skills, user_id, kwargs.get("session_id"), kwargs.get("goal") or "", answering=answering
            )
            if skill_entry.starts_run(kwargs["goal"]):
                return await self._run_skill(user_id, kwargs)
        token = current_user.set(user_id)
        handle: ActiveRun | None = None
        handle_token = None
        strategy_token = None
        try:
            strategy_token = REQUEST_STRATEGY.set(
                own_steps(own) if own is not None else await choose_strategy(self, user_id, kwargs.get("context"))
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
                REQUEST_STRATEGY.reset(strategy_token)
            current_user.reset(token)

    def _request_strategy(self) -> PlanningStrategy:
        """The strategy pinned to the running request. Outside a request (a resume, a direct call) the live default;
        an orchestrator built without a registry (bare unit tests) behaves from its ``staged_planning`` flags."""
        pinned = REQUEST_STRATEGY.get()
        if pinned is not None:
            return pinned[0]
        registry: StrategyRegistry | None = getattr(self, "strategies", None)
        if registry is not None:
            return registry.get(registry.default)
        return legacy_strategy(self)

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

        execution_context = await self._start_context(
            user_id=user_id,
            goal=goal,
            session_id=session_id,
            agent_id=agent_id,
            source_device_id=source_device_id,
            request_id=request_id,
            request_context=context or {},
        )

        # The previous turn asked a question (chat.ask) and this message answers it: plan the WHOLE original request.
        planning_goal = goal
        own_steps = bool(getattr(self._request_strategy(), "own_outline", False))  # a skill run (PAI-ORCH-023)
        execution_context.from_suggestion = bool((context or {}).get("suggestion_id"))
        # the words of an accepted offer are no answer to an earlier question
        alone = agent_id or own_steps or execution_context.from_suggestion
        pending = None if alone else self._pending().take(user_id, execution_context.session_id)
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
                record_follow_up(FollowUpKind.CORRECTION if pending.failed else FollowUpKind.ANSWER, pending.request_id)
            await self._snapshot_devices(user_id)
            await self._announce_goal(goal, execution_context, source_device_id)
            # ---- "try again" (PAI-ORCH-035 phase B): rerun the same plan, plan it again, or explain first ----
            retry_turn = None if own_steps else await RetryFlow(self).turn(goal, execution_context)
            if retry_turn is not None and retry_turn.planning_goal:
                planning_goal = retry_turn.planning_goal
            elif retry_turn is not None and retry_turn.plan is not None:
                planning_goal = retry_turn.plan.goal  # the request being rerun, not the words "try again"
            strategy, planning_context = await self._planning_inputs(
                execution_context, context or {}, source_device_id, planning_goal
            )

            turn = RequestTurn(
                goal=goal,
                planning_goal=planning_goal,
                context=execution_context,
                planning_context=planning_context,
                strategy=strategy,
                retry=retry_turn,
                own_steps=own_steps,
                agent_id=agent_id,
            )
            if self.situation_answers is not None and retry_turn is None and not own_steps and planning_goal == goal:
                turn.direct = await self.situation_answers(
                    execution_context.user_id, goal, execution_context.request_id
                )
            await self._choose_route(turn)
            planned = await self._make_plan(turn)
            if planned is None:
                return self._superseded_result(execution_context.request_id)
            await self._check_transfers(turn, planned)
            if not planned.plan.tasks:
                trace_session.set_status("failed")
            await self._announce_plan(goal, execution_context, planned.plan)
            plan, result = await self._run_stages(turn, planned, reply_sink)
            await self._keep_run(turn, plan, result)

            # ---- Final status ----
            elapsed_ms = (time.perf_counter() - t_start) * 1000
            logger.info(
                "orchestrator.run complete: status={} duration={:.1f}ms",
                result.get("status", "unknown"),
                elapsed_ms,
            )
            trace_session.set_status(result.get("status", "completed"), **outcome_for_trace(result))

            self._emit_status(
                execution_context,
                result.get("status", "done"),
                "Done" if result.get("status") == "completed" else "Failed",
            )

            return result

    async def _start_context(
        self,
        *,
        user_id: str,
        goal: str,
        session_id: str | None,
        agent_id: str | None,
        source_device_id: str | None,
        request_id: str | None,
        request_context: dict[str, Any],
    ) -> ExecutionContext:
        """The execution context of this request: its ids, the user's profile and who started it."""
        context = await self.context_manager.create_context(
            user_id=user_id,
            session_id=session_id,
            agent_id=agent_id,
            source_device_id=source_device_id,
            goal=goal,
            metadata=request_context,
        )
        if request_id:
            context.request_id = request_id
        await self._apply_user_profile(context)
        if context.origin is None:
            # Who started this: a person typing, a person speaking, or an agent acting alone.
            if agent_id:
                context.origin = Origin.AGENT_AUTONOMOUS
            elif request_context.get("mode") == "voice":
                context.origin = Origin.VOICE
            else:
                context.origin = Origin.USER_DIRECT
        return context

    async def _snapshot_devices(self, user_id: str) -> None:
        """Trace the devices this user has before any planning."""
        tracer = get_tracer()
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

    async def _announce_goal(self, goal: str, context: ExecutionContext, source_device_id: str | None) -> None:
        """Tell the event bus and the chat that the request has started."""
        tracer = get_tracer()
        goal_event = {
            "request_id": context.request_id,
            "user_id": context.user_id,
            "session_id": context.session_id,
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
            self._emit_status(context, "planning", "Understanding your request...")

    async def _planning_inputs(
        self,
        context: ExecutionContext,
        request_context: dict[str, Any],
        source_device_id: str | None,
        planning_goal: str,
    ) -> tuple[PlanningStrategy, dict[str, Any]]:
        """The strategy of this request and what its planner is told."""
        tracer = get_tracer()
        planning_context = context.to_dict()
        planning_context.update(request_context)
        planning_context["user_id"] = context.user_id
        planning_context["source_device_id"] = source_device_id
        scripts = getattr(self.planner, "plan_language", PlanLanguage.JSON) is PlanLanguage.SCRIPT
        strategy = settle_strategy(self._request_strategy(), planning_goal, scripts=scripts)
        planning_context[OFFER_CONTINUE_CONTEXT_KEY] = strategy.offers_continue  # the planner offers plan.continue
        planning_context.pop(STRATEGY_OVERRIDE_KEY, None)  # a request knob, not planner input
        pinned = REQUEST_STRATEGY.get()
        async with tracer.span("orchestrator.strategy") as strategy_span:
            strategy_span.set_attribute("strategy", strategy.name.value)
            if pinned is not None:
                strategy_span.set_attribute("chosen_by", pinned[1].chosen_by.value)
                strategy_span.set_attribute("reason", pinned[1].reason)
        return strategy, planning_context

    async def _choose_route(self, turn: RequestTurn) -> None:
        """Plain conversation skips the planner's model call; everything else is planned."""
        tracer = get_tracer()
        # When the rules cannot tell and the classifier's model call is needed, a plain first plan is made WHILE it
        # runs (speculative planning, PAI-ORCH-036) instead of after it; the classifier's answer is then taken in the
        # planner span below.
        async with tracer.span("orchestrator.route") as route_span:
            if turn.retry is not None and turn.retry.planning_goal is None:
                turn.route, turn.route_how = TurnRoute.ACT, "retry"  # nothing to classify: a rerun or an explanation
            elif turn.own_steps:
                turn.route, turn.route_how = TurnRoute.ACT, "skill"
            elif turn.direct is not None:
                turn.route, turn.route_how = TurnRoute.ACT, "situation"
            else:
                history = turn.context.conversation_history
                last_reply = str(history[-1].get("assistant") or "") if history else ""
                quick = self.fast_router.quick(turn.planning_goal, last_reply)
                if quick is not None:
                    turn.route, turn.route_how = quick
                elif (
                    self.speculative_planning
                    and turn.retry is None
                    and not isinstance(turn.strategy, HierarchicalStrategy)
                ):
                    turn.route, turn.route_how = TurnRoute.ACT, "llm_while_planning"
                    turn.classify_while_planning = True
                else:
                    turn.route, turn.route_how = await self.fast_router.classify(turn.planning_goal)
            route_span.set_attribute("route", turn.route.value)
            route_span.set_attribute("how", turn.route_how)

    async def _make_plan(self, turn: RequestTurn) -> PlannedRun | None:
        """The first plan of the request. None: a newer message replaced it meanwhile."""
        tracer = get_tracer()
        hier: HierarchicalRun | None = None  # the running outline of a hierarchical request
        nothing_ran = False  # its first step could not even be planned: only the closing reply is left
        async with tracer.span(
            "orchestrator.planner",
            goal=turn.goal[:200],
        ) as planner_span:
            planner_span.set_attribute("strategy", turn.strategy.name.value)
            if turn.retry is not None and turn.retry.plan is not None:
                plan = turn.retry.plan  # the same plan again: no planner call
                planner_span.set_attribute("retry", turn.retry.choice.decision.value)
            elif turn.retry is not None and turn.retry.explain:
                plan = self.planner.chat_only_plan(turn.goal, turn.planning_context)
                plan.tasks[0].parameters["answer"] = turn.retry.explain  # said as written, no model call
                plan.metadata["retry_explained"] = turn.retry.parent_plan_id
                planner_span.set_attribute("retry", turn.retry.choice.decision.value)
            elif turn.direct is not None:
                plan = plan_of(turn.direct, self.planner.chat_only_plan(turn.goal, turn.planning_context))
                planner_span.set_attribute("situation_answer", turn.direct.capability or "reply")
            elif turn.route is TurnRoute.CHAT:
                plan = self.planner.chat_only_plan(turn.planning_goal, turn.planning_context)
                planner_span.set_attribute("fast_chat_path", True)
            elif isinstance(turn.strategy, HierarchicalStrategy):
                # an outline, then ONE step at a time; the plan here is the first wave of steps (or the whole goal in
                # one shot when the outline is not usable)
                started: HierarchicalStart | None = await self._until_superseded(
                    _RUN_HANDLE.get(None), self._hier.start(turn.strategy, turn.planning_goal, turn.planning_context)
                )
                plan = cast("Plan", started.plan if started is not None else None)  # None = superseded, handled below
                hier = started.run if started is not None else None
                nothing_ran = started is not None and started.nothing_ran
                if started is not None and started.run is None:
                    planner_span.set_attribute("hierarchical_fallback", started.fallback_reason or "unknown")
            elif turn.classify_while_planning:
                plan, turn.route, turn.route_how = await self._plan_while_classifying(
                    turn.strategy, turn.planning_goal, turn.planning_context
                )
                planner_span.set_attribute("speculative_planning", turn.route.value)
                if turn.route is TurnRoute.CHAT:
                    planner_span.set_attribute("fast_chat_path", True)
            else:
                plan = await self._until_superseded(
                    _RUN_HANDLE.get(None),
                    turn.strategy.plan_first(self.planner, turn.planning_goal, turn.planning_context),
                )
            _handle = _RUN_HANDLE.get(None)
            if _handle is not None and (plan is None or _handle.superseded.is_set()):
                planner_span.set_attribute("superseded", True)
                self._emit_status(turn.context, "superseded", "Replaced by your newer message")
                return None
            if _handle is not None:
                _handle.phase = Phase.ACTING
            planner_span.set_attribute("plan_id", plan.id)
            planner_span.set_attribute("task_count", len(plan.tasks))
            set_attribute_once(planner_span, "plan", plan_view(plan))
        return PlannedRun(plan=plan, hier=hier, nothing_ran=nothing_ran)

    async def _check_transfers(self, turn: RequestTurn, planned: PlannedRun) -> None:
        """Ask first when a device of the plan's file transfer is not ready, instead of failing at the last step.

        Not for a rerun or an outline: those go on from steps that already ran."""
        rerun = turn.retry is not None and turn.retry.plan is not None
        if self.transfer_check is None or rerun or planned.hier is not None or turn.own_steps:
            return
        question = await self.transfer_check(planned.plan, turn.context)
        if question is not None:
            planned.plan = question

    async def _announce_plan(self, goal: str, context: ExecutionContext, plan: Plan) -> None:
        """Tell the event bus and the chat about the plan. An empty plan is an error."""
        tracer = get_tracer()
        task_specs = plan.tasks
        logger.info(
            "Created plan={} with {} tasks",
            plan.id,
            len(task_specs),
        )
        self._emit_status(
            context,
            "planned",
            f"Plan ready: {len(task_specs)} step(s)",
            task_count=len(task_specs),
            task_capabilities=[getattr(t, "capability", "?") for t in task_specs],
        )

        if not task_specs:
            raise OrchestrationError("Planner returned an empty plan")

        # ---- State at planning time (trace only; see pai.causal) ----
        async with tracer.span("state.snapshot") as snap_span:
            snap_span.set_attribute(
                "snapshot",
                await capture_state_snapshot(
                    device_manager=self.device_manager,
                    user_id=context.user_id,
                    source_device_id=context.source_device_id,
                    prompt_registry=getattr(getattr(self.planner, "goal_decomposer", None), "prompts", None),
                    plugin_manager=self.plugin_manager,
                    include_plugins=any(getattr(t, "capability", None) not in CHAT_CAPABILITY_IDS for t in task_specs),
                ),
            )

        # ---- Publish plan.created ----
        plan_event = {
            "request_id": context.request_id,
            "session_id": context.session_id,
            "plan_id": plan.id,
            "user_id": context.user_id,
            "goal": goal,
            "task_count": len(task_specs),
        }
        async with tracer.span(
            "orchestrator.publish_plan_created", event="plan.created", side_effect=True, **plan_event
        ):
            await self._publish("plan.created", plan_event)

    async def _run_stages(
        self, turn: RequestTurn, planned: PlannedRun, reply_sink: ReplySink | None
    ) -> tuple[Plan, dict[str, Any]]:
        """Run the plan and, when the strategy goes on, the stages after it. Returns the last plan and the whole result."""
        tracer = get_tracer()
        retry, context, hier = turn.retry, turn.context, planned.hier
        plan, task_specs = planned.plan, planned.plan.tasks
        async with tracer.span(
            "orchestrator.execute_plan",
            plan_id=plan.id,
            task_count=len(task_specs),
            tasks=[task_spec_view(t) for t in task_specs],
        ) as exec_span:
            rerun = retry is not None and retry.plan is not None
            if planned.nothing_ran:
                result = {}  # `drive` composes the reply that says what did not run and why
            else:
                result = await self._execute_plan(
                    plan=plan,
                    task_specs=task_specs,
                    context=context,
                    reply_sink=reply_sink,
                    allow_replan=hier is None,  # an outline re-expands a failed step itself
                    # a skill that goes on after a checkpoint has earlier steps: 1 and nothing for a new request
                    stage=hier.wave if hier is not None else 1,
                    context_outputs=hier.context_outputs() if hier is not None else None,
                    # a rerun reuses what completed steps already produced: they are never sent again
                    prior_outputs=retry.prior if rerun and retry is not None else None,
                )
            if rerun and retry is not None:
                result = {
                    **result,
                    "retry_of": retry.parent_plan_id,
                    "reused": sorted(retry.prior),
                    "adopted": sorted(retry.adopted),
                }
            stage = 1
            if hier is not None:
                plan, task_specs, result = await self._hier.drive(
                    hier, plan, result, context=context, reply_sink=reply_sink
                )
            while (
                hier is None
                and not self.is_cancel_requested(context.request_id)
                and turn.strategy.wants_next_stage(task_specs, result, stage=stage)
            ):
                stage += 1
                plan, task_specs, result = await self._run_next_stage(
                    goal=turn.planning_goal,
                    # the checklist of the request goes with it into the next stage (made once per request)
                    planning_context={
                        **turn.planning_context,
                        **self._carried_requirements(plan),
                    },
                    previous=result,
                    stage=stage,
                    context=context,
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
                "results",
                result_entries_view(result.get("results"), {t.id: t.capability for t in task_specs if t.capability}),
            )
        return plan, result

    async def _keep_run(self, turn: RequestTurn, plan: Plan, result: dict[str, Any]) -> None:
        """What stays of the request: a failed run to correct, the conversation and the memory."""
        tracer = get_tracer()
        context = turn.context
        if not turn.agent_id and not turn.own_steps:
            # (a short message after a skill run is a new request, not a correction)
            self._pending().remember_failed_run(
                result, context.user_id, context.session_id, turn.planning_goal, context.request_id
            )

        # ---- Persist conversation ----
        async with tracer.span("orchestrator.persist_interaction", side_effect=True):
            await self.context_manager.record_interaction(
                user_id=context.user_id,
                user_message=turn.goal,
                response=result,
                session_id=context.session_id,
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
                            context.user_id,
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
            run_memory.store_interaction(
                self.memory_manager,
                goal=turn.goal,
                result=result,
                user_id=context.user_id,
                session_id=context.session_id,
                request_id=context.request_id,
                success=success,
                capabilities=capabilities,
                # what the plan needed corrected (closed-set codes), kept with the goal's procedure on success
                pitfalls=list((plan.metadata or {}).get("corrections") or []) if self.plan_lessons else None,
            ),
            name=f"store_interaction:{context.request_id}",
        )

    def _emit_status(self, context: ExecutionContext, stage: str, message: str, **details: Any) -> None:
        """One progress line of the chat."""
        self._emit(
            EventType.CHAT_STATUS,
            {
                "session_id": context.session_id,
                "request_id": context.request_id,
                "stage": stage,
                "message": message,
                **details,
            },
        )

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
        """Claim an interrupted plan (``ResumeFlow.prepare``)."""
        return await ResumeFlow(self).prepare(
            plan_id=plan_id, user_id=user_id, source_device_id=source_device_id, auto=auto
        )

    async def run_resume(self, job: ResumeJob) -> dict[str, Any]:
        """Run what is left of a claimed plan (``ResumeFlow.run``)."""
        return await ResumeFlow(self).run(job)

    @property
    def _hier(self) -> HierarchicalFlow:
        """The hierarchical strategy's side of the orchestrator (stateless: made around ``self`` when needed)."""
        return HierarchicalFlow(self)

    async def resume_plan(self, *, plan_id: str, user_id: str, source_device_id: str | None = None) -> dict[str, Any]:
        """``prepare_resume`` then ``run_resume`` in one call."""
        job = await self.prepare_resume(plan_id=plan_id, user_id=user_id, source_device_id=source_device_id)
        return await self.run_resume(job)

    def spawn_resume(self, job: ResumeJob, on_done: OnDone) -> None:
        """Run a claimed plan in the background (``ResumeFlow.spawn``)."""
        ResumeFlow(self).spawn(job, on_done)

    async def _record_plan_started(self, plan: Any, context: ExecutionContext, stage: int) -> None:
        await plan_records.record_started(self.plan_repo, plan, context, stage)

    async def _record_plan_ended(self, plan: Any, status: str, result: dict[str, Any] | None) -> None:
        await plan_records.record_ended(self.plan_repo, self._get_id(plan), status, result)

    def apply_goal_check_flags(self, orchestrator_config: Any) -> None:
        """Switch the model-backed goal checks (PAI-ORCH-035) on or off from ``orchestration.*``: the requirement
        checklist and the plan check live on the planner, the outcome judge here. Called at start and by the reload."""
        self.outcome_check_judge = bool(orchestrator_config.outcome_check_judge)
        self.planner.requirement_checklist = bool(orchestrator_config.requirement_checklist)
        self.planner.plan_check_llm = bool(orchestrator_config.plan_check_llm)

    def apply_plan_language(self, orchestrator_config: OrchestratorConfig) -> None:
        """What the model writes a plan in (PAI-ORCH-042), whether a script may change something in a loop or run on a
        schedule, and whether it asks once for all it reads (PAI-ORCH-045).
        At start and by the settings reload; a plan that is under way goes on as it was made."""
        self.planner.plan_language = orchestrator_config.plan_language
        self.planner.plan_language_fallback = orchestrator_config.plan_language_fallback
        self.planner.script_changing_loops = orchestrator_config.script_changing_loops
        self.planner.script_schedules = orchestrator_config.script_schedules
        self.script_group_approvals = orchestrator_config.script_group_approvals

    def apply_repair_settings(self, orchestrator_config: OrchestratorConfig) -> None:
        """What happens after a step failed because of its own call: replacing it (``replan_on_failure``) and looking
        around first (PAI-ORCH-038). At start and by the settings reload."""
        self.replan_on_failure = orchestrator_config.replan_on_failure
        self.replan_max_attempts = orchestrator_config.replan_max_attempts
        self.explore_limits = (
            ExploreLimits(
                max_steps=orchestrator_config.explore_max_steps,
                max_seconds=orchestrator_config.explore_max_seconds,
                max_prompt_tokens=orchestrator_config.explore_max_prompt_tokens,
            )
            if orchestrator_config.explore_on_failure
            else None
        )
        self.step_repair_limits = (
            RepairLimits(
                max_tries=orchestrator_config.step_repair_max_tries,
                max_answers=orchestrator_config.step_repair_max_answers,
                max_seconds=orchestrator_config.step_repair_max_seconds,
                max_steps=orchestrator_config.step_repair_max_steps,
            )
            if orchestrator_config.step_repair
            else None
        )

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
        """The phases of one plan: its tools, repairing what failed, checking the outcome, the reply, the result."""
        run = StageRun(
            plan=plan,
            context=context,
            stage=stage,
            tool_tasks=[t for t in task_specs if not self._is_chat_task(t)],
            chat_tasks=[t for t in task_specs if self._is_chat_task(t)],
            carried=bool(carried),
            # Staged planning: what the earlier stage(s) did is part of this result and of the reply.
            results=list((carried or {}).get("results") or []),
            completed=list((carried or {}).get("completed") or []),
            failed=list((carried or {}).get("failed") or []),
            script=ScriptRunner.of_plan(getattr(plan, "metadata", None)),
            calls=CallLog(),
        )
        logger.info(
            "Executing plan={} ({} tool task(s), {} chat task(s))",
            self._get_id(plan),
            len(run.tool_tasks),
            len(run.chat_tasks),
        )
        if run.tool_tasks:
            await self._run_tools(run, prior_outputs=prior_outputs, context_outputs=context_outputs)
            if not allow_replan or self.is_cancel_requested(context.request_id):
                pass
            elif run.script is not None:
                await ScriptContinuation(self, run).go_on()
            else:
                explored = await ExploreRepair(self).repair(run, context_outputs)
                if self.replan_on_failure and not explored:
                    await self._repair_failed(run, context_outputs)
        await self._judge_stage(run, task_specs)
        for chat_task in run.chat_tasks:  # the reply always comes last
            await self._reply(run, chat_task, reply_sink)
        return await self._finish_stage(run, task_specs)

    @contextlib.contextmanager
    def _approvals_of(self, run: StageRun) -> Iterator[PlanSteps | None]:
        """While open, the user is asked once for everything the script of this plan reads, and together for steps of
        any plan that wait at the same time (PAI-ORCH-045, 4.1 and 4.2). Only when a person is there to ask; what is
        asked by voice is approved one by one."""
        user, tasks, origin = run.context.user_id, run.tool_tasks, run.context.origin
        together = self.script_group_approvals
        with contextlib.ExitStack() as stack:
            if together and run.script is not None and origin in ATTENDED:
                stack.enter_context(self.task_manager.reading.of_script(user, tasks))
            if together and origin is Origin.USER_DIRECT:
                yield stack.enter_context(self.task_manager.groups.of_plan(user, run.context.request_id, tasks))
            else:
                yield None

    async def _run_tools(
        self,
        run: StageRun,
        *,
        prior_outputs: dict[str, dict[str, Any]] | None,
        context_outputs: dict[str, dict[str, Any]] | None,
    ) -> None:
        """Run the tool steps. A plan that could not run at all still leaves one failed result per step."""
        tracer = get_tracer()
        plan, context, stage = run.plan, run.context, run.stage
        self._emit_status(
            context, "executing", f"Running {len(run.tool_tasks)} tool task(s)...", tool_count=len(run.tool_tasks)
        )
        async with tracer.span(
            "orchestrator.execute_tools",
            plan_id=self._get_id(plan),
            task_count=len(run.tool_tasks),
            # Full step views are on the parent (`orchestrator.execute_plan.tasks`) and on `dag.execute.tasks`.
            task_ids=[t.id for t in run.tool_tasks],
        ) as tools_span:
            repairer = step_repairer_for(self, run)
            try:
                with self._approvals_of(run) as approvals:
                    dag_result = await self.dag_scheduler.execute(
                        run.tool_tasks,
                        # a later stage shares the request id; its stage keeps its runtime tasks apart
                        context=context if stage <= 1 else dataclasses.replace(context, stage=stage),
                        prior_outputs=prior_outputs,
                        context_outputs=context_outputs,
                        script=run.script,
                        approvals=approvals,
                        calls=run.calls if run.script is not None else None,
                        repair=repairer,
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
                    failed=[self._get_id(t) for t in run.tool_tasks],
                )
                # The chat reply is written from these results: without entries it would
                # have nothing to say about a plan that never ran.
                run.results.extend(
                    {
                        "task_id": self._get_id(t),
                        "status": "failed",
                        "capability": self._to_dict(t).get("capability"),
                        "error": str(exc) or type(exc).__name__,
                    }
                    for t in run.tool_tasks
                )

            # Seam: the plan-level result is still the legacy dict shape
            # (consumed by chat routes / memory), so convert here once.
            # `stage` says which plan of the request a result belongs to: a later stage names an earlier stage's step
            # `s<stage>_<id>` (planning/stage_refs.py), because every plan numbers its steps task_1.. again
            run.results.extend({**r.model_dump(mode="json"), "stage": stage} for r in dag_result.results)
            explain_failures(run.results)
            await observe_run(
                getattr(self, "memory_manager", None),
                context.user_id,
                run.results[-len(dag_result.results) :] if dag_result.results else [],
                repairer.failures if repairer is not None else [],
                run.tool_tasks,
            )
            run.completed.extend(dag_result.completed)
            run.handled.extend(dag_result.handled)
            run.failed.extend(t for t in dag_result.failed + dag_result.skipped if t not in dag_result.handled)
            run.not_needed.extend(dag_result.not_needed)
            run.outcomes.update(dag_result.outcomes)
            if repairer is not None and (corrected := repairer.note()) is not None:
                run.results.append(corrected)
                run.replanned = True  # a pre-written answer names the values that were replaced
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
                    for r in run.results
                    if isinstance(r, dict)
                ],
            )
            tools_span.set_attribute("completed", len(run.completed))
            tools_span.set_attribute("failed", len(run.failed))

    async def _run_part(self, run: StageRun, plan: Plan, stage: int) -> StageRun:
        """Run the tools of a plan that goes on with what ``run`` did; its results come back apart."""
        part = StageRun(
            plan=plan,
            context=run.context,
            stage=stage,
            tool_tasks=[t for t in plan.tasks if not self._is_chat_task(t)],
            chat_tasks=[t for t in plan.tasks if self._is_chat_task(t)],
            carried=True,
            results=[],
            completed=[],
            failed=[],
            script=ScriptRunner.of_plan(plan.metadata),
            calls=run.calls,
        )
        await self._run_tools(part, prior_outputs=None, context_outputs=None)
        return part

    async def _repair_failed(self, run: StageRun, context_outputs: dict[str, dict[str, Any]] | None) -> None:
        """Replace the steps that failed because of their own call (``replan_on_failure``)."""
        plan, context = run.plan, run.context
        ran_specs: list[TaskSpec] = list(run.tool_tasks)
        for attempt in range(1, self.replan_max_attempts + 1):
            decision = replan_decision(
                {"results": run.results}, replans_used=attempt - 1, max_replans=self.replan_max_attempts
            )
            if not decision.allowed:
                if decision.failed:
                    logger.info("Not replanning plan {}: {}", self._get_id(plan), decision.reason)
                break
            new_specs = await RecoveryFlow(self).replan(
                plan=plan,
                ran_specs=ran_specs,
                failed=decision.failed,
                context=context,
                stage=run.stage,
                attempt=attempt,
                all_results=run.results,
                all_completed=run.completed,
                all_failed=run.failed,
                context_outputs=context_outputs,
            )
            if new_specs is None:
                break
            run.replanned = True
            ran_specs.extend(new_specs)

    async def _judge_stage(self, run: StageRun, task_specs: list[TaskSpec]) -> None:
        """Outcome check (PAI-ORCH-035 phase A): did what ran do what was asked?

        After the LAST stage only (a stage that is continued is not the end of the request) and never for a plan that
        asks the user a question (nothing was meant to be done yet). It only changes what the reply is told."""
        plan, context = run.plan, run.context
        asks_user = any(self._to_dict(t).get("capability") == CHAT_ASK_CAPABILITY_ID for t in run.chat_tasks)
        provisional = {
            "status": "failed" if run.failed else "completed",
            "results": run.results,
            "completed": run.completed,
            "failed": run.failed,
        }
        if asks_user or self._request_strategy().wants_next_stage(task_specs, provisional, stage=run.stage):
            return
        unplanned = bool((getattr(plan, "metadata", None) or {}).get(STAGE_NOT_PLANNED_KEY))
        if getattr(self, "outcome_check_enabled", False):
            meant = [r for r in run.results if (r.get("spec_id") or r.get("task_id")) not in run.handled]  # the script had an answer to those
            parts = parts_of(run.script, run.tool_tasks, run.outcomes) if run.script is not None else None
            run.outcome = await OutcomeFlow(self).check(plan, meant, context, parts, unplanned)
        elif unplanned:
            run.outcome = unfinished_report(run.results)

    async def _reply(self, run: StageRun, chat_task: TaskSpec, reply_sink: ReplySink | None) -> None:
        """Answer the user: ask the planner's question, say its own answer, or have the reply composed from the results."""
        plan, context = run.plan, run.context
        self._emit_status(context, "replying", "Composing reply...")
        chat_id = self._get_id(chat_task)
        chat_cap = self._to_dict(chat_task).get("capability") or CHAT_CAPABILITY_ID
        asks = chat_cap == CHAT_ASK_CAPABILITY_ID
        try:
            chat_params = self._to_dict(chat_task).get("parameters") or {}
            answer = str(chat_params.get("answer") or "").strip()
            raw = chat_params.get("raw") is True or str(chat_params.get("raw")).strip().lower() == "true"
            tools_ran = bool(run.tool_tasks) or run.carried
            if run.script is not None:
                said = await answer_of(
                    run.script, run, not_done=run.outcome is not None and bool(run.outcome.not_done())
                )
                if said.said_as is SaidAs.QUESTION:
                    asks, chat_cap = True, CHAT_ASK_CAPABILITY_ID
                    chat_task = dataclasses.replace(
                        chat_task, capability=chat_cap, parameters={"question": said.question, BEFORE_KEY: said.text}
                    )
                elif not answer:  # (else the planner left a note on what the plan cannot do: the model words both)
                    answer, raw = said.text, said.said_as is not SaidAs.REPLY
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
            elif (
                answer
                and not raw
                and not run.failed
                and not run.replanned
                and not (run.outcome and run.outcome.needs_report and run.script is None)
                and not (context.metadata or {}).get("attachments")
            ):
                # chat.reply, raw=false: the planner's answer IS the reply, no model call. When tools ran it was
                # written before them, so it is used only if every one succeeded (and the outcome check found
                # nothing not done or empty); otherwise it cannot say what happened and the reply is composed from
                # the real results. Never with attached files: the planner does not see them (they reach the reply
                # step only), so its answer cannot use them ("I can't read documents" for an attached file, ISS-0418).
                reply = await self._say_directly(answer=answer, context=context, reply_sink=reply_sink)
            else:
                reply = await self._chat_reply(
                    goal=plan.goal if hasattr(plan, "goal") else "",
                    task=chat_task,
                    context=context,
                    prior_results=run.results,
                    reply_sink=reply_sink,
                    raw_answer=answer if (raw or tools_ran) else "",
                    **({"outcome_block": render_outcome_block(run.outcome)} if run.outcome is not None else {}),
                )
            run.results.append(
                {
                    "task_id": chat_id,
                    "status": "completed",
                    "capability": chat_cap,
                    "reply": reply,
                    # chat.ask: the plan is waiting for the user's answer (their next message continues the request)
                    **({"awaiting_user": True} if asks else {}),
                }
            )
            run.completed.append(chat_id)
        except Exception as exc:  # noqa: BLE001 - boundary: logged, request continues
            logger.exception("Chat reply failed: {}", exc)
            run.failed.append(chat_id)
            run.results.append(
                {
                    "task_id": chat_id,
                    "status": "failed",
                    "capability": chat_cap,
                    "error": str(exc),
                }
            )

    async def _finish_stage(self, run: StageRun, task_specs: list[TaskSpec]) -> dict[str, Any]:
        """The result of the plan, published unless another stage follows."""
        plan, context = run.plan, run.context
        status = "failed" if run.failed else "completed"
        explain_failures(run.results)
        undo = add_undo_hints(run.results, getattr(self, "plugin_manager", None))
        result: dict[str, Any] = {
            "request_id": context.request_id,
            "plan_id": self._get_id(plan),
            "status": status,
            "results": run.results,
            "session_id": context.session_id,
            "completed": run.completed,
            "failed": run.failed,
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
                for r in run.results
                if r.get("user_message")
            ],
        }
        if run.not_needed:
            result["not_needed"] = run.not_needed
        if run.handled:
            result["handled"] = run.handled
        if run.script is not None and not run.chat_tasks:  # one step of a skill: what it says is a result of the step
            said = await answer_of(run.script, run, not_done=False)
            result |= {SAID_RESULT_KEY: said.text, QUESTION_RESULT_KEY: said.question}
        if run.outcome is not None:
            result["goal_met"] = run.outcome.goal_met.value
            result["outcome_check"] = run.outcome.model_dump(mode="json")
        if not self._request_strategy().wants_next_stage(task_specs, result, stage=run.stage):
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
                if context.explored:  # a search written from what files said asks first (tasks/private_data.py)
                    for t in plan.tasks:
                        t.metadata = {**(t.metadata or {}), EXPLORED_KEY: True}
            except Exception as exc:  # noqa: BLE001
                logger.warning("Staged planning: stage {} could not be planned: {}", stage, exc)
                span.set_error(f"stage_plan_failed: {exc}")
                plan = self.planner.chat_only_plan(goal, planning_context)
                plan.metadata[STAGE_NOT_PLANNED_KEY] = True  # the reply must not say the rest was done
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

    def _pending(self) -> PendingQuestions:
        """The open-question store (created on first use, so an orchestrator built without __init__ still works)."""
        store = getattr(self, "pending_questions", None)
        if store is None:
            store = self.pending_questions = PendingQuestions()
        return store

    async def _say_directly(
        self, *, answer: str, context: ExecutionContext, reply_sink: ReplySink | None = None
    ) -> str:
        """The planner's own answer goes to the user as it is."""
        return await ReplyComposer(self).say(answer=answer, context=context, reply_sink=reply_sink)

    async def _ask_user(
        self,
        *,
        task: Any,
        context: ExecutionContext,
        reply_sink: ReplySink | None = None,
    ) -> str:
        """Put the planner's one question to the user."""
        return await ReplyComposer(self).ask(task=task, context=context, reply_sink=reply_sink)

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
        """The model writes the reply from the results."""
        return await ReplyComposer(self).compose(
            goal=goal,
            task=task,
            context=context,
            prior_results=prior_results,
            reply_sink=reply_sink,
            raw_answer=raw_answer,
            outcome_block=outcome_block,
        )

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
                "session_id": context.session_id,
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
            # Same rule as for planned steps: plugins and connected services are authorized. Built-ins are
            # system-provided (nothing to be "enabled"), so they skip it as they do on the planner path.
            authorization = None
            async with tracer.span(
                "action.authorize",
                capability=capability,
                device_id=target.device_id,
                builtin=not needs_authorization(target),
            ):
                if needs_authorization(target):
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
                await self.task_manager.gate(runtime_task, plugin_resolution.plugin_id, authorization, context)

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

    async def sweep_stale_capability_memories(self, user_id: str | None = None) -> int:
        """Called when a user's capabilities change (``CapabilityRouter`` change listener)."""
        return await run_memory.sweep_stale_capability_memories(self.memory_manager, self.capability_router, user_id)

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
