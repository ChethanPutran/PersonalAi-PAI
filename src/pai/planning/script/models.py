"""The contract of the script package: limits, clock, call keys, answers, and what it needs from the compiler."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, JsonValue, field_validator

from pai.planning.script.errors import ScriptErrorCode

DEFAULT_MAX_TEXT_CHARS = 12_000
DEFAULT_MAX_OPERATIONS = 200_000
DEFAULT_MAX_SECONDS = 1.0
_NO_TIME = datetime(2000, 1, 1, tzinfo=UTC)


class ScriptLimits(BaseModel):
    """Bounds of one script and one replay. The first three are settings (``security.script``)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_text_chars: int = Field(default=DEFAULT_MAX_TEXT_CHARS, ge=1)
    max_operations: int = Field(default=DEFAULT_MAX_OPERATIONS, ge=1)
    max_seconds: float = Field(default=DEFAULT_MAX_SECONDS, gt=0)
    max_nodes: int = Field(default=4_000, ge=1)
    max_nesting: int = Field(default=60, ge=1, description="Syntax nesting of the script.")
    max_call_sites: int = Field(default=40, ge=1, description="Tool calls in the script, functions followed.")
    max_value_chars: int = Field(default=256 * 1024, ge=1, description="Text in one value, nested text included.")
    max_value_entries: int = Field(default=10_000, ge=1, description="Entries in one value, nested ones included.")
    max_value_nesting: int = Field(default=30, ge=1)
    max_int_bits: int = Field(default=2_048, ge=1)
    max_call_depth: int = Field(default=20, ge=1, description="Functions of the script inside each other.")
    max_pattern_chars: int = Field(default=500, ge=1)
    pattern_seconds: float = Field(default=0.2, gt=0)
    max_format_width: int = Field(default=200, ge=1, description="Width and precision in a format.")


class ScriptClock(BaseModel):
    """The time a script sees: fixed when the plan starts, so that a replay gives the same answer."""

    model_config = ConfigDict(frozen=True)

    start: AwareDatetime
    timezone: str
    known: bool = Field(default=True, description="False for a script that runs later: each time at another time")

    @field_validator("timezone")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (KeyError, OSError) as err:
            raise ValueError("unknown time zone") from err
        return value

    @property
    def zone(self) -> ZoneInfo:
        """The user's time zone."""
        return ZoneInfo(self.timezone)

    def now(self) -> datetime:
        """The start time of the plan in the user's zone."""
        return self.start.astimezone(self.zone)

    def at(self, moment: datetime) -> ScriptClock:
        """The clock of a run that starts at ``moment``."""
        return ScriptClock(start=moment, timezone=self.timezone)

    def later(self) -> ScriptClock:
        """The clock of a script whose time has not come: what it reads from the clock has no value yet."""
        return ScriptClock(start=_NO_TIME, timezone=self.timezone, known=False)


class CallKey(BaseModel):
    """One run-time call: where it stands in the script and which round of the loops around it."""

    model_config = ConfigDict(frozen=True)

    site: str
    round: tuple[int, ...] = ()


class CallSite(BaseModel):
    """A place in the script that calls a tool. Ids follow the order Python would make the calls in: ``c1``, ``c2``."""

    model_config = ConfigDict(frozen=True)

    id: str
    tool: str
    line: int


class MissingReason(StrEnum):
    """Why a call has no usable result."""

    PENDING = "pending"  # has not run yet
    FAILED = "failed"  # failed, was declined or skipped


class Missing(BaseModel):
    """A value that is not known, and the call it would come from. It is never guessed."""

    model_config = ConfigDict(frozen=True)

    reason: MissingReason
    source: CallKey
    message: str = Field(default="", description="What `except ToolError as e` sees.")


class ToolCall(BaseModel):
    """A call the script makes, as the compiler sees it. ``arguments`` are all known."""

    model_config = ConfigDict(frozen=True)

    tool: str
    arguments: dict[str, JsonValue]
    line: int


