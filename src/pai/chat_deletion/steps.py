"""Every place outside the main database that keeps something about a chat, and how it is purged (PAI-API-009).

A new store that remembers anything per chat, request or task gets a step here.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from pai.chat_deletion.service import ChatDeletionService, DeletedChat, Step
from pai.memory.session_forget import FAILED
from pai_trace.tracer import get_tracer

if TYPE_CHECKING:
    from pai.api.admin.history import AdminHistory
    from pai.app_context import PAIAppContext
    from pai.transfer.artifacts import ArtifactStore


class PurgeIncomplete(RuntimeError):
    """A place could not be purged completely; the step runs again later."""


def build_chat_deletion(
    context: PAIAppContext, *, history: AdminHistory | None, artifacts: ArtifactStore
) -> ChatDeletionService:
    """The service, wired to the running app."""
    orchestrator = context.orchestrator
    scheduler = orchestrator.dag_scheduler

    async def stop(user_id: str, session_id: str) -> None:
        orchestrator.session_runs.stop_planning(user_id, session_id)
        for request_id in scheduler.live_requests(user_id, session_id):
            await orchestrator.cancel_request(request_id, user_id=user_id)

    def is_running(user_id: str, session_id: str) -> bool:
        return orchestrator.session_runs.is_active(user_id, session_id) or bool(
            scheduler.live_requests(user_id, session_id)
        )

    async def agents(chat: DeletedChat) -> None:
        if context.agents is not None:
            chat.ids.agents.update(await context.agents.forget_session(chat.user_id, chat.session_id))

    async def memory(chat: DeletedChat) -> None:
        done = await orchestrator.memory_manager.forget_session(chat.user_id, chat.session_id)
        if failed := [layer for layer, count in done.items() if count == FAILED]:
            raise PurgeIncomplete(", ".join(failed))

    async def in_process(chat: DeletedChat) -> None:
        user_id, session_id = chat.user_id, chat.session_id
        await orchestrator.context_manager.delete_session(user_id, session_id)
        orchestrator.pending_questions.forget(user_id, session_id)
        orchestrator.idempotency.forget_session(user_id, session_id)
        orchestrator.planner.goal_decomposer.forget_session(session_id)
        scheduler.forget_runs(chat.ids.requests)
        if (offers := getattr(orchestrator, "_retry_offer_store", None)) is not None:
            offers.forget(user_id, session_id)
        if context.session_summarizer is not None:
            context.session_summarizer.forget(user_id, session_id)

    async def files(chat: DeletedChat) -> None:
        artifacts.forget_requests(chat.user_id, chat.ids.requests)
        documents = orchestrator.documents
        if documents is not None and documents.uploads is not None:
            documents.uploads.forget_session(chat.user_id, chat.session_id)

    async def events(chat: DeletedChat) -> None:
        if context.task_events is not None:
            await context.task_events.forget(chat.user_id, chat.session_id, chat.ids.requests | chat.ids.tasks)

    async def admin_history(chat: DeletedChat) -> None:
        if history is not None:
            ids = chat.ids.requests | chat.ids.tasks
            await asyncio.to_thread(history.forget, chat.user_id, chat.session_id, ids)

    async def traces(chat: DeletedChat) -> None:
        store = get_tracer().store
        if store is not None:
            started_here = store.find(user_id=chat.user_id, session_id=chat.session_id)
            await store.delete(
                chat.ids.requests | set(started_here), prefixes=[f"agent_{agent}" for agent in chat.ids.agents]
            )

    steps: list[Step] = [
        ("agents", agents),
        ("memory", memory),
        ("in_process", in_process),
        ("files", files),
        ("events", events),
        ("admin_history", admin_history),
        ("traces", traces),
    ]

    def refuse_writes(session_ids: list[str]) -> None:
        orchestrator.memory_manager.mark_sessions_deleted(session_ids)

    return ChatDeletionService(
        context.database.sessionmaker, steps=steps, stop=stop, is_running=is_running, refuse_writes=refuse_writes
    )
