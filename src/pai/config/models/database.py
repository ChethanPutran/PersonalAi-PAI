"""Settings for the main database (the ``database:`` section): backend, URL, pool size and the admin tool's URL."""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator

from pai.config.ports import default_database_admin_url


class DatabaseBackend(StrEnum):
    SQLITE = "sqlite"
    POSTGRESQL = "postgresql"
    MYSQL = "mysql"
    ORACLE = "oracle"
    SQLSERVER = "sqlserver"


class DatabaseConfig(BaseModel):
    """Database configuration."""

    model_config = ConfigDict(validate_assignment=True)  # assigning `url` re-derives `backend`

    backend: DatabaseBackend = Field(default=DatabaseBackend.SQLITE)
    url: str = Field(default="sqlite+aiosqlite:///./pai.db")
    echo: bool = Field(default=False)
    pool_size: int = Field(default=5)
    admin_url: str | None = Field(
        default_factory=default_database_admin_url,
        description="Link the admin panel shows for the database's own admin page (Adminer in the compose files). Opened in YOUR browser, so use an address you can reach, e.g. http://localhost:8082. Unset = Adminer on DATABASE_ADMIN_PORT (.env); null = no link.",
    )

    @model_validator(mode="after")
    def _backend_follows_url(self) -> "DatabaseConfig":
        """The URL scheme is the truth: `backend` is set from it, so a test or override that changes only
        the URL (sqlite for a test, postgresql in Docker) never leaves a stale backend behind."""
        scheme = self.url.split(":", 1)[0].split("+", 1)[0].lower()
        scheme = {"postgres": "postgresql"}.get(scheme, scheme)
        if scheme in (DatabaseBackend.SQLITE, DatabaseBackend.POSTGRESQL):
            self.__dict__["backend"] = DatabaseBackend(scheme)  # not setattr: validate_assignment would recurse
        return self
