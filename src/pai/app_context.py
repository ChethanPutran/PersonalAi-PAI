"""Application context shared by API handlers."""

import asyncio

from loguru import logger
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable, Optional

from fastapi import FastAPI, Request, WebSocket
from sqlalchemy.ext.asyncio import AsyncSession

from pai.agent.builtins import build_agent_capabilities
from pai.agent.runtime import AgentRuntime
from pai.agent.store import SqlAgentStore
from pai.agent.sources import OrchestratorCapabilitySource, RouterLLMClient, guard_filters
from pai.agents.manager import AgentManager
from pai.config.app import Config
from pai.config.models.memory import KnowledgeGraphConfig
from pai.executors.builtin import BuiltinExecutor
from pai.executors.builtin import BuiltinExecutor
from pai.notifications.push_service import PushService
from pai.orchestration.builtin_capabilities import BuiltinCapabilityRegistry
from pai.orchestration.builtin_plugins import BuiltinPluginSet
from pai.orchestration.builtins.schedule import PLUGIN as SCHEDULE_PLUGIN
from pai.orchestration.builtins.tasks import PLUGIN as TASK_PLUGIN
from pai.orchestration.builtins.text import PLUGIN as TEXT_PLUGIN
from pai.orchestration.builtins.devices import PLUGIN as DEVICE_PLUGIN
from pai.scheduler.validation import ScheduleValidator
from pai.orchestration.execution_context import ContextManager
from pai.orchestration.device_selector import DeviceSelector
from pai.planning.planner import Planner
from pai.plugins.packager import PluginPackager
from pai.plugins.store import PluginArtifactStore
from pai.prompts.registry import PromptRegistry
from pai.prompts.tracker import PromptVersionTracker
from pai.security.guards.llm_guard import PromptGuard
from pai.security.guards.plugin_guard import PluginGuard
from pai.storage.database import Database, create_database
from pai.storage.repositories.chat import ChatRepository
from pai.storage.repositories.task import TaskRepository
from pai.tasks.models import TaskRetryPolicy
from pai.api.admin.history import AdminHistory
from pai.api.admin.service import AdminService
from pai.voice.runner import OrchestratorTurnRunner
from pai.voice.service import VoiceService
from pai.tasks.manager import TaskManager
from pai.devices.manager import DeviceManager
from pai.plugins.manager import PluginManager
from pai.security.manager import SecurityManager
from pai.executors.manager import ExecutorManager
from pai.executors.scheduler import ExecutorScheduler
from pai.orchestration.capability_router import CapabilityRouter
from pai.orchestration.capability_resolver import CapabilityResolver
from pai.plugins.registry import PluginRegistry
from pai.event_bus.bus import EventBus
from pai.memory.manager import MemoryManager
from pai.planning.dag_scheduler import DAGScheduler
from pai.orchestration.orchestrator import TaskOrchestrator
from pai.session.manager import SessionManager
from pai.config.model_registry import ModelRegistry, check_configured, load_registry
from pai.config.settings_admin import BASE_FILE, OVERRIDES_FILE
from pai.llm.cost import CostTracker
from pai.llm.router import LLMRouter
from pai.scheduler.scheduler_service import SchedulerService
from pai.plugins.store import LocalArtifactStore


