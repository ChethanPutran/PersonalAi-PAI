"""Outcome check: did the steps that ran do what the request asked for? (PAI-ORCH-035 phase A, design section 4.2)

Runs after the last stage of a request and before its reply is composed. Code evidence only (no model): each
requirement is judged from the status and the output of the steps that cover it, read through the capability's
declared result shape (manifest ``outputSchema`` / built-in ``output=``). Without a checklist (phase C), every tool step
is an implicit requirement of its own.

Evidence table (first match wins):

=========================================================  ====================================================
Situation                                                  Verdict
=========================================================  ====================================================
A covering step failed, was denied, cancelled or skipped   ``not_done`` (failed / denied / cancelled / skipped)
No covering step                                           ``not_done: not_planned``
The step answered ``ok: false`` although it "completed"    ``not_done: reported_failure``
CHANGE step whose declared effect field is set             ``done`` (``bytes_written`` > 0, ``created: true``,
                                                           an id / path when no effect field is declared)
CHANGE step whose declared effect is zero / false          ``not_done: empty_effect``
FIND / READ step whose declared list / text is empty       ``done_empty`` (performed; nothing was found)
Anything else completed                                    ``unchecked``
=========================================================  ====================================================

``data.select`` / ``text.render_list`` notes (``skipped``, ``truncated``, ``dropped``) are kept on the verdict.

What it never does: run, re-run, re-plan or approve anything. It only changes what the reply is told and what is
recorded (plan metadata, the plan record's outcome, the ``orchestrator.outcome_check`` span, ``goal_met`` on
``plan.completed``). Pure functions: no I/O.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from pai.common.extent import part_of, words_of
from pai.planning.foreach import is_fan_out_result
from pai.planning.recovery import REPLAN_NOTE_CAPABILITY, failure_class_of
from pai.planning.requirements import Requirement, RequirementKind
from pai.planning.staging import CONTINUE_CAPABILITY_ID
from pai.security.risk.effects import CAPABILITY_EFFECTS, CapabilityEffect
from pai.tasks.failure import FailureClass


class Verdict(StrEnum):
    """What the evidence says about one requirement."""

    DONE = "done"
    DONE_EMPTY = "done_empty"  # performed, and nothing was found
    NOT_DONE = "not_done"
    UNCHECKED = "unchecked"  # completed, but the evidence cannot tell (no declared contract)


class NotDoneReason(StrEnum):
    """Why a requirement is ``not_done`` (a closed set: the reply words each one with a fixed phrase)."""

    FAILED = "failed"
    DENIED = "denied"
    CANCELLED = "cancelled"
    SKIPPED = "skipped"
    NOT_PLANNED = "not_planned"
    EMPTY_EFFECT = "empty_effect"
    REPORTED_FAILURE = "reported_failure"
    JUDGED = "judged"  # the model judge (phase D) read the result and found it did not do what was asked


class GoalMet(StrEnum):
    """The request-level answer on ``plan.completed``: ``false`` as soon as one requirement is not done."""

    YES = "true"
    NO = "false"
    UNKNOWN = "unknown"


class CheckedBy(StrEnum):
    """Who decided a verdict: the code evidence table or the model judge (phase D, only for ``unchecked``)."""

    CODE = "code"
    JUDGE = "judge"


class OutputContract(BaseModel):
    """What a capability declares about its result: its shape and, when the manifest says so, its side effects."""

    model_config = ConfigDict(frozen=True)

    output: dict[str, Any] | None = None
    side_effects: str | None = None  # manifest `sideEffects`: none | idempotent | reversible | irreversible


class RequirementVerdict(BaseModel):
    """The verdict on one requirement, with the step evidence that decided it."""

    model_config = ConfigDict(frozen=True)

    requirement: str
    kind: RequirementKind
    text: str
    verdict: Verdict
    reason: NotDoneReason | None = None
    failure_class: FailureClass | None = None
    note: str | None = None  # a fact for the reply ("bytes_written = 0", "skipped = 2"); numbers and field names only
    part: str | None = Field(default=None, description="What a result that is not everything holds: '20 of 134'")
    steps: list[str] = Field(default_factory=list)
    by: CheckedBy = CheckedBy.CODE


class OutcomeReport(BaseModel):
    """Every verdict of one request and the request-level ``goal_met``."""

    model_config = ConfigDict(frozen=True)

    verdicts: list[RequirementVerdict] = Field(default_factory=list)
    goal_met: GoalMet = GoalMet.UNKNOWN
    implicit: bool = True  # the requirements are the plan's own steps (no checklist)

    @property
    def needs_report(self) -> bool:
        """Something the reply must say plainly: not done, nothing found, or only a part of what there is."""
        return any(v.verdict in (Verdict.NOT_DONE, Verdict.DONE_EMPTY) or v.part for v in self.verdicts)

    def not_done(self) -> list[RequirementVerdict]:
        """The requirements that were not met."""
        return [v for v in self.verdicts if v.verdict is Verdict.NOT_DONE]


# Effect fields a CHANGE step's declared result may carry (read only when the declared shape has them, with that type).
EFFECT_COUNT_FIELDS = ("bytes_written", "written", "notes_changed")  # integer: > 0 done, 0 nothing changed
EFFECT_FLAG_FIELDS = ("created", "saved", "sent", "deleted", "written", "updated")  # boolean: true done, false not
EFFECT_IDENTITY_FIELDS = ("id", "path", "doc_id", "note_id", "artifact_id", "name")  # non-empty string: done
# Content a READ / FIND step's declared result may carry: all of the present ones empty = nothing was found.
CONTENT_TEXT_FIELDS = ("content", "text", "body", "summary", "answer")
# Partial-result notes (data.select, text.render_list, listings).
NOTE_COUNT_FIELDS = ("skipped", "dropped")
# Diagnostic lists (names of things a result lacked): an empty one says nothing about whether content was found.
NOTE_LIST_FIELDS = ("missing_fields",)
# Labels of one thing: a note without tags is not an empty note. Only read when the result has no text of its own.
LABEL_LIST_FIELDS = ("tags", "links")
NOTE_FLAG_FIELDS = ("truncated",)
CHANGE_SIDE_EFFECTS = frozenset({"reversible", "irreversible"})
_FAILED_STATUSES = ("failed", "cancelled")
_NUMBER_TYPES = ("integer", "number")


def _properties(schema: Mapping[str, Any] | None) -> dict[str, Any]:
    if not isinstance(schema, Mapping) or schema.get("type") != "object":
        return {}
    props = schema.get("properties")
    return {k: v for k, v in props.items() if isinstance(v, Mapping)} if isinstance(props, Mapping) else {}


def _declared(schema: Mapping[str, Any] | None, field: str, types: tuple[str, ...]) -> bool:
    return str(_properties(schema).get(field, {}).get("type") or "") in types


def _inner(output: Any) -> Any:
    """A device answers ``{"ok": true, "data": {...}}``; the manifest's ``outputSchema`` describes the inside."""
    if isinstance(output, Mapping) and "ok" in output and isinstance(output.get("data"), Mapping):
        return output["data"]
    return output


