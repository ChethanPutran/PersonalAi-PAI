"""Explore, then act: the rules of looking around step by step (design PAI-ORCH-038).

When a step that only reads failed because of its own call (a wrong path, a folder read as a file), or a command ended with
an error, guessing once more is not much better than the first guess. Exploring lets a model look, read the result and choose the next look, with tools
that can change nothing; whatever has to be done afterwards is an ordinary checked plan made from what was found.

Pure functions and models here: no I/O and no model call. ``orchestration/explore_flow.py`` runs the loop.
"""

from __future__ import annotations

import json
import posixpath
import re
from collections.abc import Iterable, Mapping
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from pai.common.enums.permission import Origin, RiskLevel
from pai.planning.capability_select import select_capabilities
from pai.planning.recovery import REPLANNABLE, command_failed, failed_steps, failure_class_of
from pai.planning.stage_first import only_reads
from pai.security.risk.registry import classify_risk
from pai.tasks.failure import FailureClass

MAX_PARALLEL_LOOKS = 3
MAX_TOOLS_SHOWN = 15
MAX_NOTE_CHARS = 1500
MAX_QUESTION_CHARS = 300
MAX_TITLE_CHARS = 60
MAX_BAD_REPLIES = 2  # unusable answers in a row before the loop gives up
EXPLORE_STAGE = 50  # keeps the looks' runtime tasks apart from stages (1..4) and replacements (101..)
#: Name recorded in ``tainted_inputs`` of a look: its values were chosen after reading results.
EXPLORE_TAINT_PARAM = "explore"
#: A person has to be there to answer an approval, so nothing that runs unattended explores.
ATTENDED = frozenset({Origin.USER_DIRECT, Origin.VOICE})
#: Opening something that is not there did nothing, so finding it first is safe. Opening it again asks again.
_OPENING = frozenset({"app.open"})
_TOO_RISKY = frozenset({RiskLevel.HIGH, RiskLevel.CRITICAL})


class ExploreEnd(StrEnum):
    """How the model ended the exploration."""

    ANSWERED = "answered"  # the findings answer the request: reply, no plan
    NEEDS_ACTION = "needs_action"  # something must still be done: plan it from the findings
    NEEDS_USER = "needs_user"  # only the user can say
    GAVE_UP = "gave_up"  # nothing useful was found


class ExploreStop(StrEnum):
    """Why the code, not the model, ended the exploration."""

    LIMIT = "limit"  # steps, time or tokens used up
    DENIED = "denied"  # a permission or the user said no: never worked around
    DEVICE_LOST = "device_lost"
    UNUSABLE = "unusable"  # the model failed or answered nothing usable
    CANCELLED = "cancelled"


class ExploreLimits(BaseModel):
    """Budgets of one exploration (``orchestration.explore_*``)."""

    model_config = ConfigDict(frozen=True)

    max_steps: int = Field(default=8, ge=1)
    max_seconds: float = Field(default=60.0, gt=0)  # working time: waiting for the user's approval is not counted
    max_prompt_tokens: int = Field(default=60_000, ge=1)  # estimated, over all calls of one exploration


class Look(BaseModel):
    """One read-only call the model asks for. ``args`` comes last, here and in the prompt: a small model closes the
    object after it, and lost a bracket when other fields followed."""

    model_config = ConfigDict(extra="ignore")

    tool: str = Field(min_length=1)
    device: str | None = None
    title: str = ""
    args: dict[str, Any] = Field(default_factory=dict)

    @field_validator("args", mode="before")
    @classmethod
    def _no_args(cls, value: Any) -> Any:
        return {} if value is None else value

    @field_validator("title", mode="before")
    @classmethod
    def _one_line(cls, value: Any) -> str:
        return " ".join(str(value or "").split())[:MAX_TITLE_CHARS]

    def placed(self, declared: Iterable[str]) -> Look:
        """The look with ``device`` / ``title`` the model wrote inside ``args`` moved back out, unless the tool has a
        parameter of that name."""
        stray = {k: self.args[k] for k in ("device", "title") if k in self.args and k not in set(declared)}
        if not stray:
            return self
        args = {k: v for k, v in self.args.items() if k not in stray}
        return Look.model_validate(
            {
                "tool": self.tool,
                "device": self.device or str(stray.get("device") or "") or None,
                "title": self.title or stray.get("title"),
                "args": args,
            }
        )


