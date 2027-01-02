"""Settings of the situation picture (the ``situation:`` section, PAI-MEM-013)."""

from __future__ import annotations

from pydantic import BaseModel, Field


class SituationConfig(BaseModel):
    """Whether PAI can look at what is going on for a user right now. Off by default. Reloadable."""

    enabled: bool = Field(default=False)  # offers the `situation.get` step
    max_lines: int = Field(default=12, ge=1, le=50)  # after sorting: what needs attention first, then the newest
    timeout_ms: int = Field(default=500, ge=50, le=5000)  # for all sources together; a late one is named as missing
    recent_minutes: int = Field(default=60, ge=1, le=1440)  # how long an ended job or a failure counts
