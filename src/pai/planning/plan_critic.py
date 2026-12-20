"""A small model reads the plan against the goal and names problems from a CLOSED list (PAI-ORCH-035, plan check).

The call runs after the plan passed the verifier and the coverage checks, on the fast ``chat`` route, with a hard
timeout. Its inputs are the user's goal, the requirement checklist (when there is one) and the plan as text; the plan is
fenced and cut, boundary tokens are escaped, and the answer is parsed strictly into ``PlanProblem`` codes with step and
requirement ids that must exist in the plan. Code then writes the correction in FIXED words (``problem_issue``): nothing
the model wrote reaches the planner, so a poisoned goal or parameter cannot steer the re-plan beyond "one of five
generic problems on a step".

What it never does: write or fix a plan, choose a capability, approve anything or block a plan. A timeout, an error or an
unusable answer is a skip and the plan goes on exactly as without the check.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from loguru import logger
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from pai.common.enums.llm import LLMRouteName
from pai.llm.guarded_call import fence
from pai.llm.models import LLMMessage, LLMRequest
from pai.planning.models import TaskSpec
from pai.planning.requirements import (
    REQUIREMENT_ID_PATTERN,
    ChecklistError,
    Requirement,
    extract_json_object,
    render_checklist,
)
from pai.planning.staging import CONTINUE_CAPABILITY_ID

PLAN_CHECK_PROMPT_ID = "planning.plan_check"
PLAN_CHECK_TIMEOUT_SECONDS = 6.0
PLAN_CHECK_MAX_TOKENS = 300
PLAN_CHECK_TEMPERATURE = 0.0
MAX_PROBLEMS = 3
PLAN_BLOCK_MAX_CHARS = 6000
PARAMETER_MAX_CHARS = 240
CHECKLIST_LINE_MAX_CHARS = 1500
ISSUE_PREFIX = "plan_check"


class PlanProblem(StrEnum):
    """What the model may report; each one has a fixed sentence in ``problem_issue``."""

    MISSING_STEP = "missing_step"
    WRONG_TARGET = "wrong_target"
    WRONG_ORDER = "wrong_order"
    EXTRA_STEP = "extra_step"
    WRONG_VALUE = "wrong_value"


class CriticSkip(StrEnum):
    """Why a plan was not checked (the trace's ``plan_check: skipped:<reason>``)."""

    NO_MODEL = "no_model"
    TIMEOUT = "timeout"
    ERROR = "error"
    UNPARSABLE = "unparsable"


class Problem(BaseModel):
    """One problem with ids that exist in the plan / checklist (an unknown id is dropped to None)."""

    model_config = ConfigDict(frozen=True)

    code: PlanProblem
    step: str | None = None
    requirement: str | None = None


class _ProblemItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    code: PlanProblem
    step: str | None = Field(default=None, max_length=40)
    requirement: str | None = Field(default=None, pattern=REQUIREMENT_ID_PATTERN)


class _Review(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    verdict: str = Field(pattern="^(ok|problems)$")
    problems: list[_ProblemItem] = Field(default_factory=list, max_length=MAX_PROBLEMS)


def review_json_schema() -> dict[str, Any]:
    """The answer's JSON schema, sent as constrained decoding where the provider supports it."""
    item = {
        "type": "object",
        "properties": {
            "code": {"enum": [p.value for p in PlanProblem]},
            "step": {"type": ["string", "null"], "maxLength": 40},
            "requirement": {"type": ["string", "null"], "pattern": REQUIREMENT_ID_PATTERN},
        },
        "required": ["code"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {
            "verdict": {"enum": ["ok", "problems"]},
            "problems": {"type": "array", "items": item, "maxItems": MAX_PROBLEMS},
        },
        "required": ["verdict"],
        "additionalProperties": False,
    }


def parse_review(answer: str, step_ids: Sequence[str], requirement_ids: Sequence[str]) -> list[Problem]:
    """The problems the model reported. ``[]`` = the plan is fine. Raises ``ChecklistError`` for anything outside the
    schema. A step or requirement id that is not in the plan / checklist is dropped (the problem stays, without it);
    ``verdict: problems`` with no usable problem is refused, and ``ok`` with problems listed means ok."""
    try:
        review = _Review.model_validate(json.loads(extract_json_object(answer)))
    except (ValueError, ValidationError) as err:
        raise ChecklistError(f"not a plan review ({err.__class__.__name__})") from err
    if review.verdict == "ok":
        return []
    if not review.problems:
        raise ChecklistError("verdict problems without a problem")
    steps, reqs = set(step_ids), set(requirement_ids)
    seen: set[tuple[PlanProblem, str | None, str | None]] = set()
    out: list[Problem] = []
    for item in review.problems:
        step = item.step if item.step in steps else None
        requirement = item.requirement if item.requirement in reqs else None
        key = (item.code, step, requirement)
        if key in seen:
            continue
        seen.add(key)
        out.append(Problem(code=item.code, step=step, requirement=requirement))
    return out


_ISSUE_WORDS: dict[PlanProblem, str] = {
    PlanProblem.MISSING_STEP: "the request asks for something no step does: add the step that does it",
    PlanProblem.WRONG_TARGET: "the step works on something other than what the user named: use the thing the user named",
    PlanProblem.WRONG_ORDER: "the step runs before what it needs is ready: make it wait for that step (depends_on or a reference)",
    PlanProblem.EXTRA_STEP: "the step does something the user did not ask for: remove it",
    PlanProblem.WRONG_VALUE: "a value the step uses differs from what the user said: use exactly the user's value",
}


def problem_issue(problem: Problem) -> str:
    """The correction line for the planner: the code, ids that exist in the plan and a fixed sentence. Never model text."""
    where = [f"step {problem.step}"] if problem.step else []
    if problem.requirement:
        where.append(f"requirement {problem.requirement}")
    place = f" ({', '.join(where)})" if where else ""
    return f"{ISSUE_PREFIX}: {problem.code.value}{place}: {_ISSUE_WORDS[problem.code]}"


def render_plan(tasks: Sequence[TaskSpec]) -> str:
    """The plan as the checker reads it: one line per step, parameters cut, a reference shown as it is written."""
    lines = []
    for t in tasks:
        try:
            params = json.dumps(t.parameters or {}, ensure_ascii=False, default=str, sort_keys=True)
        except (TypeError, ValueError):
            params = "{}"
        if len(params) > PARAMETER_MAX_CHARS:
            params = params[:PARAMETER_MAX_CHARS] + "..."
        extra = []
        if t.depends_on:
            extra.append("after " + ", ".join(t.depends_on))
        covers = (t.metadata or {}).get("covers")
        if isinstance(covers, list) and covers:
            extra.append("covers " + ", ".join(str(c) for c in covers))
        tail = f" ({'; '.join(extra)})" if extra else ""
        lines.append(f"{t.id}: {t.capability} {params}{tail}")
    return "\n".join(lines)


@dataclass(frozen=True)
class CriticResult:
    """The problems found, or why the plan was not checked, and how long the call took."""

    problems: list[Problem] = field(default_factory=list)
    skipped: CriticSkip | None = None
    elapsed_ms: float = 0.0

    @property
    def checked(self) -> bool:
        """The model answered with a usable review (problems may still be empty: the plan is fine)."""
        return self.skipped is None

    @property
    def issues(self) -> list[str]:
        """The corrections for the planner, fixed wording."""
        return [problem_issue(p) for p in self.problems]


def is_checkable(tasks: Sequence[TaskSpec]) -> bool:
    """A plan worth checking: at least one tool step, and not a partial plan that ends with ``plan.continue``."""
    tools = [t for t in tasks if t.capability and not str(t.capability).startswith("chat.")]
    return bool(tools) and not any(t.capability == CONTINUE_CAPABILITY_ID for t in tasks)


class PlanCritic:
    """Asks the small model to review a plan. Every failure is a skip, never an exception."""

    def __init__(
        self,
        llm: Any,  # LLMRouter (duck-typed: generate_request), so tests can pass a fake
        prompts: Any,  # PromptRegistry
        guard: Any,  # PromptGuard
        *,
        timeout_seconds: float = PLAN_CHECK_TIMEOUT_SECONDS,
        route: LLMRouteName = LLMRouteName.CHAT,
    ) -> None:
        self._llm = llm
        self._prompts = prompts
        self._guard = guard
        self._timeout = timeout_seconds
        self._route = route

    def check_prompt(self) -> None:
        """Fail at startup if the prompt uses a variable its meta does not declare (as the other planner prompts)."""
        meta = self._prompts._load_meta(PLAN_CHECK_PROMPT_ID)
        template = self._prompts.get(PLAN_CHECK_PROMPT_ID, version=meta["current"])
        undeclared = set(re.findall(r"{{\s*(\w+)", template.source)) - set(meta.get("variables", {}))
        if undeclared:
            raise RuntimeError(f"{PLAN_CHECK_PROMPT_ID} references undeclared variables: {sorted(undeclared)}")

    async def review(
        self, goal: str, tasks: Sequence[TaskSpec], requirements: Sequence[Requirement] | None = None
    ) -> CriticResult:
        """The problems of ``tasks`` against ``goal`` within the timeout; a skip on any failure."""
        started = time.perf_counter()

        def done(skipped: CriticSkip | None, problems: list[Problem] | None = None) -> CriticResult:
            return CriticResult(
                problems=problems or [], skipped=skipped, elapsed_ms=(time.perf_counter() - started) * 1000
            )

        if self._llm is None or self._prompts is None:
            return done(CriticSkip.NO_MODEL)
        try:
            answer = await asyncio.wait_for(self._ask(goal, tasks, requirements or []), timeout=self._timeout)
        except TimeoutError:
            logger.info("plan check: no answer within {}s; the plan goes on unchecked", self._timeout)
            return done(CriticSkip.TIMEOUT)
        except Exception as exc:  # noqa: BLE001 - boundary: the plan goes on without the check
            logger.warning("plan check call failed: {}", exc)
            return done(CriticSkip.ERROR)
        try:
            problems = parse_review(answer, [t.id for t in tasks], [r.id for r in requirements or []])
        except ChecklistError as exc:
            logger.info("plan check refused: {}", exc)
            return done(CriticSkip.UNPARSABLE)
        return done(None, problems)

    async def _ask(self, goal: str, tasks: Sequence[TaskSpec], requirements: Sequence[Requirement]) -> str:
        checklist = render_checklist(requirements)[:CHECKLIST_LINE_MAX_CHARS] if requirements else ""
        if self._guard is not None:
            inspection = self._guard.inspect_request(user_text=goal, history_block=checklist)
            goal, checklist = inspection.user_text, inspection.history_block
        plan_block, _ = fence(render_plan(tasks), "PLAN", limit=PLAN_BLOCK_MAX_CHARS)
        prompt = self._prompts.get(PLAN_CHECK_PROMPT_ID).render(
            goal=goal, checklist_block=checklist, plan_block=plan_block
        )
        response = await self._llm.generate_request(
            LLMRequest(
                messages=[LLMMessage(role="user", content=prompt)],
                temperature=PLAN_CHECK_TEMPERATURE,
                max_tokens=PLAN_CHECK_MAX_TOKENS,
                json_schema=review_json_schema(),
            ),
            route=self._route,
        )
        text = response.content or ""
        if self._guard is not None and text.strip():
            text = self._guard.sanitize_response(raw_text=text).clean_text
        return text


__all__ = [
    "PLAN_CHECK_PROMPT_ID",
    "CriticResult",
    "CriticSkip",
    "PlanCritic",
    "PlanProblem",
    "Problem",
    "is_checkable",
    "parse_review",
    "problem_issue",
    "render_plan",
    "review_json_schema",
]
