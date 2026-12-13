"""What a watch looks at, validated on the server and again on the device.

Deliberately small and declarative: no commands, only "is this process alive" and "what does this log file
say". A pattern is a regular expression; the limits below keep a user (or a confused planner) from handing the
device a pattern that burns a CPU core.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from typing import Any

try:  # Python 3.11+
    import re._constants as _sre_constants
    import re._parser as _sre_parse
except ImportError:  # pragma: no cover
    import sre_constants as _sre_constants
    import sre_parse as _sre_parse

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

BIG_REPEAT = 20  # a repeat that can run more often than this counts as big
MAX_PATTERNS = 10
MAX_PATTERN_LEN = 200
MIN_INTERVAL, MAX_INTERVAL = 5, 3600
# Failure context (opt-in): the last lines of the log kept when a watched job fails or exits. One bound on both sides.
DEFAULT_CONTEXT_LINES, MAX_CONTEXT_LINES = 20, 50
MAX_CONTEXT_LINE_BYTES, MAX_CONTEXT_TOTAL_BYTES = 4096, 16 * 1024

# Used when a log watch names no error pattern: what a crashed training run usually leaves behind.
DEFAULT_ERROR_PATTERNS = [
    r"Traceback \(most recent call last\)",
    r"CUDA out of memory",
    r"OutOfMemoryError",
    r"RuntimeError",
    r"Segmentation fault",
]


def regex_danger(pattern: str) -> str | None:
    """Why a pattern may take exponential time on a backtracking engine, or None. Walks the PARSED pattern (so
    ``(a|aa)+$``, ``(a|a)*b`` and ``(a|a?)+$`` are seen, which a text match cannot do): a repeat that can run many
    times may not contain another repeat, an alternation, or a conditional group. Python's ``re`` cannot be
    interrupted (it holds the GIL), so patterns are refused up front; mirrored in pai_device.watch.checks."""
    try:
        parsed = _sre_parse.parse(pattern)
    except Exception:  # noqa: BLE001 - boundary: the parser may raise anything; None is the defined fallback
        return None  # not a valid expression: the caller reports that

    def big(hi: int) -> bool:
        return hi == _sre_constants.MAXREPEAT or hi > BIG_REPEAT

    def walk(items: Iterable[Any], inside_big: bool) -> str | None:
        for op, av in items:
            name = str(op)
            if name in ("MAX_REPEAT", "MIN_REPEAT", "POSSESSIVE_REPEAT"):
                _lo, hi, body = av
                if inside_big and hi > 1:
                    return "a repeat inside a repeat"
                found = walk(body, inside_big or (big(hi) and hi > 1))
                if found:
                    return found
            elif name == "BRANCH":
                if inside_big:
                    return "an alternation inside a repeat"
                for alt in av[1]:
                    found = walk(alt, inside_big)
                    if found:
                        return found
            elif name == "GROUPREF_EXISTS":
                if inside_big:
                    return "a conditional inside a repeat"
                for alt in (av[1], av[2]):
                    found = walk(alt or [], inside_big)
                    if found:
                        return found
            elif name == "SUBPATTERN":
                found = walk(av[3], inside_big)
                if found:
                    return found
            elif name in ("ASSERT", "ASSERT_NOT", "ATOMIC_GROUP"):
                found = walk(av[1] if name != "ATOMIC_GROUP" else av, inside_big)
                if found:
                    return found
        return None

    return walk(list(parsed), False)


def check_pattern(p: str) -> str:
    if not isinstance(p, str) or not p:
        raise ValueError("a pattern must be a non-empty string")
    if len(p) > MAX_PATTERN_LEN:
        raise ValueError(f"a pattern may be at most {MAX_PATTERN_LEN} characters")
    danger = regex_danger(p)
    if danger:
        raise ValueError(f"pattern {p!r} can take exponential time ({danger}); simplify it")
    try:
        re.compile(p)
    except re.error as exc:
        raise ValueError(f"pattern {p!r} is not a valid regular expression: {exc}") from exc
    return p


class ProcessTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pid: int | None = Field(default=None, ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=100)  # the program's name (e.g. python3)
    cmdline_contains: str | None = Field(
        default=None, min_length=1, max_length=200
    )  # matched on the device, never sent back

    @model_validator(mode="after")
    def _something(self) -> ProcessTarget:
        if self.pid is None and not self.name and not self.cmdline_contains:
            raise ValueError("a process watch needs a pid, a name or a part of the command line")
        return self


class LogTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=1024)
    done_patterns: list[str] = Field(default_factory=list, max_length=MAX_PATTERNS)
    error_patterns: list[str] = Field(default_factory=list, max_length=MAX_PATTERNS)
    # Named groups become the "progress" shown when the user asks: (?P<step>\d+)/(?P<total>\d+).*loss[= ](?P<loss>[\d.]+)
    progress_pattern: str | None = None
    stall_seconds: int | None = Field(default=None, ge=30, le=7 * 86400)  # no new log output for this long

    @field_validator("path")
    @classmethod
    def _path(cls, v: str) -> str:
        if "\x00" in v or ".." in v.replace("\\", "/").split("/"):
            raise ValueError("the path must not contain '..'")
        if not (v.startswith("/") or v.startswith("~")):
            raise ValueError("the path must be absolute (or start with ~)")
        return v

    @field_validator("done_patterns", "error_patterns")
    @classmethod
    def _patterns(cls, v: list[str]) -> list[str]:
        return [check_pattern(p) for p in v]

    @field_validator("progress_pattern")
    @classmethod
    def _progress(cls, v: str | None) -> str | None:
        if v is None:
            return v
        check_pattern(v)
        if not re.compile(v).groupindex:
            raise ValueError("progress_pattern needs at least one named group, e.g. (?P<step>\\d+)")
        return v


class WatchSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    process: ProcessTarget | None = None
    log: LogTarget | None = None
    interval_seconds: int = Field(default=30, ge=MIN_INTERVAL, le=MAX_INTERVAL)
    notify_stall: bool = True
    expires_after_hours: int = Field(default=72, ge=1, le=24 * 30)
    # Opt-in, off by default: keep the last `context_lines` of the log (redacted, size-capped) when the job fails or
    # exits. It widens what leaves the device, so only the user sets it (app), never the planner (watch.create).
    context_on_failure: bool = False
    context_lines: int = Field(default=DEFAULT_CONTEXT_LINES, ge=1, le=MAX_CONTEXT_LINES)

    @model_validator(mode="after")
    def _target(self) -> WatchSpec:
        if self.context_on_failure and self.log is None:
            raise ValueError("failure context needs a log file to read the lines from")
        if self.process is None and self.log is None:
            raise ValueError("a watch needs something to look at: a process and/or a log file")
        if self.log is not None and not self.log.error_patterns:
            self.log = self.log.model_copy(update={"error_patterns": list(DEFAULT_ERROR_PATTERNS)})
        return self

    def describe(self) -> str:
        bits: list[str] = []
        if self.process:
            p = self.process
            bits.append(f"process {p.pid or p.name or p.cmdline_contains!r}")
        if self.log:
            bits.append(f"log {os.path.basename(self.log.path)}")
        return " and ".join(bits)


CONDITIONS = ("ok", "stalled", "finished", "error", "not_found")
