"""Settings for the application itself: name, version, environment, timezone, API prefix, CORS and the HTTP server
address.
"""

import ipaddress

from pydantic import BaseModel, Field, field_validator, model_validator

from pai.config.ports import PortVar, env_port
from pai.utils.timezone import DEFAULT_TIMEZONE, validate_timezone


class AppConfig(BaseModel):
    """Application configuration."""

    name: str = Field(default="Personal AI")
    description: str = Field(default="Context-Aware Autonomous Personal Agent System")
    version: str = Field(default="1.0.0")
    environment: str = Field(default="development")
    timezone: str = Field(
        default=DEFAULT_TIMEZONE,
        description="IANA timezone name (e.g. Asia/Kolkata, UTC); used for log times and local times",
    )

    @field_validator("timezone")
    @classmethod
    def _valid_timezone(cls, v: str) -> str:
        return validate_timezone(v)


class CORSConfig(BaseModel):
    """CORS configuration: which OTHER web origins may call the API from a browser.

    The admin panel and the user web pages are served by the backend itself (same origin) and the apps are not
    browsers, so none of them needs an entry here; list only a separately hosted web front end (a dev server).
    """

    enabled: bool = Field(default=True)
    # Empty by default: no other origin. "*" together with allow_credentials is refused below, because Starlette then
    # echoes ANY requesting origin back with credentials allowed, so every web site could use the login cookie.
    allow_origins: list[str] = Field(default_factory=list)
    allow_credentials: bool = Field(default=True)
    allow_methods: list[str] = Field(default_factory=lambda: ["*"])
    allow_headers: list[str] = Field(default_factory=lambda: ["*"])

    @model_validator(mode="after")
    def _no_wildcard_with_credentials(self) -> "CORSConfig":
        if self.enabled and self.allow_credentials and "*" in self.allow_origins:
            raise ValueError(
                'api.cors: allow_origins "*" with allow_credentials true lets any web site call the API with the '
                "user's login cookie; list the exact origins (or set allow_credentials false)"
            )
        return self


class APIConfig(BaseModel):
    """API configuration."""

    prefix: str = Field(default="/api/v1")
    # The interactive API docs: Swagger UI (/docs), ReDoc (/redoc) and the schema they read (/openapi.json). They
    # describe every route to anyone who can reach the server, without a login. true = served, false = not served
    # (404), null = only while app.environment is "development". Restart to change.
    docs: bool | None = Field(default=None)
    cors: CORSConfig = Field(default_factory=CORSConfig)
    # Reverse proxies / tunnels whose forwarded client address is believed (CF-Connecting-IP, else the first
    # X-Forwarded-For hop): IP addresses or CIDR ranges of the DIRECT peer. Empty = the peer address is always used.
    # Login throttles key on the result (ISS-0436). Restart to change.
    trusted_proxies: list[str] = Field(default_factory=list)
    # Largest request body any route accepts, in bytes (ISS-0444). Without it a JSON body of any size was read into
    # memory. Routes that take files set their own larger cap (document uploads 25 MB, transfer chunks 16 MB, admin
    # speech tests 64 MB). Restart to change.
    max_request_body_bytes: int = Field(default=4 * 1024 * 1024, ge=64 * 1024)
    # Strict-Transport-Security on https responses (https of the connection, or X-Forwarded-Proto from a trusted
    # proxy): browsers then refuse plain http to this host for that long. 0 = not sent. Restart to change (ISS-0441).
    hsts_max_age_seconds: int = Field(default=31_536_000, ge=0)
    host: str = Field(default="0.0.0.0")
    port: int = Field(default_factory=lambda: env_port(PortVar.BACKEND))  # PAI_PORT in .env

    @field_validator("trusted_proxies")
    @classmethod
    def _valid_proxies(cls, v: list[str]) -> list[str]:
        for entry in v:
            try:
                ipaddress.ip_network(entry.strip(), strict=False)
            except ValueError as err:
                raise ValueError(f"api.trusted_proxies: {entry!r} is not an IP address or CIDR range") from err
        return [entry.strip() for entry in v]


class SeverConfig(BaseModel):
    """Server configuration."""

    reload: bool = Field(default=True)
    workers: int = Field(default=1)
    shutdown_timeout: int = Field(default=30)  # seconds


def api_docs_enabled(api: APIConfig, environment: str) -> bool:
    """Whether the API docs and schema are served: ``api.docs`` when set, else only in development."""
    if api.docs is not None:
        return api.docs
    return environment.strip().lower() == "development"
