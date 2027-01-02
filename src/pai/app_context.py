"""Application context shared by API handlers."""

import asyncio
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request, WebSocket
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from pai.agent.runtime import AgentRuntime
from pai.agent.sources import OrchestratorCapabilitySource, RouterLLMClient, guard_filters
from pai.agent.store import SqlAgentStore
from pai.agents.manager import AgentManager
from pai.api.admin.history import AdminHistory
from pai.api.admin.service import AdminService
from pai.chat_deletion.service import ChatDeletionService
from pai.chat_deletion.steps import build_chat_deletion
from pai.common.enums.llm import LLMProviderName, LLMRouteName
from pai.config.app import Config
from pai.config.model_registry import ModelRegistry, check_configured, load_registry
from pai.config.settings_admin import BASE_FILE, OVERRIDES_FILE
from pai.devices.manager import DeviceManager
from pai.event_bus.task_log import TaskEventLog
from pai.executors.builtin import BuiltinExecutor
from pai.executors.manager import ExecutorManager
from pai.executors.scheduler import ExecutorScheduler
from pai.integrations.oauth import BrowserSignIn
from pai.integrations.service import IntegrationService
from pai.integrations.wiring import build_integrations, build_sign_in
from pai.llm.cost import CostTracker
from pai.llm.router import LLMRouter, config_route_models, config_router_inputs
from pai.memory.known_names import KnownNames
from pai.memory.manager import MemoryManager
from pai.memory.repair_lessons import RepairLessons
from pai.notifications.feed import NotificationFeed
from pai.notifications.push_service import PushService
from pai.orchestration.builtin_capabilities import BuiltinCapabilityRegistry
from pai.orchestration.builtin_plugin_list import ALL_BUILTIN_PLUGINS
from pai.orchestration.builtin_plugins import BuiltinPluginSet
from pai.orchestration.capability_resolver import CapabilityResolver
from pai.orchestration.capability_router import CapabilityRouter
from pai.orchestration.device_selector import DeviceSelector
from pai.orchestration.execution_context import ContextManager
from pai.orchestration.orchestrator import TaskOrchestrator
from pai.planning.dag_scheduler import DAGScheduler
from pai.planning.planner import Planner
from pai.plugins.manager import PluginManager
from pai.plugins.packager import PluginPackager
from pai.plugins.policies import PluginPolicyService
from pai.plugins.store import LocalArtifactStore
from pai.prompts.tracker import PromptVersionTracker
from pai.scheduler.scheduler_service import SchedulerService
from pai.scheduler.scripts import ScheduledScripts
from pai.scheduler.validation import ScheduleValidator
from pai.security.guards.llm_guard import PromptGuard
from pai.security.guards.plugin_guard import PluginGuard
from pai.security.manager import SecurityManager
from pai.security.password_reset import PasswordResets
from pai.session.manager import SessionManager
from pai.situation.block import SituationBlock
from pai.situation.direct import answer_for
from pai.situation.handlers import SITUATION_ID
from pai.situation.service import SituationService
from pai.situation.sources import SituationSources, schedule_reader
from pai.skills.service import SkillService
from pai.storage.database import Database, create_database
from pai.storage.repositories.chat import ChatRepository
from pai.storage.repositories.plan import PlanRepository
from pai.storage.repositories.task import TaskRepository
from pai.storage.repositories.task_attempt import TaskAttemptRepository
from pai.suggestions.service import SuggestionService
from pai.suggestions.store import SuggestionStore
from pai.tasks.manager import TaskManager
from pai.tasks.models import TaskRetryPolicy
from pai.todo.store import TodoStore
from pai.voice.runner import OrchestratorTurnRunner
from pai.voice.service import VoiceService
from pai.watch.notifier import PushNotifier
from pai_bus import EventBus
from pai_prompts.registry import PromptRegistry


