"""What the user asked for, as typed requirements (PAI-ORCH-035).

A requirement is one thing a request asked for ("find the newest PDF", "save the hash to my notes"). The outcome check
(``pai.orchestration.outcome_check``) judges each requirement against the evidence the steps left behind.

Phase A builds no checklist: without one, every tool step of the plan is an IMPLICIT requirement covered by that step
alone (``implicit_requirements``). The checklist written from the goal, the ``covers`` field on steps and the mapping
checks are phase C (design section 4.1) and will produce the same ``Requirement`` records.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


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
    target: str | None = None  # the object it applies to, if the user named one (phase C)
    depends_on: list[str] = Field(default_factory=list)
    steps: list[str] = Field(default_factory=list)
    implicit: bool = False  # derived from the plan's own steps, not from the user's words
