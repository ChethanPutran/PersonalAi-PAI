"""``watch:`` settings (pai.watch)."""
from pydantic import BaseModel, Field


class WatchConfig(BaseModel):
    # How long the saved last lines of a failed job are kept, then deleted. One value for the whole server (the admin's):
    # a user cannot make their own watches keep log lines for longer.
    failure_context_retention_hours: float = Field(default=48.0, gt=0, le=24 * 30)