@dataclass
class PAIAppContext:
    """Runtime objects owned by the FastAPI application."""

    orchestrator: TaskOrchestrator
    database: Database
    session_manager: SessionManager
    session: AsyncSession
    voice: VoiceService | None = None
    admin: AdminService | None = None
    agents: AgentRuntime | None = None  # long-running ReAct agents (pai.agent)
    transfers: Any | None = None  # TransferService: relay a file between the user's devices (pai.transfer)
    generation: Any | None = None  # GenerationService: image/audio/video generation (pai.generation)
    ocr: Any | None = None  # OcrEngines: the document.ocr engines and their readiness (pai.documents.ocr)
    maps: Any | None = None  # MapsService: the active maps provider (pai.maps)
    web_search: Any | None = None  # WebSearchService: the active search provider (pai.websearch)
    admin_ai: Any | None = None  # AdminAssistant: the admin panel's read-only troubleshooting AI (pai.admin_ai)
    managed_servers: Any | None = None  # ManagedServerService: the user's PAI-run cloud server (pai.managed_servers)
    terminal: Any | None = None  # TerminalService: live shell on a device, opened by the owner (pai.terminal)
    channels: Any | None = None  # ChannelService: live log channels, started by the user in the app (pai.channels)
    crash_reports: Any | None = None  # CrashReportStore: redacted tracebacks devices upload after a crash
    todos: TodoStore | None = None  # the user's to-dos and their reminders (pai.todo)
    notes: Any | None = None  # NoteStore: the user's notes, read-only through GET /notes (pai.notes)
    login_guard: Any | None = None  # pai.security.tokens.login_revocation.LoginTokenGuard (created on first use)
    password_resets: PasswordResets | None = None  # admin-issued reset codes: lifetime + failure counter
    two_factor: Any | None = None  # pai.security.two_factor.TwoFactorState: wrong-code counter (created on first use)
    situation: Any | None = None  # pai.situation.service.SituationService
    device_resources: Any | None = (
        None  # DeviceResourceService: CPU/memory/battery/network figures devices report (pai.devices.resources)
    )
    session_summarizer: Any | None = (
        None  # SessionSummarizer: rolling per-chat summary of older turns (pai.memory.summary)
    )
    suggestions: Any | None = None  # pai.suggestions.service.SuggestionService
    notification_feed: Any | None = None  # NotificationFeed: the app's bell, GET /notifications (pai.notifications)
    alerts: Any | None = None  # AlertService: admin alerts, /admin/alerts (pai.alerts); started by the lifespan
    integrations: IntegrationService | None = None  # connected services (pai.integrations); None = switched off
    integration_sign_in: BrowserSignIn | None = None  # signing in at a service in the browser; None = no public address
    skills: SkillService | None = None  # the user's step-by-step processes (pai.skills, PAI-ORCH-023)
    backups: Any | None = None  # BackupService: admin Backups page (pai.backups, PAI-API-008)
    watches: Any | None = None  # WatchService: watch a job on a device, notify on finish/failure (pai.watch)
    updates: object | None = None  # pai.updates.UpdateService (automatic updates)
    model_registry: ModelRegistry | None = None  # config/models.yaml (capabilities + prices)
    model_roles: dict[str, Any] = field(
        default_factory=dict
    )  # role -> configured model id (default/planner/chat/agent/stt/tts)
    # Settings editor (admin panel): the config this server started with, as plain data, and where edits are saved.
    running_settings: dict[str, Any] = field(default_factory=dict)
    settings_base_path: str = BASE_FILE
    settings_overrides_path: str = OVERRIDES_FILE
    settings_loader: Callable[[], Any] | None = None  # how a reload reads the saved config (default: Config())
    user_id: str | None = None
    session_id: str | None = None
    request_id: str | None = None
    source_device_id: str | None = None
    task_events: TaskEventLog | None = None  # TaskEventLog (per-user SSE replay log)
    _chat_deletion: ChatDeletionService | None = None  # deleting a chat with all it left (pai.chat_deletion)
    _task_event_subscription: object | None = None  # subscription handle for cleanup
    # Set at the start of shutdown so long-lived streams (SSE / WS / voice) end promptly
    # instead of holding the server open until the force-kill timeout.
    shutting_down: asyncio.Event = field(default_factory=asyncio.Event)


    @property
    def chat_deletion(self) -> ChatDeletionService:
        """Deletes a chat and everything kept because of it (always wired by ``create_app_context``)."""
        if self._chat_deletion is None:
            raise RuntimeError("chat deletion is not wired")
        return self._chat_deletion


