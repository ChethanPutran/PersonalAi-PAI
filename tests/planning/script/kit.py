"""Helpers of the script tests: a host with a few tools, real Python to compare with, and short ways to ask."""

from __future__ import annotations

import contextlib
import io
import json
import math
import re
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from pai.planning.script.check import parse_script
from pai.planning.script.interpreter import arguments_of, printed
from pai.planning.script.models import (
    CallKey,
    Missing,
    MissingReason,
    Printed,
    Replay,
    ScriptClock,
    ScriptFailure,
    ScriptIssue,
    ScriptLimits,
    ToolCall,
)
from pai.planning.script.program import Program

ZONE = ZoneInfo("Asia/Kolkata")
CLOCK = ScriptClock(start=datetime(2026, 12, 31, 9, 30, tzinfo=ZONE), timezone="Asia/Kolkata")
#: No time limit that a busy machine could reach; the tests of the limits set their own.
PATIENT = ScriptLimits(max_seconds=60)

TOOLS = {
    "server.ls": ("path", "pattern", "type", "sort", "limit"),
    "server.cat": ("path", "head", "tail"),
    "server.grep_count": ("pattern", "path"),
    "server.rm": ("path",),
    "server.open": ("path", "mode"),
    "server.docker.ps": ("all",),
    "phone.open": ("path", "mode"),
    "phone.notify": ("title", "message"),
    "laptop.open": ("path", "mode"),
    "notify": ("title", "message"),
    "summarize": ("text", "instruction"),
    "maps.geocode": ("address",),
}
CONSTANTS = {"server": "server", "phone": "phone", "laptop": "laptop", "laptop.downloads": "/home/u/Downloads"}

#: What a tool gives when it is called with these arguments.
Answer = Callable[[ToolCall], Any]


class Host:
    """A host whose results are worked out by functions; calls that are not ``known`` have no result yet."""

    def __init__(
        self,
        answers: Mapping[str, Answer | Any] | None = None,
        *,
        tools: Mapping[str, tuple[str, ...]] = TOOLS,
        constants: Mapping[str, Any] = CONSTANTS,
        failed: Mapping[str, str] | None = None,
        known: Callable[[CallKey], bool] = lambda _key: True,
    ) -> None:
        self.answers = answers or {}
        self.tools = tools
        self.constants = constants
        self.failed = failed or {}
        self.known = known
        self.asked: list[CallKey] = []

    def is_tool(self, name: str) -> bool:
        return name in self.tools

    def opens_files(self, name: str) -> bool:
        return name.endswith(".open") and name in self.tools

    def is_namespace(self, name: str) -> bool:
        return any(tool.startswith(f"{name}.") for tool in self.tools) or name in ("server", "phone", "laptop")

    def parameters(self, name: str) -> tuple[str, ...]:
        return self.tools[name]

    def constant(self, name: str) -> Any:
        return self.constants.get(name)

    def may_be_variable(self, name: str) -> bool:
        return name not in self.constants

    def hint(self, name: str) -> str:
        return ""

    def result(self, key: CallKey, call: ToolCall) -> Any:
        self.asked.append(key)
        if call.tool in self.failed or key.site in self.failed:
            message = self.failed.get(call.tool) or self.failed.get(key.site, "")
            return Missing(reason=MissingReason.FAILED, source=key, message=message)
        if call.tool not in self.answers or not self.known(key):
            return Missing(reason=MissingReason.PENDING, source=key)
        answer = self.answers[call.tool]
        return answer(call) if callable(answer) else answer


def program(text: str, host: Host | None = None, limits: ScriptLimits = PATIENT) -> Program:
    """A script that has to pass the check."""
    parsed = parse_script(text, host or Host(), limits)
    assert isinstance(parsed, Program), parsed
    return parsed


def issues(text: str, host: Host | None = None, limits: ScriptLimits = PATIENT) -> list[ScriptIssue]:
    """The mistakes of a script that has to be refused."""
    parsed = parse_script(text, host or Host(), limits)
    assert isinstance(parsed, list), "the script was accepted"
    return parsed


def output(text: str, host: Host | None = None, limits: ScriptLimits = PATIENT) -> Printed | ScriptFailure:
    """What the script prints."""
    host = host or Host()
    return printed(program(text, host, limits), host, CLOCK)


def said(text: str, host: Host | None = None) -> str:
    """The printed text of a script that has to work."""
    result = output(text, host)
    assert isinstance(result, Printed), result
    assert not result.missing, result
    return result.text


def calls(text: str, site: str, host: Host | None = None) -> Replay | ScriptFailure:
    """What is known about the calls of one place."""
    host = host or Host()
    return arguments_of(program(text, host), site, host, CLOCK)


def runs(text: str, site: str, host: Host | None = None) -> list[dict[str, Any]]:
    """The arguments of every call of one place; all of them have to be known."""
    replay = calls(text, site, host)
    assert isinstance(replay, Replay), replay
    assert not any(run.missing for run in replay.runs), replay
    return [run.arguments for run in replay.runs]


class _FixedDatetime(datetime):
    @classmethod
    def now(cls, tz: Any = None) -> datetime:
        return CLOCK.start.astimezone(tz or ZONE)


def python_says(text: str) -> str:
    """What real Python prints for the same script. Only for the scripts written in the tests."""
    names: dict[str, Any] = {
        "json": json,
        "math": math,
        "re": re,
        "datetime": _FixedDatetime,
        "timedelta": timedelta,
        "date": date,
        "timezone": timezone,
        "ZoneInfo": ZoneInfo,
        "UTC": UTC,
    }
    captured = io.StringIO()
    with contextlib.redirect_stdout(captured):
        exec(text, names)
    return captured.getvalue()
