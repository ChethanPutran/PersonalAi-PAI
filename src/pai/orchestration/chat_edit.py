"""Editing a sent chat message (ISS-0507): the message and everything after it leave the chat, which goes on from the
new text in the same chat.

The rows are removed by ``ChatRepository.remove_from``, in the transaction that stores the new message. This module
holds the rest: waiting until nothing is running in the chat, and dropping what other places kept about the removed
turns, so that the next answer is not written from them. What PAI did for a removed message is not undone.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from loguru import logger

if TYPE_CHECKING:
    from pai.orchestration.orchestrator import TaskOrchestrator

#: A request the user has just stopped needs a moment to end.
IDLE_WITHIN_SECONDS = 5.0
_POLL_SECONDS = 0.1


def _is_running(orchestrator: TaskOrchestrator, user_id: str, session_id: str) -> bool:
    return orchestrator.session_runs.is_active(user_id, session_id) or bool(
        orchestrator.dag_scheduler.live_requests(user_id, session_id)
    )


async def wait_until_idle(
    orchestrator: TaskOrchestrator, user_id: str, session_id: str, *, within: float = IDLE_WITHIN_SECONDS
) -> bool:
    """Whether no request of this chat is running, waiting ``within`` seconds for one that is ending. A running one
    would store its reply under the edited message."""
    deadline = asyncio.get_running_loop().time() + within
    while _is_running(orchestrator, user_id, session_id):
        if asyncio.get_running_loop().time() >= deadline:
            return False
        await asyncio.sleep(_POLL_SECONDS)
    return True


async def forget_removed(orchestrator: TaskOrchestrator, user_id: str, session_id: str, request_ids: set[str]) -> None:
    """Drop what is kept outside the main database about the removed turns. Never raises: the edit is already stored."""
    orchestrator.pending_questions.forget(user_id, session_id)
    if (offers := getattr(orchestrator, "_retry_offer_store", None)) is not None:
        offers.forget(user_id, session_id)
    orchestrator.planner.goal_decomposer.forget_session(session_id)
    if (summarizer := getattr(orchestrator, "session_summarizer", None)) is not None:
        summarizer.forget(user_id, session_id)
    try:
        await orchestrator.context_manager.delete_session(user_id, session_id)
        if orchestrator.memory_manager is not None:
            await orchestrator.memory_manager.forget_requests(user_id, session_id, request_ids)
    except Exception as exc:  # noqa: BLE001 - boundary: a memory store that is down must not refuse the edit
        logger.warning("chat edit: could not forget the removed turns of {}: {}", session_id, exc)
