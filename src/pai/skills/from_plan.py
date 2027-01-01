"""A skill from a request that worked ("Save as skill"): built by code from the plans that ran, no model.

Each action becomes a fixed step and the links between steps stay links. What a later stage chose after reading earlier
results may hold text from a web page or a file, so it is never copied: such a value becomes a parameter the user gives
at every run, and such a title is left out. A request whose script worked something out becomes one step in the user's own
words. The result is a draft to review, like any other.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from pai.common.enums.skills import LintLevel
from pai.planning.references import ITEM_KEY, REF_KEY, Aggregator, RefError, find_refs
from pai.planning.stage_refs import stage_label
from pai.planning.strategies.outline import MAX_STEP_GOAL_CHARS, clip
from pai.skills.lint import FORBIDDEN_PREFIXES
from pai.skills.models import (
    MAX_DESCRIPTION_CHARS,
    MAX_NAME_CHARS,
    MAX_PARAMETERS,
    MAX_STEPS,
    LintIssue,
    SkillDraft,
    SkillParameter,
    SkillStep,
    slugify,
)

#: steps that talk to the user or mark a stage: a skill's run does this itself
_NOT_ACTIONS = ("chat.", "plan.")
_NAME_WORDS = 6
_COMPLETED = "completed"
_SUPERSEDED = "superseded"  # another version of the plan replaced it
_PLANNED_ANEW = (
    "What this request did depended on what it found, so it is kept in your words and planned anew at every run. "
    "Check that the words say everything: a skill does not know the chat they come from."
)
_NOT_NAME = re.compile(r"[^a-z0-9_]+")

PlanRow = Mapping[str, Any]


class NotASkillError(ValueError):
    """Why a request cannot become a skill, in words for the user."""


def acts(row: PlanRow) -> bool:
    """Whether a plan did something besides answering."""
    return any(not str(t.get("capability") or "").startswith(_NOT_ACTIONS) for t in row.get("tasks") or [])


@dataclass
class _Builder:
    goal: str
    steps: list[SkillStep] = field(default_factory=list)
    parameters: list[SkillParameter] = field(default_factory=list)
    issues: list[LintIssue] = field(default_factory=list)
    fixed: dict[str, str] = field(default_factory=dict)  # stage label of a task -> the id of its FIXED step

    def add(self, task: Mapping[str, Any], stage: int) -> None:
        capability = str(task.get("capability") or "")
        if capability.startswith(_NOT_ACTIONS):
            return
        if capability.startswith(FORBIDDEN_PREFIXES):
            raise NotASkillError(f"That request used {capability}, which a skill cannot do.")
        if len(self.steps) >= MAX_STEPS:
            raise NotASkillError(f"That request has more than {MAX_STEPS} steps, the most a skill can have.")
        step_id = f"step_{len(self.steps) + 1}"
        chosen_later = stage > 1  # planned after reading what earlier steps returned
        title = "" if chosen_later else clip(" ".join(str(task.get("name") or "").split()), MAX_STEP_GOAL_CHARS)
        arguments = self._arguments(dict(task.get("parameters") or {}), stage, step_id if chosen_later else None)
        if arguments is None:
            self.steps.append(SkillStep(id=step_id, say=title))
            self._warn(step_id, f"This step used {capability} in a way a fixed step cannot repeat. Say it in words.")
            return
        self.steps.append(SkillStep.model_validate({"id": step_id, "say": title, "do": capability, "with": arguments}))
        label = stage_label({"stage": stage, "spec_id": task.get("id")})
        if label:
            self.fixed[label] = step_id
        if task.get("preferred_device"):
            self._warn(step_id, "This ran on a chosen device. A skill picks one of your devices when it runs.")

    def _warn(self, step_id: str, message: str) -> None:
        self.issues.append(LintIssue(level=LintLevel.WARNING, message=message, step=step_id))

    def _arguments(self, values: dict[str, Any], stage: int, asks_for: str | None) -> dict[str, Any] | None:
        """The call's values with links to steps of the skill; None = it cannot be written as a fixed step."""
        text = json.dumps(values, default=str)
        if f'"{ITEM_KEY}"' in text or "{{" in text or f'"aggregate": "{Aggregator.COLLECT}"' in text:
            return None  # once per item, or text that would read as a placeholder
        try:
            refs = find_refs(values)
        except RefError:
            return None
        out: dict[str, Any] = {}
        asked: list[SkillParameter] = []
        for name, value in values.items():
            if name in refs:
                source = self.fixed.get(f"s{stage}_{refs[name].task}") or self.fixed.get(refs[name].task)
                if source is None:
                    return None
                out[name] = {REF_KEY: {**refs[name].to_dict()[REF_KEY], "task": source}}
            elif asks_for is None or value is None or isinstance(value, bool | int | float) or self._said(value):
                out[name] = value
            elif isinstance(value, str) and len(self.parameters) + len(asked) < MAX_PARAMETERS:
                parameter = SkillParameter(
                    name=self._free_name(name, asked), description=f"{name} for {asks_for}", required=True
                )
                asked.append(parameter)
                out[name] = f"{{{{ {parameter.name} }}}}"
            else:
                return None
        self.parameters += asked
        return out

    def _said(self, value: object) -> bool:
        """The user wrote this value in the request."""
        return isinstance(value, str) and bool(value.strip()) and value.strip().lower() in self.goal.lower()

    def _free_name(self, wanted: str, asked: list[SkillParameter]) -> str:
        base = _NOT_NAME.sub("_", wanted.lower()).strip("_0123456789")[:30] or "value"
        if base in ("today", "now"):
            base = f"{base}_value"
        used = {p.name for p in [*self.parameters, *asked]}
        name, number = base, 2
        while name in used:
            name, number = f"{base}_{number}", number + 1
        return name


