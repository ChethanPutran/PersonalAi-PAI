"""configure_logging with the package's own settings model."""

from __future__ import annotations

import logging
from pathlib import Path

from loguru import logger

from pai_trace.logging import configure_logging, shutdown_logging
from pai_trace.logging_config import LoggingConfig, TerminalLogConfig


def test_logs_go_to_the_configured_files(tmp_path: Path) -> None:
    config = LoggingConfig(log_dir=tmp_path, terminal=TerminalLogConfig(enabled=False))
    configure_logging(config)
    try:
        logger.info("hello from loguru")
        logging.getLogger("some.library").warning("hello from stdlib")
        logger.complete()
    finally:
        shutdown_logging()
        logger.remove()

    app_log = (tmp_path / "app.log").read_text()
    assert "hello from loguru" in app_log and "hello from stdlib" in app_log
