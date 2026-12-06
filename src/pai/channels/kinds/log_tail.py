"""``log.tail/1``: follow (or snapshot) the end of a log file on a device (design section 8).

The parameter and item models below are the single source: the descriptor's JSON Schemas are generated from them, so
the schema a client sees can never drift from what the server enforces.
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, ValidationError, field_validator

from pai.watch.models import MAX_PATTERNS, check_pattern

from ..descriptor import KindDescriptor, KindRequires
from . import ItemError, ParamError

NAME = "log.tail"
VERSION = 1
MAX_BACKLOG_LINES = 1000
DEFAULT_BACKLOG_LINES = 200
MAX_LINE_BYTES = 4096


class LogTailParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=1024)
    backlog_lines: StrictInt = Field(default=DEFAULT_BACKLOG_LINES, ge=0, le=MAX_BACKLOG_LINES)
    follow: StrictBool = True                                    # false = snapshot: the backlog, then done
    strip_ansi: StrictBool = True
    # Added to the built-in and per-device redaction; a request can never remove those (design section 9).
    redact_extra: List[str] = Field(default_factory=list, max_length=MAX_PATTERNS)

    @field_validator("path")
    @classmethod
    def _path(cls, v: str) -> str:
        if "\x00" in v or ".." in v.replace("\\", "/").split("/"):
            raise ValueError("the path must not contain '..'")
        if not (v.startswith("/") or v.startswith("~")):
            raise ValueError("the path must be absolute (or start with ~)")
        return v

    @field_validator("redact_extra")
    @classmethod
    def _patterns(cls, v: List[str]) -> List[str]:
        return [check_pattern(p) for p in v]


class LogLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(max_length=MAX_LINE_BYTES)           # characters; the byte limit is checked in validate_item
    ts: float = Field(ge=0)


DESCRIPTOR = KindDescriptor(
    name=NAME,
    version=VERSION,
    content_type="text/line",
    params_schema=LogTailParams.model_json_schema(),
    item_schema=LogLine.model_json_schema(),
    delivery="live",
    transport="ws-relay",
    requires=KindRequires(source_plugin="files", device_switches=["allow_log_streaming"]),
    updatable=["backlog_lines"],
)


def _first_error(exc: ValidationError) -> str:
    e = exc.errors()[0]
    where = ".".join(str(x) for x in e.get("loc", ()))
    msg = str(e.get("msg", "invalid")).removeprefix("Value error, ")
    return f"{where}: {msg}" if where else msg


class LogTailKind:
    descriptor = DESCRIPTOR

    def validate_params(self, params: Mapping[str, Any]) -> Dict[str, Any]:
        try:
            return LogTailParams.model_validate(dict(params)).model_dump()
        except ValidationError as exc:
            raise ParamError(_first_error(exc)) from None

    def validate_item(self, item: Mapping[str, Any]) -> Dict[str, Any]:
        try:
            line = LogLine.model_validate(dict(item))
        except ValidationError:
            raise ItemError("item does not match log.tail/1") from None       # never echo the content
        if len(line.text.encode("utf-8", "replace")) > MAX_LINE_BYTES:
            raise ItemError("line is longer than the limit")
        return line.model_dump()

    def path_of(self, params: Mapping[str, Any]) -> str | None:
        p = params.get("path")
        return p if isinstance(p, str) else None
