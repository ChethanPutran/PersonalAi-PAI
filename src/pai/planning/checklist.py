"""Write the requirement checklist of a multi-part goal with one small model call (PAI-ORCH-035 phase C, design 4.1).

The call runs IN PARALLEL with the first planner call, on the fast ``chat`` route, with a hard timeout. Its only inputs
are the goal and the user's own last turns of the session (no tool output, no memory content), so nothing untrusted can
shape the checklist; both are boundary-escaped by the prompt guard and shown as data. The answer is parsed strictly
(``requirements.parse_checklist``). A timeout, an error or an unusable answer gives no checklist and the plan goes on
exactly as without phase C: ``ChecklistResult.skipped`` says why (the trace's ``requirements: skipped:<reason>``).

What it never does: plan, choose a capability, fill a parameter or approve anything.
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field
from typing import Any

from loguru import logger

from pai.common.enums.llm import LLMRouteName
from pai.llm.models import LLMMessage, LLMRequest
from pai.planning.requirements import (
    MAX_REQUIREMENTS,
    ChecklistError,
    Requirement,
    SkipReason,
    checklist_json_schema,
    parse_checklist,
)

REQUIREMENTS_PROMPT_ID = "planning.requirements"
DEFAULT_TIMEOUT_SECONDS = 4.0
CHECKLIST_MAX_TOKENS = 600
CHECKLIST_TEMPERATURE = 0.0
#: The user's own earlier turns shown (a follow-up like "do the same for the other folder" needs them).
HISTORY_USER_TURNS = 3
HISTORY_TURN_CHARS = 300
_HISTORY_FETCH = 8  # messages read to find the user's last turns among the assistant's


@dataclass(frozen=True)
class ChecklistResult:
    """The checklist, or why there is none, and how long the call took."""

    requirements: list[Requirement] = field(default_factory=list)
    skipped: SkipReason | None = None
    elapsed_ms: float = 0.0

    @property
    def ok(self) -> bool:
        """A usable checklist was written."""
        return self.skipped is None and bool(self.requirements)


class ChecklistWriter:
    """Asks the small model for the checklist. Every failure is a skip, never an exception."""

    def __init__(
        self,
        llm: Any,  # LLMRouter (duck-typed: generate_request), so tests can pass a fake
        prompts: Any,  # PromptRegistry
        guard: Any,  # PromptGuard
        *,
        chat_repo: Any = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        route: LLMRouteName = LLMRouteName.CHAT,
    ) -> None:
        self._llm = llm
        self._prompts = prompts
        self._guard = guard
        self._chat_repo = chat_repo
        self._timeout = timeout_seconds
        self._route = route

    def check_prompt(self) -> None:
        """Fail at startup if the prompt uses a variable its meta does not declare (as the other planner prompts)."""
        meta = self._prompts._load_meta(REQUIREMENTS_PROMPT_ID)
        template = self._prompts.get(REQUIREMENTS_PROMPT_ID, version=meta["current"])
        undeclared = set(re.findall(r"{{\s*(\w+)", template.source)) - set(meta.get("variables", {}))
        if undeclared:
            raise RuntimeError(f"{REQUIREMENTS_PROMPT_ID} references undeclared variables: {sorted(undeclared)}")

    async def write(self, goal: str, context: dict[str, Any]) -> ChecklistResult:
        """The checklist of ``goal`` within the timeout; a skip on any failure."""
        started = time.perf_counter()

        def done(reason: SkipReason | None, items: list[Requirement] | None = None) -> ChecklistResult:
            return ChecklistResult(
                requirements=items or [], skipped=reason, elapsed_ms=(time.perf_counter() - started) * 1000
            )

        if self._llm is None or self._prompts is None:
            return done(SkipReason.NO_MODEL)
        try:
            answer = await asyncio.wait_for(self._ask(goal, context), timeout=self._timeout)
        except TimeoutError:
            logger.info("requirement checklist: no answer within {}s; planning without it", self._timeout)
            return done(SkipReason.TIMEOUT)
        except Exception as exc:  # noqa: BLE001 - boundary: the plan goes on without a checklist
            logger.warning("requirement checklist call failed: {}", exc)
            return done(SkipReason.ERROR)
        try:
            return done(None, parse_checklist(answer))
        except ChecklistError as exc:
            logger.info("requirement checklist refused: {}", exc)
            return done(SkipReason.UNPARSABLE)

    async def _user_turns(self, goal: str, context: dict[str, Any]) -> str:
        """The user's own last turns of this session, without the current message (oldest first)."""
        session_id, user_id = context.get("session_id"), context.get("user_id")
        if self._chat_repo is None or not session_id:
            return ""
        try:
            msgs = await self._chat_repo.recent_messages(session_id, user_id=user_id, limit=_HISTORY_FETCH)
        except Exception as exc:  # noqa: BLE001 - the history is optional; a checklist works without it
            logger.debug("requirement checklist: history unreadable: {}", exc)
            return ""
        turns = [
            " ".join(str(getattr(m, "content", "") or "").split())[:HISTORY_TURN_CHARS]
            for m in msgs or []
            if str(getattr(m, "role", "")) == "user"
        ]
        current = " ".join(goal.split())[:HISTORY_TURN_CHARS]
        turns = [t for t in turns if t and t != current]
        return "\n".join(f"user: {t}" for t in turns[-HISTORY_USER_TURNS:])

    async def _ask(self, goal: str, context: dict[str, Any]) -> str:
        history = await self._user_turns(goal, context)
        if self._guard is not None:
            inspection = self._guard.inspect_request(user_text=goal, history_block=history)
            goal, history = inspection.user_text, inspection.history_block
        prompt = self._prompts.get(REQUIREMENTS_PROMPT_ID).render(
            goal=goal, history_block=history, max_requirements=MAX_REQUIREMENTS
        )
        response = await self._llm.generate_request(
            LLMRequest(
                messages=[LLMMessage(role="user", content=prompt)],
                temperature=CHECKLIST_TEMPERATURE,
                max_tokens=CHECKLIST_MAX_TOKENS,
                json_schema=checklist_json_schema(),
            ),
            route=self._route,
        )
        text = response.content or ""
        if self._guard is not None and text.strip():
            text = self._guard.sanitize_response(raw_text=text).clean_text
        return text


__all__ = ["REQUIREMENTS_PROMPT_ID", "ChecklistResult", "ChecklistWriter"]
