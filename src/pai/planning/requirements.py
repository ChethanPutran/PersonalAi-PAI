"""What the user asked for, as typed requirements, and how a plan covers them (PAI-ORCH-035).

A requirement is one thing a request asked for ("find the newest PDF", "save the hash to my notes"). The outcome check
(``pai.orchestration.outcome_check``) judges each requirement against the evidence the steps left behind.

Without a checklist, every tool step of the plan is an IMPLICIT requirement covered by that step alone (phase A,
``outcome_check.implicit_requirements``). Phase C (design section 4.1) adds the checklist written from the goal:

- ``is_single_part``: a code rule (no model) that a goal with one action and no conjunction needs no checklist. It is
  deliberately conservative: when in doubt the goal is multi-part (that costs a small call, never correctness).
- ``parse_checklist``: the small model's answer (``planning.requirements`` prompt, asked by ``planning/checklist.py``)
  parsed STRICTLY into ``Requirement`` records; anything outside the schema refuses the whole checklist, and the plan
  goes on exactly as without one.
- ``map_requirements``: which plan steps cover which requirement (the step's own ``covers``, else the steps whose
  capability can do that kind), with the three mapping checks (covered, order, named file). Its issues are corrections
  for the planner; they never reject a plan.

Pure functions here: no I/O and no model. Nothing in a checklist ever becomes a capability, a parameter or an approval.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from pai.planning.models import TaskSpec
from pai.planning.stage_first import PROBE_CAPABILITY_IDS
from pai.planning.staging import CONTINUE_CAPABILITY_ID


class RequirementKind(StrEnum):
    """What kind of thing a requirement asks for; it decides which evidence counts."""

    FIND = "find"  # locate / select something ("the newest PDF")
    READ = "read"  # obtain content or a value ("its size", "the page")
    TRANSFORM = "transform"  # compute or compose from results ("hash it", "summarize")
    CHANGE = "change"  # a side effect ("save", "send", "delete", "create a note")
    TELL = "tell"  # an answer shown to the user


class Requirement(BaseModel):
    """One thing the user asked for. ``steps`` are the plan steps that cover it (implicit: the one step itself)."""

    model_config = ConfigDict(frozen=True)

    id: str
    kind: RequirementKind
    text: str  # short; for an implicit requirement the capability id of its step
    target: str | None = None  # the object it applies to, if the user named one
    depends_on: list[str] = Field(default_factory=list)
    steps: list[str] = Field(default_factory=list)
    implicit: bool = False  # derived from the plan's own steps, not from the user's words
    # Covered only by the reply (a TELL, or a TRANSFORM the reply composes): no tool step leaves evidence for it.
    answered_in_reply: bool = False


# ---------------------------------------------------------------------------------------------- checklist limits

#: Where the checklist travels between the planner calls of one request (stage 2 reuses stage 1's checklist).
REQUIREMENTS_CONTEXT_KEY = "requirements"
#: Where a plan keeps its checklist and covering steps (the outcome check reads it after the last stage).
REQUIREMENTS_METADATA_KEY = "requirements"
#: The rendered checklist shown to the planner on a correction (built by code, boundary tokens escaped).
REQUIREMENTS_BLOCK_CONTEXT_KEY = "requirements_block"
MAX_REQUIREMENTS = 8
MAX_REQUIREMENT_TEXT_CHARS = 120
MAX_TARGET_CHARS = 80
REQUIREMENT_ID_PATTERN = r"^r[1-9][0-9]?$"
_REQUIREMENT_ID = re.compile(REQUIREMENT_ID_PATTERN)
COVERS_METADATA_KEY = "covers"
_MAX_REF_DEPTH = 8


class ChecklistError(ValueError):
    """The model's checklist is not exactly the expected shape; the request goes on without a checklist."""


class ChecklistSource(StrEnum):
    """Where a request's checklist came from (the trace's ``requirements`` attribute)."""

    MODEL = "model"  # the small model call, for a multi-part goal
    CARRIED = "carried"  # an earlier stage of the same request made it


class SkipReason(StrEnum):
    """Why a request has no checklist (the trace's ``requirements: skipped:<reason>``)."""

    SINGLE_PART = "single_part"  # the code rule: one action, no conjunction (no model call)
    NOT_PLANNING_A_GOAL = "not_a_goal"  # an outline step, a replacement after a failure: not the user's whole goal
    TIMEOUT = "timeout"
    ERROR = "error"
    UNPARSABLE = "unparsable"
    NO_MODEL = "no_model"


# ------------------------------------------------------------------------------------------ the single-part rule

