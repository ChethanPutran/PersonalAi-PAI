"""ISS-0442: a stream URL's ``?token=`` / ``?ticket=`` never reaches a log, on ``uvicorn.error`` as on ``uvicorn.access``.

uvicorn writes WebSocket request lines (``'%s - "WebSocket %s" [accepted]'``) on ``uvicorn.error``, which the access
filter did not cover; the loguru bridge now redacts every forwarded message as well.
"""

from __future__ import annotations

import logging
from pathlib import Path

from loguru import logger

from pai_trace.access_redact import REDACTED_LOGGERS, RedactTokenFilter, install_access_log_redaction
from pai_trace.logging import configure_logging, shutdown_logging
from pai_trace.logging_config import LoggingConfig, TerminalLogConfig

# Built at run time from obvious parts so secret scanners do not flag a test value as a leaked key.
SECRET = ".".join(["header", "fake-payload", "sig"])


def test_the_filter_is_on_uvicorn_error_and_rewrites_websocket_lines() -> None:
    install_access_log_redaction()
    install_access_log_redaction()  # idempotent
    for name in ("uvicorn.access", "uvicorn.error"):
        assert name in REDACTED_LOGGERS
        assert sum(isinstance(f, RedactTokenFilter) for f in logging.getLogger(name).filters) == 1
    record = logging.LogRecord(
        "uvicorn.error",
        logging.INFO,
        __file__,
        1,
        '%s - "WebSocket %s" [accepted]',
        ("127.0.0.1:5000", f"/api/v1/voice/stream?token={SECRET}&x=1"),
        None,
    )
    assert logging.getLogger("uvicorn.error").filter(record)
    line = record.getMessage()
    assert SECRET not in line and "token=[REDACTED]&x=1" in line


def test_the_loguru_bridge_redacts_any_library_that_logs_a_stream_url(tmp_path: Path) -> None:
    config = LoggingConfig(log_dir=tmp_path, terminal=TerminalLogConfig(enabled=False))
    configure_logging(config)
    try:
        logging.getLogger("some.websocket.library").warning("opened wss://h/api/v1/tasks/s/stream?ticket=%s", SECRET)
        logging.getLogger("other").warning(f"GET /api/v1/x?access_token={SECRET}")
        logger.complete()
    finally:
        shutdown_logging()
        logger.remove()
    text = (tmp_path / "app.log").read_text()
    assert SECRET not in text
    assert "ticket=[REDACTED]" in text and "access_token=[REDACTED]" in text
