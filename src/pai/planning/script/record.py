"""The script of a plan as it is stored with it (``plan.metadata["script"]``)."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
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
    schemas: dict[str, dict[str, Any]] = Field(  # Any: a JSON schema
        default_factory=dict, description="Step -> what the parameters that are worked out later have to fit"
    )

    @classmethod
    def of(
        cls, text: str, clock: ScriptClock, table: ScriptTable, schemas: Mapping[str, dict[str, Any]]
    ) -> ScriptRecord:
        """The record of a script that was compiled just now."""
        return cls(text=text, sha256=digest(text), clock=clock, table=table, schemas=dict(schemas))


def digest(text: str) -> str:
    """Tells two scripts apart."""
    return hashlib.sha256(text.encode()).hexdigest()
