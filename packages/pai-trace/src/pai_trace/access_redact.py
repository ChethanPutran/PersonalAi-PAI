"""Keep login tokens out of uvicorn access logs (ISS-0097).

WebSocket/SSE clients pass ``?token=<jwt>`` or ``?ticket=...`` in the URL; uvicorn logs the full
request line. This filter rewrites those query values before the record is formatted.
"""

from __future__ import annotations

import logging
import re

_SECRET = re.compile(r"(?i)([?&](?:token|ticket|access_token)=)[^&\s\"']*")
REDACTED = "[REDACTED]"


def redact_query_secrets(text: str) -> str:
    return _SECRET.sub(lambda m: m.group(1) + REDACTED, text)


class RedactTokenFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(redact_query_secrets(a) if isinstance(a, str) else a for a in record.args)
        elif isinstance(record.msg, str):
            record.msg = redact_query_secrets(record.msg)
        return True


def install_access_log_redaction() -> None:
    """Idempotent: attach the filter to uvicorn's access logger."""
    log = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, RedactTokenFilter) for f in log.filters):
        log.addFilter(RedactTokenFilter())