def _reported_failure(output: Any) -> bool:
    if not isinstance(output, Mapping):
        return False
    inner = _inner(output)
    return output.get("ok") is False or (isinstance(inner, Mapping) and inner.get("ok") is False)


def is_tool_entry(entry: Any) -> bool:
    """A result entry of a capability step (not the reply, a question, the staging marker or a replan note)."""
    if not isinstance(entry, Mapping):
        return False
    cap = str(entry.get("capability") or "")
    return bool(cap) and not cap.startswith("chat.") and cap not in (CONTINUE_CAPABILITY_ID, REPLAN_NOTE_CAPABILITY)


def step_label(entry: Mapping[str, Any]) -> str:
    """The step's plan id; a later stage's step is ``s<stage>_<id>`` (as stage references name it)."""
    sid = str(entry.get("spec_id") or entry.get("task_id") or "?")
    stage = entry.get("stage")
    return f"s{stage}_{sid}" if isinstance(stage, int) and stage > 1 else sid


def step_kind(capability: str, contract: OutputContract | None) -> RequirementKind:
    """CHANGE when the manifest declares a side effect, the declared result has an effect field, or PAI's own table of
    effects says so (a built-in like ``notes.create`` has no manifest and returns the note, ISS-0535), else READ
    (``data.select`` is FIND). Never guessed from the capability's name."""
    if contract is not None:
        if (contract.side_effects or "") in CHANGE_SIDE_EFFECTS:
            return RequirementKind.CHANGE
        schema = contract.output
        if any(_declared(schema, f, _NUMBER_TYPES) for f in EFFECT_COUNT_FIELDS) or any(
            _declared(schema, f, ("boolean",)) for f in EFFECT_FLAG_FIELDS
        ):
            return RequirementKind.CHANGE
        if CAPABILITY_EFFECTS.get(capability, CapabilityEffect.READS) is not CapabilityEffect.READS:
            return RequirementKind.CHANGE
    return RequirementKind.FIND if capability == "data.select" else RequirementKind.READ


