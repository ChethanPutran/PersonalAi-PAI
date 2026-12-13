"""Small shared helpers (the current time in the configured timezone)."""

from datetime import datetime

from pai.utils.timezone import now


def get_date() -> datetime:
    """Current time in the configured timezone (``app.timezone``), timezone-aware."""
    return now()
