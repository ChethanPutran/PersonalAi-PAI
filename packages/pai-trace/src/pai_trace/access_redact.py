"""Keep login tokens out of uvicorn's logs (ISS-0097, ISS-0442).

WebSocket/SSE clients pass ``?token=<jwt>`` or ``?ticket=...`` in the URL; uvicorn logs the full
request line on ``uvicorn.access`` (HTTP) AND on ``uvicorn.error`` (``"WebSocket /path?token=..." [accepted]``).
This filter rewrites those query values before the record is formatted. ``InterceptHandler`` (pai_trace.logging)
also runs :func:`redact_query_secrets` over every forwarded message, for loggers this filter is not attached to.
"""

from __future__ import annotations

import logging
import re

_SECRET = re.compile(r"(?i)([?&](?:token|ticket|access_token)=)[^&\s\"']*")
REDACTED = "[REDACTED]"


def redact_query_secrets(text: str) -> str:
    return _SECRET.sub(lambda m: m.group(1) + REDACTED, text)


#: The loggers that write request lines (HTTP and WebSocket) with their query string.
REDACTED_LOGGERS: tuple[str, ...] = ("uvicorn.access", "uvicorn.error", "websockets.server", "websockets.protocol")


class RedactTokenFilter(logging.Filter):
    """Rewrites ``token`` / ``ticket`` / ``access_token`` query values in a record's message and arguments."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(redact_query_secrets(a) if isinstance(a, str) else a for a in record.args)
        elif isinstance(record.args, dict):
            record.args = {k: redact_query_secrets(v) if isinstance(v, str) else v for k, v in record.args.items()}
        if isinstance(record.msg, str):
            record.msg = redact_query_secrets(record.msg)
        return True


def install_access_log_redaction() -> None:
    """Idempotent: attach the filter to every logger in :data:`REDACTED_LOGGERS`."""
    for name in REDACTED_LOGGERS:
        log = logging.getLogger(name)
        if not any(isinstance(f, RedactTokenFilter) for f in log.filters):
            log.addFilter(RedactTokenFilter())