def _partial_note(schema: Mapping[str, Any] | None, output: Mapping[str, Any]) -> str | None:
    parts = []
    for f in NOTE_COUNT_FIELDS:
        value = output.get(f)
        if _declared(schema, f, _NUMBER_TYPES) and isinstance(value, int) and not isinstance(value, bool) and value > 0:
            parts.append(f"{f} = {value}")
        elif _declared(schema, f, ("array",)) and isinstance(value, list) and value:
            parts.append(f"{f} = {len(value)}")
    parts += [f"{f} = true" for f in NOTE_FLAG_FIELDS if _declared(schema, f, ("boolean",)) and output.get(f) is True]
    return ", ".join(parts) or None


def _judge_change(schema: Mapping[str, Any] | None, output: Any) -> tuple[Verdict, NotDoneReason | None, str | None]:
    if not isinstance(output, Mapping):
        return Verdict.UNCHECKED, None, None
    for f in EFFECT_COUNT_FIELDS:
        value = output.get(f)
        if _declared(schema, f, _NUMBER_TYPES) and isinstance(value, int | float) and not isinstance(value, bool):
            if value > 0:
                return Verdict.DONE, None, None
            return Verdict.NOT_DONE, NotDoneReason.EMPTY_EFFECT, f"{f} = {value}"
    for f in EFFECT_FLAG_FIELDS:
        value = output.get(f)
        if _declared(schema, f, ("boolean",)) and isinstance(value, bool):
            if value:
                return Verdict.DONE, None, None
            return Verdict.NOT_DONE, NotDoneReason.EMPTY_EFFECT, f"{f} = false"
    for f in EFFECT_IDENTITY_FIELDS:
        value = output.get(f)
        if _declared(schema, f, ("string",)) and isinstance(value, str) and value.strip():
            return Verdict.DONE, None, None
    return Verdict.UNCHECKED, None, None


