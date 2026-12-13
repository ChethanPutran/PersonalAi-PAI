"""Settings for the scheduler service (the ``scheduler:`` section): on/off, timezone, concurrency and misfire grace."""

from pydantic import BaseModel, Field, field_validator

from pai.utils.timezone import DEFAULT_TIMEZONE, validate_timezone


class SchedulerConfig(BaseModel):
    """Scheduler configuration."""

    enabled: bool = Field(default=True)
    timezone: str = Field(
        default=DEFAULT_TIMEZONE,
        description="IANA timezone name (e.g. Asia/Kolkata, UTC); used for log times and local times",
    )

    @field_validator("timezone")
    @classmethod
    def _valid_timezone(cls, v: str) -> str:
        return validate_timezone(v)

    max_concurrent_tasks: int = Field(default=5)
    misfire_grace_time: int = Field(default=60)  # 1 minute
