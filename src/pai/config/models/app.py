"""Settings for the application itself: name, version, environment, timezone, API prefix, CORS and the HTTP server
address.
"""

from pydantic import BaseModel, Field, field_validator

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
    """CORS configuration."""

    enabled: bool = Field(default=True)
    allow_origins: list[str] = Field(default_factory=lambda: ["*"])
    allow_credentials: bool = Field(default=True)
    allow_methods: list[str] = Field(default_factory=lambda: ["*"])
    allow_headers: list[str] = Field(default_factory=lambda: ["*"])


class APIConfig(BaseModel):
    """API configuration."""

    prefix: str = Field(default="/api/v1")
    cors: CORSConfig = Field(default_factory=CORSConfig)
    host: str = Field(default="0.0.0.0")
    port: int = Field(default_factory=lambda: env_port(PortVar.BACKEND))  # PAI_PORT in .env


class SeverConfig(BaseModel):
    """Server configuration."""

    reload: bool = Field(default=True)
    workers: int = Field(default=1)
    shutdown_timeout: int = Field(default=30)  # seconds