def _judge_read(schema: Mapping[str, Any] | None, output: Any) -> tuple[Verdict, str | None]:
    """``done_empty`` when every declared list (else every declared text) present in the result is empty."""
    if isinstance(schema, Mapping) and schema.get("type") == "string" and isinstance(output, str):
        return (Verdict.DONE_EMPTY if not output.strip() else Verdict.UNCHECKED), None
    if isinstance(schema, Mapping) and schema.get("type") == "array" and isinstance(output, list):
        return (Verdict.DONE_EMPTY if not output else Verdict.UNCHECKED), None
    if not isinstance(output, Mapping):
        return Verdict.UNCHECKED, None
    note = _partial_note(schema, output)
    texts = [
        output[f] for f in CONTENT_TEXT_FIELDS if _declared(schema, f, ("string",)) and isinstance(output.get(f), str)
    ]
    passed_over = (*NOTE_COUNT_FIELDS, *NOTE_LIST_FIELDS, *(LABEL_LIST_FIELDS if texts else ()))
    lists = [
        output[f]
        for f, s in _properties(schema).items()
        if f not in passed_over and s.get("type") == "array" and isinstance(output.get(f), list)
    ]
    if lists:
        return (Verdict.DONE_EMPTY if all(not v for v in lists) else Verdict.UNCHECKED), note
    if texts:
        return (Verdict.DONE_EMPTY if all(not t.strip() for t in texts) else Verdict.UNCHECKED), note
    return Verdict.UNCHECKED, note


def _part(output: Any) -> str | None:  # Any: what a step returned
    """How much a result that is not everything holds. A step that ran once per item has a result for each."""
    outputs = [_inner(output)]
    if is_fan_out_result(output):
        outputs = [_inner(one.get("output")) for one in output["results"] if isinstance(one, Mapping) and one.get("ok")]
    cut = [one for one in outputs if part_of(one) is not None]
    return words_of(outputs, cut) if cut else None


def judge_step(
    entry: Mapping[str, Any], contract: OutputContract | None, part: str | None = None
) -> RequirementVerdict:
    """The evidence of one step, as the verdict of the implicit requirement it is. ``part``: how much of everything its
    result holds, when whoever ran it knows that and the result does not say it."""
    label = step_label(entry)
    capability = str(entry.get("capability") or "")
    kind = step_kind(capability, contract)

    def verdict(
        value: Verdict,
        reason: NotDoneReason | None = None,
        cls: FailureClass | None = None,
        note: str | None = None,
        part: str | None = None,
    ) -> RequirementVerdict:
        return RequirementVerdict(
            requirement=label,
            kind=kind,
            text=capability,
            verdict=value,
            reason=reason,
            failure_class=cls,
            note=note,
            part=part,
            steps=[label],
        )

    status = entry.get("status")
    if status == "skipped":
        return verdict(Verdict.NOT_DONE, NotDoneReason.SKIPPED)
    if status == "cancelled":
        return verdict(Verdict.NOT_DONE, NotDoneReason.CANCELLED)
    if entry.get("success") is False or status in _FAILED_STATUSES:
        cls = failure_class_of(entry)
        reason = NotDoneReason.DENIED if cls is FailureClass.PERMISSION else NotDoneReason.FAILED
        return verdict(Verdict.NOT_DONE, reason, cls)
    output = entry.get("output")
    if _reported_failure(output):
        return verdict(Verdict.NOT_DONE, NotDoneReason.REPORTED_FAILURE)
    schema = contract.output if contract is not None else None
    inner = _inner(output)
    part = _part(output) or part
    if kind is RequirementKind.CHANGE:
        value, why, note = _judge_change(schema, inner)
        return verdict(value, why, note=note, part=part)
    read_value, read_note = _judge_read(schema, inner)
    if kind is RequirementKind.FIND and read_value is Verdict.UNCHECKED and schema is not None:
        # data.select is code, not a model or a device: a non-empty selection is exactly what was asked for
        read_value = Verdict.DONE
    return verdict(read_value, note=read_note, part=part)


