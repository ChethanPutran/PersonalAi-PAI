"""Settings of integrations: outside services a user connects over MCP (the ``integrations:`` section, PAI-PLG-019)."""

from __future__ import annotations

from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator

from pai.common.enums.integrations import CustomServers


class IntegrationsConfig(BaseModel):
    """Whether users may connect outside services. Read at startup."""

    enabled: bool = Field(default=False)
    directory: str = Field(default="./connectors")  # one reviewed file per service
    max_result_bytes: int = Field(default=65_536, ge=1_000, le=1_000_000)  # a longer answer is cut
    #: Where the user's browser reaches this server, for services with a sign-in page. https, or http on localhost.
    public_base_url: str | None = Field(default=None)

    custom_servers: CustomServers = Field(default=CustomServers.ADMINS)  # who may add an MCP server of their own
    #: Hosts inside your network that such a server may be on (public ones need no entry), e.g. ["192.168.1.20"].
    custom_server_hosts: list[str] = Field(default_factory=list)

    @field_validator("public_base_url")
    @classmethod
    def _an_address_services_accept(cls, value: str | None) -> str | None:
        if not value:
            return None
        parts = urlsplit(value)
        local = parts.scheme == "http" and parts.hostname in ("localhost", "127.0.0.1")
        if not parts.hostname or not (parts.scheme == "https" or local) or parts.path.strip("/") or parts.query:
            raise ValueError("must be like https://pai.example.com or http://localhost:8000, without a path")
        return value.rstrip("/")
