"""Settings for request tracing (the ``tracing:`` section): where the JSONL traces are written and how long they
are kept.
"""

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field


class TracingConfig(BaseModel):
    """Tracing configuration."""

    # DEPRECATED, never read (tracing is always on and writes to ``persist_dir``, ISS-0058). Kept only so an old
    # overrides.yaml that still names them loads; do not set them.
    enabled: bool = Field(default=False, description="Deprecated and unused: tracing is always on.")
    folder: str = Field(
        default=str(Path("./data/tracing").resolve()), description="Deprecated and unused: see persist_dir."
    )
    # Where the TraceStore persists JSONL traces (the lifespan used a hard-coded "data/traces").
    persist_dir: str = Field(
        default="data/traces"
    )  # Days of trace files (and their full-value blobs) kept on disk; older day folders are deleted.
    retention_days: int = Field(default=7, ge=1)
    # Device frames recorded per invocation (a long-running task's conversation); the rest are counted.
    max_frames_per_request: int = Field(default=200, ge=1)
    # Of a device's stream frames, the first 20 and last 10 are recorded, then every Nth in between.
    stream_sample_every: int = Field(default=25, ge=1)
    # How much of a tool's OUTPUT (plugin or built-in result) a trace may hold.
    #   hidden   : none (only kind/size/hash). The production setting.
    #   declared : everything except outputs whose manifest says `sensitiveResult` (the old behaviour).
    #   full     : everything, including private outputs (file contents, clipboard, notes). For DEVELOPMENT only: it is
    #              refused when app.environment is production. Applies without a restart (settings reload).
    tool_results: Literal["hidden", "declared", "full"] = Field(default="hidden")
    # A value of at least this many bytes written by a second span of the same trace is a waste (and, with tool_results=full,
    # repeats private output): the span gets a `trace_warnings` entry, the root `trace.end` totals them (`repeated_value_count`,
    # `repeated_bytes`) and the log says so once per span/key. 0 = off. Only content hashes are kept, never the values.
    warn_repeated_min_bytes: int = Field(default=1500, ge=0)