def _combine(requirement: Requirement, step_verdicts: list[RequirementVerdict]) -> RequirementVerdict:
    """A requirement covered by several steps: any not done wins, then nothing found, then all done."""
    base: dict[str, Any] = {
        "requirement": requirement.id,
        "kind": requirement.kind,
        "text": requirement.text,
        "steps": requirement.steps,
    }
    if not step_verdicts:
        if requirement.answered_in_reply or requirement.steps:
            # the reply itself answers it (a TELL), or its steps left no result (replaced by a re-plan): the evidence
            # cannot tell, which is not the same as "no step was planned"
            return RequirementVerdict(**base, verdict=Verdict.UNCHECKED)
        return RequirementVerdict(**base, verdict=Verdict.NOT_DONE, reason=NotDoneReason.NOT_PLANNED)
    for v in step_verdicts:
        if v.verdict is Verdict.NOT_DONE:
            return RequirementVerdict(
                **base, verdict=v.verdict, reason=v.reason, failure_class=v.failure_class, note=v.note
            )
    notes = "; ".join(v.note for v in step_verdicts if v.note) or None
    base["part"] = "; ".join(v.part for v in step_verdicts if v.part) or None
    if any(v.verdict is Verdict.DONE_EMPTY for v in step_verdicts):
        return RequirementVerdict(**base, verdict=Verdict.DONE_EMPTY, note=notes)
    if all(v.verdict is Verdict.DONE for v in step_verdicts):
        return RequirementVerdict(**base, verdict=Verdict.DONE, note=notes)
    return RequirementVerdict(**base, verdict=Verdict.UNCHECKED, note=notes)


def implicit_requirements(results: Iterable[Any]) -> list[Requirement]:
    """Without a checklist: one requirement per tool step that has a result (kind filled in by the check)."""
    out: list[Requirement] = []
    seen: set[str] = set()
    for entry in results:
        if not is_tool_entry(entry):
            continue
        label = step_label(entry)
        if label in seen:
            continue
        seen.add(label)
        out.append(
            Requirement(
                id=label, kind=RequirementKind.READ, text=str(entry.get("capability")), steps=[label], implicit=True
            )
        )
    return out


def goal_met_of(verdicts: Iterable[RequirementVerdict]) -> GoalMet:
    """``false`` if any requirement is not done; ``unknown`` if nothing was checked or something stays unchecked."""
    items = list(verdicts)
    if any(v.verdict is Verdict.NOT_DONE for v in items):
        return GoalMet.NO
    if not items or any(v.verdict is Verdict.UNCHECKED for v in items):
        return GoalMet.UNKNOWN
    return GoalMet.YES


_REST = "rest"  # the verdict that stands for the steps of a stage that could not be planned


def _rest_not_planned(entries: list[Any]) -> RequirementVerdict:
    """What was to follow ``entries``. Its note names the only steps that did run (capability ids, from code)."""
    ran = ", ".join(dict.fromkeys(str(e.get("capability")) for e in entries)) or "none"
    return RequirementVerdict(
        requirement=_REST,
        kind=RequirementKind.CHANGE,
        text="the rest of the request",
        verdict=Verdict.NOT_DONE,
        reason=NotDoneReason.NOT_PLANNED,
        note=ran,
    )


def _rest_line(ran: str) -> str:
    """Spelled out: with "what was to follow is not done" the reply model still said it had done it."""
    return (
        f"THE REQUEST IS NOT FINISHED. Only these steps ran: {ran}. Every other part of the request is NOT DONE: the "
        "next steps could not be planned, so none of them ran. Do not say that anything else was done."
    )


def check_outcome(
    results: Iterable[Any],
    contracts: Mapping[str, OutputContract],
    requirements: list[Requirement] | None = None,
    parts: Mapping[str, str] | None = None,
    unplanned: bool = False,
) -> OutcomeReport:
    """Judge every requirement from the step results. ``requirements`` None = the plan's own steps (implicit).

    ``parts``: how much the results that are not everything hold, by the id of the step in its plan.
    ``unplanned``: the steps that were to follow could not be planned, so no step stands for them."""
    known = parts or {}
    entries = [e for e in results if is_tool_entry(e)]
    by_step = {
        step_label(e): judge_step(e, contracts.get(str(e.get("capability"))), known.get(str(e.get("spec_id"))))
        for e in entries
    }
    if requirements is None:
        verdicts = list(by_step.values())
    else:
        verdicts = [_combine(r, [by_step[s] for s in r.steps if s in by_step]) for r in requirements]
    if unplanned:
        verdicts = [_rest_not_planned(entries), *verdicts]  # first: the block keeps its first lines
    return OutcomeReport(verdicts=verdicts, goal_met=goal_met_of(verdicts), implicit=requirements is None)