@dataclass
class PAIAppContext:
    """Runtime objects owned by the FastAPI application."""

    orchestrator: TaskOrchestrator
    database: Database
    session_manager: SessionManager
    session: AsyncSession
    voice: Optional[VoiceService] = None
    admin: Optional[AdminService] = None
    agents: Optional[AgentRuntime] = None          # long-running ReAct agents (pai.agent)
    transfers: Optional[Any] = None                # TransferService: relay a file between the user's devices (pai.transfer)
    generation: Optional[Any] = None                # GenerationService: image/audio/video generation (pai.generation)
    maps: Optional[Any] = None                     # MapsService: the active maps provider (pai.maps)
    web_search: Optional[Any] = None               # WebSearchService: the active search provider (pai.websearch)
    admin_ai: Optional[Any] = None                 # AdminAssistant: the admin panel's read-only troubleshooting AI (pai.admin_ai)
    managed_servers: Optional[Any] = None          # ManagedServerService: the user's PAI-run cloud server (pai.managed_servers)
    terminal: Optional[Any] = None                 # TerminalService: live shell on a device, opened by the owner (pai.terminal)
    channels: Optional[Any] = None                 # ChannelService: live log channels, started by the user in the app (pai.channels)
    crash_reports: Optional[Any] = None            # CrashReportStore: redacted tracebacks devices upload after a crash
    notes: Optional[Any] = None                    # NoteStore: the user's notes, read-only through GET /notes (pai.notes)
    watches: Optional[Any] = None                  # WatchService: watch a job on a device, notify on finish/failure (pai.watch)
    updates: Optional[object] = None               # pai.updates.UpdateService (automatic updates)
    model_registry: Optional[ModelRegistry] = None  # config/models.yaml (capabilities + prices)
    model_roles: dict = field(default_factory=dict)  # role -> configured model id (default/planner/chat/agent/stt/tts)
    # Settings editor (admin panel): the config this server started with, as plain data, and where edits are saved.
    running_settings: dict = field(default_factory=dict)
    settings_base_path: str = BASE_FILE
    settings_overrides_path: str = OVERRIDES_FILE
    settings_loader: Optional[Callable[[], Any]] = None     # how a reload reads the saved config (default: Config())
    user_id: Optional[str] = None
    session_id: Optional[str] = None
    request_id: Optional[str] = None
    source_device_id: Optional[str] = None
    task_events: Optional[object] = None          # TaskEventLog (per-user SSE replay log)
    _task_event_subscription: Optional[object] = None  # subscription handle for cleanup
    # Set at the start of shutdown so long-lived streams (SSE / WS / voice) end promptly
    # instead of holding the server open until the force-kill timeout.
    shutting_down: asyncio.Event = field(default_factory=asyncio.Event)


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
    memory_manager = MemoryManager(
        event_bus=event_bus,
        config=config.memory
    )

    device_manager = DeviceManager(session_factory=database.factory,
                                   event_bus=event_bus,
                                   config = config.devices
                                   )
    agent_manager = AgentManager(event_bus=event_bus)
    security_manager = SecurityManager(session_factory=database.factory,
                                       event_bus=event_bus,
                                       authorization_config=config.security.authorization)

    plugin_artifact_store = LocalArtifactStore(packages_root=config.plugins.plugin_local_artifact_path)
    packager = PluginPackager(packages_root=config.plugins.plugin_local_artifact_path)
    plugin_manager = PluginManager(
        event_bus=event_bus,
        plugin_registry_dir=config.plugins.plugin_registry_path,
        artifact_store=plugin_artifact_store,
        session_factory=database.factory,
        packager=packager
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
    from pai.agent.plugin import agent_plugin_info
    plugin_manager.register_builtin_plugin(agent_plugin_info())      # the user enables it (Settings / Plugins)
    from pai.notes.plugin import notes_plugin_info
    from pai.websearch.plugin import web_search_plugin_info
    plugin_manager.register_builtin_plugin(web_search_plugin_info())  # built in, off until the user enables it
    plugin_manager.register_builtin_plugin(notes_plugin_info())
    from pai.maps.plugin import maps_plugin_info
    plugin_manager.register_builtin_plugin(maps_plugin_info())
    from pai.documents.builtins import documents_plugin_info
    plugin_manager.register_builtin_plugin(documents_plugin_info())
    # SecurityManager is built before these exist; it refuses to initialize without them.
    security_manager.plugin_manager = plugin_manager
    security_manager.device_manager = device_manager
    device_manager.set_capability_router(capability_router)
    running_settings = config.model_dump(mode="json")      # before anything below fills in defaults at runtime

    # Model registry (config/models.yaml): token prices for LLM cost, STT/TTS prices for voice cost, and a startup check
    # that the configured models exist and can do their role. `llm_pricing` in config.yaml still overrides a price.
    model_registry = load_registry(config.models_file)
    for note in model_registry.warnings:
        logger.warning("models registry: {}", note)
    pricing = {**model_registry.llm_pricing(), **config.llm_pricing}
    air = config.voice.airouter
    if air.stt_cost_per_minute_usd is None:
        air.stt_cost_per_minute_usd = model_registry.stt_price(air.stt_model)
    if air.tts_cost_per_1k_chars_usd is None:
        air.tts_cost_per_1k_chars_usd = model_registry.tts_price(air.tts_model)
    model_roles = {"default": str(config.llm_provider.model_name), **{r: str(m) for r, m in config.llm_routes.items()}}
    for note in check_configured(model_registry, model_roles, stt=air.stt_model, tts=air.tts_model,
                               reasoning=config.llm_reasoning):
        logger.warning("models registry: {}", note)

    cost_tracker = (CostTracker(ledger_path=config.llm_cost.ledger_path,
                                   initial_credits_usd=config.llm_cost.initial_credits_usd,
                                   credits_path=config.llm_cost.credits_path) if config.llm_cost.track else None)
    llm_router = LLMRouter(default_config=config.llm_provider, pricing=pricing,
                           cost_tracker=cost_tracker)
    for _role, _model in (config.llm_routes or {}).items():
        llm_router.register_route(_role, llm_router.default_route.provider, _model)
    # Per-account monthly usage limit (set by an admin; see pai.llm.limits). Enforced in the router, so chat, voice
    # and agents are all covered; the orchestrator and the account routes read the same guard.
    from pai.llm.limits import UsageGuard
    usage_guard = UsageGuard(cost_tracker, database.sessionmaker,
                             default_limit_usd=config.llm_cost.default_user_limit_usd)
    llm_router.usage_guard = usage_guard
    llm_router.set_reasoning(config.llm_reasoning, model_registry.reasoning_support())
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
        prompt_guard=prompt_guard  
    )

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

    # Audit events (plugin enabled, device switches, cloud servers, terminals, denials, ...) also go on the bus so the
    # admin Events tab shows them next to task and device events.
    from pai.api.admin.audit_bridge import attach_audit_bridge
    attach_audit_bridge(security_manager.audit_logger, event_bus)

    # Persistent admin history (events + finished DAG runs) kept for the task cleanup window.
    admin_history = None
    if config.admin.enabled and config.admin.history_enabled:
        admin_history = AdminHistory(config.admin.history_dir, retention_days=config.admin.history_retention_days)

    dag_scheduler = DAGScheduler(
        task_manager=task_manager, event_bus=event_bus,
        history_size=config.admin.dag_history_size, history_store=admin_history,
    )

    push_service = PushService()

    # One validation service, shared by the REST routes, the chat builtin and the scheduler.
    schedule_validator = ScheduleValidator(
        capability_router=capability_router,
        device_manager=device_manager,
        security_manager=security_manager,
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

    
    # Core built-ins: one declaration per family (pai.orchestration.builtin_plugins); more families are added below,
    # once the services they need exist.
    builtin_plugins = BuiltinPluginSet([SCHEDULE_PLUGIN, TASK_PLUGIN, DEVICE_PLUGIN])
    builtin_plugins.install({
        "session_factory": database.sessionmaker, "scheduler_service": scheduler_service,
        "schedule_validator": schedule_validator, "task_manager": task_manager, "device_manager": device_manager,
    }, builtin_registry)

    # Device-free admin.test.* capabilities (sleep/echo/fail/stream) — dev/test environments only.
    if config.admin.test_capabilities:
        from pai.api.admin.test_capabilities import build_admin_test_capabilities
        for cap in build_admin_test_capabilities(task_manager):
            builtin_registry.register(cap)

        
    # Executor — registered under the name the router will route to
    builtin_executor = BuiltinExecutor(builtin_registry)
    executor_manager.register(builtin_executor)

    plugin_guard = PluginGuard(session_factory=database.sessionmaker, plugin_manager=plugin_manager, device_manager=device_manager)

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
    )

    capability_router.register_change_listener(
        orchestrator.sweep_stale_capability_memories,
    )
    from pai.users.profile import UserProfileService
    orchestrator.user_profiles = UserProfileService(database.sessionmaker)     # personalization for prompts

    # Long-running ReAct agents. Their tools are the user's own capabilities, run through
    # orchestrator.execute_action (so authorization/confirmation/audit are unchanged); their LLM
    # calls and everything they say are screened by the same PromptGuard as chat.
    observation_filter, response_filter = guard_filters(prompt_guard)
    from pai.watch.notifier import PushNotifier
    agent_runtime = AgentRuntime(
        event_bus=event_bus,
        capability_source=OrchestratorCapabilitySource(orchestrator),
        llm=RouterLLMClient(llm_router, route="agent"),
        store=SqlAgentStore(database.sessionmaker),         # agents survive a restart (come back paused)
        prompt=lambda: prompt_registry.get("agent.react"),
        observation_filter=observation_filter,
        response_filter=response_filter,
        # a push when an agent asks something, finishes or fails (the app may be closed)
        notifier=PushNotifier(push_service=push_service, session_factory=database.sessionmaker, devices=device_manager),
    )
    for cap in build_agent_capabilities(agent_runtime):     # lets the planner start/steer agents
        builtin_registry.register(cap)

    # Watchers: "tell me when my training finishes or breaks". The device checks locally; the server keeps the
    # latest sample, answers "how is it going?" and sends the push notifications.
    from pai.watch.builtins import build_watch_capabilities
    from pai.watch.service import WatchService
    from pai.watch.store import SqlWatchStore
    watch_service = WatchService(
        store=SqlWatchStore(database.sessionmaker), devices=device_manager,
        context_retention_hours=config.watch.failure_context_retention_hours,
        finished_retention_days=config.watch.finished_retention_days,
        notifier=PushNotifier(push_service=push_service, session_factory=database.sessionmaker, devices=device_manager))
    for cap in build_watch_capabilities(watch_service):
        builtin_registry.register(cap)

    # File transfer between the user's devices (relayed, resumable, checked on both ends). Asks the user first.
    from pathlib import Path as _Path
    from pai.transfer.builtins import build_transfer_capabilities
    from pai.transfer.service import TransferService
    from pai.documents.index import FILES_PLUGIN_IDS

    async def _has_files_plugin(device_id: str) -> bool:
        installed = {p["plugin_id"] for p in await plugin_manager.list_device_plugins(device_id) if p.get("is_installed")}
        return any(pid in installed for pid in FILES_PLUGIN_IDS)

    from pai.transfer.artifacts import ArtifactStore
    artifact_store = ArtifactStore(_Path("data/artifacts"))
    artifact_store.start()
    transfer_service = TransferService(
        directory=_Path("data/transfers"), devices=device_manager, has_files_plugin=_has_files_plugin, artifacts=artifact_store,
        notifier=PushNotifier(push_service=push_service, session_factory=database.sessionmaker, devices=device_manager))
    # Live log channels. NOT a capability: only a user's explicit action in the app (REST) starts one, never chat, a
    # schedule or an agent. The ``channel.`` prefix is also denied to agents.
    from pai.channels.service import ChannelService
    channel_service = ChannelService(
        devices=device_manager, config=config.channels, has_files_plugin=_has_files_plugin,
        audit=lambda *a, **kw: orchestrator.security_manager.audit_logger.record(*a, **kw))

    # Live terminal. NOT a capability either: only the owner's explicit, password-confirmed action in the app / admin panel.
    from pai.terminal.service import TerminalService
    from pai.security.audit.models import AuditEventType as _AE

    def _terminal_audit(kind: str, *, user_id: str, device_id: str, session_id: str, reason: str = "", seconds: int = 0) -> None:
        orchestrator.security_manager.audit_logger.record(
            _AE.TERMINAL_OPENED if kind == "opened" else _AE.TERMINAL_CLOSED, user_id=user_id, device_id=device_id,
            allowed=True, reason=reason or "terminal " + kind, metadata={"session_id": session_id, "seconds": seconds})

    terminal_service = TerminalService(send_to_device=device_manager.send, audit=_terminal_audit)

    # The user's PAI-managed cloud server: one container running pai-device (off until `managed_servers.enabled`).
    from pai.managed_servers import ManagedServerService
    from pai.managed_servers.docker_provider import DockerProvider
    from pai.transfer.service import ACTIVE as _TRANSFER_ACTIVE
    ms_cfg = config.managed_servers

    async def _server_busy(user_id: str, device_id: str) -> bool:
        """Something is still using the cloud server: an open terminal, an active watch or a transfer."""
        if terminal_service.list(user_id, device_id):
            return True
        if any(w["device_id"] == device_id for w in watch_service.list(user_id, active_only=True)):
            return True
        return any(t["status"] in _TRANSFER_ACTIVE and device_id in (t["from_device"], t["to_device"])
                   for t in transfer_service.list(user_id))

    def _server_provider(cfg, token):
        if cfg.provider == "remote":
            from pai.managed_servers.provider import ProviderError, UnconfiguredProvider
            from pai.managed_servers.remote_provider import RemoteProvider
            try:
                return RemoteProvider(cfg.provisioner_url, token)
            except ProviderError:              # no secret yet: keep the backend up; every server call says why
                if cfg.enabled:
                    logger.error("managed_servers is enabled but PAI_PROVISIONER_TOKEN is not set")
                return UnconfiguredProvider()
        return DockerProvider(docker_host=cfg.docker_host, network=cfg.network, runtime=cfg.runtime,
                              enforce_disk_quota=cfg.enforce_disk_quota)

    managed_servers = ManagedServerService(
        config=ms_cfg, devices=device_manager, session_factory=database.sessionmaker, event_bus=event_bus,
        busy=_server_busy,
        provider=_server_provider(ms_cfg, config.secrets.provisioner_token))
    device_manager.on_activity(managed_servers.touch)

    transfer_caps = build_transfer_capabilities(transfer_service, artifact_store)
    for cap in transfer_caps:
        builtin_registry.register(cap)
    task_manager.confirming_builtins.update({c.id: c.confirmation_reason for c in transfer_caps if c.requires_confirmation})

    BuiltinPluginSet([TEXT_PLUGIN]).install({"llm": llm_router, "prompt_guard": prompt_guard}, builtin_registry)

    from pai.vision.builtins import build_vision_capabilities
    vision_caps = build_vision_capabilities(llm_router, artifact_store, guard=prompt_guard, registry=model_registry)
    for cap in vision_caps:
        builtin_registry.register(cap)
    task_manager.confirming_builtins.update({c.id: c.confirmation_reason for c in vision_caps if c.requires_confirmation})

    # File staging for task references (orchestration.task_reference_file_staging) needs the transfer service built above.
    refs_cfg = config.orchestration
    if refs_cfg.task_references and refs_cfg.task_reference_file_staging:
        from pai.transfer.staging import FileStager
        task_manager.file_stager = FileStager(service=transfer_service, run_task=task_manager.run)
        dag_scheduler.file_staging = True

    # Document search (RAG over the folders the user allowed in the files plugin): devices upload text chunks,
    # the backend embeds and searches them (own collection; never mixed into memory).
    from pai.documents.builtins import build_document_capabilities
    from pai.documents.index import DocumentIndex
    from pai.documents.service import DocumentService
    from pai.documents.uploads import DocumentUploads
    from pai.memory.vector_store import VectorStore
    vs_cfg = config.memory.vector_store
    document_index = DocumentIndex(VectorStore(persistence_path=vs_cfg.persist_directory, collection_name="pai_documents",
                                               embedding_model=vs_cfg.embeddings.model_name))
    document_service = DocumentService(document_index, plugin_manager, device_manager,
                                       uploads=DocumentUploads(_Path("data/documents"), document_index))
    orchestrator.documents = document_service
    orchestrator.usage_guard = usage_guard
    from pai.generation.service import GenerationService
    generation = GenerationService(config.generation, config.secrets, llm_provider=str(getattr(config.llm_provider.provider, "value", config.llm_provider.provider)),
                                   cost_tracker=cost_tracker, usage_guard=usage_guard)
    for cap in build_document_capabilities(document_service, llm=llm_router, guard=prompt_guard, generation=generation, ocr=config.ocr,
                                           timezone=str(getattr(config.app.timezone, "value", config.app.timezone))):
        builtin_registry.register(cap)
        if cap.requires_confirmation:
            task_manager.confirming_builtins[cap.id] = cap.confirmation_reason

    # Web search (six switchable providers), maps (OSM or Google) and notes (database or files): built-in plugins the user must enable.
    from pai.notes.plugin import build_notes_capabilities
    from pai.notes.store import build_note_store
    from pai.websearch.plugin import build_web_search_capabilities
    from pai.websearch.service import WebSearchService
    web_search = WebSearchService(config.web_search, config.secrets)
    note_store = build_note_store(config.notes, database.sessionmaker)
    from pai.maps.plugin import build_maps_capabilities
    from pai.maps.service import MapsService
    maps = MapsService(config.maps, config.secrets)
    for cap in [*build_web_search_capabilities(web_search),
                *build_maps_capabilities(maps, timezone=str(getattr(config.app.timezone, "value", config.app.timezone))),
                *build_notes_capabilities(note_store, max_chars=config.notes.max_chars_per_note)]:
        builtin_registry.register(cap)
        if cap.requires_confirmation:
            task_manager.confirming_builtins[cap.id] = cap.confirmation_reason

    from pai.orchestration.builtins.assist import build_assist_capabilities
    for cap in build_assist_capabilities(
            plugin_manager=plugin_manager, capability_router=capability_router, device_manager=device_manager,
            memory_manager=memory_manager, session_factory=database.sessionmaker,
            get_cost_tracker=lambda: getattr(orchestrator.planner.llm, "cost_tracker", None),
            get_usage_guard=lambda: usage_guard):
        builtin_registry.register(cap)

    session_manager = SessionManager(session_factory=database.factory)

    from pai.devices.crash_reports import CrashReportStore
    from pai.updates.service import UpdateService
    update_service = UpdateService(
        config.update, plugin_registry=plugin_manager.registry,
        event_bus=event_bus, audit_logger=security_manager.audit_logger,
        plugins_dir=config.plugins.plugin_registry_path)

    voice = VoiceService.build(config.voice, OrchestratorTurnRunner(orchestrator, database), cost_tracker=cost_tracker)
    from pai.admin_ai import AdminAssistant, build_tools
    from pai.admin_ai.devices import make_device_state
    from pai.observability.tracer import get_tracer as _get_tracer
    from pai.admin_ai.source import SourceReader
    _source = SourceReader(_Path(__file__).resolve().parents[2])   # repo root (src/pai/app_context.py -> repo)
    _device_state = make_device_state(device_manager=device_manager, session_factory=database.factory)
    admin_ai = AdminAssistant(llm_router=llm_router, prompts=prompt_registry, prompt_guard=prompt_guard,
                              tools=lambda: build_tools(store=_get_tracer().store, device_state=_device_state, source=_source))
    return PAIAppContext(
        orchestrator=orchestrator,
        web_search=web_search,
        maps=maps,
        generation=generation,
        database=database,
        session_manager=session_manager,
        session=session_manager.factory(),
        voice=voice,
        admin=AdminService(orchestrator, config.admin, voice=voice, history=admin_history) if config.admin.enabled else None,
        agents=agent_runtime,
        admin_ai=admin_ai,
        watches=watch_service,
        notes=note_store,
        crash_reports=CrashReportStore(_Path("data/crash_reports")),
        transfers=transfer_service,
        channels=channel_service,
        terminal=terminal_service,
        managed_servers=managed_servers,
        updates=update_service,
        model_registry=model_registry,
        running_settings=running_settings,
        model_roles={**model_roles, "stt": air.stt_model or "", "tts": air.tts_model or ""},
    )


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