def create_app_context(config: Config) -> PAIAppContext:
    """Create the application context with injectable runtime dependencies."""

    # ── Event bus —
    event_bus = EventBus(config=config.event_bus)

    # ── Database — create a single shared database instance for the app ──
    database = create_database(config.database)

    prompt_registry = PromptRegistry(config.prompts.registry)
    prompt_tracker = PromptVersionTracker(
        session_factory=database.sessionmaker,
        enabled=config.prompts.track_usage,
    )

    # Registry
    builtin_registry = BuiltinCapabilityRegistry()

    # ── Context manager — honor context_history_size ──
    context_manager = ContextManager(
        max_history=config.context.max_history,
    )

    # ── Memory —
    memory_manager = MemoryManager(event_bus=event_bus, config=config.memory)
    # The recall log keeps recalled text in RAM: only for the dev-only Memory tab (same rule as AdminService.dev_tools_enabled).
    memory_manager.recall_log.enabled = bool(
        config.admin.enabled and config.admin.dev_tools and config.app.environment.strip().lower() == "development"
    )

    device_manager = DeviceManager(session_factory=database.factory, event_bus=event_bus, config=config.devices)
    agent_manager = AgentManager(event_bus=event_bus)
    security_manager = SecurityManager(
        session_factory=database.factory, event_bus=event_bus, authorization_config=config.security.authorization
    )
    if config.security.audit.persist:
        # The audit log survives restarts: events go to the audit_events table in batches (PAI-SEC-014, ISS-0010);
        # the in-memory recent view stays as it was. Started/stopped by the lifespan once the database is up.
        from pai.security.audit.db_repository import DbAuditRepository

        security_manager.audit_logger.repository = DbAuditRepository(
            database.factory,
            retention_days=config.security.audit.retention_days,
            flush_seconds=config.security.audit.flush_seconds,
            recent=security_manager.audit_logger.repository,
        )

    plugin_artifact_store = LocalArtifactStore(packages_root=config.plugins.plugin_local_artifact_path)
    packager = PluginPackager(packages_root=config.plugins.plugin_local_artifact_path)
    plugin_manager = PluginManager(
        event_bus=event_bus,
        plugin_registry_dir=config.plugins.plugin_registry_path,
        artifact_store=plugin_artifact_store,
        session_factory=database.factory,
        packager=packager,
    )

    capability_router = CapabilityRouter(
        device_manager=device_manager,
        plugin_manager=plugin_manager,
        session_factory=database.factory,
        builtin_registry=builtin_registry,
    )

    # ── Wire router into managers for cache invalidation ──
    plugin_manager.set_capability_router(capability_router)
    plugin_manager.attach_operations(device_manager)
    # User-switched built-in families (agent, web search, notes, maps, documents): listed by the plugin manager, off until
    # the user enables them. Declared on the family (BuiltinPlugin.info); registered here, installed further down.
    builtin_plugins = BuiltinPluginSet(ALL_BUILTIN_PLUGINS)
    builtin_plugins.register_user_switches(plugin_manager)
    # SecurityManager is built before these exist; it refuses to initialize without them.
    security_manager.plugin_manager = plugin_manager
    security_manager.device_manager = device_manager
    device_manager.set_capability_router(capability_router)
    running_settings = config.model_dump(mode="json")  # before anything below fills in defaults at runtime

    # Model registry (config/models.yaml): token prices for LLM cost, STT/TTS prices for voice cost, and a startup check
    # that the configured models exist and can do their role. `llm_pricing` in config.yaml still overrides a price.
    model_registry = load_registry(config.models_file)
    for note in model_registry.warnings:
        logger.warning("models registry: {}", note)
    pricing = {**model_registry.llm_pricing(), **config.llm_pricing}
    air_stt, air_tts = config.voice.speech_to_text.airouter, config.voice.text_to_speech.airouter
    if air_stt.cost_per_minute_usd is None:
        air_stt.cost_per_minute_usd = model_registry.stt_price(air_stt.model)
    if air_tts.cost_per_1k_chars_usd is None:
        air_tts.cost_per_1k_chars_usd = model_registry.tts_price(air_tts.model)
    model_roles, route_kinds = config_route_models(config)
    for note in check_configured(
        model_registry,
        model_roles,
        stt=air_stt.model,
        tts=air_tts.model,
        reasoning=config.llm_reasoning.as_map(),
        kinds=route_kinds,
    ):
        logger.warning("models registry: {}", note)

    cost_tracker = (
        CostTracker(
            ledger_path=Path(config.llm_cost.ledger_path) if config.llm_cost.ledger_path else None,
            initial_credits_usd=config.llm_cost.initial_credits_usd,
            credits_path=Path(config.llm_cost.credits_path) if config.llm_cost.credits_path else None,
            currency=config.llm_cost.currency,
            usd_exchange_rate=config.llm_cost.usd_exchange_rate,
        )
        if config.llm_cost.track
        else None
    )
    if cost_tracker is None:
        # Without a tracker nothing is counted, so no per-account or default usage limit can ever be enforced (ISS-0083).
        logger.warning("llm_cost.track is false: LLM usage is not counted and usage limits are NOT enforced")
    # Every configured provider by id, every route of the catalogue on its provider + model (design PAI-LLM-011).
    llm_router = LLMRouter(**config_router_inputs(config), pricing=pricing, cost_tracker=cost_tracker)
    # Per-account monthly usage limit (set by an admin; see pai.llm.limits). Enforced in the router, so chat, voice
    # and agents are all covered; the orchestrator and the account routes read the same guard.
    from pai.llm.limits import UsageGuard

    usage_guard = UsageGuard(
        cost_tracker, database.sessionmaker, default_limit_usd=config.llm_cost.default_user_limit_usd
    )
    llm_router.usage_guard = usage_guard
    llm_router.set_reasoning(config.llm_reasoning.as_map(), model_registry.reasoning_support())
    llm_router.set_context(config.llm_context, model_registry.context_windows())
    chat_repo = ChatRepository(session_factory=database.sessionmaker)

    prompt_guard = PromptGuard(config.prompts.guard)

    planning_engine = Planner(
        event_bus=event_bus,
        llm_router=llm_router,
        capability_router=capability_router,
        memory_manager=memory_manager,
        chat_repo=chat_repo,
        prompt_registry=prompt_registry,
        prompt_tracker=prompt_tracker,
        prompt_guard=prompt_guard,
    )

    # Rolling summary of the turns older than the live window (off by default; config context.summary). The planner and
    # the reply read it, the chat route asks it to fold after a reply is stored.
    from pai.memory.summary import SessionSummarizer
    from pai.storage.repositories.session_summary import SessionSummaryRepository

    session_summarizer = SessionSummarizer(
        chat_repo=chat_repo,
        summary_repo=SessionSummaryRepository(session_factory=database.sessionmaker),
        llm=llm_router,
        prompt_guard=prompt_guard,
        memory_guard=memory_manager.guard,
        prompts=prompt_registry,
        config=config.context.summary,
    )
    planning_engine.goal_decomposer.session_summarizer = session_summarizer
    # What to remember from each turn, decided by a model (PAI-MEM-011; config memory.curation, route memory_extract).
    from pai.memory.curation import MemoryCurator

    memory_manager.curator = MemoryCurator(llm=llm_router, prompts=prompt_registry, config=config.memory.curation)
    planning_engine.goal_decomposer.folder_facts = security_manager.device_folders  # folder block + plan-time paths

    # ── Task store —
    task_store = TaskRepository(session_factory=database.sessionmaker)

    # ── ExecutorManager — pass executor URLs from config ──
    # Today ExecutorManager() ignores them. Either it needs an
    # `executors=config.executor.executors` kwarg, or the URLs are
    # supposed to be wired through the scheduler. If it's the latter,
    # pass them to ExecutorScheduler instead.

    executor_manager = ExecutorManager(event_bus=event_bus, config=config.executor)

    executor_scheduler = ExecutorScheduler(
        llm_service=llm_router,
        plugin_manager=plugin_manager,
        manager=executor_manager,
        device_manager=device_manager,
    )

    device_selector = DeviceSelector(
        device_manager=device_manager,
        executor_manager=executor_manager,
        capability_router=capability_router,
        resource_routing=config.orchestration.resource_routing,
    )
    capability_resolver = CapabilityResolver(plugin_manager, capability_router)

    # TaskManager now owns task running (capability resolution, device
    # selection, authorization) — the separate TaskRunner was merged into it.
    task_manager = TaskManager(
        store=task_store,
        scheduler=executor_scheduler,
        executor_manager=executor_manager,
        capability_resolver=capability_resolver,
        device_selector=device_selector,
        security_manager=security_manager,
        event_bus=event_bus,
        session_factory=database.factory,
        retry_policy=TaskRetryPolicy(
            default_max_retries=config.tasks.retry_attempts,
            base_delay_seconds=config.tasks.retry_delay,
        ),
    )
    task_manager.attempt_repo = TaskAttemptRepository(session_factory=database.sessionmaker)
    # Admin plugin policies ("Enabled for new users", "Ask before each use"; pai.plugins.policies, PAI-PLG-017): one
    # instance read by the task gate, the confirmation dialog, agent grants and schedule preflight.
    plugin_policies = PluginPolicyService(
        database.factory,
        builtin_plugin_of=lambda cap: (c.plugin_id if (c := builtin_registry.get(cap)) is not None else None),
    )
    task_manager.plugin_policies = plugin_policies
    security_manager.plugin_policies = plugin_policies

    # Audit events (plugin enabled, device switches, cloud servers, terminals, denials, ...) also go on the bus so the
    # admin Events tab shows them next to task and device events.
    from pai.api.admin.audit_bridge import attach_audit_bridge

    attach_audit_bridge(security_manager.audit_logger, event_bus)

    # Persistent admin history (events + finished DAG runs) kept for the task cleanup window.
    admin_history = None
    if config.admin.enabled and config.admin.history_enabled:
        admin_history = AdminHistory(config.admin.history_dir, retention_days=config.admin.history_retention_days)

    dag_scheduler = DAGScheduler(
        task_manager=task_manager,
        event_bus=event_bus,
        history_size=config.admin.dag_history_size,
        history_store=admin_history,
        max_steps_per_user=config.orchestration.max_parallel_steps_per_user,
    )

    push_service = PushService()

    # One validation service, shared by the REST routes, the chat builtin and the scheduler.
    schedule_validator = ScheduleValidator(
        capability_router=capability_router,
        device_manager=device_manager,
        security_manager=security_manager,
        confirming_builtins=task_manager.confirming_builtins,
    )
    scheduler_service = SchedulerService(
        session_factory=database.sessionmaker,
        task_manager=task_manager,
        executor=executor_manager,
        device_manager=device_manager,
        push_service=push_service,
        validator=schedule_validator,
        audit_logger=security_manager.audit_logger,
    )

    # Executor — registered under the name the router will route to
    builtin_executor = BuiltinExecutor(builtin_registry)
    executor_manager.register(builtin_executor)
    # The app's bell: entries recorded from events the server already publishes (pai.notifications.recorder) and
    # from the pushes below; each push notifier also writes a feed entry.
    notification_feed = NotificationFeed(
        session_factory=database.sessionmaker, config=config.notification_feed, devices=device_manager
    )
    # what repaired a step before (PAI-MEM-014); the planner reads it, memory writes it
    memory_manager.repair_lessons = RepairLessons(config.memory.learning, database.sessionmaker)
    memory_manager.known_names = KnownNames(config.memory.learning, database.sessionmaker, memory_manager.guard)
    suggestions = SuggestionService(
        config.suggestions,
        SuggestionStore(database.sessionmaker),
        feed=notification_feed,
        devices=device_manager,
        pusher=PushNotifier(push_service=push_service, session_factory=database.sessionmaker, devices=device_manager),
        default_timezone=str(getattr(config.app.timezone, "value", config.app.timezone)),
    )
    integrations = build_integrations(
        config.integrations,
        config.secrets,
        database.sessionmaker,
        plugins=plugin_manager,
        router=capability_router,
        security=security_manager,
        executors=executor_manager,
        feed=notification_feed,
        ask=task_manager.ask_while_running,
        data_directory=Path(config.storage.data_directory),
        api_prefix=config.api.prefix,
    )

    plugin_guard = PluginGuard(session_factory=database.sessionmaker)

    orchestrator = TaskOrchestrator(
        context_manager=context_manager,
        planning_engine=planning_engine,
        agent_manager=agent_manager,
        task_manager=task_manager,
        device_manager=device_manager,
        plugin_artifact_store=plugin_artifact_store,
        plugin_manager=plugin_manager,
        security_manager=security_manager,
        executor_manager=executor_manager,
        capability_router=capability_router,
        event_bus=event_bus,
        capability_resolver=capability_resolver,
        memory_manager=memory_manager,
        dag_scheduler=dag_scheduler,
        chat_repo=chat_repo,
        device_selector=device_selector,
        scheduler_service=scheduler_service,
        push_service=push_service,
        prompt_registry=prompt_registry,
        prompt_tracker=prompt_tracker,
        plugin_guard=plugin_guard,
        prompt_guard=prompt_guard,
        orchestrator_config=config.orchestration,
        plan_repo=PlanRepository(session_factory=database.sessionmaker),
    )

    orchestrator.session_summarizer = session_summarizer
    # Fan-out caps are security settings (ADR-0004): the planner, the verifier and the scheduler check the same ones.
    from pai.planning.foreach import ForeachLimits
    from pai.planning.script.prepared import ScriptRunLimits

    foreach_limits = ForeachLimits.from_config(config.security.authorization)
    dag_scheduler.foreach_limits = foreach_limits
    planning_engine.goal_decomposer.foreach_limits = foreach_limits
    planning_engine.verifier.foreach_limits = foreach_limits
    script_limits = ScriptRunLimits.from_config(config.security.authorization)
    dag_scheduler.script_limits = script_limits
    planning_engine.verifier.script_limits = script_limits

    async def _tell_user_task_reconciled(task: Any) -> None:
        """A step reported as failed ("may have run") really completed: say so in its chat session."""
        from pai.orchestration.late_result_notice import build_notice
        from pai.storage.repositories.chat import ChatRepository

        notice = await build_notice(task, orchestrator.plan_repo)
        if notice is None:
            return
        session_id, plan_id, message = notice
        async with database.session() as db_session:  # its own session that COMMITS (see api/routes/plans.py)
            await ChatRepository(db_session).append_message(
                session_id,
                "assistant",
                message,
                plan_id=plan_id,
                task_id=task.id,
                status="completed",
                metadata={"reconciled_task": task.id},
            )
            await db_session.commit()

    task_manager.on_reconciled = _tell_user_task_reconciled

    capability_router.register_change_listener(
        orchestrator.sweep_stale_capability_memories,
    )
    from pai.users.profile import UserProfileService

    orchestrator.user_profiles = UserProfileService(database.sessionmaker)  # personalization for prompts

    # Long-running ReAct agents. Their tools are the user's own capabilities, run through
    # orchestrator.execute_action (so authorization/confirmation/audit are unchanged); their LLM
    # calls and everything they say are screened by the same PromptGuard as chat.
    observation_filter, response_filter = guard_filters(prompt_guard)
    # Fold status ("Compacting earlier messages...") goes to the chat owner's connected devices (PAI-MEM-008 UI status).
    from pai.memory.compaction import CompactionBusPublisher, CompactionFanout, CompactionPusher
    from pai.notifications.recorder import RecordingNotifier

    session_summarizer.notifier = CompactionFanout(CompactionPusher(device_manager), CompactionBusPublisher(event_bus))

    def _notifier() -> RecordingNotifier:
        return RecordingNotifier(
            inner=PushNotifier(push_service=push_service, session_factory=database.sessionmaker, devices=device_manager),
            feed=notification_feed,
            watch_offers=suggestions.watch_event,
        )

    scheduler_service.notifier = _notifier()  # a scheduled skill or script ended
    scheduler_service.script_runner = schedule_validator.scripts = ScheduledScripts(
        schedule_validator, dag_scheduler, task_manager, enabled=lambda: orchestrator.planner.script_schedules
    )

    agent_runtime = AgentRuntime(
        event_bus=event_bus,
        capability_source=OrchestratorCapabilitySource(orchestrator),
        llm=RouterLLMClient(llm_router, route=LLMRouteName.AGENT),
        store=SqlAgentStore(database.sessionmaker),  # agents survive a restart (come back paused)
        prompt=lambda: prompt_registry.get("agent.react"),
        observation_filter=observation_filter,
        response_filter=response_filter,
        # a push when an agent asks something, finishes or fails (the app may be closed)
        notifier=_notifier(),
    )

    # Watchers: "tell me when my training finishes or breaks". The device checks locally; the server keeps the
    # latest sample, answers "how is it going?" and sends the push notifications.
    from pai.watch.service import WatchService
    from pai.watch.store import SqlWatchStore

    watch_service = WatchService(
        store=SqlWatchStore(database.sessionmaker),
        devices=device_manager,
        path_placer=security_manager.place_device_path,
        context_retention_hours=config.watch.failure_context_retention_hours,
        finished_retention_days=config.watch.finished_retention_days,
        notifier=_notifier(),
    )

    # Resource figures devices report on their heartbeat: latest sample in memory, averaged buckets in the database.
    from pai.devices.resources import DeviceResourceService

    device_resources = DeviceResourceService(
        database.sessionmaker,
        bucket_seconds=config.devices.resource_bucket_seconds,
        retention_days=config.devices.resource_retention_days,
        event_bus=event_bus,
    )
    device_manager.resource_service = device_resources
    device_selector.resources = device_resources  # shadow scorer reads the latest figures

    # File transfer between the user's devices (relayed, resumable, checked on both ends). Asks the user first.
    from pathlib import Path as _Path

    from pai.documents.index import FILES_PLUGIN_IDS
    from pai.transfer.service import TransferService

    async def _has_files_plugin(device_id: str) -> bool:
        installed = {
            p["plugin_id"] for p in await plugin_manager.list_device_plugins(device_id) if p.get("is_installed")
        }
        return any(pid in installed for pid in FILES_PLUGIN_IDS)

    from pai.tasks.kept_values import KeptValues
    from pai.transfer.artifacts import ArtifactStore

    artifact_store = ArtifactStore(_Path("data/artifacts"))
    artifact_store.start()
    task_manager.kept_values = KeptValues(artifact_store)
    transfer_service = TransferService(
        directory=_Path("data/transfers"),
        devices=device_manager,
        has_files_plugin=_has_files_plugin,
        path_placer=security_manager.place_device_path,
        artifacts=artifact_store,
        notifier=_notifier(),
    )
    from functools import partial

    from pai.transfer.preflight import transfer_question

    orchestrator.transfer_check = partial(transfer_question, transfer_service)
    # Live log channels. NOT a capability: only a user's explicit action in the app (REST) starts one, never chat, a
    # schedule or an agent. The ``channel.`` prefix is also denied to agents.
    from pai.channels.service import ChannelService

    channel_service = ChannelService(
        devices=device_manager,
        config=config.channels,
        has_files_plugin=_has_files_plugin,
        path_placer=security_manager.place_device_path,
        audit=lambda *a, **kw: orchestrator.security_manager.audit_logger.record(*a, **kw),
    )

    # Live terminal. NOT a capability either: only the owner's explicit, password-confirmed action in the app / admin panel.
    from pai.security.audit.models import AuditEventType as _AE
    from pai.terminal.service import TerminalService

    def _terminal_audit(
        kind: str, *, user_id: str, device_id: str, session_id: str, reason: str = "", seconds: int = 0
    ) -> None:
        orchestrator.security_manager.audit_logger.record(
            _AE.TERMINAL_OPENED if kind == "opened" else _AE.TERMINAL_CLOSED,
            user_id=user_id,
            device_id=device_id,
            allowed=True,
            reason=reason or "terminal " + kind,
            metadata={"session_id": session_id, "seconds": seconds},
        )

    terminal_service = TerminalService(send_to_device=device_manager.send, audit=_terminal_audit)

    # The user's PAI-managed cloud server: one container running pai-device (off until `managed_servers.enabled`).
    from pai.config.models.managed_servers import ManagedServersConfig
    from pai.managed_servers import ManagedServerService
    from pai.managed_servers.docker_provider import DockerProvider
    from pai.managed_servers.provider import ServerProvider
    from pai.transfer.service import ACTIVE as _TRANSFER_ACTIVE

    ms_cfg = config.managed_servers

    async def _server_busy(user_id: str, device_id: str) -> bool:
        """Something is still using the cloud server: an open terminal, an active watch or a transfer."""
        if terminal_service.list(user_id, device_id):
            return True
        if any(w["device_id"] == device_id for w in watch_service.list(user_id, active_only=True)):
            return True
        return any(
            t["status"] in _TRANSFER_ACTIVE and device_id in (t["from_device"], t["to_device"])
            for t in transfer_service.list(user_id)
        )

    def _server_provider(cfg: ManagedServersConfig, token: str | None) -> ServerProvider:
        if cfg.provider == "remote":
            from pai.managed_servers.provider import ProviderError, UnconfiguredProvider
            from pai.managed_servers.remote_provider import RemoteProvider

            try:
                return RemoteProvider(cfg.provisioner_url, token or "")
            except ProviderError:  # no secret yet: keep the backend up; every server call says why
                if cfg.enabled:
                    logger.error("managed_servers is enabled but PAI_PROVISIONER_TOKEN is not set")
                return UnconfiguredProvider()
        return DockerProvider(
            docker_host=cfg.docker_host,
            network=cfg.network,
            runtime=cfg.runtime,
            enforce_disk_quota=cfg.enforce_disk_quota,
        )

    managed_servers = ManagedServerService(
        config=ms_cfg,
        devices=device_manager,
        session_factory=database.sessionmaker,
        event_bus=event_bus,
        busy=_server_busy,
        provider=_server_provider(ms_cfg, config.secrets.provisioner_token),
    )
    device_manager.on_activity(managed_servers.touch)
    device_manager.on_connect(task_manager.device_connected)  # recovered tasks wait for their device

    # File staging for task references (orchestration.task_reference_file_staging) needs the transfer service built above.
    refs_cfg = config.orchestration
    if refs_cfg.task_references and refs_cfg.task_reference_file_staging:
        from pai.transfer.staging import FileStager

        task_manager.file_stager = FileStager(service=transfer_service, run_task=task_manager.run)
        dag_scheduler.file_staging = True

    # Document search (RAG over the folders the user allowed in the files plugin): devices upload text chunks,
    # the backend embeds and searches them (own collection; never mixed into memory).
    from pai.documents.index import DocumentIndex
    from pai.documents.service import DocumentService
    from pai.documents.uploads import DocumentUploads
    from pai.memory.vector_store import VectorStore

    vs_cfg = config.memory.vector_store
    document_index = DocumentIndex(
        VectorStore(
            persistence_path=vs_cfg.persist_directory,
            collection_name="pai_documents",
            embedding_model=vs_cfg.embeddings.model_name,
        )
    )
    uploads = DocumentUploads(
        _Path("data/documents"),
        document_index,
        max_bytes_per_user=config.uploads.max_bytes_per_user,
        max_concurrent_per_user=config.uploads.max_concurrent_per_user,
    )
    document_service = DocumentService(document_index, plugin_manager, device_manager, uploads=uploads)
    orchestrator.documents = document_service
    orchestrator.usage_guard = usage_guard
    from pai.generation.service import GenerationService

    generation = GenerationService(
        config.generation,
        config.secrets,
        llm_keys={k: config.llm_key_for_kind(k) for k in (LLMProviderName.OPENAI, LLMProviderName.GEMINI)},
        cost_tracker=cost_tracker,
        usage_guard=usage_guard,
    )

    # Web search (eight switchable providers), maps (OSM or Google) and notes (database or files): built-in plugins the user must enable.
    from pai.notes.store import build_note_store
    from pai.websearch.service import WebSearchService

    web_search = WebSearchService(
        config.web_search,
        config.secrets,
        usage_path=Path(config.storage.data_directory) / "provider_usage" / "web_search.json",
    )
    note_store = build_note_store(config.notes, database.sessionmaker)
    from pai.maps.service import MapsService

    timezone = str(getattr(config.app.timezone, "value", config.app.timezone))
    todo_store = TodoStore(database.sessionmaker, default_timezone=timezone)

    maps = MapsService(config.maps, config.secrets)
    from pai.documents.ocr import OcrEngines

    # built here (not inside the documents plugin) so the admin providers view can show the engines' readiness
    ocr_engines = OcrEngines(config.ocr, llm=llm_router, guard=prompt_guard)
    plan_repo = PlanRepository(session_factory=database.sessionmaker)
    situation = SituationService.from_config(
        SituationSources(
            devices=device_manager,
            resources=device_resources,
            tasks=task_manager,
            watches=watch_service,
            transfers=transfer_service,
            agents=agent_runtime,
            schedules=schedule_reader(database.sessionmaker),
            todos=todo_store,
            plugins=plugin_manager,
            plans=plan_repo,
        ),
        config.situation,
    )
    # Every family of backend capabilities, registered in one place (pai.orchestration.builtin_plugins). A family whose
    # service is missing is skipped and logged.
    builtin_plugins.install(
        {
            "session_factory": database.sessionmaker,
            "scheduler_service": scheduler_service,
            "schedule_validator": schedule_validator,
            "task_manager": task_manager,
            "device_manager": device_manager,
            "llm": llm_router,
            "prompt_guard": prompt_guard,
            "agent_runtime": agent_runtime,
            "watch_service": watch_service,
            "artifact_store": artifact_store,
            "transfer_service": transfer_service,
            "model_registry": model_registry,
            "document_service": document_service,
            "generation": generation,
            "ocr": config.ocr,
            "ocr_engines": ocr_engines,
            "web_search": web_search,
            "maps": maps,
            "note_store": note_store,
            "notes_max_chars": config.notes.max_chars_per_note,
            "todo_store": todo_store,
            "timezone": timezone,
            "plugin_manager": plugin_manager,
            "situation": situation,
            "capability_router": capability_router,
            "memory_manager": memory_manager,
            "get_cost_tracker": lambda: getattr(orchestrator.planner.llm, "cost_tracker", None),
            "get_usage_guard": lambda: usage_guard,
            # device-free admin.test.* capabilities: dev/test environments only
            "admin_test_task_manager": task_manager if config.admin.test_capabilities else None,
        },
        builtin_registry,
    )
    builtin_registry.set_offered(SITUATION_ID, situation.enabled)
    orchestrator.fast_router.looks_now = lambda: situation.enabled
    orchestrator.situation_answers = partial(answer_for, situation)
    if (decomposer := getattr(orchestrator.planner, "goal_decomposer", None)) is not None:
        decomposer.situation = SituationBlock(situation)
        decomposer.lessons = memory_manager.repair_lessons
        decomposer.names = memory_manager.known_names
    agent_runtime.use_situation(partial(SituationBlock(situation).for_agent, timezone=timezone))
    suggestions.watches, suggestions.plans = watch_service, plan_repo

    async def _timezone_of(user_id: str) -> str | None:
        profiles = orchestrator.user_profiles
        return (await profiles.get(user_id)).timezone if profiles is not None else None

    suggestions.use_timezones(_timezone_of)
    orchestrator.suggestions = suggestions
    task_manager.confirming_builtins.update(
        {c.id: c.confirmation_reason for c in builtin_registry.list_all() if c.requires_confirmation}
    )

    session_manager = SessionManager(session_factory=database.factory)

    from pai.devices.crash_reports import CrashReportStore
    from pai.updates.service import UpdateService

    update_service = UpdateService(
        config.update,
        plugin_registry=plugin_manager.registry,
        event_bus=event_bus,
        audit_logger=security_manager.audit_logger,
        plugins_dir=config.plugins.plugin_registry_path,
    )

    voice = VoiceService.build(config.voice, OrchestratorTurnRunner(orchestrator, database), cost_tracker=cost_tracker)
    from pai.admin_ai import AdminAssistant, build_tools
    from pai.admin_ai.devices import make_device_state
    from pai.admin_ai.source import SourceReader
    from pai_trace.tracer import get_tracer as _get_tracer

    _source = SourceReader(_Path(__file__).resolve().parents[2])  # repo root (src/pai/app_context.py -> repo)
    _device_state = make_device_state(device_manager=device_manager, session_factory=database.factory)
    admin_ai = AdminAssistant(
        llm_router=llm_router,
        prompts=prompt_registry,
        prompt_guard=prompt_guard,
        tools=lambda: build_tools(store=_get_tracer().store, device_state=_device_state, source=_source),
    )
    admin_service = (
        AdminService(
            orchestrator, config.admin, voice=voice, history=admin_history, environment=config.app.environment
        )
        if config.admin.enabled
        else None
    )
    # The dev-only per-request planning strategy override (PAI-ORCH-031): same gate as the Plugin Lab, admin accounts only.
    orchestrator.dev_tools_enabled = lambda: bool(admin_service is not None and admin_service.dev_tools_enabled)

    async def _is_admin_user(user_id: str) -> bool:
        from pai.api.dependencies import user_is_admin  # api.dependencies imports this module

        async with database.session() as db_session:
            return await user_is_admin(db_session, user_id)

    orchestrator.is_admin_user = _is_admin_user

    skills = _build_skills(config, database, orchestrator, builtin_registry, event_bus, agent_runtime)

    context = PAIAppContext(
        orchestrator=orchestrator,
        skills=skills,
        integrations=integrations,
        integration_sign_in=build_sign_in(config.integrations, integrations, config.api.prefix),
        password_resets=PasswordResets(lifetime_minutes=config.security.authentication.password_reset_code_minutes),
        web_search=web_search,
        maps=maps,
        generation=generation,
        ocr=ocr_engines,
        database=database,
        session_manager=session_manager,
        session=session_manager.factory(),
        voice=voice,
        admin=admin_service,
        agents=agent_runtime,
        admin_ai=admin_ai,
        session_summarizer=session_summarizer,
        watches=watch_service,
        notification_feed=notification_feed,
        suggestions=suggestions,
        backups=_build_backups(config, database),
        device_resources=device_resources,
        notes=note_store,
        todos=todo_store,
        situation=situation,
        crash_reports=CrashReportStore(_Path("data/crash_reports")),
        transfers=transfer_service,
        channels=channel_service,
        terminal=terminal_service,
        managed_servers=managed_servers,
        updates=update_service,
        model_registry=model_registry,
        running_settings=running_settings,
        model_roles={**model_roles, "stt": air_stt.model or "", "tts": air_tts.model or ""},
    )
    context._chat_deletion = build_chat_deletion(context, history=admin_history, artifacts=artifact_store)
    return context


