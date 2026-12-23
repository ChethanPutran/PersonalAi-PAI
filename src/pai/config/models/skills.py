"""Settings of skills: step-by-step processes the user teaches PAI (the ``skills:`` section, PAI-ORCH-023)."""

from __future__ import annotations

from pydantic import BaseModel, Field


class SkillsConfig(BaseModel):
    """Whether skills exist for users, and how many and how big they may be. Reloadable, except ``directory``."""

    enabled: bool = Field(default=False)
    directory: str = Field(default="./skills")  # built-in skill files, read at startup
    max_per_user: int = Field(default=100, ge=1, le=1000)
    max_body_chars: int = Field(default=3000, ge=200, le=10_000)  # the guidance text of one skill
    max_offered: int = Field(default=3, ge=0, le=10)  # guides shown for one request; 0 = none
    max_offered_chars: int = Field(default=3000, ge=200, le=20_000)  # their texts together
    checkpoint_timeout_hours: int = Field(default=24, ge=1, le=720)  # a run nobody answers for this long is stopped
    run_retention_days: int = Field(default=30, ge=1, le=365)  # run records older than this are deleted
