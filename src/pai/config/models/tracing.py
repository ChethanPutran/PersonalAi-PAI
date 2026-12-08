from pathlib import Path

from pydantic import BaseModel, Field


class TracingConfig(BaseModel):
    """Tracing configuration."""
    enabled: bool = Field(default=False)
    folder: str = Field(default=str(Path("./data/tracing").resolve()))
    # Where the TraceStore persists JSONL traces (the lifespan used a hard-coded "data/traces").
    persist_dir: str = Field(default="data/traces")    # Days of trace files (and their full-value blobs) kept on disk; older day folders are deleted.
    retention_days: int = Field(default=7, ge=1)
    # Device frames recorded per invocation (a long-running task's conversation); the rest are counted.
    max_frames_per_request: int = Field(default=200, ge=1)
    # Of a device's stream frames, the first 20 and last 10 are recorded, then every Nth in between.
    stream_sample_every: int = Field(default=25, ge=1)
