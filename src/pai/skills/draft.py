"""PAI writes a skill for the user: a model turns "a skill that ..." into a ``SkillDraft``, or changes one.

The answer is text to review, nothing more. It has the same shape as a skill written by hand, passes the same linter
(whose findings go back to the model once), and is stored only when the user saves it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from pydantic import ValidationError

from pai.common.enums.llm import LLMRouteName
from pai.llm.models import LLMMessage, LLMRequest
from pai.planning.goal_decomposer import GoalDecomposer
from pai.planning.strategies.outline import OutlineError, clip
from pai.planning.strategies.outline_planner import parse_json_object
from pai.skills.lint import FORBIDDEN_PREFIXES, errors
from pai.skills.models import MAX_STEPS, LintIssue, SkillDraft
from pai_trace.tracer import get_tracer

DRAFT_PROMPT_ID = "skills.draft"
ATTEMPTS = 2
MIN_DESCRIPTION_CHARS = 8
MAX_DESCRIPTION_CHARS = 2000
TOOL_DESCRIPTION_CHARS = 110
MAX_PROBLEMS = 8

Lint = Callable[[SkillDraft], Awaitable[list[LintIssue]]]

#: "make me a skill that ...", "please create a new skill to ...", "write a skill called ... which ..."
_ASKS_FOR_SKILL = re.compile(
    r"^\s*(?:(?:hey|hi|ok|please|pai|can you|could you|would you|i want you to)[\s,]+)*"
    r"(?:make|create|write|build|draft|add|set up)\s+(?:me\s+|us\s+)?(?:a|another)\s+(?:new\s+)?(?:pai\s+)?skill\b\s*"
    r"(?P<what>(?:that|to|which|for|where|when|called|named|:|,|-)\s*.*)$",
    re.I | re.S,
)


class DraftError(Exception):
    """The model did not produce a usable skill."""


def asked_skill(message: str) -> str | None:
    """What the skill should do when a chat message asks PAI to write one ("make a skill that ..."), else None."""
    match = _ASKS_FOR_SKILL.match(message)
    if match is None:
        return None
    what = match.group("what").strip(" :,-\n")
    return what if len(what) >= MIN_DESCRIPTION_CHARS else None


def tools_block(offered: Mapping[str, Mapping[str, Any]]) -> str:
    """The tools a step may call, one line each: id, parameters (``*`` = required), what it does."""
    lines = []
    for capability, entry in sorted(offered.items()):
        if capability.startswith(FORBIDDEN_PREFIXES):
            continue
        schema = entry.get("parameters") or {}
        required = set(schema.get("required") or [])
        names = ", ".join(f"{name}{'*' if name in required else ''}" for name in schema.get("properties") or {})
        lines.append(f"- {capability}({names}): {clip(entry.get('description'), TOOL_DESCRIPTION_CHARS)}")
    return "\n".join(lines) or "- (none: write every step in words)"


def _validation_problems(err: ValidationError) -> list[str]:
    return [f"{'.'.join(str(part) for part in e['loc']) or 'skill'}: {e['msg']}" for e in err.errors()][:MAX_PROBLEMS]


class SkillDrafter:
    """Asks the ``skill_draft`` model for a skill, through the planner's own building blocks (router with the usage
    limit, prompt registry, prompt guard, prompt tracker)."""

    def __init__(self, decomposer: GoalDecomposer) -> None:
        self._d = decomposer

    async def write(
        self,
        user_id: str,
        description: str,
        *,
        offered: Mapping[str, Mapping[str, Any]],
        references: bool,
        lint: Lint,
        current: SkillDraft | None = None,
    ) -> tuple[SkillDraft, list[LintIssue]]:
        """A checked draft and the linter's findings. A draft that still has errors after the second try is returned
        with them, for the user to fix; ``DraftError`` when there is no readable draft at all."""
        problems: list[str] = []
        best: tuple[SkillDraft, list[LintIssue]] | None = None
        tools = tools_block(offered)
        async with get_tracer().span("skills.draft", user_id=user_id, change=current is not None) as span:
            for attempt in range(1, ATTEMPTS + 1):
                span.set_attribute("attempts", attempt)
                answer = await self._ask(user_id, description, tools, references, current, problems, span)
                try:
                    draft = SkillDraft.model_validate(self._shape(parse_json_object(answer)))
                except OutlineError as err:
                    problems = [str(err)]
                    continue
                except ValidationError as err:
                    problems = _validation_problems(err)
                    continue
                issues = await lint(draft)
                best = draft, issues
                problems = [f"step {i.step}: {i.message}" if i.step else i.message for i in errors(issues)]
                if not problems:
                    break
                problems = problems[:MAX_PROBLEMS]
            span.set_attribute("problems", problems)
        if best is None:
            raise DraftError("; ".join(problems))
        return best

    @staticmethod
    def _shape(data: dict[str, Any]) -> dict[str, Any]:
        """The prompt calls the body "guidance", the word users see."""
        if "guidance" in data:
            data["body"] = data.pop("guidance") or ""
        return data

    async def _ask(
        self,
        user_id: str,
        description: str,
        tools: str,
        references: bool,
        current: SkillDraft | None,
        problems: list[str],
        span: Any,  # the tracer's span, or its no-op twin
    ) -> str:
        d = self._d
        template = d.prompts.get(DRAFT_PROMPT_ID)
        prompt = template.render(
            description=self._fenced(d.prompt_guard.inspect_request(user_text=description, span=span).user_text),
            current_draft=self._fenced(self._as_json(current)) if current is not None else "",
            problems=problems,
            capabilities_block=tools,
            references=references,
            max_steps=MAX_STEPS,
        )
        await d.prompt_tracker.record(
            template=template, rendered_text=prompt, user_id=user_id, session_id=None, span=span
        )
        request = LLMRequest(
            messages=[LLMMessage(role="user", content=prompt)], temperature=0.1, max_tokens=d.max_tokens
        )
        response = await d.llm.generate_request(request, route=LLMRouteName.SKILL_DRAFT)
        text = response.content or ""
        return d.prompt_guard.sanitize_response(raw_text=text, span=span).clean_text if text.strip() else ""

    @staticmethod
    def _as_json(draft: SkillDraft) -> str:
        data = draft.model_dump(mode="json", by_alias=True, exclude_defaults=True)
        if "body" in data:
            data["guidance"] = data.pop("body")
        return json.dumps(data, ensure_ascii=False)

    @staticmethod
    def _fenced(text: str) -> str:
        """The text cannot close its own data block."""
        return text.replace("<<<", "< < <").replace(">>>", "> > >")
