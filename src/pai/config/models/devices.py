"""Settings for connected devices (the ``devices:`` section): which kinds of access are allowed and how long resource
and presence samples are kept.
"""

from pydantic import BaseModel, Field


class DeviceConfig(BaseModel):
    """Configuration for devices."""

    enabled: bool = Field(default=True)
    allow_remote_access: bool = Field(default=False)
    allow_local_access: bool = Field(default=True)
    allow_web_access: bool = Field(default=False)
    # Resource figures devices report (CPU, memory, battery, network ...): kept as averages/peaks per bucket, then
    # deleted after this many days. One value for the whole server (the admin's).
    resource_retention_days: float = Field(default=10.0, gt=0, le=365)
    resource_bucket_seconds: int = Field(default=300, ge=60, le=3600)
    # Online/offline history: events older than this many days are deleted. The last event before the cutoff is kept for
    # each device, so a device that has been up for longer than this still shows as online in its history.
    presence_retention_days: float = Field(default=90.0, gt=0, le=3650)