def _worked_out(task: Mapping[str, Any]) -> bool:
    """Whether the script of the plan decided about this step or gave it a value (PAI-ORCH-042)."""
    script = task.get("script") or {}
    return bool(script.get("computed") or script.get("decided_by"))


def _in_words(goal: str) -> tuple[SkillStep, LintIssue]:
    """The request as one step. Fixed calls cannot repeat it: what it did depended on what it found."""
    if len(goal) > MAX_STEP_GOAL_CHARS:
        raise NotASkillError(
            f"That request decided things from its own results, so it has to be saved in your words, and a step has room "
            f"for {MAX_STEP_GOAL_CHARS} characters. Ask for it in fewer words first."
        )
    if "{{" in goal:
        raise NotASkillError("That request has {{ in it, which a skill would read as one of its own values.")
    step = SkillStep(id="step_1", say=goal)
    return step, LintIssue(level=LintLevel.WARNING, message=_PLANNED_ANEW, step=step.id)


def _in_order(tasks: list[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The tasks so that each comes after the ones it waits for, otherwise in the plan's order."""
    left, done, out = list(tasks), set[str](), list[Mapping[str, Any]]()
    ids = {str(t.get("id")) for t in tasks}
    while left:
        ready = next((t for t in left if {d for d in t.get("depends_on") or [] if d in ids} <= done), left[0])
        left.remove(ready)
        done.add(str(ready.get("id")))
        out.append(ready)
    return out


def draft_from_plans(rows: Iterable[PlanRow], *, name: str = "") -> tuple[SkillDraft, list[LintIssue]]:
    """The skill that repeats a request, from all its plans, and what the user should look at.

    ``NotASkillError`` when it did not fully work or cannot be repeated."""
    plans = sorted((r for r in rows if r.get("status") != _SUPERSEDED), key=lambda r: int(r.get("stage") or 1))
    if not any(acts(p) for p in plans):
        raise NotASkillError("There is no finished request here to save. Ask for something first.")
    outcomes = [p.get("outcome") or {} for p in plans]
    if any(p.get("status") != _COMPLETED for p in plans) or any(
        o.get("failed") or o.get("goal_met") == "false" for o in outcomes
    ):
        raise NotASkillError("Only a request that finished and worked can be saved as a skill.")
    if any((p.get("extra") or {}).get("tasks_truncated") for p in plans):
        raise NotASkillError("That request was too big to keep, so it cannot be saved as a skill.")
    goal = " ".join(str(plans[0].get("goal") or "").split())
    builder = _Builder(goal)
    if any(_worked_out(task) for plan in plans for task in plan.get("tasks") or []):
        step, issue = _in_words(goal)
        builder.steps, builder.issues = [step], [issue]
    else:
        for plan in plans:
            for task in _in_order(list(plan.get("tasks") or [])):
                builder.add(task, int(plan.get("stage") or 1))
    title = clip(name.strip() or " ".join(goal.split()[:_NAME_WORDS]).strip(" .,:;!?"), MAX_NAME_CHARS)
    draft = SkillDraft(
        name=title if slugify(title) else "My skill",
        description=clip(goal, MAX_DESCRIPTION_CHARS),
        parameters=builder.parameters,
        steps=builder.steps,
    )
    return draft, builder.issues
