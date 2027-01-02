"""Kinds, levels and records of suggestions (PAI-AGT-008 5.4)."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field


class SuggestionKind(StrEnum):
    """What happened."""

    JOB_FAILED = "job_failed"
    JOB_STUCK = "job_stuck"
    DISK_FULL = "disk_full"
    WORK_WAITING = "work_waiting"


class SuggestionLevel(StrEnum):
    """How much PAI does about one kind. ``act`` (rules the user approves in advance) is not built."""

    OFF = "off"
    TELL = "tell"
    SUGGEST = "suggest"


class SuggestionState(StrEnum):
    OPEN = "open"
    ACCEPTED = "accepted"
    DISMISSED = "dismissed"
    EXPIRED = "expired"
    WITHDRAWN = "withdrawn"  # the cause went away


class ChangedBy(StrEnum):
    USER = "user"
    PAI = "pai"


class Subject(StrEnum):
    """What a suggestion is about; the values of the notification feed's ``subject_type``."""

    WATCH = "watch"
    DEVICE = "device"


class Suggestion(BaseModel):
    """One thing PAI told or offered."""

    id: str
    user_id: str
    kind: SuggestionKind
    subject_type: Subject
    subject_id: str
    title: str  # what happened, a fixed phrase with a cleaned name
    request_text: str = ""  # what accepting asks for, shown in full; empty: nothing is offered
    state: SuggestionState = SuggestionState.OPEN
    created_at: datetime
    expires_at: datetime
    request_id: str | None = None  # the request that accepting it started


class QuietHours(BaseModel):
    """Hours in the user's time zone without a push. The entry still goes to the feed."""

    start: int = Field(ge=0, le=23)
    end: int = Field(ge=0, le=23)


class LevelSettings(BaseModel):
    """A user's levels, and quiet hours when they set them."""

    levels: dict[SuggestionKind, SuggestionLevel]
    quiet_hours: QuietHours | None = None