# Any of these means "more than one part": a conjunction or sequencing word, a clause separator, two questions.
_MULTI_PART = re.compile(
    r"\b(?:and|then|also|plus|after|afterwards|before|while|as well)\b|[,;&\n+]",
    re.IGNORECASE,
)
_WORD = re.compile(r"[a-z]+")
#: Verbs that name an action. Two of them in a goal = multi-part. Deliberately broad: a false "multi-part" costs one
#: small model call; a false "single-part" only means no checklist (the plan is checked as without phase C).
ACTION_VERBS = frozenset(
    {
        "add", "analyse", "analyze", "archive", "ask", "book", "calculate", "call", "capture", "change", "check",
        "close", "compare", "compress", "compute", "convert", "copy", "count", "create", "delete", "describe",
        "download", "draft", "edit", "email", "export", "extract", "fetch", "fill", "find", "forward", "generate",
        "get", "grep", "hash", "index", "install", "kill", "launch", "list", "locate", "look", "make", "message",
        "move", "note", "notify", "open", "pick", "play", "post", "print", "read", "record", "remind", "remove",
        "rename", "reply", "restart", "run", "save", "scan", "schedule", "search", "select", "send", "set", "share",
        "show", "start", "stop", "store", "summarise", "summarize", "take", "tell", "translate", "transfer", "update",
        "upload", "watch", "write", "zip",
    }
)  # fmt: skip


def _has_two_questions(text: str) -> bool:
    """True when two question marks enclose some text. A string check, not a regex: ``\\?.*\\S.*\\?`` is polynomial
    on long input made of ``?`` and ``!`` (CodeQL)."""
    first, last = text.find("?"), text.rfind("?")
    return first != last and bool(text[first + 1 : last].strip())


def is_single_part(goal: str) -> bool:
    """True when the goal is clearly ONE request (one action word at most, no conjunction, separator or second
    question): its checklist is the plan itself and no model call is made."""
    text = " ".join((goal or "").split()).lower()
    if not text or _MULTI_PART.search(text) or _has_two_questions(text):
        return False
    return sum(1 for word in _WORD.findall(text) if word in ACTION_VERBS) <= 1


# ------------------------------------------------------------------------------------------------- parsing

_THINK = re.compile(r"<think>.*?</think>", re.S | re.I)
_FENCE = re.compile(r"^```(?:json)?|```$", re.M)


class _ChecklistItem(BaseModel):
    """One requirement exactly as the model must write it (anything else refuses the checklist)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=REQUIREMENT_ID_PATTERN)
    kind: RequirementKind
    text: str = Field(min_length=1, max_length=MAX_REQUIREMENT_TEXT_CHARS)
    target: str | None = Field(default=None, max_length=MAX_TARGET_CHARS)
    depends_on: list[str] = Field(default_factory=list, max_length=MAX_REQUIREMENTS)


class _ChecklistAnswer(BaseModel):
    """The whole answer: one object with the requirement list, nothing else."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    requirements: list[_ChecklistItem] = Field(min_length=1, max_length=MAX_REQUIREMENTS)