def _build_skills(
    config: Config,
    database: Database,
    orchestrator: TaskOrchestrator,
    builtin_registry: BuiltinCapabilityRegistry,
    event_bus: EventBus,
    agent_runtime: AgentRuntime,
) -> SkillService:
    """The skills service (PAI-ORCH-023), wired into the orchestrator's ``/run`` and the chat commands."""
    from pai.common.enums.planning import PlanningStrategyName
    from pai.planning.strategies import HierarchicalLimits, HierarchicalStrategy
    from pai.skills.commands import register_skill_commands
    from pai.skills.draft import SkillDrafter
    from pai.skills.scheduled import ScheduledSkills

    def is_known(capability: str) -> bool:
        registry = orchestrator.plugin_manager.registry
        return builtin_registry.has(capability) or registry.has_capability(capability)

    def limits() -> HierarchicalLimits:
        strategy = orchestrator.strategies.get(PlanningStrategyName.HIERARCHICAL)  # the live one (Settings reload)
        return strategy.limits if isinstance(strategy, HierarchicalStrategy) else HierarchicalLimits()

    async def timezone_of(user_id: str) -> str | None:
        profiles = orchestrator.user_profiles
        return (await profiles.get(user_id)).timezone if profiles is not None else None

    service = SkillService(
        config.skills,
        database.sessionmaker,
        orchestrator.capability_router,
        is_known_capability=is_known,
        event_bus=event_bus,
        audit=orchestrator.security_manager.audit_logger,
        limits=limits,
        references_enabled=config.orchestration.task_references,
        timezone_of=timezone_of,
        drafter=SkillDrafter(orchestrator.planner.goal_decomposer),
        plans=orchestrator.plan_repo,
        outputs=getattr(orchestrator.task_manager, "attempt_repo", None),
    )
    orchestrator.skills = service
    scheduler = orchestrator.scheduler_service
    if scheduler.validator is not None:
        scheduler.skill_runner = scheduler.validator.skills = ScheduledSkills(service, scheduler.validator)
    orchestrator.planner.goal_decomposer.guides = service.guides
    agent_runtime.use_guides(service.guides.block_for)
    register_skill_commands(orchestrator.command_registry, service)
    return service


