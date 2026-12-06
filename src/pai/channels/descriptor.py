"""The kind descriptor: the contract between a source, the server and a sink (design 4.2).

A descriptor is versioned. Changing the params or the item shape means a NEW version (``log.tail/2``); old and new
can exist side by side. ``params_schema`` and ``item_schema`` are JSON Schema documents, so a Python, a Dart and a
device implementation can all validate against the same thing.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Literal, Optional, Tuple

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from pydantic import BaseModel, ConfigDict, Field, field_validator

KIND_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$")
REF_RE = re.compile(r"^([a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*)/([1-9][0-9]*)$")


class KindRequires(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_plugin: Optional[str] = None                       # e.g. "files": must be installed on the source device
    device_switches: List[str] = Field(default_factory=list)  # e.g. ["allow_log_streaming"]


class KindDescriptor(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=64)
    version: int = Field(ge=1)
    content_type: str = Field(min_length=1, max_length=64)    # e.g. "text/line"
    params_schema: Dict[str, Any]
    item_schema: Dict[str, Any]
    delivery: Literal["live", "buffered"] = "live"
    transport: Literal["ws-relay", "webrtc"] = "ws-relay"
    requires: KindRequires = Field(default_factory=KindRequires)
    updatable: List[str] = Field(default_factory=list)        # params a running source may change (channel.update)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not KIND_NAME_RE.match(v):
            raise ValueError("a kind name is lower case dotted words, e.g. log.tail")
        return v

    @field_validator("params_schema", "item_schema")
    @classmethod
    def _schema(cls, v: Dict[str, Any]) -> Dict[str, Any]:
        try:
            Draft202012Validator.check_schema(v)
        except SchemaError as exc:
            raise ValueError(f"not a valid JSON Schema: {exc.message}") from None
        return v

    @property
    def ref(self) -> str:
        return f"{self.name}/{self.version}"

    def wire(self) -> Dict[str, Any]:
        """What goes into a subscriber's ``hello`` frame."""
        return self.model_dump(mode="json")


def parse_ref(ref: str) -> Tuple[str, int]:
    """``"log.tail/1"`` -> ``("log.tail", 1)``; anything else is a ValueError."""
    m = REF_RE.match(ref or "")
    if not m:
        raise ValueError(f"{ref!r} is not a kind reference like log.tail/1")
    return m.group(1), int(m.group(2))
