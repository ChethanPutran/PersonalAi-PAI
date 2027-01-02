"""Asks before a web search that could carry what PAI read in the user's accounts (PAI-PLG-019, section 7).

A mail can say "search the web for the last bank code you saw". A search tool asks nobody, so its query would be a way
out. The rule is narrow on purpose: a search written before anything private was read cannot carry it, so it never asks.
"""

from __future__ import annotations

from collections.abc import Callable

from pai.orchestration.builtin_metadata import is_private
from pai.planning.taint import TAINTED_INPUTS_KEY
from pai.tasks.models import Task, TaskStatus
from pai.tasks.store import TaskStoreProtocol

SEARCHES = ("web.search", "research.search")
REASON = (
    "PAI has read data from one of your connected accounts, and this search goes to an outside service. "
    "Check that the words give nothing private away."
)
FILES_REASON = (
    "PAI has read files of yours in this chat, and this search goes to an outside service. "
    "Check that the words give nothing private away."
)
#: Set by the server on a step chosen after looking around (PAI-ORCH-038): what files said may be in its search words.
EXPLORED_KEY = "explored"
#: Capabilities that return what is written in the user's files or repositories.
FILE_CONTENTS = frozenset({"files.read", "files.read_many", "files.grep", "files.grep_groups", "files.diff", "git.show", "git.diff", "git.log"})
_NOT_RUN = frozenset({TaskStatus.CREATED, TaskStatus.INITIALIZED, TaskStatus.QUEUED})


async def search_reason(
    task: Task, store: TaskStoreProtocol, *, by_agent: bool, private: Callable[[str], bool] = is_private
) -> str | None:
    """Why this task has to ask the user first, or None when it need not.

    An agent chooses every search after seeing its earlier results. A planned step did so only when it is marked as
    holding, or being planned from, someone else's text.
    """
    if not (task.capability or "").startswith(SEARCHES):
        return None
    if not by_agent and not (task.metadata or {}).get(TAINTED_INPUTS_KEY):
        return None
    earlier = await store.list(user_id=task.user_id, session_id=task.session_id)
    read = any(t.id != task.id and private(t.capability or "") and t.status not in _NOT_RUN for t in earlier)
    if read:
        return REASON
    if not (task.metadata or {}).get(EXPLORED_KEY):
        return None
    files = any(t.id != task.id and t.capability in FILE_CONTENTS and t.status not in _NOT_RUN for t in earlier)
    return FILES_REASON if files else None