def _build_backups(config: Any, database: Any) -> Any:
    """The admin Backups service (PAI-API-008): the main database through its engine, plus the files the
    configuration places (memory stores, overrides.yaml, documents and note files)."""
    from pai.backups.archive import Sources
    from pai.backups.locations import resolve_locations
    from pai.backups.service import BackupService
    from pai.config.models.backups import BackupsConfig
    from pai.config.paths import OVERRIDES_FILE

    locations = resolve_locations(config, OVERRIDES_FILE)

    def sources(cfg: BackupsConfig) -> Sources:
        return Sources(
            engine=database.engine,
            database_backend=database.engine.dialect.name,
            memory_dbs=locations.memory_dbs,
            overrides_file=locations.overrides_file,
            file_dirs=locations.file_dirs,
            include_files=cfg.include_files,
        )

    return BackupService(config.backups, locations.backups_dir, sources)


def get_app_context_from_state(app: FastAPI) -> PAIAppContext:
    context = getattr(app.state, "context", None)
    if context is None:
        raise RuntimeError("PAI application context is not configured")
    return context


def get_app_context(request: Request) -> PAIAppContext:
    return get_app_context_from_state(request.app)


def get_ws_app_context(websocket: WebSocket) -> PAIAppContext:
    return get_app_context_from_state(websocket.app)


def get_orchestrator(request: Request) -> TaskOrchestrator:
    return get_app_context(request).orchestrator


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    ctx = get_app_context(request)
    async with ctx.database.session() as session:
        yield session
