"""Settings of suggestions: PAI tells about, and later offers help with, what happened (PAI-AGT-008)."""

from __future__ import annotations

from pydantic import BaseModel, Field


class SuggestionsConfig(BaseModel):
    """Off by default. Reloadable. Each user also chooses a level per kind, ``off`` until they raise it."""

    enabled: bool = Field(default=False)
    max_per_day: int = Field(default=5, ge=1, le=100)  # offers per user; more become plain notices
    repeat_hours: int = Field(default=24, ge=1, le=720)  # the same kind about the same thing only once in this time
    expire_hours: int = Field(default=24, ge=1, le=720)
    dismissals_to_quiet: int = Field(default=3, ge=1, le=20)  # in a row: the kind drops to `tell`
    disk_pct: int = Field(default=90, ge=50, le=99)
    keep_days: int = Field(default=30, ge=1, le=365)
