"""A question the assistant asked (`chat.ask`) and the request it belongs to, so the answer can resume it.

A plan that asks a question runs nothing else. The next message is the answer, usually a bare value ("/tmp/pai/old.md",
"the front one"), and by then the original request is only an old chat message the planner may not rebuild: it plans
just the part the answer is about and the rest of the request is lost. So the question is remembered per
(user, session), and the next planning round gets the WHOLE original request with the answer filled in.

In memory only, bounded (entries and age): losing it after a restart just means the planner falls back to reading the
conversation. An answer that is not an answer is still treated as a new request (the text says so).
"""

from __future__ import annotations

import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

from loguru import logger

from pai.planning.goal_decomposer import CHAT_CAPABILITY_IDS

MAX_GOAL = 1500
MAX_QUESTION = 300
MAX_ANSWER = 1000
MAX_FAILED = 400
MAX_RETRY_WORDS = 25  # a longer message after a failed run is a new request, not a correction


@dataclass(frozen=True)
class Pending:
    goal: str
    question: str
    at: float
    failed: str = ""  # set when the request ran and a step failed (no question was asked): what ran and what did not
    request_id: str = ""  # the request that asked (or failed): the answer's trace links back to it (PAI-OBS-009)


class PendingQuestions:
    def __init__(self, ttl_seconds: float = 1800.0, max_entries: int = 256) -> None:
        self.ttl = ttl_seconds
        self.max_entries = max_entries
        self._items: OrderedDict[tuple[str, str], Pending] = OrderedDict()

    def remember(
        self, user_id: str | None, session_id: str | None, goal: str, question: str, *, request_id: str | None = None
    ) -> None:
        if not user_id or not session_id or not (goal or "").strip():
            return
        self._items.pop((user_id, session_id), None)
        self._items[(user_id, session_id)] = Pending(
            goal.strip()[:MAX_GOAL],
            " ".join(question.split())[:MAX_QUESTION],
            time.monotonic(),
            request_id=request_id or "",
        )
        while len(self._items) > self.max_entries:
            self._items.popitem(last=False)

    def remember_failure(
        self, user_id: str | None, session_id: str | None, goal: str, steps: str, *, request_id: str | None = None
    ) -> None:
        """A request ran and a step failed. The next short message is probably a correction ("the folder is received"):
        it should continue THIS request, not start a new one with no goal, device or earlier steps."""
        if not user_id or not session_id or not (goal or "").strip():
            return
        self._items.pop((user_id, session_id), None)
        self._items[(user_id, session_id)] = Pending(
            goal.strip()[:MAX_GOAL],
            "",
            time.monotonic(),
            " ".join(steps.split())[:MAX_FAILED] or "a step failed",
            request_id=request_id or "",
        )
        while len(self._items) > self.max_entries:
            self._items.popitem(last=False)

    def remember_failed_run(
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
                self.remember_failure(user_id, session_id, goal, steps, request_id=request_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("could not remember the failed run: {}", exc)

    def forget(self, user_id: str, session_id: str) -> int:
        """Drop what this chat was waiting for (the chat was deleted)."""
        return int(self._items.pop((user_id, session_id), None) is not None)

    def is_asking(self, user_id: str | None, session_id: str | None) -> bool:
        """Whether this session waits for the answer to a question. Looks only: nothing is consumed."""
        item = self._items.get((user_id or "", session_id or ""))
        return item is not None and bool(item.question) and time.monotonic() - item.at <= self.ttl

    def take(self, user_id: str | None, session_id: str | None) -> Pending | None:
        """The open question of this session, once: it is consumed, so a later message is not read as its answer."""
        item = self._items.pop((user_id or "", session_id or ""), None)
        if item is None or time.monotonic() - item.at > self.ttl:
            return None
        return item


def resume_goal(pending: Pending, answer: str) -> str:
    """The request the planner should plan: the original goal, the question and the answer, together."""
    if pending.failed:
        if len(answer.split()) > MAX_RETRY_WORDS:
            return answer  # long: a new request
        return (
            f"{pending.goal}\n\n"
            f"[That request was tried and did not finish. What happened: {pending.failed}. The user now says: "
            f'"{answer.strip()[:MAX_ANSWER]}". If this corrects or continues that request, plan the COMPLETE original '
            "request again (the same devices and every step, nothing of it is kept), with this change applied. If it is "
            "about something else, treat it as a new request instead.]"
        )
    return (
        f"{pending.goal}\n\n"
        f'[Earlier the assistant asked: "{pending.question}" and the user answered: "{answer.strip()[:MAX_ANSWER]}". '
        "Plan the COMPLETE original request above, every step of it, with this answer filled in. Nothing of it has been "
        "done yet. If the answer is not an answer to that question, treat it as a new request instead.]"
    )
