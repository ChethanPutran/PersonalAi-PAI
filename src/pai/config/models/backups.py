"""Settings for server backups (the ``backups:`` section; admin Backups page, PAI-API-008).

Reloadable from Settings (group ``backups``): the schedule, what is kept and what is included take effect on the
running server. ``directory`` is read at start only.
"""

from __future__ import annotations

import re
from enum import StrEnum

from pydantic import BaseModel, Field, field_validator

DEFAULT_KEEP_LAST = 7
DEFAULT_AT = "03:00"
_HH_MM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class BackupSchedule(StrEnum):
    """How often a scheduled backup runs (the board's "Back up" choice)."""

    DAILY = "daily"
    WEEKLY = "weekly"


class BackupsConfig(BaseModel):
    """What the server backs up, when, and how many archives it keeps."""

    enabled: bool = Field(default=False)  # the schedule; "Back up now" works either way
    schedule: BackupSchedule = Field(default=BackupSchedule.DAILY)
    at: str = Field(default=DEFAULT_AT)  # HH:MM, UTC
    weekday: int = Field(default=0, ge=0, le=6)  # weekly backups: 0 = Monday
    keep_last: int = Field(default=DEFAULT_KEEP_LAST, ge=1, le=365)  # successful archives kept; older ones deleted
    include_files: bool = Field(default=True)  # uploaded documents and note files (notes.storage: files)
    directory: str | None = Field(default=None)  # null = <storage.data_directory>/backups; read at start

    @field_validator("at")
    @classmethod
    def _check_at(cls, value: str) -> str:
        if not _HH_MM.match(value):
            raise ValueError("at must be a time of day as HH:MM (24-hour, UTC), e.g. 03:00")
        return value
