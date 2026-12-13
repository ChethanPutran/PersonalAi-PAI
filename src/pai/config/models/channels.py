"""``channels:`` settings (live log channels, design section 7). Initial values: a benchmark confirms or changes them."""

from pydantic import BaseModel, Field


class ChannelsConfig(BaseModel):
    enabled: bool = True
    max_active_per_user: int = Field(default=3, ge=1, le=50)
    max_subscribers_per_channel: int = Field(default=3, ge=1, le=20)
    max_lifetime_s: int = Field(default=12 * 3600, ge=60)
    unattached_expiry_s: float = Field(default=60.0, gt=0)
    open_timeout_s: float = Field(default=10.0, gt=0)
    subscriber_grace_s: float = Field(default=30.0, ge=0)
    source_grace_s: float = Field(default=30.0, ge=0)
    lease_s: int = Field(default=45, ge=5, le=600)
    ticket_ttl_s: float = Field(default=60.0, gt=0)
    ring_items: int = Field(default=1000, ge=10, le=100000)
    ring_bytes: int = Field(default=512 * 1024, ge=4096)
    subscriber_queue: int = Field(default=256, ge=8, le=10000)
    slow_overflows: int = Field(default=5, ge=1)
    slow_window_s: float = Field(default=30.0, gt=0)
    max_lines_per_s: int = Field(default=200, ge=1, le=10000)
    max_bytes_per_s: int = Field(default=262144, ge=1024)
    max_line_bytes: int = Field(default=4096, ge=64, le=65536)
    batch_ms: int = Field(default=200, ge=20, le=5000)
