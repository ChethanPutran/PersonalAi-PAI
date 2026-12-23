"""What a skill is: a header, guidance text and, for a procedure, ordered steps.

The same models read a built-in skill's files, a request body and a database row, so a skill has one shape everywhere.
A skill holds instructions only. It carries no authority: every action a run proposes is authorized, confirmed and
audited when it happens.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from pai.common.enums.skills import LintLevel, OnFailure, SkillKind, SkillRunStatus, SkillSource
from pai.planning.strategies.outline import MAX_STEP_EXPECTS_CHARS, MAX_STEP_GOAL_CHARS

MAX_STEPS = 20
MAX_PARAMETERS = 12
MAX_TRIGGERS = 10
MAX_REQUIRES = 10
MAX_NAME_CHARS = 80
MAX_DESCRIPTION_CHARS = 300
MAX_BODY_CHARS = 10_000  # the hard ceiling; the configured limit (``skills.max_body_chars``) is checked by the linter
MAX_PARAMETER_VALUE_CHARS = 200
MAX_CHECKPOINT_CHARS = 200
MIN_RUNS_TO_JUDGE = 3
SLUG_PATTERN = r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$"
NAME_PATTERN = r"^[a-z][a-z0-9_]{0,39}$"

#: a parameter's or a step's name, usable inside ``{{ }}`` and ``$ref``
Identifier = Annotated[str, StringConstraints(pattern=NAME_PATTERN)]
#: a value given for a parameter
ParameterValue = str | int | float | bool

_NOT_SLUG = re.compile(r"[^a-z0-9]+")


def slugify(name: str) -> str:
    """The short name a skill is started with: ``Weekly report`` -> ``weekly-report`` ("" when nothing is left)."""
    return _NOT_SLUG.sub("-", name.lower()).strip("-")[:64].strip("-")


class SkillParameter(BaseModel):
    """A value the user gives when starting the skill."""

    model_config = ConfigDict(extra="forbid")

    name: Identifier
    description: str = Field(default="", max_length=MAX_DESCRIPTION_CHARS)
    required: bool = False
    default: ParameterValue | None = None


class SkillStep(BaseModel):
    """One step: words the planner turns into tasks (``say``), or one fixed call (``do`` + ``with``, no model).

    On a fixed step ``say`` is only the label people see."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    id: Identifier
    say: str = Field(default="", max_length=MAX_STEP_GOAL_CHARS)
    do: str | None = Field(default=None, max_length=128)
    arguments: dict[str, Any] = Field(default_factory=dict, alias="with")  # Any: a capability's own JSON parameters
    after: list[Identifier] | None = None  # None = the previous step; [] = nothing
    on_failure: OnFailure = OnFailure.STOP
    expects: str = Field(default="", max_length=MAX_STEP_EXPECTS_CHARS)
    checkpoint: str = Field(default="", max_length=MAX_CHECKPOINT_CHARS)  # the question to stop with after this step

    @property
    def label(self) -> str:
        """What the step is called in a checklist."""
        return self.say.strip() or (self.do or self.id)


class SkillDraft(BaseModel):
    """What an author writes. Checked further by ``pai.skills.lint``."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=MAX_NAME_CHARS)
    description: str = Field(default="", max_length=MAX_DESCRIPTION_CHARS)
    kind: SkillKind = SkillKind.PROCEDURE
    triggers: list[Annotated[str, StringConstraints(max_length=120)]] = Field(
        default_factory=list, max_length=MAX_TRIGGERS
    )
    requires: list[Annotated[str, StringConstraints(max_length=64)]] = Field(
        default_factory=list, max_length=MAX_REQUIRES
    )
    parameters: list[SkillParameter] = Field(default_factory=list, max_length=MAX_PARAMETERS)
    body: str = Field(default="", max_length=MAX_BODY_CHARS)
    steps: list[SkillStep] = Field(default_factory=list, max_length=MAX_STEPS)  # none in a guide

    @field_validator("name")
    @classmethod
    def _name_has_a_slug(cls, value: str) -> str:
        name = " ".join(value.split())
        if not slugify(name):
            raise ValueError("the name needs at least one letter or digit")
        return name


class Skill(SkillDraft):
    """A stored skill."""

    id: str
    slug: str = Field(pattern=SLUG_PATTERN)
    source: SkillSource
    version: int = Field(default=1, ge=1)
    enabled: bool = True
    forked_from: str | None = None  # the built-in skill this one is a copy of
    forked_from_version: int | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    def draft(self) -> SkillDraft:
        """The part an author edits."""
        return SkillDraft.model_validate({name: getattr(self, name) for name in SkillDraft.model_fields})


class LintIssue(BaseModel):
    """One finding about a draft, on the step it is about (None = the skill as a whole)."""

    level: LintLevel
    message: str
    step: str | None = None


class SkillUse(BaseModel):
    """How often a skill ran and how it went, over the run records that are kept."""

    users: int = 0
    runs: int = 0
    completed: int = 0
    failed: int = 0

    @property
    def mostly_fails(self) -> bool:
        """Enough finished runs to judge, and more than half of them failed."""
        finished = self.completed + self.failed
        return finished >= MIN_RUNS_TO_JUDGE and 2 * self.failed > finished


class BuiltinUse(SkillUse):
    """The use of one skill that comes with PAI, over every account."""

    id: str
    name: str
    description: str
    kind: SkillKind
    version: int
    switched_off: int = 0  # accounts that switched it off
    copies: int = 0  # accounts that changed it through a copy


class SkillsOverview(BaseModel):
    """What an admin sees of the skills on this server. Of the skills people wrote only totals: they are private."""

    enabled: bool
    days: int  # how long run records are kept, so what the counts cover
    builtin: list[BuiltinUse]
    own: SkillUse
    own_skills: int


class SkillRunInfo(BaseModel):
    """One run of a skill, as the list of runs shows it. Results are in the plan record, not here."""

    id: str
    skill_id: str
    skill_version: int
    request_id: str
    parameters: dict[str, ParameterValue]
    status: SkillRunStatus
    current_step: int | None = None  # the last step that started, counted from 1
    started_at: datetime
    finished_at: datetime | None = None