class PreparedCall(BaseModel):
    """One round of a site: its arguments by name. An argument in ``missing`` needs a result that is not there."""

    model_config = ConfigDict(frozen=True)

    key: CallKey
    tool: str
    line: int
    arguments: dict[str, JsonValue]
    missing: dict[str, Missing] = Field(default_factory=dict)
    undecided: Missing | None = Field(default=None, description="Why it will never be known whether this round is made")

    @property
    def failure(self) -> ScriptFailure | None:
        """Why this round cannot run, or ``None`` when every argument is known."""
        if self.undecided is not None:
            source = self.undecided.source.site
            text = f"it cannot be decided whether this runs: that needs the result of {source}"
            return ScriptFailure(code=ScriptErrorCode.UNDECIDED, line=self.line, text=text, cause=self.undecided)
        if not self.missing:
            return None
        cause = next(
            (m for m in self.missing.values() if m.reason is MissingReason.FAILED), next(iter(self.missing.values()))
        )
        names = ", ".join(sorted(self.missing))
        return ScriptFailure(
            code=ScriptErrorCode.VALUE_MISSING,
            line=self.line,
            text=f"no value for {names}: it needs the result of {cause.source.site}",
            cause=cause,
        )


class Replay(BaseModel):
    """What a replay found out for one site. An empty list is an answer: the call is not needed."""

    model_config = ConfigDict(frozen=True)

    runs: list[PreparedCall]


class Printed(BaseModel):
    """What the script prints with the results known so far."""

    model_config = ConfigDict(frozen=True)

    text: str
    question: str | None = Field(default=None, description="The text of `ask(...)`, when the script got there.")
    more: str | None = Field(default=None, description="The text of `more(...)`, when the script got there.")
    missing: list[Missing] = Field(default_factory=list, description="Why a print or the question was left out.")
    has_data: bool = Field(default=False, description="A whole list or record was made into text, which is no sentence.")


class ScriptIssue(BaseModel):
    """One mistake found before anything runs, in words the model can act on."""

    model_config = ConfigDict(frozen=True)

    code: ScriptErrorCode
    line: int
    text: str
    hint: str = ""


class ScriptFailure(BaseModel):
    """Why a replay has no answer. ``text`` never holds a value of the script."""

    model_config = ConfigDict(frozen=True)

    code: ScriptErrorCode
    line: int
    text: str
    cause: Missing | None = None


class ToolNames(Protocol):
    """Which dotted names are tools. ``server.docker.ps`` is a tool, ``server`` and ``server.docker`` lead to tools."""

    def opens_files(self, name: str) -> bool:
        """Whether ``name`` works like Python's ``open``, and not as ``laptop.app.open``."""

    def is_tool(self, name: str) -> bool:
        """Whether ``name`` can be called."""

    def is_namespace(self, name: str) -> bool:
        """Whether ``name`` is a device or a tool family."""

    def parameters(self, name: str) -> tuple[str, ...]:
        """The parameter names of a tool, in the order of positional arguments."""

    def constant(self, name: str) -> Any:  # Any: plain data, checked when it enters the script
        """The value of a name such as ``laptop.downloads`` or ``laptop``, ``None`` when it has none."""

    def may_be_variable(self, name: str) -> bool:
        """Whether a script may use a namespace for its own variable, when it does not use it as a namespace too."""

    def hint(self, name: str) -> str:
        """What to write instead of a dotted name that does not exist, empty when there is nothing to say."""


class ToolHost(ToolNames, Protocol):
    """What the interpreter needs from the compiler. It never runs a tool.

    Its methods must not raise: an error of Python would be told as a mistake in the script.
    """

    def result(self, key: CallKey, call: ToolCall) -> Any:  # Any: plain data or ``Missing``
        """The result of a call that ended, as plain data with real datetimes, or why there is none."""
