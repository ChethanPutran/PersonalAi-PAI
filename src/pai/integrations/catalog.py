"""The connector files: ``connectors/<id>.yaml``, one reviewed file per service PAI can connect to.

The file, not the server, decides which tools exist, what each may do and how it is described to the model. A server
that adds a tool or rewrites its texts changes nothing here. Unlike a skill, a broken file stops the start: leaving a
rule out silently could offer a tool without its limits.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)

from pai.common.enums.integrations import AuthKind, SignInClient, ToolEffect
from pai.config.settings_admin import SettingsError, parse_yaml_dict

_ID = r"^[a-z][a-z0-9_]{1,40}$"
_TOOL_ID = r"^[a-z][a-z0-9_]{1,60}$"  # planning reads ids of this form; a server may use others
CUSTOM_PREFIX = "x_"  # reserved for servers a user adds, so they can never pass for a reviewed one


class ConnectorFileError(ValueError):
    """A connector file that does not follow the rules."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SubjectSource(_Strict):
    """Which reading tool says what a call is about, for the approval: an id alone tells a person nothing. It gets the
    parameters it shares with the call."""

    label: str = Field(min_length=1, max_length=30)
    tool: str
    fields: tuple[str, ...] = Field(min_length=1)


class ToolRule(_Strict):
    """What PAI allows and says about one tool of a server."""

    effect: ToolEffect
    on_server: str = ""  # what the server calls it, when that is not PAI's name for it
    description: str = Field(min_length=60, max_length=1500)
    #: The parameters offered, each in PAI's words. One the server has but this map lacks is never sent.
    parameters: dict[str, str] = Field(default_factory=dict)
    #: Parameters that name a person or an address: never filled from another step's result.
    literal: tuple[str, ...] = ()
    subject: tuple[SubjectSource, ...] = ()
    daily_limit: int | None = Field(default=None, ge=1)  # calls a day for each user, where all share an allowance
    timeout_seconds: int = Field(default=30, ge=1, le=120)

    @model_validator(mode="after")
    def _parameters_are_described(self) -> ToolRule:
        if blank := [name for name, text in self.parameters.items() if not text.strip()]:
            raise ValueError(f"parameters without a description: {', '.join(blank)}")
        if unknown := sorted(set(self.literal) - set(self.parameters)):
            raise ValueError(f"literal names parameters that are not offered: {', '.join(unknown)}")
        return self


class AccountSource(_Strict):
    """Which tool says whose account a connection belongs to, and in which field of its result (``user.name`` is the
    ``name`` inside ``user``)."""

    tool: str
    field: str


class ConnectorSpec(_Strict):
    """One service: where its server is, how a user signs in and which tools it offers."""

    id: str = Field(pattern=_ID)
    name: str = Field(min_length=1, max_length=60)
    description: str = Field(min_length=20, max_length=300)  # shown on the user's Integrations screen
    auth: AuthKind
    token_help: str = ""  # how to make the token, for AuthKind.TOKEN
    scopes: tuple[str, ...] = ()  # what to ask for, for AuthKind.OAUTH; empty = what the server suggests
    client: SignInClient | None = None  # set where PAI cannot register itself; None = it can
    account: AccountSource | None = None  # shown to the user as "connected as ..."
    url: str
    keywords: str = ""  # words that make the planner consider this service
    tools: dict[Annotated[str, StringConstraints(pattern=_TOOL_ID)], ToolRule] = Field(min_length=1)

    @field_validator("id")
    @classmethod
    def _not_reserved(cls, value: str) -> str:
        if value.startswith(CUSTOM_PREFIX):
            raise ValueError(f"{CUSTOM_PREFIX} is reserved for servers a user adds")
        return value

    @field_validator("url")
    @classmethod
    def _https_only(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
            raise ValueError("must be an https address without a user name or password")
        return value

    @field_validator("tools")
    @classmethod
    def _name_the_service(cls, value: dict[str, ToolRule], info: ValidationInfo) -> dict[str, ToolRule]:
        """``{name}`` in a tool's text is the service: files can share tools, and the model still tells them apart."""
        name = str(info.data.get("name", ""))
        texts = {tool: rule.description.replace("{name}", name) for tool, rule in value.items()}
        return {tool: rule.model_copy(update={"description": texts[tool]}) for tool, rule in value.items()}

    @model_validator(mode="after")
    def _token_is_explained(self) -> ConnectorSpec:
        if self.auth is AuthKind.TOKEN and not self.token_help:
            raise ValueError("a service with a token needs token_help")
        if self.scopes and self.auth is not AuthKind.OAUTH:
            raise ValueError("scopes are only for a service with a sign-in page")
        if self.client and self.auth is not AuthKind.OAUTH:
            raise ValueError("client is only for a service with a sign-in page")
        if self.account and self.account.tool not in self.tools:
            raise ValueError(f"account names a tool that is not offered: {self.account.tool}")
        for name, rule in self.tools.items():
            sources = [self.tools.get(source.tool) for source in rule.subject]
            if any(source is None or source.effect is not ToolEffect.READ for source in sources):
                raise ValueError(f"the subject of {name} must come from a reading tool of this file")
        return self

    def capability_id(self, tool: str) -> str:
        """The id the planner uses for one of this service's tools."""
        return f"{self.id}.{tool}"

    def server_name(self, tool: str) -> str:
        """What the server calls one of the tools."""
        return self.tools[tool].on_server or tool


def _read(path: Path) -> dict[str, Any]:
    try:
        return parse_yaml_dict(path.read_text(encoding="utf-8"), path.name)
    except (OSError, SettingsError) as err:
        raise ConnectorFileError(f"{path.name}: {err}") from err


def _with_shared(own: dict[str, Any], files: Mapping[str, dict[str, Any]]) -> dict[str, Any]:
    """A file that says ``same_as`` another one: everything it does not say itself comes from there."""
    other = own.get("same_as")
    if other is None:
        return own
    shared = files.get(str(other))
    if shared is None or "same_as" in shared:
        raise ValueError(f"same_as: {other} is not a connector file with tools of its own")
    return {**shared, **{key: value for key, value in own.items() if key != "same_as"}}


def load_connectors(directory: Path) -> dict[str, ConnectorSpec]:
    """Connector id -> spec for every file of ``directory``. ``ConnectorFileError`` names the first bad file."""
    if not directory.is_dir():
        raise ConnectorFileError(f"{directory} is not a folder")
    out: dict[str, ConnectorSpec] = {}
    paths = sorted(directory.glob("*.yaml"))
    files = {path.stem: _read(path) for path in paths}
    for path in paths:
        try:
            spec = ConnectorSpec.model_validate(_with_shared(files[path.stem], files))
        except (ValueError, ValidationError) as err:
            raise ConnectorFileError(f"{path.name}: {err}") from err
        if spec.id != path.stem:
            raise ConnectorFileError(f"{path.name}: the file must be called {spec.id}.yaml")
        out[spec.id] = spec
    return out
