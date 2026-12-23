"""Fixed words of the integrations feature: outside services connected over MCP (PAI-PLG-019)."""

from __future__ import annotations

from enum import StrEnum

MCP_EXECUTOR = "mcp_executor"  # runs a connected service's tools
SERVER_TARGET = "self"  # the "device" of whatever the backend runs itself


class AuthKind(StrEnum):
    """How a user proves to a service who they are."""

    NONE = "none"  # the service answers anyone; the user still has to switch it on
    TOKEN = "token"  # the user pastes a token they made at the service
    OAUTH = "oauth"  # the user signs in at the service in their browser


class SignInClient(StrEnum):
    """A company whose sign-in only knows apps the server's owner registered there (the keys are in ``.env``)."""

    GOOGLE = "google"
    MICROSOFT = "microsoft"  # personal accounts
    MICROSOFT_WORK = "microsoft_work"  # work and school accounts; the same app as MICROSOFT


class ToolEffect(StrEnum):
    """What a tool does to the world. PAI decides this in the connector file; the server's own hints are not used."""

    READ = "read"
    WRITE = "write"  # changes something only the user sees
    OUTWARD = "outward"  # other people see it: send, share, comment
    DESTRUCTIVE = "destructive"  # hard or impossible to take back
    UNKNOWN = "unknown"  # a tool of a server the user added: nobody checked what it does


class CustomServers(StrEnum):
    """Who may add an MCP server by its address."""

    OFF = "off"  # nobody, and servers added earlier are not used
    ADMINS = "admins"
    USERS = "users"


class ConnectionStatus(StrEnum):
    """How a user's connection to a service stands."""

    ACTIVE = "active"
    NEEDS_RECONNECT = "needs_reconnect"  # the service refused the stored token
