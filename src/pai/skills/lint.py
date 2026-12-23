"""Checks a skill before it is stored: errors refuse the save, warnings are returned with it. Pure, no model."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from pai.common.enums.skills import LintLevel, SkillKind
from pai.planning.did_you_mean import did_you_mean
from pai.planning.goal_decomposer import literal_parameter_problem
from pai.planning.references import RefError, find_refs, ref_denied
from pai.planning.staging import CONTINUE_CAPABILITY_ID
from pai.security.guards.llm_guard import SECRET_PATTERNS
from pai.skills import placeholders
from pai.skills.models import LintIssue, SkillDraft, SkillStep
from pai.skills.phrases import phrase_problem

#: families a step may not call: they start more work of their own, or talk to the user in the middle of the run
FORBIDDEN_PREFIXES = ("agent.", "schedule.", "chat.", "plan.")
MIN_DESCRIPTION_CHARS = 15


@dataclass(frozen=True)
class LintContext:
    """What the server knows about capabilities, for one user."""

    is_known: Callable[[str], bool]  # does any plugin or built-in define this capability id?
    offered: Mapping[str, Mapping[str, Any]]  # the capabilities the user can use right now, with their schemas
    max_body_chars: int
    references_enabled: bool  # orchestration.task_references


def step_waits(steps: list[SkillStep]) -> dict[str, list[str]]:
    """step id -> the steps it waits for (``after``, or the previous step when it says nothing)."""
    out: dict[str, list[str]] = {}
    previous: str | None = None
    for step in steps:
        out[step.id] = list(step.after) if step.after is not None else ([previous] if previous else [])
        previous = step.id
    return out


def _closure(step_id: str, waits: Mapping[str, list[str]]) -> set[str]:
    seen: set[str] = set()
    todo = list(waits.get(step_id, []))
    while todo:
        current = todo.pop()
        if current not in seen:
            seen.add(current)
            todo.extend(waits.get(current, []))
    return seen


class _Linter:
    def __init__(self, draft: SkillDraft, ctx: LintContext) -> None:
        self.draft = draft
        self.ctx = ctx
        self.issues: list[LintIssue] = []
        self.declared = {p.name for p in draft.parameters}
        self.steps = {s.id: s for s in draft.steps}
        self.waits = step_waits(draft.steps)

    def _add(self, level: LintLevel, message: str, step: SkillStep | None = None) -> None:
        self.issues.append(LintIssue(level=level, message=message, step=step.id if step else None))

    def error(self, message: str, step: SkillStep | None = None) -> None:
        self._add(LintLevel.ERROR, message, step)

    def warn(self, message: str, step: SkillStep | None = None) -> None:
        self._add(LintLevel.WARNING, message, step)

    def run(self) -> list[LintIssue]:
        self._header()
        if self.draft.kind is SkillKind.GUIDE:
            self._guide()
            return self.issues
        if not self.draft.steps:
            self.error("It needs at least one step.")
            return self.issues
        self._order()
        if self.draft.steps[-1].checkpoint:
            self.warn("It is the last step, so there is nothing to wait before.", self.draft.steps[-1])
        for step in self.draft.steps:
            for problem in placeholders.problems(
                [step.say, step.expects, step.checkpoint, step.arguments], self.declared
            ):
                self.error(problem, step)
            if step.do is None:
                self._worded(step)
            else:
                self._fixed(step, step.do)
        return self.issues

    def _header(self) -> None:
        draft = self.draft
        if len(draft.description.strip()) < MIN_DESCRIPTION_CHARS:
            self.warn("Say in the description what this skill does and when to use it.")
        if len(draft.body) > self.ctx.max_body_chars:
            self.error(f"The guidance is {len(draft.body)} characters long; at most {self.ctx.max_body_chars} fit.")
        if len(self.declared) != len(draft.parameters):
            self.error("Two parameters have the same name.")
        reserved = self.declared & placeholders.DATES
        if reserved:
            self.error(f"{', '.join(sorted(reserved))} cannot be a parameter name: it already means a date.")
        for phrase in draft.triggers:
            problem = phrase_problem(phrase)
            if problem:
                self.error(problem)
        text = draft.model_dump_json(by_alias=True)
        if any(pattern.search(text) for pattern, _tag in SECRET_PATTERNS):
            self.error("This looks like it holds a password, key or token. A skill must not contain secrets.")

    def _guide(self) -> None:
        if not self.draft.body.strip():
            self.error("Write the guidance: it is all a guide has.")
        if self.draft.steps or self.draft.parameters:
            self.error("A guide has no steps and no values to fill in; those belong to a process.")

    def _order(self) -> None:
        if len(self.steps) != len(self.draft.steps):
            self.error("Two steps have the same id.")
            return
        for step in self.draft.steps:
            for other in self.waits[step.id]:
                if other not in self.steps:
                    self.error(f"It waits for {other!r}, which is not a step.", step)
            if step.id in _closure(step.id, self.waits):
                self.error("It waits for itself, directly or through other steps.", step)

    def _worded(self, step: SkillStep) -> None:
        if not step.say.strip():
            self.error("A step needs words (say) or a fixed call (do).", step)
        if step.arguments:
            self.error("`with` belongs to a fixed step: name the capability in `do`.", step)

    def _fixed(self, step: SkillStep, capability: str) -> None:
        if capability.startswith(FORBIDDEN_PREFIXES) or capability == CONTINUE_CAPABILITY_ID:
            self.error(f"A skill cannot use {capability}.", step)
            return
        references = self._references(step, capability)
        entry = self.ctx.offered.get(capability)
        if entry is None:
            if self.ctx.is_known(capability):
                self.warn(f"{capability} is not available right now (switched off, or its device is offline).", step)
            else:
                hint = did_you_mean(capability, self.ctx.offered)
                self.error(f"There is no capability {capability!r}. {hint}".strip(), step)
            return
        schema = dict(entry.get("parameters") or {})
        unknown = sorted(set(step.arguments) - set(schema.get("properties") or {}))
        if unknown and schema.get("properties"):
            self.warn(f"{capability} has no parameter {', '.join(unknown)}.", step)
        open_values = references | {
            name for name, value in step.arguments.items() if "{{" in str(value)
        }  # known only when the step runs
        literal = {name: value for name, value in step.arguments.items() if name not in open_values}
        problem = literal_parameter_problem(capability, literal, schema, given=open_values)
        if problem:
            self.error(problem, step)

    def _references(self, step: SkillStep, capability: str) -> set[str]:
        """The parameters read from an earlier step (``$ref``), each checked."""
        try:
            refs = find_refs(step.arguments)
        except RefError as exc:
            self.error(str(exc), step)
            return set()
        if refs and not self.ctx.references_enabled:
            self.error("Reading a value from an earlier step is switched off on this server (task references).", step)
        for parameter, ref in refs.items():
            source = self.steps.get(ref.task)
            if source is None or ref.task not in _closure(step.id, self.waits):
                self.error(f"{parameter!r} reads {ref.task!r}, which is not a step before this one.", step)
            elif source.do is None:
                self.error(f"{parameter!r} reads {ref.task!r}: only the result of a fixed step can be read.", step)
            denied = ref_denied(capability, parameter, lenient_server_file=True)
            if denied:
                self.error(denied, step)
        return set(refs)


def lint(draft: SkillDraft, ctx: LintContext) -> list[LintIssue]:
    """Everything wrong or doubtful about a draft."""
    return _Linter(draft, ctx).run()


def errors(issues: list[LintIssue]) -> list[LintIssue]:
    """The findings that refuse a save."""
    return [i for i in issues if i.level is LintLevel.ERROR]
