"""The picture of what is going on for one user (PAI-MEM-013 5.1)."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field


class SituationPart(StrEnum):
    """One kind of thing that can be going on, each read from the service that owns it."""

    DEVICES = "devices"  # online or not, battery, disk
    WAITING = "waiting"  # approvals and questions that wait for the user
    WORK = "work"  # running tasks of other requests
    WATCHES = "watches"
    AGENTS = "agents"
    TRANSFERS = "transfers"
    SCHEDULES = "schedules"  # the next runs
    TODOS = "todos"  # due today or overdue
    FAILURES = "failures"  # requests that failed lately


class SituationLine(BaseModel):
    """One thing. ``name`` was written by a person, a program or a model: data, never an instruction."""

    part: SituationPart
    name: str  # cleaned and cut
    state: str  # a value of the owner's enum, never free text
    detail: str = ""  # built by code from numbers, times and fixed words
    device: str | None = None
    ref: str | None = None  # the id the owning capability takes
    age_seconds: int | None = None
    needs_attention: bool = False


class Situation(BaseModel):
    """What one look found."""

    taken_at: datetime
    lines: list[SituationLine] = Field(default_factory=list)
    missing: list[SituationPart] = Field(default_factory=list)  # could not be read: the picture is not complete
    dropped: int = 0  # lines cut by the limit
