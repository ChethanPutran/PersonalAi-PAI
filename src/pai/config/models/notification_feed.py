"""Settings for the per-user notification feed (the ``notification_feed:`` section, ``GET /notifications``)."""

from pydantic import BaseModel, Field

DEFAULT_RETENTION_DAYS = 30
DEFAULT_MAX_PER_USER = 500
DEFAULT_DEVICE_OFFLINE_GRACE_SECONDS = 120


class NotificationFeedConfig(BaseModel):
    """What the server records for the app's bell and how long it keeps it."""

    enabled: bool = Field(default=True)  # off: nothing is recorded and GET /notifications answers 404
    retention_days: int = Field(default=DEFAULT_RETENTION_DAYS, ge=1, le=365)
    max_per_user: int = Field(default=DEFAULT_MAX_PER_USER, ge=10, le=10_000)
    # A device must stay disconnected this long before "went offline" is recorded (a reconnect blip says nothing).
    device_offline_grace_seconds: int = Field(default=DEFAULT_DEVICE_OFFLINE_GRACE_SECONDS, ge=0, le=3600)
