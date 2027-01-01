"""The script of a plan as it is stored with it (``plan.metadata["script"]``)."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from pai.planning.script.language import LANGUAGE_VERSION
from pai.planning.script.models import ScriptClock
from pai.planning.script.table import ScriptTable

#: Where a plan keeps its script (``Plan.metadata``, and ``extra`` of a stored plan).
SCRIPT_KEY = "script"


class ScriptRecord(BaseModel):
    """Everything a later look at the script needs to give the same values."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str
    sha256: str
    clock: ScriptClock
    language_version: int = LANGUAGE_VERSION
    table: ScriptTable
    first_call: int = Field(default=1, ge=1, description="Number of its first call, when it goes on after another script")
    given: tuple[str, ...] = Field(default=(), description="Earlier results its first calls stand for, in their order")
    schemas: dict[str, dict[str, Any]] = Field(  # Any: a JSON schema
        default_factory=dict, description="Step -> what the parameters that are worked out later have to fit"
    )

    @classmethod
    def of(
        cls,
        text: str,
        clock: ScriptClock,
        table: ScriptTable,
        schemas: Mapping[str, dict[str, Any]],
        first_call: int = 1,
        given: Sequence[str] = (),
    ) -> ScriptRecord:
        """The record of a script that was compiled just now."""
        return cls(
            text=text,
            sha256=digest(text),
            clock=clock,
            table=table,
            schemas=dict(schemas),
            first_call=first_call,
            given=tuple(given),
        )


def given_steps(metadata: Mapping[str, Any]) -> set[str]:
    """The ids in the script of a plan that stand for results of earlier plans."""
    stored = metadata.get(SCRIPT_KEY) or {}
    first = int(stored.get("first_call") or 1)
    return {f"c{first + number}" for number in range(len(stored.get("given") or ()))}


def digest(text: str) -> str:
    """Tells two scripts apart."""
    return hashlib.sha256(text.encode()).hexdigest()
