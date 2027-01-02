"""FastAPI lifespan: starts the application context and tracing at boot and shuts everything down in order."""

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager

from fastapi import FastAPI
from loguru import logger

from pai.app_context import PAIAppContext
from pai.config.app import Config
from pai.observability import Tracer, TraceStore, install_pai_tracing, set_tracer
from pai.observability import frames as frame_trace
from pai.observability.resources import ResourceMonitor
from pai.security.audit.db_repository import DbAuditRepository
from pai.server.shutdown import ShutdownReport, leftover_task_names, run_step
from pai_trace.logging import shutdown_logging
from pai_trace.sensitive import configure_result_capture
from pai_trace.tracer import configure_repeat_warning, get_tracer


def create_lifespan(config: Config, context: PAIAppContext) -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
    """Application lifespan manager."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.context = context

        # ── 1. Tracing ──
        previous_tracer = get_tracer()  # put back at shutdown: a stopped store must not keep collecting
        store = TraceStore(persist_dir=config.tracing.persist_dir, retention_days=config.tracing.retention_days)
        frame_trace.configure(
            max_frames=config.tracing.max_frames_per_request, stream_sample_every=config.tracing.stream_sample_every
        )
        install_pai_tracing()  # PAI's rules for the standalone pai_trace package (idempotent)
        configure_result_capture(config.tracing.tool_results, environment=config.app.environment)
        configure_repeat_warning(config.tracing.warn_repeated_min_bytes)
        await store.start()
        set_tracer(Tracer(store=store))
        app.state.tracer = get_tracer()

        # ── 2. Database schema ──
        logger.info("Creating database schema...")
        await context.database.initialize()
        audit_store = context.orchestrator.security_manager.audit_logger.repository
        if isinstance(audit_store, DbAuditRepository):
            await audit_store.start()  # the audit log's database writer (PAI-SEC-014)

        # ── 3. Event bus ──
        #
        # `EventBus` was being constructed but never started. Nothing
        # in `orchestrator.initialize()` calls `.start()`, so the
        # worker task that drains the queue and dispatches to
        # subscribers was never created. Every `event_bus.publish()`
        # succeeded — the event went into the queue — but `_dispatch()`
        # was never called, so subscribers (including the chat status
        # WS route's `_on_status`) never fired.
        #
        # Start it before the orchestrator, so any manager that wants
        # to subscribe during its own `_on_initialize()` has a live bus.
        await context.orchestrator._event_bus.start()

        # ── 4. Status bridges ──
        #
        # Register BEFORE the orchestrator initializes so any events
        # published during manager `_on_initialize()` are caught. No
        # manager currently publishes at init, but this is defensive:
        # moving a publish into an init hook later shouldn't quietly
        # drop events because the bus subscriber list was still empty.
        from pai.orchestration.status_bridge import StatusBridge

        bridge = StatusBridge(
            event_bus=context.orchestrator._event_bus,
            device_manager=context.orchestrator.device_manager,
        )
        await bridge.start()
        app.state.status_bridge = bridge

        # Per-user task event log + publisher (GET /tasks/events). Before the orchestrator so
        # no task event is missed; JetStream falls back to memory if the broker is unreachable.
        from pai.event_bus.task_log import build_task_event_log
        from pai.orchestration.task_event_publisher import TaskEventPublisher

        servers = list(config.event_bus.nats.servers or [config.event_bus.nats.url])
        context.task_events = await build_task_event_log(config.task_events, servers)
        task_publisher = TaskEventPublisher(event_bus=context.orchestrator._event_bus, log=context.task_events)
        await task_publisher.start()
        app.state.task_event_publisher = task_publisher

        # The app's bell (GET /notifications): entries from approvals, acting requests, devices, plugin installs.
        feed = getattr(context, "notification_feed", None)
        if feed is not None:
            from pai.notifications.recorder import NotificationRecorder

            recorder = NotificationRecorder(
                event_bus=context.orchestrator._event_bus, feed=feed, devices=context.orchestrator.device_manager
            )
            await recorder.start()
            app.state.notification_recorder = recorder
            if context.suggestions is not None:
                await context.suggestions.start(context.orchestrator._event_bus)
        logger.info("EventBus started")

        # ── 6. Orchestrator final flag ──
        await context.orchestrator.initialize()
        if context.agents is not None:
            await context.agents.initialize()
        if getattr(context, "watches", None) is not None:
            await context.watches.start()
        if getattr(context, "device_resources", None) is not None:
            await context.device_resources.start()
        if getattr(context, "transfers", None) is not None:
            await context.transfers.start()
        if getattr(context, "channels", None) is not None:
            await context.channels.start()
        if getattr(context, "terminal", None) is not None:
            await context.terminal.start()
        if context.integrations is not None:
            await context.integrations.start()
        if getattr(context, "managed_servers", None) is not None:
            await context.managed_servers.initialize()  # reconciles containers with the records, starts the idle timer
        if getattr(context, "admin", None) is not None:
            await context.admin.start_history()  # persistent task/DAG event + DAG run history
        # Admin alerts (PAI-OBS-010): rules checked on a timer over signals the server already has.
        from pai.alerts.service import AlertService
        from pai.alerts.signals import ContextSignals

        context.alerts = AlertService(
            session_factory=context.database.sessionmaker,
            config=config.alerts,
            signals=ContextSignals(context),
            feed=getattr(context, "notification_feed", None),
            event_bus=context.orchestrator._event_bus,
        )
        await context.alerts.start()
        skills = getattr(context, "skills", None)
        if skills is not None:
            await skills.initialize()  # reads the built-in skills, closes runs a stopped server left open
        await context.chat_deletion.start()  # finishes purges a restart interrupted
        backups = getattr(context, "backups", None)
        if backups is not None:
            await backups.start()  # admin Backups: recovers an interrupted run, starts the schedule

        logger.info(
            "Startup complete: {} plugins, {} devices, {} executors, {} routes",
            len(context.orchestrator.plugin_manager.get_catalog()),
            len(await context.orchestrator.device_manager.registry.all()),
            len(context.orchestrator.executor_manager.names()),
            len([r for r in app.routes if hasattr(r, "methods")]),
        )
        logger.info(
            "API server running on {}:{}",
            config.api.host,
            config.api.port,
        )
        logger.info("Tracing enabled → {}", config.tracing.persist_dir)

        context.orchestrator.scheduler_service.start()

        # Automatic updates (signed manifests; plugins, and the backend itself under pai-update-launcher).
        if getattr(context, "updates", None) is not None:
            await context.updates.initialize()

        # Optional periodic memory/size logging (resource_monitor.enabled; off by default).
        monitor = ResourceMonitor(context, config.resource_monitor)
        await monitor.start()
        app.state.resource_monitor = monitor

        # ── 7. Embedded device agent (optional) ──
        # Runs the PAI DeviceAgent as a supervised background task in
        # this same event loop. Skips itself if PAI_EMBED_AGENT is false
        # or the credentials are not set. Delay in EmbeddedAgent gives
        # uvicorn time to bind its socket before the agent's login.
        # from pai.agent_runtime import EmbeddedAgent
        # embedded_agent = EmbeddedAgent()
        # await embedded_agent.start()
        # app.state.embedded_agent = embedded_agent

        yield

        # ── Shutdown ──
        # Ordered (dependents before dependencies), every step bounded and non-raising, and a
        # final report listing anything that did not stop.
        logger.info("Shutting down Personal AI System...")
        report = ShutdownReport()
        orch = context.orchestrator

        # 0. Tell long-lived streams (SSE / WS / voice) to wrap up.
        context.shutting_down.set()

        # 1. Voice first: each live conversation ends with `session.ended`. It needs the
        #    orchestrator (to persist the interrupted turn), so it goes before it.
        if context.voice is not None:
            await run_step(report, "voice", context.voice.aclose, timeout=5.0)
        if getattr(context, "admin", None) is not None:  # background admin runs (demo DAGs, goals)
            await run_step(report, "admin", context.admin.aclose, timeout=5.0)

        # Agents act through the orchestrator, so they stop before it does.
        if getattr(context, "terminal", None) is not None:
            await run_step(report, "terminal", context.terminal.shutdown, timeout=5.0)
        if getattr(context, "channels", None) is not None:
            await run_step(
                report, "channels", context.channels.shutdown, timeout=5.0
            )  # tells viewers, stops devices reading
        if getattr(context, "transfers", None) is not None:
            await run_step(report, "transfers", context.transfers.shutdown, timeout=5.0)
        await run_step(report, "chat_deletion", context.chat_deletion.shutdown, timeout=5.0)
        if backups is not None:
            await run_step(report, "backups", backups.shutdown, timeout=5.0)
        uploads = getattr(getattr(context.orchestrator, "documents", None), "uploads", None)
        if uploads is not None:
            await run_step(report, "document_uploads", uploads.shutdown, timeout=5.0)
        if context.integrations is not None:
            await run_step(report, "integrations", context.integrations.shutdown, timeout=5.0)
        if getattr(context, "managed_servers", None) is not None:
            await run_step(report, "managed_servers", context.managed_servers.shutdown, timeout=5.0)
        if getattr(context, "session_summarizer", None) is not None:
            await run_step(report, "session_summarizer", context.session_summarizer.shutdown, timeout=5.0)
        if getattr(context, "alerts", None) is not None:
            await run_step(report, "alerts", context.alerts.stop, timeout=2.0)
        if getattr(context, "watches", None) is not None:
            await run_step(report, "watches", context.watches.shutdown, timeout=5.0)
        if getattr(context, "device_resources", None) is not None:
            await run_step(report, "device_resources", context.device_resources.shutdown, timeout=5.0)
        if getattr(context, "agents", None) is not None:
            await run_step(report, "agents", context.agents.shutdown, timeout=10.0)

        await run_step(report, "resource_monitor", monitor.stop, timeout=2.0)

        # 2. Clients/producers of work: embedded agent, scheduler, status bridge.
        embedded = getattr(app.state, "embedded_agent", None)
        if embedded is not None:
            await run_step(report, "embedded_agent", embedded.stop, timeout=10.0)
        await run_step(report, "scheduler", orch.scheduler_service.stop, timeout=5.0)
        if getattr(context, "updates", None) is not None:
            await run_step(report, "updates", context.updates.shutdown, timeout=5.0)
        bridge = getattr(app.state, "status_bridge", None)
        if bridge is not None:
            await run_step(report, "status_bridge", bridge.stop, timeout=2.0)
        publisher = getattr(app.state, "task_event_publisher", None)
        if publisher is not None:
            await run_step(report, "task_event_publisher", publisher.stop, timeout=2.0)
        suggestions = getattr(context, "suggestions", None)
        if suggestions is not None:
            await run_step(report, "suggestions", suggestions.stop, timeout=2.0)
        running_recorder = getattr(app.state, "notification_recorder", None)
        if running_recorder is not None:
            await run_step(report, "notification_recorder", running_recorder.stop, timeout=2.0)
        if context.task_events is not None:
            await run_step(report, "task_event_log", context.task_events.close, timeout=5.0)

        # 3. The orchestrator owns the managers (tasks are interrupted — not cancelled — so
        #    they stay recoverable —, executors, memory, plugins, devices, LLM clients, bus).
        await run_step(report, "orchestrator", orch.shutdown, timeout=30.0)

        # 4. Things the managers were using.
        await run_step(report, "app_session", context.session.close, timeout=2.0)
        await run_step(report, "trace_store", store.stop, timeout=3.0)
        set_tracer(previous_tracer)  # without this every later span in the process piled up in a stopped store
        audit_store = orch.security_manager.audit_logger.repository
        if isinstance(audit_store, DbAuditRepository):
            await run_step(report, "audit_log", audit_store.stop, timeout=5.0)  # writes what is still waiting
        await run_step(report, "database", context.database.close, timeout=5.0)
        context._task_event_subscription = None

        # 5. Let background log writers flush, then report anything still alive.
        await asyncio.sleep(0)
        report.leftover_tasks = leftover_task_names()
        with contextlib.suppress(Exception):
            await logger.complete()
        if report.clean:
            logger.info("Shutdown complete ({})", report.summary())
        else:
            logger.error("Shutdown finished with problems: {}", report.summary())
        app.state.shutdown_report = report

        # 6. Last of all: release log files and writer threads.
        shutdown_logging()

    return lifespan
