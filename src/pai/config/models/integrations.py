"""Settings of integrations: outside services a user connects over MCP (the ``integrations:`` section, PAI-PLG-019)."""

from __future__ import annotations

from pydantic import BaseModel, Field


class IntegrationsConfig(BaseModel):
    """Whether users may connect outside services. Read at startup."""

    enabled: bool = Field(default=False)
    directory: str = Field(default="./connectors")  # one reviewed file per service
    max_result_bytes: int = Field(default=65_536, ge=1_000, le=1_000_000)  # a longer answer is cut