def unfinished_report(results: Iterable[Any]) -> OutcomeReport:
    """The one finding that does not depend on ``orchestration.outcome_check``: a later stage could not be planned.
    Without it the reply is told nothing and says the rest was done (ISS-0561)."""
    verdicts = [_rest_not_planned([e for e in results if is_tool_entry(e)])]
    return OutcomeReport(verdicts=verdicts, goal_met=goal_met_of(verdicts), implicit=True)


_REASON_WORDS: dict[NotDoneReason, str] = {
    NotDoneReason.FAILED: "it failed",
    NotDoneReason.DENIED: "it was not allowed (declined, or blocked by a rule or a setting)",
    NotDoneReason.CANCELLED: "it was cancelled",
    NotDoneReason.SKIPPED: "it did not run because an earlier step did not succeed",
    NotDoneReason.NOT_PLANNED: "no step was planned for it",
    NotDoneReason.EMPTY_EFFECT: "it ran but changed nothing",
    NotDoneReason.REPORTED_FAILURE: "the tool reported that it did not succeed",
    NotDoneReason.JUDGED: "a check of its result found it did not do what was asked",
}
MAX_BLOCK_LINES = 20


def render_outcome_block(report: OutcomeReport | None) -> str:
    """The reply prompt's GOAL CHECK lines: only requirements NOT DONE, with NOTHING FOUND or with ONLY A PART (empty
    otherwise, so a request where everything was met renders the reply prompt exactly as before). Built only from step ids,
    capability ids, closed reason codes and numbers: nothing a tool, file or page wrote."""
    if report is None or not report.needs_report:
        return ""
    lines = []
    for v in report.verdicts:
        if v.requirement == _REST:
            lines.append(_rest_line(v.note or "none"))
        elif v.verdict is Verdict.NOT_DONE and v.reason is not None:
            why = _REASON_WORDS[v.reason]
            if v.failure_class is not None and v.reason is NotDoneReason.FAILED:
                why = f"{why} ({v.failure_class.value})"
            if v.note:
                why = f"{why} ({v.note})"
            lines.append(f"- {v.requirement} {v.text}: NOT DONE: {why}")
        elif v.verdict is Verdict.DONE_EMPTY:
            lines.append(f"- {v.requirement} {v.text}: NOTHING FOUND: it ran and found nothing")
        elif v.part:
            lines.append(f"- {v.requirement} {v.text}: ONLY A PART: {v.part}")
    return "\n".join(lines[:MAX_BLOCK_LINES])


def trace_view(report: OutcomeReport) -> list[dict[str, Any]]:
    """Compact verdicts for the ``orchestrator.outcome_check`` span (no outputs, ever)."""
    return [
        {
            "requirement": v.requirement,
            "capability": v.text,
            "kind": v.kind.value,
            "verdict": v.verdict.value,
            **({"reason": v.reason.value} if v.reason else {}),
            **({"part": v.part} if v.part else {}),
            **({"failure_class": v.failure_class.value} if v.failure_class else {}),
            **({"note": v.note} if v.note else {}),
            "by": v.by.value,
        }
        for v in report.verdicts
    ]


def failure_classes_of(results: Iterable[Any]) -> dict[str, str]:
    """step label -> failure class of every tool step that failed (kept on the plan record for "try again")."""
    out: dict[str, str] = {}
    for entry in results:
        if not is_tool_entry(entry) or entry.get("status") == "skipped":
            continue
        if entry.get("success") is False or entry.get("status") in _FAILED_STATUSES:
            out[step_label(entry)] = failure_class_of(entry).value
    return out
