"""Ports PAI listens on or links to, read from the environment (or `.env`) in one place.

The compose files publish and start the services from these same variables. A port written a second time in YAML or in a model
default goes stale as soon as the variable is changed: with `PAI_PORT=9000`, cloud servers were still told to connect to 8000
(ISS-0404). A URL that has to name one of these ports builds its default here; an explicit value in the configuration wins.
"""

from __future__ import annotations

import os
from enum import StrEnum

MAX_PORT = 65535


class PortVar(StrEnum):
    """The environment variables that hold a port."""

    BACKEND = "PAI_PORT"
    PROVISIONER = "PAI_PROVISIONER_PORT"
    DATABASE_ADMIN = "DATABASE_ADMIN_PORT"


#: Used when the variable is unset or empty; the same fallbacks as `${VAR:-...}` in the compose files.
DEFAULT_PORTS: dict[PortVar, int] = {
    PortVar.BACKEND: 8000,
    PortVar.PROVISIONER: 9000,
    PortVar.DATABASE_ADMIN: 8082,
}


def env_port(var: PortVar) -> int:
    """The port in `var`: the process environment first, then `.env`, then its default. A value that is not a port raises
    `ValueError` naming the variable, instead of a connection error much later."""
    from dotenv import dotenv_values

    raw = (os.environ.get(var) or dotenv_values(".env").get(var) or "").strip()
    if not raw:
        return DEFAULT_PORTS[var]
    if not (raw.isascii() and raw.isdigit() and 1 <= int(raw) <= MAX_PORT):
        raise ValueError(f"{var} must be a port number from 1 to {MAX_PORT}, got {raw!r}")
    return int(raw)


def default_backend_url() -> str:
    """The backend as a cloud server container sees it: the port published on the Docker host."""
    return f"http://host.docker.internal:{env_port(PortVar.BACKEND)}"


def default_provisioner_url() -> str:
    """The provisioner on the compose network (`provisioner` is its name in every compose file)."""
    return f"http://provisioner:{env_port(PortVar.PROVISIONER)}"


def default_database_admin_url() -> str:
    """Adminer, as published by the compose files; the admin API swaps in the host the admin's browser uses."""
    return f"http://localhost:{env_port(PortVar.DATABASE_ADMIN)}/?pgsql=pai-database&username=pai&db=pai"
