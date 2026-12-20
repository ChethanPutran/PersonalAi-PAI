"""The model judge of the outcome check (PAI-ORCH-035 phase D, design 4.2): a small model reads the results of the steps
that did a part of the request and says done / not_done / unsure for the parts the code evidence could not judge.

Only ``unchecked`` verdicts are sent. Step results are untrusted DATA: they are cut, fenced with boundary markers that are
escaped inside them, and the answer goes through the response guard. The answer is parsed strictly (a closed verdict and a
closed reason per part, ids that must be among those asked about); ``unsure``, a part left out, a timeout or any error
keeps the verdict ``unchecked``. The judge can turn ``unchecked`` into ``done`` or ``not_done`` (reason ``judged``) and
nothing else: it never changes a code verdict, never re-runs, re-plans or approves anything, and its words never reach the
reply (the reply gets fixed phrases for the reason codes).
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from loguru import logger
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from pai.common.enums.llm import LLMRouteName
from pai.llm.guarded_call import fence
from pai.llm.models import LLMMessage, LLMRequest
from pai.orchestration.outcome_check import (
    CheckedBy,
    NotDoneReason,
    OutcomeReport,
    RequirementVerdict,
    Verdict,
    goal_met_of,
    is_tool_entry,
    step_label,
)
from pai.planning.requirements import ChecklistError, extract_json_object

OUTCOME_JUDGE_PROMPT_ID = "orchestration.outcome_judge"
JUDGE_TIMEOUT_SECONDS = 8.0
JUDGE_MAX_TOKENS = 400
JUDGE_TEMPERATURE = 0.0
MAX_ITEMS = 8
STEP_RESULT_MAX_CHARS = 1200
EVIDENCE_MAX_CHARS = 6000
_ITEM_ID = re.compile(r"^[A-Za-z0-9_]{1,40}$")


class JudgeVerdict(StrEnum):
    """What the model may say about a part."""

    DONE = "done"
    NOT_DONE = "not_done"
    UNSURE = "unsure"


class JudgeReason(StrEnum):
    """Why a part is not done, from a closed set (each has a fixed phrase for the reply)."""

    MISSING_CONTENT = "missing_content"
    WRONG_TARGET = "wrong_target"
    ERROR_IN_OUTPUT = "error_in_output"
    PARTIAL = "partial"
    OFF_TOPIC = "off_topic"


JUDGE_REASON_WORDS: dict[JudgeReason, str] = {
    JudgeReason.MISSING_CONTENT: "the result had no usable content for it",
    JudgeReason.WRONG_TARGET: "the result was about something other than what was named",
    JudgeReason.ERROR_IN_OUTPUT: "the result reports an error or that nothing happened",
    JudgeReason.PARTIAL: "only part of what was asked is there",
    JudgeReason.OFF_TOPIC: "the result does not relate to it",
}


class JudgeSkip(StrEnum):
    """Why nothing was judged (the span's ``judge: skipped:<reason>``)."""

    NO_MODEL = "no_model"
    NOTHING_TO_JUDGE = "nothing_to_judge"
    TIMEOUT = "timeout"
    ERROR = "error"
    UNPARSABLE = "unparsable"


class Judgement(BaseModel):
    """The model's answer about one part."""

    model_config = ConfigDict(frozen=True)

    id: str
    verdict: JudgeVerdict
    reason: JudgeReason | None = None


class _Item(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=_ITEM_ID.pattern)
    verdict: JudgeVerdict
    reason: JudgeReason | None = None


class _Answer(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    verdicts: list[_Item] = Field(min_length=1, max_length=MAX_ITEMS)


def judge_json_schema() -> dict[str, Any]:
    """The answer's JSON schema, sent as constrained decoding where the provider supports it."""
    item = {
        "type": "object",
        "properties": {
            "id": {"type": "string", "pattern": _ITEM_ID.pattern},
            "verdict": {"enum": [v.value for v in JudgeVerdict]},
            "reason": {"enum": [*(r.value for r in JudgeReason), None]},
        },
        "required": ["id", "verdict"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {"verdicts": {"type": "array", "items": item, "minItems": 1, "maxItems": MAX_ITEMS}},
        "required": ["verdicts"],
        "additionalProperties": False,
    }


def parse_judgements(answer: str, item_ids: Sequence[str]) -> list[Judgement]:
    """The model's verdicts for the parts asked about. Raises ``ChecklistError`` for anything outside the schema. An id
    that was not asked about is dropped, a repeated id keeps its first answer, ``not_done`` without a reason is
    ``unsure`` (a verdict that cannot be worded is not used), and a reason on a ``done`` is ignored."""
    try:
        parsed = _Answer.model_validate(json.loads(extract_json_object(answer)))
    except (ValueError, ValidationError) as err:
        raise ChecklistError(f"not a judgement ({err.__class__.__name__})") from err
    asked = set(item_ids)
    seen: set[str] = set()
    out: list[Judgement] = []
    for item in parsed.verdicts:
        if item.id not in asked or item.id in seen:
            continue
        seen.add(item.id)
        verdict, reason = item.verdict, item.reason
        if verdict is JudgeVerdict.NOT_DONE and reason is None:
            verdict = JudgeVerdict.UNSURE
        if verdict is not JudgeVerdict.NOT_DONE:
            reason = None
        out.append(Judgement(id=item.id, verdict=verdict, reason=reason))
    return out


def judgeable(report: OutcomeReport) -> list[RequirementVerdict]:
    """The verdicts the code could not decide and a step left evidence for (at most ``MAX_ITEMS``)."""
    return [v for v in report.verdicts if v.verdict is Verdict.UNCHECKED and v.steps][:MAX_ITEMS]


def render_items(items: Iterable[RequirementVerdict]) -> str:
    """The parts to judge, one line each. The text is the user's own words (checklist) or a capability id (implicit)."""
    return "\n".join(f"- {v.requirement} [{v.kind.value}] {' '.join(v.text.split())[:160]}" for v in items)


def render_evidence(items: Sequence[RequirementVerdict], results: Iterable[Any]) -> str:
    """The results of the steps behind the items, each cut, the whole bounded (boundary markers are escaped by the
    caller's ``fence``)."""
    by_label: dict[str, Mapping[str, Any]] = {step_label(e): e for e in results if is_tool_entry(e)}
    lines: list[str] = []
    done: set[str] = set()
    for item in items:
        for label in item.steps:
            entry = by_label.get(label)
            if entry is None or label in done:
                continue
            done.add(label)
            try:
                body = json.dumps(entry.get("output"), ensure_ascii=False, default=str)
            except (TypeError, ValueError):
                body = str(entry.get("output"))
            if len(body) > STEP_RESULT_MAX_CHARS:
                body = body[:STEP_RESULT_MAX_CHARS] + "..."
            lines.append(f"[{label}] {entry.get('capability')} (for {item.requirement}): {body}")
    return "\n".join(lines)


def apply_judgements(report: OutcomeReport, judgements: Iterable[Judgement]) -> OutcomeReport:
    """The report with the judge's verdicts applied to ``unchecked`` parts only (a code verdict is never changed)."""
    by_id = {j.id: j for j in judgements}
    changed = False
    out: list[RequirementVerdict] = []
    for v in report.verdicts:
        j = by_id.get(v.requirement)
        if v.verdict is not Verdict.UNCHECKED or j is None or j.verdict is JudgeVerdict.UNSURE:
            out.append(v)
            continue
        changed = True
        if j.verdict is JudgeVerdict.DONE:
            out.append(v.model_copy(update={"verdict": Verdict.DONE, "by": CheckedBy.JUDGE}))
        else:
            reason = j.reason or JudgeReason.MISSING_CONTENT
            out.append(
                v.model_copy(
                    update={
                        "verdict": Verdict.NOT_DONE,
                        "reason": NotDoneReason.JUDGED,
                        "note": JUDGE_REASON_WORDS[reason],
                        "by": CheckedBy.JUDGE,
                    }
                )
            )
    if not changed:
        return report
    return report.model_copy(update={"verdicts": out, "goal_met": goal_met_of(out)})


@dataclass(frozen=True)
class JudgeResult:
    """What the judge said, or why it said nothing, and how long the call took."""

    judgements: list[Judgement] = field(default_factory=list)
    skipped: JudgeSkip | None = None
    asked: int = 0
    elapsed_ms: float = 0.0

    @property
    def ok(self) -> bool:
        """The model answered with a usable judgement."""
        return self.skipped is None


class OutcomeJudge:
    """Asks the small model for the judgement. Every failure is a skip, never an exception."""

    def __init__(
        self,
        llm: Any,  # LLMRouter (duck-typed: generate_request), so tests can pass a fake
        prompts: Any,  # PromptRegistry
        guard: Any,  # PromptGuard
        *,
        timeout_seconds: float = JUDGE_TIMEOUT_SECONDS,
        route: LLMRouteName = LLMRouteName.CHAT,
    ) -> None:
        self._llm = llm
        self._prompts = prompts
        self._guard = guard
        self._timeout = timeout_seconds
        self._route = route

    def check_prompt(self) -> None:
        """Fail at startup if the prompt uses a variable its meta does not declare."""
        meta = self._prompts._load_meta(OUTCOME_JUDGE_PROMPT_ID)
        template = self._prompts.get(OUTCOME_JUDGE_PROMPT_ID, version=meta["current"])
        undeclared = set(re.findall(r"{{\s*(\w+)", template.source)) - set(meta.get("variables", {}))
        if undeclared:
            raise RuntimeError(f"{OUTCOME_JUDGE_PROMPT_ID} references undeclared variables: {sorted(undeclared)}")

    async def judge(self, goal: str, report: OutcomeReport, results: Iterable[Any]) -> JudgeResult:
        """Judge the ``unchecked`` parts of ``report`` from ``results`` within the timeout; a skip on any failure."""
        started = time.perf_counter()
        items = judgeable(report)
        entries = list(results)

        def done(skipped: JudgeSkip | None, judgements: list[Judgement] | None = None) -> JudgeResult:
            return JudgeResult(
                judgements=judgements or [],
                skipped=skipped,
                asked=len(items),
                elapsed_ms=(time.perf_counter() - started) * 1000,
            )

        if self._llm is None or self._prompts is None:
            return done(JudgeSkip.NO_MODEL)
        evidence = render_evidence(items, entries) if items else ""
        if not items or not evidence:
            return done(JudgeSkip.NOTHING_TO_JUDGE)
        try:
            answer = await asyncio.wait_for(self._ask(goal, items, evidence), timeout=self._timeout)
        except TimeoutError:
            logger.info("outcome judge: no answer within {}s; verdicts stay unchecked", self._timeout)
            return done(JudgeSkip.TIMEOUT)
        except Exception as exc:  # noqa: BLE001 - boundary: the verdicts stay as the code left them
            logger.warning("outcome judge call failed: {}", exc)
            return done(JudgeSkip.ERROR)
        try:
            return done(None, parse_judgements(answer, [v.requirement for v in items]))
        except ChecklistError as exc:
            logger.info("outcome judge refused: {}", exc)
            return done(JudgeSkip.UNPARSABLE)

    async def _ask(self, goal: str, items: Sequence[RequirementVerdict], evidence: str) -> str:
        items_block = render_items(items)
        if self._guard is not None:
            inspection = self._guard.inspect_request(user_text=goal, history_block=items_block)
            goal, items_block = inspection.user_text, inspection.history_block
        evidence_block, _ = fence(evidence, "STEP_RESULTS", limit=EVIDENCE_MAX_CHARS)
        prompt = self._prompts.get(OUTCOME_JUDGE_PROMPT_ID).render(
            goal=goal, items_block=items_block, evidence_block=evidence_block
        )
        response = await self._llm.generate_request(
            LLMRequest(
                messages=[LLMMessage(role="user", content=prompt)],
                temperature=JUDGE_TEMPERATURE,
                max_tokens=JUDGE_MAX_TOKENS,
                json_schema=judge_json_schema(),
            ),
            route=self._route,
        )
        text = response.content or ""
        if self._guard is not None and text.strip():
            text = self._guard.sanitize_response(raw_text=text).clean_text
        return text


__all__ = [
    "OUTCOME_JUDGE_PROMPT_ID",
    "JudgeReason",
    "JudgeResult",
    "JudgeSkip",
    "JudgeVerdict",
    "Judgement",
    "OutcomeJudge",
    "apply_judgements",
    "judge_json_schema",
    "judgeable",
    "parse_judgements",
    "render_evidence",
]
