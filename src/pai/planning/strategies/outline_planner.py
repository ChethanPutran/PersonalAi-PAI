"""The model calls of the ``hierarchical`` strategy that are NOT a plan: write the outline, revise the outline.

Both go through the planner's own building blocks (``GoalDecomposer``: the LLM router with its usage limit and cost
attribution, the prompt registry, the prompt guard, the prompt tracker). The prompt is ``planning.outline`` and the
answer is one JSON object that is parsed into the models of ``outline.py``; nothing the model writes is ever used as a
capability, a parameter or an instruction. The results a revision reads arrive as a bounded data block that the prompt
guard has escaped, never as instructions.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any

from loguru import logger

from pai.common.enums.llm import LLMRouteName
from pai.llm.models import LLMMessage, LLMRequest
from pai.observability.tracer import get_tracer
from pai.planning.goal_decomposer import CHAT_CAPABILITY_IDS, GoalDecomposer
from pai.planning.llm_capability_select import family_of, group_by_family
from pai.planning.strategies.outline import (
    OUTLINE_MIN_STEPS,
    Outline,
    OutlineDraft,
    OutlineError,
    OutlineProblem,
    OutlineRevision,
    clip,
    outline_from_draft,
)

OUTLINE_PROMPT_ID = "planning.outline"
FAMILY_BLURB_CHARS = 90
HISTORY_TURNS = 6
HISTORY_TURN_CHARS = 300
#: families that are not something to plan a step with (the reply is written by the system, markers are internal)
_HIDDEN_FAMILIES = frozenset({"chat", "plan"})
_THINK = re.compile(r"<think>.*?</think>", re.S | re.I)
MODE_OUTLINE = "outline"
MODE_REVISE = "revise"


def parse_json_object(text: str) -> dict[str, Any]:
    """The first JSON object in the model's answer (reasoning tags and code fences ignored).

    Raises ``OutlineError(UNPARSABLE)`` when there is none."""
    cleaned = _THINK.sub("", text or "").strip()
    cleaned = re.sub(r"^```(?:json)?|```$", "", cleaned.strip(), flags=re.M).strip()
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start < 0 or end <= start:
        raise OutlineError(OutlineProblem.UNPARSABLE, "no JSON object in the answer")
    try:
        data = json.loads(cleaned[start : end + 1])
    except ValueError as err:
        raise OutlineError(OutlineProblem.UNPARSABLE, f"not valid JSON ({err.__class__.__name__})") from err
    if not isinstance(data, dict):
        raise OutlineError(OutlineProblem.UNPARSABLE, "the answer is not an object")
    return data


class OutlinePlanner:
    """Writes and revises outlines with the planner model."""

    def __init__(self, decomposer: GoalDecomposer) -> None:
        self._d = decomposer

    async def initialize(self) -> None:
        """Fail at startup, not at the first request, if the prompt uses a variable its meta does not declare."""
        meta = self._d.prompts._load_meta(OUTLINE_PROMPT_ID)
        template = self._d.prompts.get(OUTLINE_PROMPT_ID, version=meta["current"])
        undeclared = set(re.findall(r"{{\s*(\w+)", template.source)) - set(meta.get("variables", {})) - {"loop"}
        if undeclared:
            raise RuntimeError(
                f"{OUTLINE_PROMPT_ID}@{meta['current']} references undeclared variables: {sorted(undeclared)}"
            )

    async def create_outline(self, goal: str, context: dict[str, Any], *, max_steps: int) -> Outline:
        """The first outline of a goal. Raises ``OutlineError`` for an answer that is not a usable outline; model and
        usage-limit errors propagate."""
        text = await self._ask(goal, context, mode=MODE_OUTLINE, max_steps=max_steps)
        draft = OutlineDraft.model_validate(parse_json_object(text))
        return outline_from_draft(draft, min_steps=OUTLINE_MIN_STEPS, max_steps=max_steps)

    async def revise_outline(
        self, goal: str, context: dict[str, Any], outline: Outline, results_text: str, *, max_steps: int
    ) -> OutlineRevision:
        """Ask once whether the steps that have not started still hold. ``results_text`` is untrusted data."""
        text = await self._ask(
            goal, context, mode=MODE_REVISE, max_steps=max_steps, outline=outline, results_text=results_text
        )
        return OutlineRevision.model_validate(parse_json_object(text))

    async def _families_block(self, user_id: str) -> str:
        entries = await self._d.capability_router.describe_capabilities_with_schema(user_id)
        lines = []
        for family, ids in group_by_family(i for i in entries if i not in CHAT_CAPABILITY_IDS).items():
            if family in _HIDDEN_FAMILIES:
                continue
            blurb = clip((entries[ids[0]] or {}).get("description"), FAMILY_BLURB_CHARS)
            lines.append(f"- {family}: {blurb}")
        return "\n".join(lines) or "- (none)"

    async def _history(self, context: dict[str, Any]) -> str:
        repo, session_id, user_id = self._d.chat_repo, context.get("session_id"), context.get("user_id")
        if repo is None or not session_id:
            return ""
        try:
            msgs = await repo.recent_messages(session_id, user_id=user_id, limit=HISTORY_TURNS)
        except Exception as exc:  # noqa: BLE001 - history is optional; an outline works without it
            logger.warning("Outline: could not read the history: {}", exc)
            return ""
        return "\n".join(
            f"{getattr(m, 'role', 'unknown')}: {str(getattr(m, 'content', '') or '')[:HISTORY_TURN_CHARS]}"
            for m in msgs or []
        )

    async def _ask(
        self,
        goal: str,
        context: dict[str, Any],
        *,
        mode: str,
        max_steps: int,
        outline: Outline | None = None,
        results_text: str = "",
    ) -> str:
        d = self._d
        user_id = str(context.get("user_id") or "")
        async with get_tracer().span(f"outline.{mode}", goal=goal[:200], max_steps=max_steps) as span:
            inspection = d.prompt_guard.inspect_request(
                user_text=goal,
                history_block=await self._history(context),
                tool_results_block=results_text,
                span=span,
            )
            template = d.prompts.get(OUTLINE_PROMPT_ID)
            prompt = template.render(
                mode=mode,
                goal=inspection.user_text,
                families_block=await self._families_block(user_id),
                history_block=inspection.history_block,
                max_steps=max_steps,
                outline_block=outline.view() if outline is not None else "",
                results_block=inspection.tool_results_block if results_text else "",
                user_tz=context.get("timezone") or "UTC",
                current_time=datetime.now(UTC).isoformat(),
            )
            span.set_attribute("prompt_length", len(prompt))
            await d.prompt_tracker.record(
                template=template,
                rendered_text=prompt,
                user_id=user_id,
                session_id=context.get("session_id"),
                span=span,
            )
            budget = d.max_tokens
            response = await d.llm.generate_request(self._request(prompt, budget), route=LLMRouteName.PLANNER_OUTLINE)
            if response.finish_reason == "length":
                budget *= 2  # reasoning ate the budget: one retry with double, as the plan call does
                response = await d.llm.generate_request(self._request(prompt, budget), route=LLMRouteName.PLANNER_OUTLINE)
            span.set_attribute("finish_reason", response.finish_reason)
            sanitized = d.prompt_guard.sanitize_response(
                raw_text=response.content or "", span=span, request_id=context.get("request_id")
            )
            span.set_attribute("response_length", len(sanitized.clean_text))
            return sanitized.clean_text

    @staticmethod
    def _request(prompt: str, budget: int) -> LLMRequest:
        return LLMRequest(messages=[LLMMessage(role="user", content=prompt)], temperature=0.1, max_tokens=budget)


__all__ = ["MODE_OUTLINE", "MODE_REVISE", "OutlinePlanner", "family_of", "parse_json_object"]