def checklist_json_schema() -> dict[str, Any]:
    """The answer's JSON schema, sent as constrained decoding where the provider supports it."""
    item = {
        "type": "object",
        "properties": {
            "id": {"type": "string", "pattern": REQUIREMENT_ID_PATTERN},
            "kind": {"enum": [k.value for k in RequirementKind]},
            "text": {"type": "string", "minLength": 1, "maxLength": MAX_REQUIREMENT_TEXT_CHARS},
            "target": {"type": ["string", "null"], "maxLength": MAX_TARGET_CHARS},
            "depends_on": {
                "type": "array",
                "items": {"type": "string", "pattern": REQUIREMENT_ID_PATTERN},
                "maxItems": MAX_REQUIREMENTS,
            },
        },
        "required": ["id", "kind", "text", "depends_on"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {"requirements": {"type": "array", "items": item, "minItems": 1, "maxItems": MAX_REQUIREMENTS}},
        "required": ["requirements"],
        "additionalProperties": False,
    }


def _one_line(text: str) -> str:
    return " ".join(text.split())


def extract_json_object(answer: str) -> str:
    """The ``{...}`` text of a model answer (think blocks and code fences dropped). Raises ``ChecklistError`` when the
    answer holds no object. Shared by every small-model check of PAI-ORCH-035 (checklist, plan check, outcome judge)."""
    cleaned = _FENCE.sub("", _THINK.sub("", answer or "")).strip()
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start < 0 or end <= start:
        raise ChecklistError("no JSON object in the answer")
    return cleaned[start : end + 1]


def parse_checklist(answer: str) -> list[Requirement]:
    """The model's checklist as ``Requirement`` records.

    Raises ``ChecklistError`` for anything outside the schema: not one JSON object, an unknown key or kind, a bad or
    repeated id, too many items, a text that is empty or too long, a dependency on an id that is not an EARLIER
    requirement."""
    try:
        parsed = _ChecklistAnswer.model_validate(json.loads(extract_json_object(answer)))
    except (ValueError, ValidationError) as err:
        raise ChecklistError(f"not a checklist ({err.__class__.__name__})") from err
    seen: list[str] = []
    out: list[Requirement] = []
    for item in parsed.requirements:
        if item.id in seen:
            raise ChecklistError(f"requirement id {item.id} is repeated")
        if any(dep not in seen for dep in item.depends_on):
            raise ChecklistError(f"requirement {item.id} depends on an id that is not an earlier requirement")
        text = _one_line(item.text)
        if not text:
            raise ChecklistError(f"requirement {item.id} has no text")
        target = _one_line(item.target) if item.target else ""
        seen.append(item.id)
        out.append(
            Requirement(
                id=item.id,
                kind=item.kind,
                text=text,
                target=target or None,
                depends_on=list(dict.fromkeys(item.depends_on)),
            )
        )
    return out


def parse_covers(value: Any) -> list[str]:
    """A plan step's ``covers`` as written by the planner: requirement ids only, each once (anything else dropped)."""
    if not isinstance(value, list):
        return []
    ids = [v.strip() for v in value if isinstance(v, str) and _REQUIREMENT_ID.match(v.strip())]
    return list(dict.fromkeys(ids))[:MAX_REQUIREMENTS]


# ------------------------------------------------------------------------------------------ the checklist block

_KIND_WORDS: dict[RequirementKind, str] = {
    RequirementKind.FIND: "find or choose something",
    RequirementKind.READ: "get content or a value",
    RequirementKind.TRANSFORM: "compute or compose something from results",
    RequirementKind.CHANGE: "change something: save, send, create, delete, set",
    RequirementKind.TELL: "tell the user something",
}


def render_checklist(requirements: Sequence[Requirement]) -> str:
    """The checklist for the planner prompt: one line per requirement. The texts are the user's words as a small model
    restated them, so the caller escapes boundary tokens and the prompt shows the block as DATA."""
    lines = []
    for r in requirements:
        extra = []
        if r.target:
            extra.append(f"target: {r.target}")
        if r.depends_on:
            extra.append("after " + ", ".join(r.depends_on))
        tail = f" ({'; '.join(extra)})" if extra else ""
        lines.append(f"- {r.id} [{r.kind.value}] {r.text}{tail}")
    return "\n".join(lines)


# ------------------------------------------------------------------------------------------- mapping to steps


class StepRole(StrEnum):
    """What a plan step can do for a requirement (from the capability's metadata, never from the goal's words)."""

    TOOL = "tool"  # any capability step: it finds, reads or computes something
    WRITER = "writer"  # a capability step that may change something (not on the read-only allow-list)
    REPLY = "reply"  # the final reply (chat.reply): it tells and may compose


#: Which steps can do which kind of requirement (design 4.1). A CHANGE needs a step that is not a known read-only
#: one: the read-only allow-list is the one the stage-first probes use (``stage_first.PROBE_CAPABILITY_IDS``), so an
#: unknown or new capability counts as a possible writer. The check can therefore miss a gap, never invent one.
REQUIREMENT_CAPABILITY_KINDS: dict[RequirementKind, frozenset[StepRole]] = {
    RequirementKind.FIND: frozenset({StepRole.TOOL}),
    RequirementKind.READ: frozenset({StepRole.TOOL}),
    RequirementKind.TRANSFORM: frozenset({StepRole.TOOL, StepRole.REPLY}),
    RequirementKind.CHANGE: frozenset({StepRole.WRITER}),
    RequirementKind.TELL: frozenset({StepRole.REPLY}),
}
REPLY_CAPABILITY_ID = "chat.reply"
#: Parameter names that hold the file a step works on: a file the user named must appear in one of them.
PATH_PARAMETER_NAMES = frozenset(
    {"path", "paths", "file", "files", "file_path", "filename", "source", "src", "destination", "dest", "target_path"}
)
_FILE_LIKE = re.compile(r"(?:^|[\\/])[^\\/\s]+\.[a-z0-9]{1,8}$", re.IGNORECASE)


class MappingIssue(StrEnum):
    """The mapping checks; each code starts its message (the trace and the correction say which check)."""

    UNCOVERED = "requirement_uncovered"
    ORDER = "requirement_order"
    TARGET = "requirement_target"


def step_roles(capability: str | None) -> frozenset[StepRole]:
    """The roles of a step with this capability (empty for questions, the staging marker and other chat steps)."""
    cap = capability or ""
    if cap == REPLY_CAPABILITY_ID:
        return frozenset({StepRole.REPLY})
    if not cap or cap.startswith("chat.") or cap == CONTINUE_CAPABILITY_ID:
        return frozenset()
    if cap in PROBE_CAPABILITY_IDS:
        return frozenset({StepRole.TOOL})
    return frozenset({StepRole.TOOL, StepRole.WRITER})


def step_covers(task: TaskSpec) -> list[str]:
    """The requirement ids the planner said this step covers (kept in the step's metadata by the decomposer)."""
    return parse_covers((task.metadata or {}).get(COVERS_METADATA_KEY))


def _ref_tasks(value: Any, depth: int = 0) -> set[str]:
    """The step ids a parameter value references (``{"$ref": {"task": ...}}`` anywhere inside it)."""
    if depth > _MAX_REF_DEPTH:
        return set()
    found: set[str] = set()
    if isinstance(value, Mapping):
        body = value.get("$ref")
        if isinstance(body, Mapping) and isinstance(body.get("task"), str):
            found.add(str(body["task"]))
        for item in value.values():
            found |= _ref_tasks(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            found |= _ref_tasks(item, depth + 1)
    return found


def _ancestors(tasks: Sequence[TaskSpec]) -> dict[str, set[str]]:
    """step id -> every step it waits for, directly or through others (``depends_on`` and references)."""
    direct = {t.id: set(t.depends_on) | _ref_tasks(t.parameters) for t in tasks}
    out: dict[str, set[str]] = {}
    for start in direct:
        seen: set[str] = set()
        todo = list(direct[start])
        while todo:
            step = todo.pop()
            if step in seen or step == start:
                continue
            seen.add(step)
            todo.extend(direct.get(step, ()))
        out[start] = seen
    return out


def _literal_paths(task: TaskSpec) -> list[str]:
    """The literal (not referenced) values of a step's path parameters, case-folded."""
    values: list[str] = []
    for key, value in (task.parameters or {}).items():
        if key not in PATH_PARAMETER_NAMES:
            continue
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, str) and item.strip():
                values.append(item.strip().casefold())
    return values


def _file_name(target: str | None) -> str | None:
    """The basename of a target that names a file ("report.pdf", "~/x/notes.txt"); None for anything else."""
    if not target or not _FILE_LIKE.search(target.strip()):
        return None
    return re.split(r"[\\/]", target.strip())[-1].casefold()


def step_label(task_id: str, stage: int) -> str:
    """The step's label in results and requirements: a later stage's step is ``s<stage>_<id>`` (stage references)."""
    return f"s{stage}_{task_id}" if stage > 1 else task_id


class RequirementMapping(BaseModel):
    """The checklist with each requirement's covering steps filled in, and the mapping issues."""

    model_config = ConfigDict(frozen=True)

    requirements: list[Requirement]
    issues: list[str] = Field(default_factory=list)
    uncovered: list[str] = Field(default_factory=list)  # covered by no step so far (carried to the outcome check)


def _uncovered_issue(req: Requirement) -> str:
    return (
        f"{MappingIssue.UNCOVERED.value}: requirement {req.id} ({_KIND_WORDS[req.kind]}) is done by no step: add the "
        f'step that does it and give that step "covers": ["{req.id}"] (the parts are listed under WHAT THE USER '
        "ASKED FOR)"
    )


def _cover_of(
    req: Requirement, tasks: Sequence[TaskSpec], roles: Mapping[str, frozenset[StepRole]]
) -> tuple[list[TaskSpec], str | None]:
    """The steps that cover ``req`` and, when the user's file is not used by any step that has a path, the issue."""
    able = [t for t in tasks if roles[t.id] & REQUIREMENT_CAPABILITY_KINDS[req.kind]]
    declared = [t for t in able if req.id in step_covers(t)]
    cover = declared or able
    file_name = _file_name(req.target)
    tools = [t for t in cover if StepRole.TOOL in roles[t.id]]
    if not file_name or not tools:
        return cover, None
    named = [t for t in tools if any(file_name in p for p in _literal_paths(t))]
    if named:
        return [*named, *(t for t in cover if StepRole.REPLY in roles[t.id])], None
    if any(_literal_paths(t) for t in tools):
        return cover, (
            f"{MappingIssue.TARGET.value}: requirement {req.id} names a file, but no step's path uses it: work on the "
            "file the user named"
        )
    return cover, None  # the file comes from a reference (a listing chose it): nothing to compare


def map_requirements(
    requirements: Sequence[Requirement], tasks: Sequence[TaskSpec], *, stage: int = 1
) -> RequirementMapping:
    """Which steps of ``tasks`` cover each requirement, and what does not hold.

    A requirement is covered by the steps that name it in ``covers`` and can do its kind; when no step names it, by
    every step that can do its kind (narrowed to the steps whose path names the user's file, when the user named one).
    Steps of earlier stages (``Requirement.steps`` as carried) keep counting. A plan that ends with ``plan.continue``
    is checked only for what it covers: the rest is left for the next stage. Issue messages carry ids, kinds and
    fixed words only, never the requirement's text: they reach the planner as trusted corrections."""
    staged = any(t.capability == CONTINUE_CAPABILITY_ID for t in tasks)
    roles = {t.id: step_roles(t.capability) for t in tasks}
    ancestors = _ancestors(tasks)
    has_reply = any(StepRole.REPLY in r for r in roles.values())
    covers_now: dict[str, list[TaskSpec]] = {}
    issues: list[str] = []
    for req in requirements:
        cover, target_issue = _cover_of(req, tasks, roles)
        covers_now[req.id] = cover
        if target_issue:
            issues.append(target_issue)
        if not cover and not req.steps and not staged:
            issues.append(_uncovered_issue(req))
    earlier = {r.id for r in requirements if r.steps}
    for req in requirements:
        mine = [t for t in covers_now[req.id] if StepRole.TOOL in roles[t.id]]
        for dep in req.depends_on:
            theirs = [t for t in covers_now.get(dep, []) if StepRole.TOOL in roles[t.id]]
            if not mine or not theirs or dep in earlier:
                continue  # done by the reply, not done here, or done by an earlier stage: nothing to order
            if not any(m.id == d.id or d.id in ancestors.get(m.id, set()) for m in mine for d in theirs):
                issues.append(
                    f"{MappingIssue.ORDER.value}: requirement {req.id} needs what {dep} gives, but no step doing "
                    f'{req.id} waits for a step doing {dep}: add "depends_on" (or a reference) to that step'
                )
    out: list[Requirement] = []
    uncovered: list[str] = []
    for req in requirements:
        cover = covers_now[req.id]
        labels = [step_label(t.id, stage) for t in cover if StepRole.TOOL in roles[t.id]]
        steps = list(dict.fromkeys([*req.steps, *labels]))
        in_reply = not steps and (has_reply and any(StepRole.REPLY in roles[t.id] for t in cover))
        if not steps and not in_reply:
            uncovered.append(req.id)
        out.append(req.model_copy(update={"steps": steps, "answered_in_reply": in_reply}))
    return RequirementMapping(requirements=out, issues=list(dict.fromkeys(issues)), uncovered=uncovered)


def requirements_record(mapping: RequirementMapping, *, source: ChecklistSource) -> dict[str, Any]:
    """What is kept on the plan and carried to the next stage: the requirements with their steps, what is uncovered."""
    return {
        "source": source.value,
        "items": [r.model_dump(mode="json") for r in mapping.requirements],
        "uncovered": list(mapping.uncovered),
    }


def requirements_from_record(record: Any) -> list[Requirement] | None:
    """The checklist kept on a plan (``plan.metadata["requirements"]``) or in the planning context; None when there is
    none or it does not validate (a tampered or older record is never trusted)."""
    items = record.get("items") if isinstance(record, Mapping) else None
    if not isinstance(items, list) or not items or len(items) > MAX_REQUIREMENTS:
        return None
    try:
        return [Requirement.model_validate(i) for i in items]
    except ValidationError:
        return None


def checklist_view(requirements: Iterable[Requirement]) -> list[dict[str, Any]]:
    """Compact checklist for traces: ids, kinds, dependencies and steps (the text is the user's own words)."""
    return [
        {
            "id": r.id,
            "kind": r.kind.value,
            "text": r.text[:MAX_REQUIREMENT_TEXT_CHARS],
            **({"depends_on": r.depends_on} if r.depends_on else {}),
            "steps": r.steps,
            **({"answered_in_reply": True} if r.answered_in_reply else {}),
        }
        for r in requirements
    ]
