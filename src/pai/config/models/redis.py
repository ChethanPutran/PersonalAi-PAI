"""Settings for the optional Redis connection (the ``redis:`` section)."""

from pydantic import BaseModel, Field


class RedisConfig(BaseModel):
    """Redis configuration."""

    host: str = Field(default="localhost")
    port: int = Field(default=6379)
    database: int = Field(default=0)
    max_connections: int = Field(default=10)
    socket_timeout: float | None = Field(default=None)
    socket_connect_timeout: float | None = Field(default=None)
    decode_responses: bool = Field(default=True)
    password: str | None = Field(default=None)