class ExploreReply(BaseModel):
    """One answer of the model: looks to run, a search for more tools, or the end."""

    model_config = ConfigDict(extra="ignore")

    looks: list[Look] = Field(default_factory=list)
    find_tools: str | None = None
    finish: ExploreEnd | None = None
    note: str = ""
    question: str = ""


class ExploreOutcome(BaseModel):
    """What an exploration came to. ``results`` are the evidence; ``note`` is the model's own words, untrusted."""

    end: ExploreEnd
    stopped_by: ExploreStop | None = None
    note: str = ""
    question: str = ""
    results: list[dict[str, Any]] = Field(default_factory=list)  # successful looks, as the scheduler reports results
    did_not_work: list[str] = Field(default_factory=list)
    steps: int = 0

    @property
    def should_act(self) -> bool:
        """Plan the rest: the model said so, or a search that had found something ended early (never after a refusal)."""
        early = self.stopped_by in (ExploreStop.LIMIT, ExploreStop.UNUSABLE)
        return self.end is ExploreEnd.NEEDS_ACTION or (early and bool(self.results))


class ExploreReplyError(ValueError):
    """The model's answer is not one of the shapes above. The text is shown to the model."""


def first_json_object(text: str) -> Any:
    """The first JSON object in a model's answer, without its thinking. ``ValueError`` says what is wrong with it."""
    cleaned = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S | re.I)
    start = cleaned.find("{")
    if start < 0:
        raise ValueError("no JSON object in the answer")
    try:
        data, _ = json.JSONDecoder().raw_decode(cleaned[start:])
    except ValueError as err:
        raise ValueError(f"not valid JSON: {err}") from err
    return data


def parse_explore_reply(text: str) -> ExploreReply:
    """The model's answer, checked. Raises ``ExploreReplyError`` in words the model can act on."""
    try:
        reply = ExploreReply.model_validate(first_json_object(text))
    except ValidationError as err:
        raise ExploreReplyError("; ".join(f"{e['loc']}: {e['msg']}" for e in err.errors()[:3])) from err
    except ValueError as err:
        raise ExploreReplyError(str(err)) from err
    if sum((bool(reply.looks), bool(reply.find_tools), reply.finish is not None)) != 1:
        raise ExploreReplyError('give exactly one of "looks", "find_tools" or "finish"')
    if len(reply.looks) > MAX_PARALLEL_LOOKS:
        raise ExploreReplyError(f"at most {MAX_PARALLEL_LOOKS} looks at once")
    if reply.finish is ExploreEnd.NEEDS_USER and not reply.question.strip():
        raise ExploreReplyError('"needs_user" needs a "question"')
    return reply


def may_look(capability: str) -> bool:
    """May exploring use this capability? Only one that reads and is below HIGH risk. Checked when tools are offered and
    again on every call; one that asks for approval is allowed, and asks."""
    return only_reads(capability) and classify_risk(capability) not in _TOO_RISKY


def may_explore(result: Mapping[str, Any], origin: Origin | None) -> bool:
    """Is this failure one to explore? A person is there, and every failed step either only reads and failed because of
    its own call (never a denial, a timeout or a lost device), or is a command that ran and ended with an error, or tried
    to open something that is not there. Any other failed action is not looked into. Looking runs no command and opens
    nothing: a corrected step is a new one, which asks."""
    failed = failed_steps(result)
    if origin not in ATTENDED or not failed:
        return False
    return all(
        command_failed(f)
        or (failure_class_of(f) in REPLANNABLE and may_look(str(f.get("capability") or "")))
        or (f.get("capability") in _OPENING and failure_class_of(f) is FailureClass.MISSING_DEPENDENCY)
        for f in failed
    )


def tools_to_show(
    goal: str, allowed: Mapping[str, Mapping[str, Any]], *, first: Iterable[str] = (), limit: int = MAX_TOOLS_SHOWN
) -> list[str]:
    """At most ``limit`` tools: the families of the steps that failed, then those whose words fit the goal, then the rest."""
    families = {c.split(".", 1)[0] for c in first}
    scores = select_capabilities(goal, allowed, min_total=0).scores or {}
    return sorted(allowed, key=lambda c: (c.split(".", 1)[0] not in families, -scores.get(c, 0.0), c))[:limit]


# ── one question per folder (design 5.9) ──────────────────────────────────────────────────────────────────────────

#: File tools whose every path is in these parameters, so code can tell that a call stays inside a folder.
_FOLDER_LOOKS: dict[str, tuple[str, ...]] = {
    "files.list": ("path",),
    "files.stat": ("path",),
    "files.read": ("path",),
    "files.read_many": ("paths",),
    "files.grep": ("path",),
    "files.hash": ("path",),
    "files.count": ("path",),
    "files.grep_groups": ("path",),
    "files.du": ("path",),
    "files.diff": ("path", "other"),
}
_QUOTED_PATH = re.compile(r"""(["'`])(/[^"'`\n]+)\1""")
_BARE_PATH = re.compile(r"(?<![\w.~/:\"'`-])(/[^\s\"'`,;()<>|]+)")
_HOMES = frozenset({"home", "Users"})
_SYSTEM = frozenset({"etc", "proc", "sys", "dev", "root", "boot", "run", "var", "usr", "bin", "sbin", "lib"})
_HOME_DEPTH = 3  # /home/<user>/<folder>: a whole home folder is too much for one question
_OTHER_DEPTH = 2


def is_wide(folder: str) -> bool:
    """Too much to cover with one question: the disk, a home folder, a system folder."""
    parts = [p for p in folder.split("/") if p]
    if not parts or parts[0] in _SYSTEM:
        return True
    return len(parts) < (_HOME_DEPTH if parts[0] in _HOMES else _OTHER_DEPTH)


def folders_named(message: str) -> list[str]:
    """Absolute folders (or files) the user wrote in their own message, without the ones too wide to cover."""
    found = [m.group(2) for m in _QUOTED_PATH.finditer(message or "")]
    found += [m.group(1).rstrip(".:!?") for m in _BARE_PATH.finditer(message or "")]
    clean = (posixpath.normpath(p) for p in found if ".." not in p.split("/"))
    return [p for p in dict.fromkeys(clean) if not is_wide(p)]


def path_parameters(capability: str) -> tuple[str, ...]:
    """The parameters that hold every path this file tool reads; empty for any other tool."""
    return _FOLDER_LOOKS.get(capability, ())


def paths_of_look(capability: str, params: Mapping[str, Any]) -> list[str] | None:
    """Every path this call reads, or None: no file tool, or a path code cannot judge (relative, with ``..``)."""
    paths: list[Any] = []
    for key in path_parameters(capability):
        value = params.get(key)
        paths.extend(value if isinstance(value, list) else [value])
    if not paths or not all(isinstance(p, str) and p.startswith("/") and ".." not in p.split("/") for p in paths):
        return None
    return [posixpath.normpath(p) for p in paths]


def folder_of_look(capability: str, params: Mapping[str, Any], folders: Iterable[str]) -> str | None:
    """The named folder this call stays inside with every path it has, or None."""
    normal = paths_of_look(capability, params)
    if normal is None:
        return None
    return next((f for f in folders if all(p == f or p.startswith(f"{f}/") for p in normal)), None)


def folder_question(folder: str, device: str) -> str:
    """What the approval of the first look in a named folder says: approving it covers the folder for this request."""
    return (
        f"PAI wants to look in {folder} on {device} to finish this request. If you approve, it may read anything in that "
        "folder until this request ends. It cannot change anything there."
    )
